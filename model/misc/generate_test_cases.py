"""
This module generates AI-authored CSV test suites for a target Python
function, in the exact format `AbinModel.parse_csv_data` (and the
`benchmarks/*.csv` files) expect: a `test_cases`/`expected_output` pair
of columns plus one `paramName: type` column per function parameter.

Supports three providers -- Anthropic (Claude), OpenAI (ChatGPT), and
Google (Gemini) -- all normalized to the same structured `TestCaseSuite`
output. Each provider's API key is read from its usual environment
variable (ANTHROPIC_API_KEY / OPENAI_API_KEY / GEMINI_API_KEY, see
`.env`) or can be passed in explicitly per call (e.g. from the frontend).

Design note: the LLM is asked to reason about what the function's name,
signature, and docstring say it *should* do, and to derive
`expected_output` from that intended behavior -- not by mentally
executing the (possibly buggy) implementation. That's the whole point of
a bug-repair test suite: it has to encode the correct behavior, not
whatever the current, potentially-defective code happens to produce.
"""
import argparse
import ast
import json
from pathlib import Path
from typing import Dict, List, Tuple

from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv(override=True)  # .env's *_API_KEY vars win over blank/stale shell vars

import anthropic
import pandas as pd
from google import genai
from google.genai import types as genai_types
from openai import OpenAI

from model.misc import secrets_store

# Kept in sync with the castType branches in AbinModel.parse_csv_data.
SUPPORTED_CAST_TYPES = {'int', 'float', 'str', 'list', 'dict'}

PROVIDERS = ('anthropic', 'openai', 'gemini')

DEFAULT_MODELS = {
    'anthropic': 'claude-opus-5',
    'openai': 'gpt-5.1',
    'gemini': 'gemini-3.1-pro-preview',
}
# Model IDs move fast -- these are current as of this writing but not
# guaranteed to stay valid. The frontend and --model always let you
# override them; if a request 404s on "model not found", check that
# provider's docs for its current model ID.

# Backward-compatible alias -- generate_test_cases.py's original single-provider default.
DEFAULT_MODEL = DEFAULT_MODELS['anthropic']


class GeneratedTestCase(BaseModel):
    """ One row of the generated suite, as returned by the model.

    `inputs`/`expected_output` are JSON-encoded literal strings (e.g.
    "42", "\\"hello\\"", "[1, 2, 3]", "true", "null") rather than typed
    fields, so the schema doesn't need to special-case every possible
    parameter type -- they're decoded with json.loads() once on our side.
    """
    test_id: str
    description: str
    inputs: List[str]
    expected_output: str


class TestCaseSuite(BaseModel):
    test_cases: List[GeneratedTestCase]


def get_function_source_and_params(source_path: Path, function_name: str) -> Tuple[str, List[str]]:
    """ Returns the target function's source text and parameter names,
    in declaration order.

    :param source_path: Path to the .py file containing the function.
    :type  source_path: Path
    :param function_name: The target function's name.
    :type  function_name: str
    :rtype: Tuple[str, List[str]]
    """
    tree = ast.parse(source_path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function_name:
            params = [arg.arg for arg in node.args.args]
            return ast.unparse(node), params
    raise ValueError(f"Function '{function_name}' not found in {source_path}")


def build_prompt(function_source: str, function_name: str, params: List[str], num_cases: int,
                 extra_instructions: str = '') -> str:
    """ Builds the test-generation prompt for the given function.
    :rtype: str
    """
    return f"""You are a senior SDET designing a minimal-but-thorough unit test suite \
for the Python function `{function_name}` below.

SOURCE:
```python
{function_source}
```

IMPORTANT: The implementation above may be BUGGY -- that is the whole point \
of this exercise. Reason about what the function's name, parameters, and \
docstring say it SHOULD do, and derive `expected_output` from that intended \
behavior, NOT by mentally executing the code as written. If the current \
implementation looks wrong for a case, your expected_output should reflect \
the CORRECT behavior, not whatever this code would currently produce.

METHODOLOGY:
1. Equivalence partitioning: typical valid inputs, and distinct classes of \
invalid/edge inputs where they make sense for this function.
2. Boundary value analysis: minimums, maximums, empty collections, zero, \
values immediately at/around any comparison thresholds you can infer.
3. Condition coverage: for compound boolean logic, pick inputs that flip \
each individual condition's truth value independently (MC/DC).
4. Avoid redundant tests -- one test per distinct logical path/case.

OUTPUT REQUIREMENTS:
- Generate approximately {num_cases} test cases.
- The function's parameters, in order, are: {', '.join(params)}.
- For each test case, `inputs` must be a list of exactly {len(params)} \
strings, one per parameter in that order, each a JSON-encoded literal \
(e.g. "42", "3.14", "\\"hello\\"", "[1, 2, 3]", "true", "null").
- `expected_output` must likewise be a single JSON-encoded literal string.
- `test_id` values must be unique (e.g. T001, T002, ...).
- `description` is a short one-line rationale for what the case covers.
{extra_instructions}"""


def _to_csv_cell(value, cast_type: str) -> str:
    """ Renders a decoded JSON value as the raw text a CSV cell needs to
    hold for `parse_csv_data` to reconstruct it under `cast_type`.
    :rtype: str
    """
    if cast_type in ('dict', 'json') or cast_type.startswith('list') or cast_type.startswith('tuple'):
        return json.dumps(value)
    return str(value)


def build_dataframe(suite: TestCaseSuite, params: List[str], param_types: Dict[str, str]) -> pd.DataFrame:
    """ Converts a generated TestCaseSuite into the benchmarks/*.csv shape.
    :rtype: pd.DataFrame
    """
    rows = []
    for tc in suite.test_cases:
        if len(tc.inputs) != len(params):
            # Malformed row (wrong arity) -- skip rather than fail the whole suite.
            continue
        row = {
            'test_cases': tc.test_id,
            'expected_output': repr(json.loads(tc.expected_output)),
        }
        for name, raw in zip(params, tc.inputs):
            cast_type = param_types[name]
            row[f'{name}: {cast_type}'] = _to_csv_cell(json.loads(raw), cast_type)
        rows.append(row)
    columns = ['test_cases', 'expected_output'] + [f'{p}: {param_types[p]}' for p in params]
    return pd.DataFrame(rows, columns=columns)


def build_injectable_dataframe(suite: TestCaseSuite, params: List[str], param_types: Dict[str, str]) -> pd.DataFrame:
    """ Converts a generated TestCaseSuite into the *parsed* shape
    `AbinModel.inject_tests()` expects: bare parameter-name columns
    (no "name: type" suffix) holding real typed Python values -- what
    `AbinModel.parse_csv_data()` itself produces from a CSV file, not
    the raw cell-text shape `build_dataframe()` renders for `write_csv()`.
    :rtype: pd.DataFrame
    """
    rows = []
    for tc in suite.test_cases:
        if len(tc.inputs) != len(params):
            continue
        row = {'test_cases': tc.test_id, 'expected_output': json.loads(tc.expected_output)}
        for name, raw in zip(params, tc.inputs):
            row[name] = json.loads(raw)
        rows.append(row)
    columns = ['test_cases', 'expected_output'] + list(params)
    return pd.DataFrame(rows, columns=columns)


def _call_anthropic(prompt: str, model: str, api_key: str = None) -> TestCaseSuite:
    """ :rtype: TestCaseSuite """
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    response = client.messages.parse(
        model=model,
        max_tokens=8000,
        thinking={"type": "adaptive"},
        messages=[{"role": "user", "content": prompt}],
        output_format=TestCaseSuite,
    )
    return response.parsed_output


def _call_openai(prompt: str, model: str, api_key: str = None) -> TestCaseSuite:
    """ :rtype: TestCaseSuite """
    client = OpenAI(api_key=api_key) if api_key else OpenAI()
    completion = client.beta.chat.completions.parse(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        response_format=TestCaseSuite,
    )
    return completion.choices[0].message.parsed


def _call_gemini(prompt: str, model: str, api_key: str = None) -> TestCaseSuite:
    """ :rtype: TestCaseSuite """
    client = genai.Client(api_key=api_key) if api_key else genai.Client()
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=genai_types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=TestCaseSuite,
        ),
    )
    return response.parsed


_PROVIDER_CALLS = {
    'anthropic': _call_anthropic,
    'openai': _call_openai,
    'gemini': _call_gemini,
}


def _generate_suite(source_path: str, function_name: str, param_types: Dict[str, str],
        num_cases: int, provider: str, model: str, api_key: str = None,
        extra_instructions: str = '') -> Tuple[TestCaseSuite, List[str]]:
    """ Calls the given LLM provider to generate a TestCaseSuite for the
    target function.

    Shared by `generate_test_cases()` and `generate_injectable_test_cases()`
    -- they differ only in which shape they render the result into.

    :param provider: One of PROVIDERS ('anthropic', 'openai', 'gemini').
    :type  provider: str
    :param api_key: Overrides that provider's API key env var for this
        call only (e.g. a key entered in the frontend). Never logged or
        persisted; falls back to the environment/`.env` when omitted.
    :type  api_key: str
    :rtype: Tuple[TestCaseSuite, List[str]]
    """
    if provider not in _PROVIDER_CALLS:
        raise ValueError(f"Unknown provider '{provider}'. Supported: {PROVIDERS}.")

    path = Path(source_path)
    function_source, params = get_function_source_and_params(path, function_name)

    missing = [p for p in params if p not in param_types]
    if missing:
        raise ValueError(
            f"Missing type for parameter(s): {', '.join(missing)}. "
            f"Supported types: {sorted(SUPPORTED_CAST_TYPES)}."
        )

    if not api_key:
        api_key = secrets_store.get_key(provider)  # saved in the app, else the environment/.env
    prompt = build_prompt(function_source, function_name, params, num_cases, extra_instructions)
    suite = _PROVIDER_CALLS[provider](prompt, model or DEFAULT_MODELS[provider], api_key)
    return suite, params


def generate_injectable_test_cases(source_path: str, function_name: str, param_types: Dict[str, str],
        num_cases: int = 10, provider: str = 'anthropic', model: str = None, api_key: str = None) -> pd.DataFrame:
    """ Generates an AI-authored test suite ready for
    `AbinModel.inject_tests()` -- same parameters as `generate_test_cases`,
    but returns the parsed (bare-column, typed-value) shape instead of
    the CSV-file shape.
    :rtype: pd.DataFrame
    """
    suite, params = _generate_suite(source_path, function_name, param_types, num_cases, provider, model, api_key)
    return build_injectable_dataframe(suite, params, param_types)


def generate_test_cases(source_path: str, function_name: str, param_types: Dict[str, str],
        num_cases: int = 10, provider: str = 'anthropic', model: str = None, api_key: str = None) -> pd.DataFrame:
    """ Generates an AI-authored test suite for a target function.

    :param source_path: Path to the .py file containing the function.
    :type  source_path: str
    :param function_name: The target function's name.
    :type  function_name: str
    :param param_types: Maps each parameter name to a CSV cast type
        (one of SUPPORTED_CAST_TYPES).
    :type  param_types: Dict[str, str]
    :param num_cases: Roughly how many test cases to request.
    :type  num_cases: int
    :param provider: One of PROVIDERS ('anthropic', 'openai', 'gemini').
    :type  provider: str
    :param model: The model to use; defaults to DEFAULT_MODELS[provider].
    :type  model: str
    :param api_key: Overrides that provider's API key for this call only.
    :type  api_key: str
    :rtype: pd.DataFrame
    """
    suite, params = _generate_suite(source_path, function_name, param_types, num_cases, provider, model, api_key)
    return build_dataframe(suite, params, param_types)


def generate_test_case_frames(source_path: str, function_name: str, param_types: Dict[str, str],
        num_cases: int = 10, provider: str = 'anthropic', model: str = None,
        api_key: str = None, extra_instructions: str = '') -> Tuple[pd.DataFrame, pd.DataFrame]:
    """ One LLM call, both renderings of the result: the typed frame
    `AbinModel.inject_tests()` needs, and the benchmarks/*.csv-shaped frame
    for showing/exporting the same cases (rows line up 1:1).
    :rtype: Tuple[pd.DataFrame, pd.DataFrame]  (injectable, csv_shaped)
    """
    suite, params = _generate_suite(source_path, function_name, param_types, num_cases, provider, model, api_key,
                                    extra_instructions)
    return (build_injectable_dataframe(suite, params, param_types),
            build_dataframe(suite, params, param_types))


def _already_written(frame: pd.DataFrame, params: List[str], limit: int = 40) -> str:
    """ Prompt text listing cases teammates already produced (inputs -> expected). """
    lines = [f"- ({', '.join(repr(r[p]) for p in params)}) -> {r['expected_output']!r}"
             for _, r in frame.head(limit).iterrows()]
    return ("\nOther test authors on this task have ALREADY written the cases below. Do not repeat or "
            "trivially vary them; cover different behaviours, boundaries and failure modes.\n"
            + "\n".join(lines) + "\n")


def generate_frames(source_path: str, function_name: str, param_types: Dict[str, str], num_cases: int,
                    participants: List[Dict[str, str]], extra_instructions: str = '',
                    progress=None) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """ Generates tests with one or several LLMs.

    `participants` is a list of {"provider", "model", "api_key"} (model/api_key
    optional). With one participant this is exactly generate_test_case_frames.
    With several they work as a team, taking turns: the cases are split between
    them, and each later participant is shown what the earlier ones wrote and
    asked for different cases. Duplicate inputs are dropped, ids are prefixed
    with the author (`anthropic_T001`), and a participant that fails (bad key,
    outage) is skipped with a message; only if all fail does this raise.
    :rtype: Tuple[pd.DataFrame, pd.DataFrame]  (injectable, csv_shaped)
    """
    say = progress or (lambda _m: None)
    if not participants:
        raise ValueError("No AI provider selected.")
    if len(participants) == 1:
        p = participants[0]
        return generate_test_case_frames(source_path, function_name, param_types, num_cases, p["provider"],
                                         p.get("model") or None, p.get("api_key") or None, extra_instructions)
    params = list(param_types)
    n = len(participants)
    typed: List[pd.DataFrame] = []
    shown: List[pd.DataFrame] = []
    seen = set()
    errors = []
    for i, p in enumerate(participants):
        share = num_cases // n + (1 if i < num_cases % n else 0)
        if share <= 0:
            continue
        name = p["provider"]
        so_far = pd.concat(typed, ignore_index=True) if typed else None
        extra = extra_instructions + (_already_written(so_far, params) if so_far is not None else '')
        say(f"  {name}: writing {share} case(s)" + (f" (after seeing {len(so_far)} from the others)" if so_far is not None else "") + "...")
        try:
            t, c = generate_test_case_frames(source_path, function_name, param_types, share, name,
                                             p.get("model") or None, p.get("api_key") or None, extra)
        except Exception as e:
            errors.append(f"{name}: {e}")
            say(f"  [error] {name} failed ({e}); continuing with the others.")
            continue
        keep = []
        for idx, row in t.iterrows():
            key = repr([row[x] for x in params])
            keep.append(key not in seen)
            seen.add(key)
        dropped = keep.count(False)
        if dropped:
            say(f"  {name}: dropped {dropped} duplicate case(s).")
        mask = pd.Series(keep, index=t.index)
        t, c = t[mask].reset_index(drop=True), c[mask].reset_index(drop=True)
        ids = [f"{name}_{x}" for x in t["test_cases"]]
        t["test_cases"], c["test_cases"] = ids, ids
        typed.append(t)
        shown.append(c)
    if not typed:
        raise RuntimeError("; ".join(errors) or "no test cases were generated")
    return pd.concat(typed, ignore_index=True), pd.concat(shown, ignore_index=True)


def write_csv(df: pd.DataFrame, output_path: str) -> None:
    """ Writes a generated test suite DataFrame to a CSV file.
    :rtype: None
    """
    df.to_csv(output_path, index=False)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate an AI-authored CSV test suite for a Python function."
    )
    parser.add_argument("source", help="Path to the .py file containing the target function")
    parser.add_argument("function", help="Name of the target function")
    parser.add_argument("types", help="Comma-separated name:type pairs, e.g. 'x:int,y:int,z:int'")
    parser.add_argument("-n", "--num-cases", type=int, default=10)
    parser.add_argument("-o", "--output", default=None, help="Output CSV path (default: <function>.csv)")
    parser.add_argument("-p", "--provider", choices=PROVIDERS, default="anthropic")
    parser.add_argument("-m", "--model", default=None, help="Defaults to that provider's DEFAULT_MODELS entry")
    args = parser.parse_args()

    param_types = dict(pair.split(":") for pair in args.types.split(","))
    df = generate_test_cases(args.source, args.function, param_types, args.num_cases, args.provider, args.model)
    output_path = args.output or f"{args.function}.csv"
    write_csv(df, output_path)
    print(f"Wrote {len(df)} test cases to {output_path}")


if __name__ == "__main__":
    main()
