"""
Mutation testing for a test suite.

A *mutant* is the target function with one small, deliberate change (``<`` ->
``<=``, ``+`` -> ``-``, a deleted statement, ...). A test *kills* a mutant when
the mutant behaves differently from the reference program on that test. The
*mutation score* is killed / total mutants: how many deliberate bugs the suite
would have noticed.

Everything here is pure Python and platform independent (no fork, no signals,
no POSIX-only calls): mutants are compiled and run in memory, and the per-test
timeout is a watchdog thread that raises an exception inside the running
thread (``PyThreadState_SetAsyncExc``), the same mechanism on Windows, macOS
and Linux.

What "reference" means: the program the suite is scored against -- the
repaired program when a repair was found, otherwise the program as given.
A mutant is killed by a test when its outcome (return value, or exception
type, or timeout) differs from the reference's outcome on that test. Tests
whose reference outcome is not repeatable (random, time, ...) cannot kill
anything and are reported as such. Equivalent mutants (changes that do not
alter behaviour) can never be killed and are not detected, so 100% is
usually unreachable; that is why the target is a percentage.
"""
import ast
import contextlib
import copy
import ctypes
import io
import math
import random
import re
import threading
import time
from dataclasses import dataclass, field
from types import ModuleType
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

DEFAULT_TARGET = 0.98
DEFAULT_MAX_MUTANTS = 120
DEFAULT_TIME_BUDGET = 60.0  # seconds for one whole analysis
_MIN_TEST_TIMEOUT = 0.5
_MAX_TEST_TIMEOUT = 3.0
_REFERENCE_TIMEOUT = 1.0
_LOOPING_REFERENCE_LIMIT = 0.2
_ADDRESS_RE = re.compile(r"0x[0-9a-fA-F]+")


class _MutantTimeout(Exception):
    """ Injected into the thread running a mutant that exceeded its time limit. """


# ---------------------------------------------------------------------------
# Mutant generation
# ---------------------------------------------------------------------------

_BINOPS = {
    ast.Add: [ast.Sub], ast.Sub: [ast.Add], ast.Mult: [ast.Add], ast.Div: [ast.Mult],
    ast.FloorDiv: [ast.Div], ast.Mod: [ast.Mult], ast.Pow: [ast.Mult],
    ast.BitAnd: [ast.BitOr], ast.BitOr: [ast.BitAnd], ast.BitXor: [ast.BitAnd],
    ast.LShift: [ast.RShift], ast.RShift: [ast.LShift],
}
_CMPOPS = {
    ast.Lt: [ast.LtE, ast.Gt], ast.LtE: [ast.Lt, ast.GtE], ast.Gt: [ast.GtE, ast.Lt],
    ast.GtE: [ast.Gt, ast.LtE], ast.Eq: [ast.NotEq], ast.NotEq: [ast.Eq],
    ast.Is: [ast.IsNot], ast.IsNot: [ast.Is], ast.In: [ast.NotIn], ast.NotIn: [ast.In],
}
_SYMBOLS = {
    ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.FloorDiv: "//", ast.Mod: "%",
    ast.Pow: "**", ast.BitAnd: "&", ast.BitOr: "|", ast.BitXor: "^", ast.LShift: "<<",
    ast.RShift: ">>", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=", ast.Eq: "==",
    ast.NotEq: "!=", ast.Is: "is", ast.IsNot: "is not", ast.In: "in", ast.NotIn: "not in",
    ast.And: "and", ast.Or: "or",
}


@dataclass
class Mutant:
    id: int
    line: int          # line in the ORIGINAL source
    description: str
    source: str        # full mutated module source
    killed_by: List[int] = field(default_factory=list)  # indices into the test suite
    analyzed: bool = False


def _sym(op) -> str:
    return _SYMBOLS.get(type(op), type(op).__name__)


def _short(node: ast.AST, limit: int = 60) -> str:
    try:
        text = ast.unparse(node).replace("\n", " ")
    except Exception:
        text = type(node).__name__
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _find_function(tree: ast.Module, name: str):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    return None


def _is_docstring(fn, stmt) -> bool:
    return (bool(fn.body) and stmt is fn.body[0] and isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str))


def _sites(fn) -> List[Tuple[int, str, object]]:
    """ Every place a mutation can be applied: (index of the node in ast.walk
    order, kind, parameter). ast.walk order is deterministic, so the same index
    finds the same node in a deep copy. """
    sites = []
    doc = fn.body[0].value if fn.body and _is_docstring(fn, fn.body[0]) else None
    for idx, node in enumerate(ast.walk(fn)):
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            sites += [(idx, "binop", new) for new in _BINOPS[type(node.op)]]
        elif isinstance(node, ast.AugAssign) and type(node.op) in _BINOPS:
            sites += [(idx, "augop", new) for new in _BINOPS[type(node.op)]]
        elif isinstance(node, ast.Compare):
            for pos, op in enumerate(node.ops):
                sites += [(idx, "cmp", (pos, new)) for new in _CMPOPS.get(type(op), [])]
        elif isinstance(node, ast.BoolOp):
            sites.append((idx, "boolop", None))
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub)):
            sites.append((idx, "unary", None))
        elif isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, bool):
                sites.append((idx, "const", None))
            elif isinstance(v, (int, float)):
                sites.append((idx, "const", None))
            elif isinstance(v, str) and node is not doc:
                sites.append((idx, "const", None))
        elif isinstance(node, (ast.If, ast.While, ast.IfExp)):
            sites.append((idx, "negate", None))
        elif isinstance(node, ast.Return) and node.value is not None and not (
                isinstance(node.value, ast.Constant) and node.value.value is None):
            sites.append((idx, "return_none", None))
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)) or (
                isinstance(node, ast.Expr) and not _is_docstring(fn, node)):
            sites.append((idx, "delete", None))
    return sites


def _apply(tree: ast.Module, fn_name: str, idx: int, kind: str, param) -> Optional[str]:
    """ Applies one mutation to `tree` in place; returns a description (or None
    if it turned out not to apply). """
    fn = _find_function(tree, fn_name)
    nodes = list(ast.walk(fn))
    node = nodes[idx]
    line = getattr(node, "lineno", 0)
    if kind == "binop":
        before = _sym(node.op)
        node.op = param()
        return f"line {line}: `{before}` -> `{_sym(node.op)}` in `{_short(node)}`"
    if kind == "augop":
        before = _sym(node.op)
        node.op = param()
        return f"line {line}: `{before}=` -> `{_sym(node.op)}=` in `{_short(node)}`"
    if kind == "cmp":
        pos, new = param
        before = _sym(node.ops[pos])
        node.ops[pos] = new()
        return f"line {line}: `{before}` -> `{_sym(node.ops[pos])}` in `{_short(node)}`"
    if kind == "boolop":
        before = _sym(node.op)
        node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
        return f"line {line}: `{before}` -> `{_sym(node.op)}` in `{_short(node)}`"
    if kind == "unary":
        before = _short(node)
        parent = next(p for p in nodes if any(c is node for c in ast.iter_child_nodes(p)))
        _replace_child(parent, node, node.operand)
        return f"line {line}: removed `{'-' if isinstance(node.op, ast.USub) else 'not'}` from `{before}`"
    if kind == "const":
        v = node.value
        if isinstance(v, bool):
            node.value = not v
        elif isinstance(v, (int, float)):
            node.value = v + 1
        else:
            node.value = "" if v else "mutant"
        return f"line {line}: constant `{v!r}` -> `{node.value!r}`"
    if kind == "negate":
        before = _short(node.test)
        node.test = ast.UnaryOp(op=ast.Not(), operand=node.test)
        return f"line {line}: condition `{before}` negated"
    if kind == "return_none":
        before = _short(node)
        node.value = ast.Constant(value=None)
        return f"line {line}: `{before}` -> `return None`"
    if kind == "delete":
        before = _short(node)
        parent = next(p for p in nodes if any(c is node for c in ast.iter_child_nodes(p)))
        _replace_child(parent, node, ast.Pass())
        return f"line {line}: removed statement `{before}`"
    return None


def _replace_child(parent, old, new) -> None:
    for name, value in ast.iter_fields(parent):
        if value is old:
            setattr(parent, name, new)
            return
        if isinstance(value, list):
            for i, item in enumerate(value):
                if item is old:
                    value[i] = new
                    return


def _fix_body(tree: ast.Module) -> None:
    ast.fix_missing_locations(tree)


def generate_mutants(source: str, function_name: str, max_mutants: int = DEFAULT_MAX_MUTANTS,
                     seed: int = 0) -> List[Mutant]:
    """ Mutants of `function_name` (the rest of the module is left alone).
    Mutants that do not change the program text, or duplicate an earlier one,
    are dropped. If there are more than `max_mutants`, a seeded sample is
    kept, so the same inputs always give the same mutants.
    :rtype: List[Mutant]
    """
    tree = ast.parse(source)
    fn = _find_function(tree, function_name)
    if fn is None:
        raise ValueError(f"Function '{function_name}' not found.")
    original_text = ast.unparse(tree)
    seen = {original_text}
    found: List[Mutant] = []
    for idx, kind, param in _sites(fn):
        candidate = copy.deepcopy(tree)
        try:
            description = _apply(candidate, function_name, idx, kind, param)
            _fix_body(candidate)
            text = ast.unparse(candidate)
            compile(text, "<mutant>", "exec")
        except Exception:
            continue
        if description is None or text in seen:
            continue
        seen.add(text)
        line = int(re.match(r"line (\d+)", description).group(1))
        found.append(Mutant(id=0, line=line, description=description, source=text))
    if len(found) > max_mutants:
        keep = sorted(random.Random(seed).sample(range(len(found)), max_mutants))
        found = [found[i] for i in keep]
    for i, m in enumerate(found, 1):
        m.id = i
    return found


# ---------------------------------------------------------------------------
# Running a suite
# ---------------------------------------------------------------------------

Outcome = Tuple[str, str]  # ("ok", repr(result)) | ("exc", ExceptionName) | ("timeout", "")


_WORKER_STACK = 16 * 1024 * 1024  # non-main threads get a small default stack on macOS/Windows


def _outcome_of(call: Callable[[], object], seconds: float) -> Tuple[Outcome, object, float]:
    """ Runs `call` on a worker thread with a time limit. Returns
    (outcome, raw result or None, seconds taken).

    On timeout the worker is sent an exception (PyThreadState_SetAsyncExc, the
    same on every OS). Code that swallows it (a bare `except:` inside a loop)
    cannot be stopped by any means short of killing the process, so after a
    grace period the worker is abandoned -- it is a daemon thread, so it never
    blocks exit -- and the test counts as a timeout. """
    box: Dict[str, object] = {}

    def work():
        try:
            box["result"] = call()
            box["outcome"] = ("ok", _ADDRESS_RE.sub("0x", repr(box["result"])))
        except _MutantTimeout:
            box["outcome"] = ("timeout", "")
        except BaseException as e:  # a mutant may even call exit(); that is just an outcome
            box["outcome"] = ("exc", type(e).__name__)

    worker = threading.Thread(target=work, daemon=True)
    previous = threading.stack_size()
    try:
        threading.stack_size(_WORKER_STACK)
    except (ValueError, RuntimeError):
        pass
    started = time.perf_counter()
    try:
        worker.start()
    finally:
        try:
            threading.stack_size(previous)
        except (ValueError, RuntimeError):
            pass
    worker.join(seconds)
    if worker.is_alive():
        grace = time.monotonic() + 1.0
        while worker.is_alive() and time.monotonic() < grace:
            ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(worker.ident), ctypes.py_object(_MutantTimeout))
            worker.join(0.05)
        return ("timeout", ""), None, time.perf_counter() - started
    return box.get("outcome", ("exc", "WorkerError")), box.get("result"), time.perf_counter() - started


def _rows(test_suite) -> List[tuple]:
    """ (test name, expected, args) per row; same layout ModelTester reads. """
    return [(name, expected, args) for _, name, expected, *args in test_suite.itertuples()]


def run_suite(source: str, function_name: str, test_suite,
              timeouts: Optional[Sequence[float]] = None) -> List[Tuple[Outcome, object, float]]:
    """ Runs every test against `source` in a fresh in-memory module. Each test
    gets its own copy of the arguments, so a mutant that edits its inputs cannot
    leak into the next test.
    :rtype: List[Tuple[Outcome, object, float]]  (outcome, raw result, seconds)
    """
    rows = _rows(test_suite)
    module = ModuleType("mutation_target")
    try:
        exec(compile(source, "<mutation_target>", "exec"), module.__dict__)
        func = getattr(module, function_name)
    except BaseException as e:
        failure: Outcome = ("exc", type(e).__name__)
        return [(failure, None, 0.0)] * len(rows)
    out = []
    for i, (_, _, args) in enumerate(rows):
        limit = timeouts[i] if timeouts is not None else _REFERENCE_TIMEOUT
        args_copy = copy.deepcopy(args)
        out.append(_outcome_of(lambda a=args_copy: func(*a), limit))
    return out


def passes_oracle(source: str, function_name: str, test_suite) -> List[bool]:
    """ Which tests' expected outputs does `source` produce? (Used to vet
    AI-written tests against the reference program.)
    :rtype: List[bool]
    """
    rows = _rows(test_suite)
    results = run_suite(source, function_name, test_suite)
    verdicts = []
    for (outcome, raw, _), (_, expected, _) in zip(results, rows):
        try:
            verdicts.append(outcome[0] == "ok" and bool(raw == expected))
        except Exception:
            verdicts.append(False)
    return verdicts


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

@dataclass
class MutationReport:
    function: str
    test_names: List[str]
    mutants: List[Mutant]
    stable: List[bool]                     # per test: reference outcome repeatable
    reference_passes: List[Optional[bool]]  # per test: reference output == expected
    complete: bool = True                  # False if the time budget ran out
    reference_failures: int = 0

    # --- derived -----------------------------------------------------------
    @property
    def analyzed(self) -> List[Mutant]:
        return [m for m in self.mutants if m.analyzed]

    @property
    def killed(self) -> int:
        return sum(1 for m in self.analyzed if m.killed_by)

    @property
    def score(self) -> float:
        n = len(self.analyzed)
        return self.killed / n if n else 0.0

    def kills_by_test(self) -> List[Set[int]]:
        """ For each test, the ids of the mutants it kills. """
        kills: List[Set[int]] = [set() for _ in self.test_names]
        for m in self.analyzed:
            for t in m.killed_by:
                kills[t].add(m.id)
        return kills


def analyze_suite(source: str, function_name: str, test_suite, *,
                  max_mutants: int = DEFAULT_MAX_MUTANTS, time_budget: float = DEFAULT_TIME_BUDGET,
                  should_stop: Optional[Callable[[], bool]] = None,
                  progress: Optional[Callable[[str], None]] = None) -> MutationReport:
    """ Scores `test_suite` against mutants of `function_name` in `source`.
    :rtype: MutationReport
    """
    say = progress or (lambda _msg: None)
    stop = should_stop or (lambda: False)
    names = [str(n) for n in test_suite["test_cases"].tolist()]
    deadline = time.monotonic() + time_budget
    # Anything the target prints would otherwise flood the console/CLI.
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        mutants = generate_mutants(source, function_name, max_mutants)
        say(f"Generated {len(mutants)} mutant(s) of {function_name}().")
        first = run_suite(source, function_name, test_suite)
        # A test that already timed out is not re-run for the stability check
        # (a near-zero limit just reproduces the timeout), so a looping
        # reference costs one timeout per test, not two.
        second = run_suite(source, function_name, test_suite,
                           [0.05 if a[0][0] == "timeout" else _REFERENCE_TIMEOUT for a in first])
        stable = [a[0] == b[0] for a, b in zip(first, second)]
        # Where the reference itself loops, a mutant that also loops is "the
        # same", so a short limit is enough to tell, and keeps a buggy
        # reference from making every mutant pay the full timeout.
        timeouts = [_LOOPING_REFERENCE_LIMIT if a[0][0] == "timeout"
                    else min(max(_MIN_TEST_TIMEOUT, 10 * max(a[2], b[2])), _MAX_TEST_TIMEOUT)
                    for a, b in zip(first, second)]
        rows = _rows(test_suite)
        passes: List[Optional[bool]] = []
        for (outcome, raw, _), (_, expected, _) in zip(first, rows):
            try:
                passes.append(outcome[0] == "ok" and bool(raw == expected))
            except Exception:
                passes.append(False)
        report = MutationReport(function_name, names, mutants, stable, passes,
                                reference_failures=sum(1 for p in passes if not p))
        reference = [r[0] for r in first]
        for n, mutant in enumerate(mutants, 1):
            if stop():
                report.complete = False
                break
            if time.monotonic() > deadline:
                report.complete = False
                say(f"Time budget reached after {n - 1} of {len(mutants)} mutants.")
                break
            results = run_suite(mutant.source, function_name, test_suite, timeouts)
            mutant.killed_by = [i for i, (res, ref) in enumerate(zip(results, reference))
                                if stable[i] and res[0] != ref]
            mutant.analyzed = True
            if n % 10 == 0 or n == len(mutants):
                say(f"Mutation testing: {n}/{len(mutants)} mutants, score so far "
                    f"{100 * report.score:.0f}%.")
    return report


def minimal_suite(report: MutationReport, target: float = DEFAULT_TARGET,
                  max_tests: Optional[int] = None) -> Dict[str, object]:
    """ Smallest set of tests (greedy set cover) that kills at least `target` of
    the mutants the whole suite kills. With `max_tests`, stops there instead and
    says whether the target was reached.
    :rtype: dict
    """
    kills = report.kills_by_test()
    goal_set = set().union(*kills) if kills else set()
    needed = min(len(goal_set), max(0, math.ceil(target * len(goal_set) - 1e-9)))
    chosen: List[int] = []
    covered: Set[int] = set()
    while len(covered) < needed and (max_tests is None or len(chosen) < max_tests):
        best, gain = None, 0
        for t, ks in enumerate(kills):
            if t in chosen:
                continue
            g = len(ks - covered)
            if g > gain:
                best, gain = t, g
        if best is None:
            break
        chosen.append(best)
        covered |= kills[best]
    chosen.sort()
    n = len(report.analyzed)
    return {
        "target": target,
        "tests": chosen,
        "reached": len(covered) >= needed,
        "retained": (len(covered) / len(goal_set)) if goal_set else 1.0,
        "score": (len(covered) / n) if n else 0.0,
    }


def report_to_dict(report: MutationReport, target: float = DEFAULT_TARGET,
                   max_tests: Optional[int] = None) -> Dict[str, object]:
    """ JSON-friendly summary: overall score, per-test contributions, surviving
    mutants, the minimal suite and the tests it would remove.
    :rtype: dict
    """
    kills = report.kills_by_test()
    n = len(report.analyzed)
    mini = minimal_suite(report, target, max_tests)
    keep = set(mini["tests"])
    covered: Set[int] = set()
    tests = []
    for t, name in enumerate(report.test_names):
        others = set().union(*(k for j, k in enumerate(kills) if j != t)) if len(kills) > 1 else set()
        marginal = kills[t] - covered           # new kills, in suite order
        covered |= kills[t]
        tests.append({
            "index": t, "name": name,
            "kills": len(kills[t]),
            "standalone_score": (len(kills[t]) / n) if n else 0.0,
            "unique_kills": len(kills[t] - others),
            "marginal_kills": len(marginal),
            "cumulative_score": (len(covered) / n) if n else 0.0,
            "stable": report.stable[t],
            "passes_reference": report.reference_passes[t],
            "keep": t in keep,
        })
    removed = sorted((x for x in tests if not x["keep"]), key=lambda x: (x["kills"], x["unique_kills"], x["index"]))
    survivors = [m for m in report.analyzed if not m.killed_by]
    return {
        "function": report.function,
        "complete": report.complete,
        "mutants_total": len(report.mutants),
        "mutants_analyzed": n,
        "killed": report.killed,
        "survived": n - report.killed,
        "score": report.score,
        "tests": tests,
        "unstable_tests": [x["name"] for x in tests if not x["stable"]],
        "reference_failures": report.reference_failures,
        "survivors": [{"id": m.id, "line": m.line, "description": m.description} for m in survivors],
        "minimal": {
            "target": target, "max_tests": max_tests, "count": len(keep), "of": len(tests),
            "reached": mini["reached"], "retained": mini["retained"], "score": mini["score"],
            "tests": sorted(keep),
        },
        "removed": [{"index": x["index"], "name": x["name"], "kills": x["kills"]} for x in removed],
    }
