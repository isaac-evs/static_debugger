"""
How many tests does a function need? Estimated from its code, not typed in.

The count is built from the structure the tests have to exercise:

  paths       cyclomatic complexity = 1 + decision points. This is the number of
              independent paths, i.e. the minimum for 100% branch coverage.
              Decisions: if/elif, loops, except handlers, conditional
              expressions, comprehension loops/filters, assert, match cases, and
              every extra operand of `and`/`or`.
  boundaries  +1 per distinct relational comparison (<, <=, >, >=): the path
              tests land on either side of a threshold, the extra test lands ON it.
  conditions  +1 per compound `and`/`or` condition (MC/DC needs n+1 tests for n
              operands; the paths already supply most of them).
  loops       +1 per loop (zero, one and many iterations, not just skip/enter).
  inputs      +1 for collection/string parameters (empty input) and +1 if there
              are numeric parameters (zero / negative), at most 3 together.

Functions in the same file that the target calls are counted too (they run
whenever the target does). Three figures come out: `minimum` (paths only),
`recommended` (all of the above) and `thorough` (1.5x). The number to ASK an
LLM for is the recommended count plus 20%, because some generated cases get
dropped (duplicates, wrong expected output), minus the tests the suite already
has. This is a starting point: the mutation loop that follows measures what the
suite actually misses and tops it up.
"""
import ast
import math
from typing import Dict, Optional, Set

OVERSAMPLE = 1.2
THOROUGH = 1.5
MAX_TESTS = 60
_RELATIONAL = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)


def _functions(tree: ast.Module) -> Dict[str, ast.AST]:
    return {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _called_names(fn: ast.AST) -> Set[str]:
    return {n.func.id for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}


def _reachable(funcs: Dict[str, ast.AST], target: str) -> Dict[str, ast.AST]:
    """ The target plus every module-level function it calls, transitively. """
    seen: Dict[str, ast.AST] = {}
    todo = [target]
    while todo:
        name = todo.pop()
        if name in seen or name not in funcs:
            continue
        seen[name] = funcs[name]
        todo.extend(_called_names(funcs[name]))
    return seen


def estimate_tests(source: str, function_name: str, param_types: Optional[Dict[str, str]] = None,
                   existing: int = 0) -> Dict[str, object]:
    """ :param param_types: {parameter: csv type} (e.g. 'list[int]'); used for the input cases.
    :param existing: tests the suite already has.
    :raises ValueError: if the function is not in `source`.
    """
    tree = ast.parse(source)
    funcs = _functions(tree)
    if function_name not in funcs:
        raise ValueError(f"Function '{function_name}' not found.")
    scope = _reachable(funcs, function_name)

    decisions = 0
    loops = 0
    boolops = 0
    relational = set()
    for fn in scope.values():
        for node in ast.walk(fn):
            if isinstance(node, (ast.If, ast.IfExp, ast.ExceptHandler, ast.Assert)):
                decisions += 1
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                decisions += 1
                loops += 1
            elif isinstance(node, ast.comprehension):
                decisions += 1 + len(node.ifs)
                loops += 1
            elif isinstance(node, ast.BoolOp):
                decisions += len(node.values) - 1
                boolops += 1
            elif hasattr(ast, "match_case") and isinstance(node, ast.match_case):
                decisions += 1
            if isinstance(node, ast.Compare) and any(isinstance(op, _RELATIONAL) for op in node.ops):
                relational.add(ast.unparse(node))

    paths = 1 + decisions
    boundaries = len(relational)
    types = param_types
    if types is None:
        params = [a.arg for a in funcs[function_name].args.args]
        types = {p: "" for p in params}
    collections = sum(1 for t in types.values() if t.startswith(("list", "tuple", "dict", "str", "json")))
    numeric = any(t in ("int", "float") for t in types.values())
    inputs = min(3, collections + (1 if numeric else 0))

    recommended = paths + boundaries + boolops + loops + inputs
    thorough = math.ceil(recommended * THOROUGH)
    target = min(MAX_TESTS, math.ceil(recommended * OVERSAMPLE))
    to_generate = max(0, target - max(0, existing))

    reasons = [f"{paths} independent paths (complexity {paths}: {decisions} decision point(s) + 1)"]
    if boundaries:
        reasons.append(f"{boundaries} boundary case(s) for relational comparison(s)")
    if boolops:
        reasons.append(f"{boolops} compound and/or condition(s)")
    if loops:
        reasons.append(f"{loops} loop(s): zero, one and many iterations")
    if inputs:
        reasons.append(f"{inputs} input-domain case(s) (empty / zero inputs)")
    if len(scope) > 1:
        reasons.append("includes " + ", ".join(sorted(n for n in scope if n != function_name)) + "()")
    return {
        "function": function_name,
        "complexity": paths,
        "minimum": paths,
        "recommended": recommended,
        "thorough": thorough,
        "target": target,
        "existing": existing,
        "generate": to_generate,
        "reasons": reasons,
        "breakdown": {"paths": paths, "boundaries": boundaries, "conditions": boolops, "loops": loops,
                      "inputs": inputs},
    }
