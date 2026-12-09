"""
Minimal Flask frontend for AbinDebugger.

Mirrors cli.py's flags (--model, --tests, --func, --complexity, --schema,
--generate-ai-tests, --ai-model) as an HTML form -- model/tests files and
target functions are auto-detected instead of typed in, and the run
streams live progress into an in-page terminal panel instead of a
separate results page.

Can be started from anywhere -- it chdirs to a fixed directory itself,
so form paths and config.py's relative paths (e.g. SQLITE_DB_PATH)
resolve consistently either way:

    python3 frontend/app.py
    # or
    cd frontend && python3 app.py

When frozen into a desktop app with PyInstaller (see desktop.py), bundled
resources (templates/, benchmarks/) are read from the extracted bundle
(sys._MEIPASS), which is often read-only and wiped between launches, so
writable state (patterns.db) instead lives under ~/.abindebugger. Running
from source, both are just the project root, unchanged from before.

The repair run executes on a background thread so it can stream live
while the request/response cycle stays free for the browser's SSE
connection. AbinModel's per-test timeout is a threading.Timer
(utils.start_test_timer -- cross-platform, unlike the SIGALRM it used
to be) that just flips a shared flag (config.TIMEOUT_SIGNAL_RECEIVED),
which AbinCollector.collect() polls on every traced line/call and
raises TimeoutError from *whichever thread is actually executing the
candidate* (see model/debugger/AbinCollector.py). That polling happens
on the worker thread, so ordinary hung Python code (loops, recursion)
is still correctly interrupted here, same as in cli.py. The one real
gap: code that blocks in a C-level call with no Python bytecode/trace
events (e.g. a long time.sleep(), a blocking network call) won't be
interrupted by this mechanism on any thread -- for that case, use the
Abort button (POST /abort/<run_id>, checked cooperatively between
hypotheses in AbinModel._search) to bail out of the run itself.
"""
import ast
import csv
import io
import json
import logging
import math
import os
import queue
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from textwrap import dedent
from urllib.parse import urlsplit

if getattr(sys, "frozen", False):
    # Inside a PyInstaller bundle: bundled data files (templates/,
    # benchmarks/) live under the extraction root, not next to this file.
    RESOURCE_ROOT = Path(sys._MEIPASS)
    DATA_DIR = Path.home() / ".abindebugger"  # writable, persists across launches
else:
    RESOURCE_ROOT = Path(__file__).resolve().parent.parent
    DATA_DIR = RESOURCE_ROOT

sys.path.insert(0, str(RESOURCE_ROOT))
DATA_DIR.mkdir(parents=True, exist_ok=True)
os.chdir(DATA_DIR)  # config.py's relative paths (e.g. SQLITE_DB_PATH) and
                     # cli.py's convention both assume cwd == a fixed,
                     # writable directory; enforce that regardless of where
                     # this was launched from. (Requires use_reloader=False
                     # below -- Werkzeug's reloader re-execs using a relative
                     # script path that breaks once cwd has moved.)

import pandas as pd
from flask import Flask, Response, jsonify, render_template, request

import cli  # runs cli.load_settings(), wiring DebugController.APP_SETTINGS
import config as DebugController
import logger as AbinLogging
from AbinModel import AbinModel, parse_csv_data
from model.core.ModelTester import PassedTest
from model.HypothesisRefinement import AbductionSchema
from model.misc import pattern_store, secrets_store, suite_analysis
from model.misc.mining_jobs import mine_repos, parse_repo, parse_repo_list
from model.misc.popular_repos import fetch_popular
from model.misc.test_estimator import OVERSAMPLE, estimate_tests
from model.misc.test_detection import detect_tests
from model.misc.generate_test_cases import DEFAULT_MODELS, PROVIDERS, generate_frames

# patterns.db (the mined bug-fix pattern database HypothesisGenerator reads
# from -- read-only outside of cli.py --mine) ships as a bundled resource,
# not writable state, so it must resolve against RESOURCE_ROOT regardless of
# cwd/DATA_DIR. cli.load_settings()'s fallback leaves this as a bare
# relative "patterns.db", which would otherwise silently resolve to an
# empty DB under DATA_DIR and starve the search of every learned pattern.
DebugController.APP_SETTINGS["SQLITE_DB_PATH"] = str(RESOURCE_ROOT / "patterns.db")
# Patterns mined through the UI go here (writable, survives app updates) and are
# read next to the shipped database -- see model/misc/pattern_store.py.
DebugController.APP_SETTINGS["USER_PATTERNS_DB_PATH"] = str(DATA_DIR / "user_patterns.db")

app = Flask(__name__, template_folder=str(RESOURCE_ROOT / "frontend" / "templates"))

SCHEMA_MAP = {
    "DFS": AbductionSchema.DFS,
    "BFS": AbductionSchema.BFS,
    "A_STAR": AbductionSchema.A_star,
}

BENCHMARKS_DIR = RESOURCE_ROOT / "benchmarks"

RUNS = {}  # run_id -> queue.Queue, populated by _execute_run, drained by /stream
_DONE = object()  # sentinel marking end-of-stream on a run's queue

RUN_RESULTS = {}  # run_id -> CSV text for /download, populated once a run finishes
_MAX_STORED_RESULTS = 30  # bounds memory for a long-lived local session

RUN_AI_TESTS = {}  # run_id -> CSV text of the LLM-generated test cases, for /ai-tests download
RUN_REPAIRS = {}  # run_id -> (filename, source) of a successfully repaired program, for /repaired download

RUN_SUITES = {}  # run_id -> {"pruned": csv, "full": csv}, the analysed suite, for /suite download

RUN_CANCEL_EVENTS = {}  # run_id -> threading.Event, set by /abort, checked by AbinModel._search


def _outcome_label(observation, index: int) -> str:
    """ 'PASSED'/'FAILED' for observation[index], or '' if that index
    doesn't exist (the run never got that far -- e.g. AI test generation
    or AbinModel setup failed before any test executed).

    Observations are positional (same order/length as the test suite
    DataFrame), not name-keyed: a test that never got to execute is
    recorded with the generic name 'UndefinedTest', so correlating by
    name would collide multiple real tests into one row. Index is the
    only reliable join key.
    :rtype: str
    """
    if not observation or index >= len(observation):
        return ""
    return "PASSED" if observation[index][1] is PassedTest else "FAILED"


def _build_results_csv(test_ids, prev_observation, new_observation) -> str:
    """ Renders a before/after pass-fail table as CSV text, joining
    purely by position (see _outcome_label).
    :rtype: str
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["test_case", "before", "after"])
    for i, test_id in enumerate(test_ids):
        writer.writerow([test_id, _outcome_label(prev_observation, i), _outcome_label(new_observation, i)])
    return buf.getvalue()


def resolve_path(raw: str) -> str:
    """ Resolves a form path against the bundled resource root, not the
    process's cwd -- so "benchmarks/Middle.py" works the same whether
    running from source (any launch directory) or from a frozen build.
    :rtype: str
    """
    path = Path(raw)
    return str(path if path.is_absolute() else RESOURCE_ROOT / path)


def list_benchmark_files():
    """ Auto-detects available model (.py) and test-suite (.csv) files
    under benchmarks/, as project-root-relative paths.
    :rtype: Tuple[List[str], List[str]]
    """
    if not BENCHMARKS_DIR.is_dir():
        return [], []
    models = sorted(f"benchmarks/{p.name}" for p in BENCHMARKS_DIR.glob("*.py"))
    tests = sorted(f"benchmarks/{p.name}" for p in BENCHMARKS_DIR.glob("*.csv"))
    return models, tests


def list_functions(model_path: str) -> list:
    """ Auto-detects top-level function names defined in a .py file.
    :rtype: List[str]
    """
    tree = ast.parse(Path(model_path).read_text())
    return [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _suspicious_payload(function: str, src_lines, influence_path, scores) -> dict:
    """ The data behind the "suspicious lines" view: every line of the program
    the fault localizer analysed, with its Ochiai suspiciousness (None for lines
    no test executed) and its place in the order the search will try them.

    Scores and ranks are separate on purpose: lines can tie on score, and the
    rank breaks ties by proximity to the top line, so a lower rank is not
    necessarily a lower score.
    :rtype: dict
    """
    rank_of = {}
    for position, (_, lineno) in enumerate(influence_path, 1):
        rank_of.setdefault(lineno, position)
    score_of = {}
    for (_, lineno), score in scores.items():
        score_of[lineno] = max(score, score_of.get(lineno, score))
    return {
        "function": function,
        "ranked": len(rank_of),
        "lines": [
            {"n": n, "text": text, "score": score_of.get(n), "rank": rank_of.get(n)}
            for n, text in enumerate(src_lines, 1)
        ],
    }


class _QueueLogHandler(logging.Handler):
    """ Forwards a single run's debugging_logger records into its SSE
    queue, filtered to the run's own worker thread so concurrent runs
    (e.g. two browser tabs) never cross-talk. """

    def __init__(self, q: queue.Queue, thread_id: int):
        super().__init__()
        self.q = q
        self.thread_id = thread_id

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread != self.thread_id:
            return
        message = dedent(str(record.getMessage())).strip()
        if message:
            self.q.put(message)


def _execute_run(run_id: str, q: queue.Queue, form: dict, cancel_event: threading.Event) -> None:
    """ Runs one debugging session (mirrors cli.py's main()), pushing
    each progress line into `q` as it happens instead of printing.
    Runs on a background thread -- see the module docstring's caveat
    about signal-based per-test timeouts. """
    handler = _QueueLogHandler(q, threading.get_ident())
    logger_obj = AbinLogging.debugging_logger
    prev_level = logger_obj.level
    logger_obj.addHandler(handler)
    logger_obj.setLevel(logging.INFO)  # force visibility for the live terminal, regardless of .env LOG_LEVEL
    start_time = time.time()
    try:
        model_path = resolve_path(form.get("model", ""))
        tests_path = resolve_path(form.get("tests", ""))
        func_name = form.get("func", "")
        complexity = int(form.get("complexity") or 3)
        schema = form.get("schema", "DFS")
        ai_auto = (form.get("generate_ai_tests") or "").strip().lower() == "auto"  # size it from the code
        num_ai_tests = 0 if ai_auto else int(form.get("generate_ai_tests") or 0)
        participants = _participants(form)  # keys are never logged or persisted -- used for this run only
        ai_label = ", ".join(f"{p['provider']}/{p['model']}" for p in participants)
        do_mutation = form.get("mutation") == "on" or form.get("score_only") == "on"
        score_only = form.get("score_only") == "on"
        target = min(max(float(form.get("mutation_target") or 98), 1.0), 100.0) / 100.0
        max_rounds = max(1, int(form.get("mutation_rounds") or 3))
        max_tests = int(form["mutation_max_tests"]) if (form.get("mutation_max_tests") or "").strip() else None

        q.put(f"Loading test suite from {tests_path}...")
        try:
            df = pd.read_csv(tests_path, keep_default_na=False)
        except Exception as e:
            q.put(f"[error] Failed to load test suite: {e}")
            return
        test_cases, parsed_types = parse_csv_data(df)

        raw_suite = df
        if not score_only:
            q.put(f"Initializing repair for '{func_name}' in '{model_path}'...")
            q.put(f"Complexity: {complexity} | Schema: {schema}")
        try:
            abin = AbinModel(
                function_name=func_name,
                bugged_file_path=model_path,
                test_suite=test_cases,
                max_complexity=complexity,
                abduction_schema=SCHEMA_MAP[schema],
            )
        except Exception as e:
            q.put(f"[error] Failed to initialize AbinModel: {e}")
            return
        abin.cancel_event = cancel_event
        # Sent the moment the original program has been localized -- before any
        # hypothesis is tried -- so the view is there while the search runs.
        abin.on_localization = lambda src_lines, path, scores: q.put(
            "SUSPICIOUS::" + json.dumps(_suspicious_payload(func_name, src_lines, path, scores)))

        round_tests = num_ai_tests  # how many cases each later (mutation-driven) round asks for
        if ai_auto and not cancel_event.is_set():
            est = estimate_tests(Path(model_path).read_text(encoding="utf-8"), func_name,
                                 param_types_of(parsed_types), existing=len(test_cases))
            q.put(f"Estimated test need for {func_name}(): about {est['recommended']} "
                  f"(at least {est['minimum']}, thorough {est['thorough']}) -- " + "; ".join(est["reasons"]) + ".")
            num_ai_tests = est["generate"]
            round_tests = max(3, math.ceil(est["target"] * 0.25))
            if num_ai_tests == 0:
                q.put(f"The suite already has {len(test_cases)} test(s), enough for the estimate; "
                      "not generating more up front (the mutation rounds can still add some).")
            else:
                q.put(f"Asking for {num_ai_tests} new case(s): target {est['target']} "
                      f"(recommended + {round((OVERSAMPLE - 1) * 100)}% for cases that get dropped) minus the {len(test_cases)} existing.")
        if num_ai_tests > 0 and not cancel_event.is_set():
            param_types = dict(zip(parsed_types["input_args"], parsed_types["type"]))
            q.put(f"Generating {num_ai_tests} AI-authored test case(s) via {ai_label}"
                  + (" (taking turns)" if len(participants) > 1 else "") + "...")
            try:
                ai_tests, ai_tests_csv = generate_frames(
                    model_path, func_name, param_types, num_ai_tests, participants, progress=q.put)
            except Exception as e:
                q.put(f"[error] AI test generation failed: {e}. Continuing without AI-generated tests.")
            else:
                abin.inject_tests(ai_tests)
                raw_suite = pd.concat([df, ai_tests_csv.reindex(columns=df.columns)], ignore_index=True)
                q.put(f"Injected {len(ai_tests)} AI-generated test case(s). Test suite size: {len(abin.test_suite)}")
                # Shown/exported as soon as they exist -- not only if the repair
                # succeeds -- since they're worth reviewing either way.
                _publish_ai_tests(run_id, q, ai_tests_csv, participants)
            # AI generation is a blocking network call, not interruptible via
            # cancel_event -- if the user aborted while it was in flight, skip
            # straight to reporting the abort instead of starting the search.

        if cancel_event.is_set():
            q.put("Aborted by user.")
            q.put("RESULT::" + json.dumps({"status": "aborted", "message": "Aborted by user.", "code": None}))
            return

        if score_only:
            _execute_mutation(run_id, q, cancel_event, model_path, func_name, abin.test_suite, raw_suite, len(df),
                              None, target, max_rounds, max_tests, round_tests, participants,
                              param_types_of(parsed_types))
            q.put("RESULT::" + json.dumps({"status": "scored", "message": "Suite analysis finished.", "code": None}))
            return

        try:
            repaired_code, behavior, prev_observation, new_observation = abin.start_auto_debugging()
        except Exception as e:
            q.put(f"[error] Debugging run failed: {e}")
            return

        if cancel_event.is_set():
            q.put("Aborted by user.")
            q.put("RESULT::" + json.dumps({"status": "aborted", "message": "Aborted by user.", "code": None}))
            return

        # Valid first: for a program that already passes, the engine hands
        # back its unchanged source, which is not a repair (and must never
        # be offered as a "repaired program").
        if behavior.name == "Valid":
            result = {"status": "valid", "message": "NO DEFECT FOUND. All tests passed on the original model.",
                      "code": None}
        elif repaired_code:
            result = {"status": "success", "message": "SUCCESSFUL REPAIR! Found candidate fix:",
                      "code": "\n".join(repaired_code)}
            filename = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(model_path).stem) + "_repaired.py"
            if len(RUN_REPAIRS) >= _MAX_STORED_RESULTS:
                RUN_REPAIRS.pop(next(iter(RUN_REPAIRS)))
            RUN_REPAIRS[run_id] = (filename, result["code"] + "\n")
            result["program"] = {
                "function": func_name,
                "filename": filename,
                "download_url": f"/repaired/{run_id}.py",
            }
        else:
            result = {"status": "failed",
                      "message": "UNABLE TO REPAIR. No candidate hypotheses passed the test suite.", "code": None}

        test_ids = test_cases["test_cases"].tolist()
        before_passed = sum(1 for i in range(len(test_ids)) if _outcome_label(prev_observation, i) == "PASSED")
        after_passed = sum(1 for i in range(len(test_ids)) if _outcome_label(new_observation, i) == "PASSED")
        result["stats"] = {
            "function": func_name,
            "complexity": complexity,
            "schema": schema,
            "hypotheses_tried": abin.abduction_breadth,
            "duration_seconds": round(time.time() - start_time, 2),
            "before_passed": before_passed,
            "after_passed": after_passed,
            "total_tests": len(test_ids),
            "download_url": f"/download/{run_id}.csv",
        }
        if len(RUN_RESULTS) >= _MAX_STORED_RESULTS:
            RUN_RESULTS.pop(next(iter(RUN_RESULTS)))
        RUN_RESULTS[run_id] = _build_results_csv(test_ids, prev_observation, new_observation)

        q.put("RESULT::" + json.dumps(result))
        if do_mutation and not cancel_event.is_set():
            _execute_mutation(run_id, q, cancel_event, model_path, func_name, abin.test_suite, raw_suite, len(df),
                              result["code"] if result["status"] == "success" else None,
                              target, max_rounds, max_tests, round_tests, participants,
                              param_types_of(parsed_types))
    finally:
        logger_obj.removeHandler(handler)
        logger_obj.setLevel(prev_level)
        RUN_CANCEL_EVENTS.pop(run_id, None)
        q.put(_DONE)


def _publish_ai_tests(run_id, q, ai_tests_csv, participants) -> None:
    """ Stores the AI-written cases for download and sends them to the page's
    "AI-generated test cases" panel (called again when later rounds add more). """
    if len(RUN_AI_TESTS) >= _MAX_STORED_RESULTS and run_id not in RUN_AI_TESTS:
        RUN_AI_TESTS.pop(next(iter(RUN_AI_TESTS)))
    RUN_AI_TESTS[run_id] = ai_tests_csv.to_csv(index=False)
    q.put("AI_TESTS::" + json.dumps({
        "provider": ", ".join(p["provider"] for p in participants),
        "model": ", ".join(p["model"] for p in participants),
        "columns": [str(c) for c in ai_tests_csv.columns],
        "rows": [[str(v) for v in row] for row in ai_tests_csv.itertuples(index=False)],
        "download_url": f"/ai-tests/{run_id}.csv",
        "filename": f"abindebugger_ai_tests_{run_id[:8]}.csv",
    }))


def _participants(form: dict) -> list:
    """ The LLMs to generate with. `ai_collab` (JSON list of {provider, model, api_key}) with two or
    more entries means they collaborate; otherwise the single-provider fields are used.
    :rtype: list
    """
    chosen = []
    try:
        for item in json.loads(form.get("ai_collab") or "[]"):
            if item.get("provider") in PROVIDERS and all(c["provider"] != item["provider"] for c in chosen):
                chosen.append({"provider": item["provider"],
                               "model": item.get("model") or DEFAULT_MODELS[item["provider"]],
                               "api_key": None})  # keys come from the key manager (secrets_store), never the form
    except (ValueError, AttributeError, TypeError):
        chosen = []
    if len(chosen) >= 2:
        return chosen
    provider = form.get("ai_provider") or "anthropic"
    return [{"provider": provider, "model": form.get("ai_model") or DEFAULT_MODELS.get(provider),
             "api_key": None}]


def param_types_of(parsed_types) -> dict:
    """ {parameter: csv type} of a parsed suite. :rtype: dict """
    return dict(zip(parsed_types["input_args"], parsed_types["type"]))


def _execute_mutation(run_id, q, cancel_event, model_path, func_name, parsed, raw, base_rows, repaired_source,
                      target, max_rounds, max_tests, round_tests, participants,
                      param_types) -> None:
    """ Scores the suite against mutants of the repaired program (or of the
    program as given when there is no repair), optionally improving it
    iteratively, and streams the result to the page. Never raises: a failure
    here must not take down a repair that already succeeded. """
    try:
        original = Path(model_path).read_text(encoding="utf-8")
        reference = repaired_source if repaired_source else original
        q.put("")
        q.put("Mutation testing the suite against "
              + ("the repaired program..." if repaired_source else "the program as given (no repair available)..."))
        generator = None
        if round_tests > 0:
            generator = lambda extra: generate_frames(
                model_path, func_name, param_types, round_tests, participants, extra, progress=q.put)
        data = suite_analysis.analyze(
            reference, func_name, parsed, raw, target=target, max_rounds=max_rounds, generator=generator,
            max_tests=max_tests, should_stop=cancel_event.is_set, progress=q.put)
        for line in suite_analysis.summary_lines(data):
            q.put(line)
        if len(data["final_raw"]) > len(raw):  # iterative rounds added AI tests: show them with the others
            _publish_ai_tests(run_id, q, data["final_raw"].iloc[base_rows:], participants)
        if len(RUN_SUITES) >= _MAX_STORED_RESULTS:
            RUN_SUITES.pop(next(iter(RUN_SUITES)))
        RUN_SUITES[run_id] = {"pruned": data["pruned_csv"], "full": data["final_raw"].to_csv(index=False)}
        payload = suite_analysis.public(data)
        payload["reference"] = "repaired" if repaired_source else "original"
        payload["downloads"] = {
            "pruned": {"url": f"/suite/{run_id}.csv?kind=pruned", "filename": f"abindebugger_minimal_suite_{run_id[:8]}.csv"},
            "full": {"url": f"/suite/{run_id}.csv?kind=full", "filename": f"abindebugger_full_suite_{run_id[:8]}.csv"},
        }
        q.put("MUTATION::" + json.dumps(payload))
    except Exception as e:
        q.put(f"[error] Mutation analysis failed: {e}")


_MINE_LOCK = threading.Lock()  # one mining job at a time: two clones of one repo would collide


def _execute_mine(run_id: str, q: queue.Queue, spec: dict, cancel_event: threading.Event) -> None:
    """ Mines one or many GitHub repositories (an explicit list, or the most
    popular Python projects) and adds the new patterns to the user database.
    Each repository is saved when it finishes; aborting keeps those and
    discards only the one in progress. """
    # Everything that can raise lives inside the try: the finally below is the
    # only thing that releases _MINE_LOCK and ends the stream, so a failure
    # before it would leave every later mining request stuck on "already running".
    handler = None
    logger_obj = AbinLogging.mining_logger
    prev_level = logger_obj.level
    start_time = time.time()
    try:
        handler = _QueueLogHandler(q, threading.get_ident())
        logger_obj.addHandler(handler)
        logger_obj.setLevel(logging.INFO)  # visible in the live terminal regardless of .env LOG_LEVEL
        user_db = DebugController.APP_SETTINGS["USER_PATTERNS_DB_PATH"]
        shipped_db = DebugController.APP_SETTINGS["SQLITE_DB_PATH"]
        repos = spec.get("repos")
        if repos is None:
            already = [r["repo"] for r in pattern_store.pattern_summary(shipped_db, user_db)["repos"]]
            q.put(f"Looking up the {spec['popular']} most popular Python repositories on GitHub "
                  f"(skipping {len(already)} already mined, and any over {spec['max_mb']} MB)...")
            found, note = fetch_popular(spec["popular"], spec["max_mb"], already)
            if note:
                q.put(f"Note: {note}.")
            if not found:
                q.put("[error] No repositories to mine.")
                return
            q.put("Will mine: " + ", ".join(r["repo"] for r in found))
            repos = [parse_repo(r["repo"]) for r in found]
        result = mine_repos(repos, user_db=user_db, shipped_db=shipped_db, say=q.put, cancel_event=cancel_event)
        done, failed = result["mined"], result["failed"]
        summary = (f"{result['inserted']} new pattern(s) added from {len(done)} repositor{'y' if len(done) == 1 else 'ies'}"
                   + (f"; {result['duplicates']} already known" if result["duplicates"] else "")
                   + f" ({result['commits_scanned']} commits scanned)."
                   + (f" {len(failed)} failed: " + ", ".join(f['repo'] for f in failed) + "." if failed else ""))
        if result["aborted"]:
            summary = "Aborted by user. Finished repositories were kept: " + summary
            q.put(summary)
            q.put("RESULT::" + json.dumps({"status": "aborted", "message": summary, "code": None}))
            return
        if done and result["inserted"] == 0:
            summary += " Only commits that change exactly one line of one .py file are usable, so many repositories yield few or none."
        if not done and failed:
            q.put("RESULT::" + json.dumps({"status": "failed", "message": summary, "code": None}))
            return
        q.put("RESULT::" + json.dumps({
            "status": "mined", "message": summary, "code": None,
            "mined": {"repos": done, "failed": failed, "inserted": result["inserted"],
                      "duplicates": result["duplicates"], "commits_scanned": result["commits_scanned"],
                      "seconds": round(time.time() - start_time, 1)},
        }))
    except Exception as e:
        q.put(f"[error] Mining failed: {e}")
    finally:
        if handler is not None:
            logger_obj.removeHandler(handler)
        logger_obj.setLevel(prev_level)
        RUN_CANCEL_EVENTS.pop(run_id, None)
        _MINE_LOCK.release()
        q.put(_DONE)


@app.route("/", methods=["GET"])
def index():
    models, tests = list_benchmark_files()
    return render_template(
        "index.html",
        models=models,
        tests=tests,
        providers=PROVIDERS,
        default_models=DEFAULT_MODELS,
    )


@app.route("/functions", methods=["GET"])
def functions():
    model = request.args.get("model", "")
    if not model:
        return jsonify({"functions": []})
    try:
        return jsonify({"functions": list_functions(resolve_path(model))})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


@app.before_request
def _protect_keys():
    """ The key routes hand out secrets, so they only answer the local page itself:
    the Host must be the loopback name (defeats DNS rebinding) and changes need a
    header a cross-site form cannot send (defeats forged requests). """
    if not request.path.startswith("/keys"):
        return None
    host = urlsplit("//" + (request.host or "")).hostname or ""
    if host.lower() not in _LOCAL_HOSTS:
        return jsonify({"error": "Key management is only available from this computer."}), 403
    if request.method != "GET" and request.headers.get("X-AbinDebugger") != "1":
        return jsonify({"error": "Missing request header."}), 403
    return None


@app.after_request
def _no_store_keys(resp):
    if request.path.startswith("/keys"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/keys", methods=["GET"])
def keys():
    return jsonify({"keys": secrets_store.status(), "path": str(secrets_store.secrets_path())})


@app.route("/keys/<provider>", methods=["PUT"])
def save_key(provider):
    try:
        key = secrets_store.clean_key(provider, request.form.get("key", ""))
        secrets_store.save_key(provider, key)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except OSError as e:
        return jsonify({"error": f"Couldn't write the key file: {e.strerror or e}"}), 500
    return jsonify({"ok": True})


@app.route("/keys/<provider>", methods=["DELETE"])
def remove_key(provider):
    if provider not in secrets_store.ENV_VARS:
        return jsonify({"error": "Unknown provider."}), 404
    try:
        secrets_store.delete_key(provider)
    except OSError as e:
        return jsonify({"error": f"Couldn't update the key file: {e.strerror or e}"}), 500
    return jsonify({"ok": True})


@app.route("/keys/<provider>/reveal", methods=["GET"])
def reveal_key(provider):
    source, key = secrets_store.key_source(provider)
    if not key:
        return jsonify({"error": "No key set."}), 404
    return jsonify({"key": key, "source": source})


@app.route("/keys/<provider>/test", methods=["POST"])
def test_key(provider):
    """ Checks the key typed in the box (not yet saved) if given, else the one in use. """
    if provider not in secrets_store.ENV_VARS:
        return jsonify({"error": "Unknown provider."}), 404
    typed = request.form.get("key", "").strip()
    try:
        key = secrets_store.clean_key(provider, typed) if typed else secrets_store.get_key(provider)
    except ValueError as e:
        return jsonify({"ok": False, "message": str(e)})
    if not key:
        return jsonify({"ok": False, "message": "No key set."})
    ok, message = secrets_store.check_key(provider, key)
    return jsonify({"ok": ok, "message": message})


@app.route("/detect", methods=["GET"])
def detect():
    """ Automatic test-case detection for a model: the suites that fit it
    (by name and by matching columns) and the functions those suites exercise. """
    model = request.args.get("model", "")
    if not model:
        return jsonify({"tests": []})
    try:
        _, tests = list_benchmark_files()
        found = detect_tests(resolve_path(model), [resolve_path(t) for t in tests])
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    root = str(RESOURCE_ROOT)
    for d in found:
        d["path"] = Path(d["path"]).relative_to(root).as_posix()  # same form the dropdown uses on every OS
    return jsonify({"tests": found})


@app.route("/estimate", methods=["GET"])
def estimate():
    """ How many tests the function needs, from its code (and the chosen suite's size). """
    model, func, tests = (request.args.get(k, "") for k in ("model", "func", "tests"))
    if not model or not func:
        return jsonify({"error": "model and func are required"}), 400
    try:
        types, existing = None, 0
        if tests:
            df = pd.read_csv(resolve_path(tests), keep_default_na=False)
            existing = len(df)
            types = {c.split(":")[0].strip(): c.split(":")[1].strip() for c in df.columns[2:] if ":" in c}
        return jsonify(estimate_tests(Path(resolve_path(model)).read_text(encoding="utf-8"), func, types, existing))
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/run", methods=["POST"])
def run():
    run_id = uuid.uuid4().hex
    q = queue.Queue()
    RUNS[run_id] = q
    cancel_event = threading.Event()
    RUN_CANCEL_EVENTS[run_id] = cancel_event
    threading.Thread(target=_execute_run, args=(run_id, q, request.form.to_dict(), cancel_event), daemon=True).start()
    return jsonify({"run_id": run_id})


@app.route("/patterns", methods=["GET"])
def patterns():
    summary = pattern_store.pattern_summary(
        DebugController.APP_SETTINGS["SQLITE_DB_PATH"], DebugController.APP_SETTINGS["USER_PATTERNS_DB_PATH"])
    summary["git_available"] = shutil.which("git") is not None
    return jsonify(summary)


@app.route("/mine", methods=["POST"])
def mine():
    """ Starts a mining job: `repos` (one or several, comma/space/newline separated) or
    `popular` (how many of the most-starred Python repositories to take). """
    try:
        popular = int(request.form.get("popular") or 0)
        max_mb = int(request.form.get("max_mb") or 300)
        if popular:
            if not 1 <= popular <= 50:
                raise ValueError("Choose between 1 and 50 popular repositories.")
            spec = {"popular": popular, "max_mb": max(1, max_mb)}
        else:
            spec = {"repos": parse_repo_list(request.form.get("repo", ""))}
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if shutil.which("git") is None:
        return jsonify({"error": "Mining needs Git, which isn't installed on this computer. "
                                 "Install it from https://git-scm.com/downloads and restart the app."}), 400
    if not _MINE_LOCK.acquire(blocking=False):
        return jsonify({"error": "A mining job is already running."}), 409
    run_id = uuid.uuid4().hex
    RUNS[run_id] = queue.Queue()
    cancel_event = threading.Event()
    RUN_CANCEL_EVENTS[run_id] = cancel_event
    threading.Thread(target=_execute_mine, args=(run_id, RUNS[run_id], spec, cancel_event), daemon=True).start()
    return jsonify({"run_id": run_id})


@app.route("/popular", methods=["GET"])
def popular():
    """ Preview of what "mine popular repositories" would take. """
    try:
        count = min(max(int(request.args.get("count", 10)), 1), 50)
        max_mb = max(1, int(request.args.get("max_mb", 300)))
    except ValueError:
        return jsonify({"error": "count and max_mb must be numbers"}), 400
    already = [r["repo"] for r in pattern_store.pattern_summary(
        DebugController.APP_SETTINGS["SQLITE_DB_PATH"], DebugController.APP_SETTINGS["USER_PATTERNS_DB_PATH"])["repos"]]
    found, note = fetch_popular(count, max_mb, already)
    return jsonify({"repos": found, "note": note})


@app.route("/abort/<run_id>", methods=["POST"])
def abort(run_id):
    """ Best-effort cancellation: sets a flag AbinModel._search checks
    between hypotheses (and recursive dives), so it stops within roughly
    one hypothesis's worth of test evaluation rather than instantly --
    there's no safe way to hard-kill a running Python thread mid-write.
    :rtype: Response
    """
    cancel_event = RUN_CANCEL_EVENTS.get(run_id)
    if cancel_event is None:
        return jsonify({"error": "unknown or already-finished run_id"}), 404
    cancel_event.set()
    return jsonify({"ok": True})


@app.route("/stream/<run_id>", methods=["GET"])
def stream(run_id):
    q = RUNS.get(run_id)
    if q is None:
        return jsonify({"error": "unknown run_id"}), 404

    def generate():
        while True:
            item = q.get()
            if item is _DONE:
                yield "event: done\ndata: {}\n\n"
                break
            for line in str(item).splitlines() or [""]:
                yield f"data: {line}\n\n"
        RUNS.pop(run_id, None)

    return Response(generate(), mimetype="text/event-stream")


@app.route("/download/<run_id>.csv", methods=["GET"])
def download(run_id):
    csv_text = RUN_RESULTS.get(run_id)
    if csv_text is None:
        return jsonify({"error": "unknown or expired run_id"}), 404
    return Response(
        csv_text,
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="abindebugger_{run_id[:8]}.csv"'},
    )


@app.route("/ai-tests/<run_id>.csv", methods=["GET"])
def download_ai_tests(run_id):
    csv_text = RUN_AI_TESTS.get(run_id)
    if csv_text is None:
        return jsonify({"error": "no AI-generated tests for this run_id (or expired)"}), 404
    return Response(
        csv_text,
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="abindebugger_ai_tests_{run_id[:8]}.csv"'},
    )


@app.route("/suite/<run_id>.csv", methods=["GET"])
def download_suite(run_id):
    kind = request.args.get("kind", "pruned")
    stored = RUN_SUITES.get(run_id)
    if stored is None or kind not in stored:
        return jsonify({"error": "no analysed suite for this run_id (or expired)"}), 404
    return Response(
        stored[kind],
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="abindebugger_{kind}_suite_{run_id[:8]}.csv"'},
    )


@app.route("/repaired/<run_id>.py", methods=["GET"])
def download_repaired(run_id):
    stored = RUN_REPAIRS.get(run_id)
    if stored is None:
        return jsonify({"error": "no repaired program for this run_id (or expired)"}), 404
    filename, source = stored
    return Response(
        source,
        mimetype="text/x-python",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


if __name__ == "__main__":
    app.run(debug=True, port=5000, use_reloader=False, threaded=True)
