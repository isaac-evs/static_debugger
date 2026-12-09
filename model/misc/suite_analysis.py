"""
Mutation analysis of a test suite, including the optional *iterative* loop.

Is the process iterative? Only when it has to be, and it says so: the suite is
scored once (round 1). If the score is already at the target there is nothing
more to do and the result reports `iterative: False`. If it is below the target
and an AI test generator is available, further rounds ask the LLM for tests
aimed at the mutants that survived, vet them against the reference program,
re-score, and keep going until the target is met, a round adds nothing, or the
round limit is reached. Without a generator the analysis is single-pass.
Every result carries the per-round history and why it stopped.
"""
from typing import Callable, Dict, List, Optional, Tuple

import pandas as pd

from model.misc.mutation_testing import (
    DEFAULT_MAX_MUTANTS, DEFAULT_TARGET, DEFAULT_TIME_BUDGET,
    MutationReport, analyze_suite, passes_oracle, report_to_dict,
)

Generator = Callable[[str], Tuple[pd.DataFrame, pd.DataFrame]]  # extra instructions -> (typed frame, csv frame)

STOP_REASONS = {
    "target_reached": "target score reached",
    "no_survivors": "no surviving mutants",
    "no_generator": "below target, but no AI test generator is configured, so no further rounds",
    "max_rounds": "round limit reached",
    "no_improvement": "the new tests did not raise the score",
    "no_valid_tests": "none of the new tests agreed with the reference program",
    "generation_failed": "test generation failed",
    "time_budget": "time budget exhausted",
    "aborted": "aborted",
}


def _survivor_prompt(report_dict: dict, limit: int = 15) -> str:
    lines = [f"- {s['description']}" for s in report_dict["survivors"][:limit]]
    return (
        "\nThe current suite fails to detect the deliberate defects (mutants) listed below. "
        "Each is a small change to the function. Write tests that a CORRECT implementation passes "
        "but that an implementation containing that change would fail. Do not repeat existing cases.\n"
        + "\n".join(lines) + "\n"
    )


def analyze(reference_source: str, function_name: str, parsed: pd.DataFrame, raw: pd.DataFrame, *,
            target: float = DEFAULT_TARGET, max_rounds: int = 3, generator: Optional[Generator] = None,
            max_tests: Optional[int] = None, max_mutants: int = DEFAULT_MAX_MUTANTS,
            time_budget: float = DEFAULT_TIME_BUDGET,
            should_stop: Callable[[], bool] = lambda: False,
            progress: Callable[[str], None] = lambda _m: None) -> Dict[str, object]:
    """ :param parsed: the suite as AbinModel runs it (typed values).
    :param raw: the same suite in CSV-cell form, row for row (used to export the pruned suite).
    :returns: report dict (see mutation_testing.report_to_dict) plus
        `rounds`, `iterative`, `stop_reason`, `target`, `pruned_csv`, `final_parsed`, `final_raw`.
    """
    parsed, raw = parsed.reset_index(drop=True), raw.reset_index(drop=True)
    kwargs = dict(max_mutants=max_mutants, time_budget=time_budget, should_stop=should_stop, progress=progress)
    report = analyze_suite(reference_source, function_name, parsed, **kwargs)
    data = report_to_dict(report, target, max_tests)
    rounds = [{"round": 1, "tests": len(parsed), "score": data["score"], "added": 0, "rejected": 0, "kept": True}]
    reason = None
    while reason is None:
        if data["score"] >= target:
            reason = "target_reached"
        elif not data["survivors"]:
            reason = "no_survivors"
        elif should_stop():
            reason = "aborted"
        elif not data["complete"]:
            reason = "time_budget"
        elif generator is None:
            reason = "no_generator"
        elif len(rounds) >= max_rounds:
            reason = "max_rounds"
        else:
            n = len(rounds) + 1
            progress(f"Round {n}: score {100 * data['score']:.0f}% is below the {100 * target:.0f}% target; "
                     f"asking for tests that catch the {len(data['survivors'])} surviving mutant(s)...")
            try:
                new_parsed, new_raw = generator(_survivor_prompt(data))
            except Exception as e:  # network/provider errors must not lose the analysis already done
                progress(f"[error] Test generation failed: {e}")
                reason = "generation_failed"
                continue
            new_parsed = new_parsed.reset_index(drop=True)
            new_raw = new_raw.reset_index(drop=True)
            ids = [f"r{n}_{t}" for t in new_parsed["test_cases"]]
            new_parsed["test_cases"], new_raw["test_cases"] = ids, ids
            ok = passes_oracle(reference_source, function_name, new_parsed)  # the reference is the oracle
            rejected = ok.count(False)
            if rejected:
                progress(f"Discarded {rejected} new test(s) that the reference program does not pass.")
            if not any(ok):
                rounds.append({"round": n, "tests": len(parsed), "score": data["score"], "added": 0,
                               "rejected": rejected, "kept": False})
                reason = "no_valid_tests"
                continue
            keep = pd.Series(ok)
            cand_parsed = pd.concat([parsed, new_parsed[keep].reset_index(drop=True)], ignore_index=True)
            cand_raw = pd.concat([raw, new_raw.reindex(columns=raw.columns)[keep].reset_index(drop=True)],
                                 ignore_index=True)
            cand_report = analyze_suite(reference_source, function_name, cand_parsed, **kwargs)
            cand_data = report_to_dict(cand_report, target, max_tests)
            rounds.append({"round": n, "tests": len(cand_parsed), "score": cand_data["score"],
                           "added": len(cand_parsed) - len(parsed), "rejected": rejected, "kept": True})
            if cand_data["score"] <= data["score"] and cand_data["complete"]:
                rounds[-1]["kept"] = False
                reason = "no_improvement"  # the old suite stays; new tests that add nothing are not kept
                continue
            parsed, raw, report, data = cand_parsed, cand_raw, cand_report, cand_data

    keep_rows = data["minimal"]["tests"]
    data.update({
        "target": target,
        "rounds": rounds,
        "iterative": len(rounds) > 1,
        "stop_reason": reason,
        "stop_reason_text": STOP_REASONS[reason],
        "pruned_csv": raw.iloc[keep_rows].to_csv(index=False),
        "final_parsed": parsed,
        "final_raw": raw,
    })
    return data


def summary_lines(data: dict) -> List[str]:
    """ Plain-text summary (CLI and the live terminal). ASCII only: the Windows
    console's legacy code page cannot print arrows or box characters. """
    m = data["minimal"]
    lines = [
        f"Mutation score: {100 * data['score']:.1f}% ({data['killed']}/{data['mutants_analyzed']} mutants killed"
        + ("" if data["complete"] else f"; partial, {data['mutants_total']} generated") + ")",
        f"Minimal suite: {m['count']} of {m['of']} tests keep {100 * m['retained']:.1f}% of the kills "
        f"(target {100 * data['target']:.0f}%" + ("" if m["reached"] else ", NOT reached within the test limit") + ")",
        f"Iterative: {'yes, ' + str(len(data['rounds'])) + ' rounds' if data['iterative'] else 'no, single pass'}"
        f" -- stopped because {data['stop_reason_text']}",
    ]
    if data["removed"]:
        lines.append("Removable (fewest kills first): " + ", ".join(
            f"{r['name']}({r['kills']})" for r in data["removed"][:10]) + (" ..." if len(data["removed"]) > 10 else ""))
    return lines


def public(data: dict) -> dict:
    """ The JSON-safe part of an analysis result (drops the DataFrames and the CSV text). """
    return {k: v for k, v in data.items() if k not in ("final_parsed", "final_raw", "pruned_csv")}
