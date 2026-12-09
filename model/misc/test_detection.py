"""
Automatic test-case detection: given a program, find the test-suite CSV(s)
that belong to it and the function(s) those tests exercise.

Two independent signals, so a wrong guess from one is caught by the other:
 * file name: ``Middle.py`` <-> ``Middle.csv`` (``RegexV8.py`` <-> ``RegexV8_block0.csv``)
 * shape: a suite's input columns (``x: int, y: int``) must match a function's
   parameters (``def middle(x, y, z)`` needs columns x, y, z, in that order).
"""
import ast
import csv
from pathlib import Path
from typing import Dict, Iterable, List


def function_signatures(model_path: str) -> Dict[str, List[str]]:
    """ Top-level function name -> parameter names, in order.
    :rtype: Dict[str, List[str]]
    """
    tree = ast.parse(Path(model_path).read_text(encoding="utf-8"))
    return {n.name: [a.arg for a in n.args.args]
            for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def csv_parameters(csv_path: str) -> List[str]:
    """ Input-parameter names of a suite: the header minus the first two
    columns (test name, expected output), without the ': type' suffix.
    :rtype: List[str]
    """
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        header = next(csv.reader(f), [])
    return [col.split(":")[0].strip() for col in header[2:]]


def _name_match(model_stem: str, csv_stem: str) -> int:
    """ 2 = same name, 1 = suite name extends the program name, 0 = unrelated. """
    a, b = model_stem.lower(), csv_stem.lower()
    if a == b:
        return 2
    return 1 if b.startswith(a + "_") or b.startswith(a) else 0


def detect_tests(model_path: str, csv_paths: Iterable[str]) -> List[dict]:
    """ Every suite that fits `model_path`, best first. A suite fits if its
    name matches the program's or its columns match some function's
    parameters; name + shape together rank highest.
    :rtype: List[dict]  each {"path", "name_match", "functions", "score"}
    """
    try:
        signatures = function_signatures(model_path)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return []
    stem = Path(model_path).stem
    found = []
    for path in csv_paths:
        try:
            params = csv_parameters(path)
        except (OSError, UnicodeDecodeError, csv.Error):
            continue
        functions = [name for name, p in signatures.items() if p == params]
        name_match = _name_match(stem, Path(path).stem)
        if not functions and not name_match:
            continue
        found.append({"path": str(path), "name_match": name_match, "functions": functions,
                      "score": name_match * 2 + (3 if functions else 0)})
    return sorted(found, key=lambda d: (-d["score"], d["path"]))
