# Changelog

A log of notable fixes and architectural changes, with the reasoning
behind each one. Newest first.

## Estimating how many tests to generate (Auto mode)

**Module:** `model/misc/test_estimator.py` (new), `frontend/app.py` (`/estimate`, `generate_ai_tests=auto`), `frontend/templates/index.html`, `cli.py`, `frontend/AbinDebugger.spec`

**Description:** The number of AI test cases used to be typed in by hand. It is now computed from the function: independent paths (cyclomatic complexity: if/elif, loops, except, conditional expressions, comprehension loops/filters, assert, match cases, every extra operand of and/or) + 1 boundary case per distinct relational comparison + 1 per compound and/or condition + 1 per loop (zero/one/many) + up to 3 input-domain cases (empty collections/strings, zero/negative numbers). Same-file functions the target calls are included. It reports `minimum` (paths only), `recommended` (all of it) and `thorough` (1.5x). The count asked of the LLM is recommended + 20% (some cases get dropped as duplicates or wrong) minus the tests the suite already has, capped at 60; 0 means the suite is already big enough. In Auto mode, later mutation-driven rounds ask for max(3, 25% of the target) cases each, and the mutation loop remains what measures what is actually missing.
UI: "Choose how many cases automatically" in the AI dialog, and a live "Suggested for f(): about N tests (at least ..., thorough ...)" hint under the form (reasons in its tooltip) that follows the selected function and suite. CLI: `--generate-ai-tests auto`, and `--estimate-tests` to just print the estimate. Manual numbers still work.

**Verified:** counting rules on hand-computed snippets (straight line, if/elif/else, nested and/or with a loop, helper functions counted and unused ones not, comprehensions), missing function, the 60 cap, `generate=0` when the suite is big; the `/estimate` route; a full Auto run through the server with a fake provider (asked for 8 = 15 target - 7 existing; mutation round asked for 4); manual mode unchanged; the page in headless Chrome (hint, tooltip, summary, hint follows function changes); CLI estimate and argument validation.
**Not validated:** the formula is a structural heuristic, not calibrated against outcomes. A comparison with the minimal subsets of the benchmarks' hand-written suites showed no clear relationship (those suites only reach 65-91% mutation score, so their sizes say little). Treat the number as a sensible starting point; the mutation score is the real measure. No real LLM was called.

---

## API key manager (save, see, test, replace and remove LLM keys in the UI)

**Module:** `model/misc/secrets_store.py` (new), `model/misc/generate_test_cases.py`, `frontend/app.py`, `frontend/templates/index.html`, `frontend/AbinDebugger.spec`

**Description:** Keys used to be typed into a per-run box and forgotten. The header's "API keys" button (also reachable from the AI dialog) now opens a manager with one row per provider: a status pill (Saved / From ANTHROPIC_API_KEY etc. / Not set), the key masked (`sk-ant...abcd`), Show/Hide (auto-hides after 15 s), Test (one cheap authenticated request), Replace/Add and Remove. Saving checks the key first and, if the provider rejects it, asks for a second click to keep it anyway. The AI summary warns "no key for ..." before a run. Order of use: saved key, then the environment/`.env`; every generation path (UI, CLI, collaboration, iterative rounds) picks it up, and the per-run key boxes are gone.
Stored in `~/.abindebugger/secrets.json` (home directory, so it can't be committed; written atomically, mode 0600 where the OS supports it). **Plain text**, like `.env`: without an OS keychain (not a dependency here) any encryption key would have to sit beside it.
Protections on the `/keys` routes: loopback Host only (DNS rebinding), a custom header on every change (forged forms), `Cache-Control: no-store`, keys never logged or echoed in error messages. The page uses inline two-step buttons instead of `confirm()`, which is unreliable in the desktop webview.

**Verified (macOS):** endpoints (save/clean/reject, reveal, delete, 403 without header or with a foreign Host, saved-over-env precedence, file mode 0600 inside a temp home, no leftover temp files), generation actually receiving the saved key, error text not leaking a key, and the dialog driven in headless Chrome (add with failed check, save anyway, show/hide, test, summary updates). Provider checks were stubbed in the page test and a bogus key was sent to a provider only in the unit test. **Not verified:** a valid key against each real provider; Windows (file permissions there rely on the profile folder); the desktop webview.

---

## Bulk mining: several repositories, or the most popular ones, in one go

**Module:** `model/misc/mining_jobs.py` (new, shared clone/scan/cleanup code moved out of `frontend/app.py`), `model/misc/popular_repos.py` (new), `frontend/app.py`, `frontend/templates/index.html`, `cli.py`

**Description:** "Mine more..." now takes several repositories (comma/space/newline separated) or "the N most popular Python projects" (1-50, with a size cap, default 300 MB). Popular ones come from GitHub's search API (`GITHUB_TOKEN` optional, for rate limits), skipping repositories already mined, archived ones, oversized ones, and curated lists/books/courses by name (they have no code to mine); if GitHub can't be reached a built-in list of well-known projects is used and the page says so. A preview button shows the list first. Repositories are mined one after another, each saved as it finishes: one failing (missing, private, clone error) is reported and skipped; aborting keeps finished ones and discards only the one in progress. CLI: `--mine-popular N [--mine-max-mb MB]`.

The page also shows a "Mining results" panel after a job (per-repository new-pattern counts, failures with their reason, totals) and refreshes the pattern counter.

**Found along the way:** a failed clone left an empty `topRepositories/<owner>` folder behind; now removed.

**Verified:** offline with a fake GitHub (git `insteadOf`): 3-repo batch with one missing repo, re-mine dedupe, bad input (400), popular mode with a stubbed list, out-of-range count (400), abort after the first repo (kept it, no clones left, pre-existing clones untouched); live GitHub search from the server and from the page (headless Chrome). **Not verified:** a long real-world batch of large repositories; real Windows; the CLI `--mine-popular` path was written but not run.

---

## Collaborative test generation (several LLMs at once)

**Module:** `model/misc/generate_test_cases.py` (`generate_frames`), `frontend/app.py`, `frontend/templates/index.html`, `cli.py`

**Description:** Claude, ChatGPT and Gemini can now write the AI tests as a team. The requested cases are split between the chosen models; they take turns, and each later model is shown the cases already written and told to cover different behaviour. Duplicate inputs are dropped, ids are prefixed by author (`openai_T2`), a model that fails (bad key, outage) is skipped with a message, and only if all fail does generation fail. One model selected behaves exactly as before. The iterative mutation rounds use the same team. UI: "Use several models together" in the AI dialog (own model/key per provider); CLI: `--ai-collab anthropic,openai,gemini`.

Also: AI tests added by the iterative mutation rounds now appear in the "AI-generated test cases" panel and its download (before, they were only in the full-suite download).

**Verified:** with fake providers (no API keys here): turn order, hand-off of earlier cases into later prompts, duplicate removal, per-provider keys/models, one failing member, all failing, Flask end to end (suite, download), CLI argument validation, dialog in headless Chrome. **Not verified:** real provider calls.

---

## Mutation testing of the suite: scores, minimal suite, pruning, iterative AI rounds, test auto-detection

**Module:** `model/misc/{mutation_testing,suite_analysis,test_detection}.py` (new), `model/misc/generate_test_cases.py`, `frontend/app.py`, `frontend/templates/index.html`, `cli.py`, `frontend/AbinDebugger.spec`

**Description:**
1. *Mutants and score.* AST mutants of the target function (operator swaps, boundary shifts, negated conditions, constant changes, `return None`, statement deletion); duplicates and no-ops dropped; seeded sample above 120. A test kills a mutant when the mutant's outcome (value, exception type, or timeout) differs from the reference's. Reference = the repaired program, else the program as given (flagged, since a buggy reference makes kills less meaningful). Tests whose reference outcome is not repeatable are reported and cannot kill.
2. *Per-test contribution:* kills, unique kills, new kills in suite order, cumulative score.
3. *Minimal suite* (greedy set cover) keeping >= target % (default 98) of the kills, optionally capped (`--max-tests 20`); tests outside it are listed as removable, fewest kills first; the minimal and full suites download as CSV.
4. *Iterative?* Decided per run and reported: single pass if the target is met or no AI generator is configured; otherwise up to N rounds of AI tests aimed at surviving mutants, vetted against the reference, kept only if the score rises. The stop reason is always shown.
5. *Auto-detection:* `/detect` pairs a model with suites by file name and by CSV columns matching function parameters; the page selects the suite and function.
6. *Benchmark score:* `--score-only` (CLI) / "Score only" (UI) scores a suite against the program without repairing.

**Cross-platform:** no signals/fork; the per-test timeout runs the test on a daemon thread and injects an exception (`PyThreadState_SetAsyncExc`), abandoning the thread if the code swallows it; CLI output is ASCII and tolerant of legacy console code pages; CSV written with explicit newline/encoding; paths returned by `/detect` use forward slashes.

**Verified (macOS):** engine battery (infinite loop, exception-swallowing loop abandoned in ~1.3 s, input mutation isolation, non-deterministic test, printing target, NQueens), end-to-end through the Flask routes (repair + analysis, downloads, score-only), CLI incl. `PYTHONUTF8=0 PYTHONIOENCODING=cp1252`, page driven in headless Chrome and screenshotted. Iterative rounds were exercised with a fake generator only (no API key). **Not verified:** a real Windows machine or the Windows build; real LLM rounds. Known limit: a buggy reference that loops on most tests (e.g. HappyNumber unrepaired) is slow and hits the 60 s budget, reported as partial.

---

## Mine patterns from the UI, suspicious-line view, light console; fix a tracer-pollution regression

**Module:** `frontend/app.py`, `frontend/templates/index.html`, `model/misc/pattern_store.py` (new), `model/misc/bug_mining.py`, `model/HypothesisGenerator.py`, `model/core/{AbinDebugger,ModelTester}.py`, `AbinModel.py`, `cli.py`, `.gitignore`, docs

**Description:**
1. *Mining.* "Mine more..." clones a GitHub repo (as a `git clone` subprocess, so it reports progress, can be cancelled, and fails with a readable message), runs the existing miner, and stores new patterns in a separate `user_patterns.db`, deduplicated by commit hash against both databases (the shipped one already holds repeats: 31,402 rows, 30,679 distinct commits). The shipped `patterns.db` stays read-only (checksum unchanged after mining in the frozen app); `HypothesisGenerator` now reads both. Clones this job created are removed afterwards; pre-existing ones never are. Abort discards everything. `mineBugCommitsFromRepo` gained an optional `should_stop`.
2. *Suspicious lines.* `get_influence_path` computed an Ochiai score per line and discarded it; it now keeps `influence_scores`, and `AbinModel.on_localization` fires once after the first localization (before any hypothesis). The panel shades every executed line by score and badges the search order (#1-#3). It shows the localizer's *normalized* source, because that is what the line numbers refer to.
3. *Console* is white with black text; every colour is >= 4.5:1 (checked, not eyeballed).

**Impact / found along the way:**
- **Regression from the Windows timer fix (mine):** `threading.Timer` was created inside the traced `with debugger:` block, so `Thread.__init__ -> WeakSet.add` was recorded as coverage. Candidates are filtered by function *name* only, so a target named `add` (or `start`, `wait`, `run`...) got bogus candidates (`_weakrefset.py` lines 85/86/88); which one the search tried first depended on the hash seed, and a bogus one aborted the generator. A toy `add` repair succeeded in 8/20 runs. The timer is now armed before the tracer is on: 20/20, and the candidates are exactly the program's lines. Never showed on the shipped benchmarks (`middle1`, ...), whose names don't collide.
- `import pydriller` raises without a `git` executable, so mining code is imported lazily; the app and repairs work on a machine with no Git (verified), and mining says how to install it.
- A mining job that raised before its `try` leaked the job lock (every later job: "already running"); setup is now inside the `try`.
- Pre-existing, **not fixed**: ties in suspiciousness are broken by set iteration order, so `#1`/`#2` between equal-score lines can swap between runs.

**Verified:** Offline harness with a fake GitHub (git `insteadOf` via env vars, no config touched) and an *empty* shipped DB, so only mined patterns can fix anything: toy bug unrepairable before mining, repaired after (also via the CLI, 20/20; 6/6 failures without the user DB); 1 of 3 fix-like commits kept; dedupe on re-mine; abort mid-scan (1,500-commit repo) and mid-clone (slow fake git, 0.1s, process terminated); concurrent job -> 409; hostile repo names rejected (16) and URL forms accepted; missing repo; pre-existing clone and unrelated clones untouched; no Git. Real `kennethreitz/records` mined through the existing code (378 commits, 4 patterns). Lookup refactor compared to `HEAD` on 38 real lookups: identical. Frozen `.app` built and driven: mining, suspicious event, and the shipped DB byte-identical afterwards. Page checked in jsdom (heat, ties, XSS-safe text, dialog flows, no-git state, regressions in run/abort/downloads) and rendered in headless Chrome on real data. **Not verified:** real Windows (clone-directory removal with open handles is written defensively but untested), mining a large real repo, the CLI's `--mine` path.

---

## View and download the repaired program (.py); fix "no defect" reported as a repair

**Module:** `frontend/app.py`, `frontend/templates/index.html`, `frontend/desktop.py`, `cli.py`, `README.md`, `guide.md`

**Description:** The repaired source only appeared inside the terminal
transcript. Added a "Repaired program" panel showing it on its own, and a
`.py` download (`GET /repaired/<run_id>.py`, filename
`<model stem>_repaired.py`, sanitized to `[A-Za-z0-9_.-]` before it goes
into `Content-Disposition`; stored in a bounded `RUN_REPAIRS` dict).
The download bridge for the desktop app was CSV-only (`save_csv`, with a
hardcoded CSV file-type filter); it's now a generic `save_text()` that picks
the dialog's file-type filter from the extension, shared by all three
download links (results CSV, AI-test CSV, repaired `.py`).

Found while building it: the status logic checked `if repaired_code:`
*before* `behavior == Valid`. For a program that already passes every test
the engine returns its **unchanged** source, so `app.py` and `cli.py`
reported "SUCCESSFUL REPAIR! Found candidate fix" for code that needed no
repair -- and this feature would have offered that as a "repaired program".
Reordered in both so `Valid` is checked first, and a program is only stored
and offered when a real repair was found.

**Impact:** An already-correct program now reports "NO DEFECT FOUND"
(previously mislabelled as a repair, in the CLI too). Failed and valid runs
offer no download. Note the file is the whole module with only the target
function repaired (other functions, e.g. `middle2`, are untouched), and it's
regenerated from the AST, so the original's comments and module docstring
aren't preserved.

**Fix:** See above.

**Verified:** Through the real server: a successful repair returns the
program payload, the download has the right type/filename, matches the
displayed code plus a trailing newline, and -- executed -- passes all 7
tests of `Middle.csv` (including the two that failed before). An
already-passing program yields status `valid`, no program, and a 404 on the
download; a failed repair likewise; a model file named `weird name!.py`
downloads as `weird_name__repaired.py`; unknown run_id 404s. `cli.py` now
prints NO DEFECT FOUND for the passing case and still reports a real repair.
Page checked in jsdom: panel shows/hides correctly, whitespace preserved,
code rendered as text, plain browser leaves `<a download>` alone, desktop
click routes to `save_text` with the `.py` name, and the results/AI-test
links still work through the renamed bridge call. `Api.save_text` checked
with a mocked native dialog (correct file-type filter per extension, file
written, cancel returns False). The native dialog itself can't be automated
here.

---

## View and download the LLM-generated test cases (CSV)

**Module:** `model/misc/generate_test_cases.py`, `frontend/app.py`, `frontend/templates/index.html`, `README.md`, `guide.md`

**Description:** AI-generated cases were injected into the suite but never
shown, and the only export was the standalone `generate_test_cases.py` CLI.
Added `generate_test_case_frames()`: one LLM call, rendered twice from the
same suite &mdash; the typed frame `inject_tests()` needs, plus the
`benchmarks/*.csv`-shaped frame (via the existing `build_dataframe`, so no
pandas dtype/`np.int64` repr issues from converting back). `_execute_run`
now emits an `AI_TESTS::` event the moment the cases exist (before the
search, so they're reviewable even if the repair fails or is aborted),
stores the CSV in a bounded `RUN_AI_TESTS` dict (30 runs, like
`RUN_RESULTS`), and serves it from `GET /ai-tests/<run_id>.csv`. The UI
gets an "AI-generated test cases" panel with a scrollable table and a
Download CSV button. Cells are set via `textContent` only, since they're
LLM output. The desktop app's Save As bridge (needed because WKWebView
can't download) is now shared by both CSV links via `bindCsvDownload()`,
with a per-link suggested filename (`abindebugger_ai_tests_<id>.csv`).

**Impact:** No change to runs without AI tests (no event, no stored file,
download 404s). The exported file round-trips through `parse_csv_data`, so
it can be reused as a `--tests` file.

**Fix:** N/A (new capability).

**Verified:** Stubbed-LLM end-to-end through the real Flask server: exactly
one `AI_TESTS` event before `RESULT`, a malformed row (wrong arity) is
dropped from both the injected tests and the export, the AI cases show up
in the search (`Testing AI1...`), download is `text/csv` with the right
filename, the CSV parses back through `parse_csv_data`, an unknown run_id
404s, and a no-AI run emits nothing. Page exercised in jsdom (15 checks):
table headers/rows, a `<img onerror>` cell rendered as literal text with no
element injected, meta line, plain-browser click left as a normal
download, desktop click (fake `pywebview` bridge) prevented and routed to
`save_csv` with the AI filename, panel cleared on a new run. **Not** live
verified against a real provider: the Anthropic key in `.env` was rejected
(401), which also confirmed the failure path (error line, search continues
without AI tests, download 404s).

---

## Fix Windows build crashing on launch (Unix-only SIGALRM timeout)

**Module:** `utils.py`, `model/core/ModelTester.py`, `model/FaultLocalizator.py`, `model/debugger/Tracer.py`, `.github/workflows/build-desktop.yml`

**Description:** The per-test timeout used `signal.SIGALRM`/`signal.setitimer`/
`signal.ITIMER_REAL`, none of which exist on Windows. `ModelTester.py` and
`FaultLocalizator.py` registered the handler at import time, so the
packaged Windows app died on launch with `AttributeError: module 'signal'
has no attribute 'SIGALRM'` (reproduced by deleting those names from
`signal` and running the previous code). The v1.0.x Windows CI builds
still went green, because PyInstaller bundles code without executing it.

**Impact:** The Windows release couldn't run at all.

**Fix:** The signal handler only ever flipped a flag
(`config.TIMEOUT_SIGNAL_RECEIVED`) that `AbinCollector.collect()` polls to
raise the actual `TimeoutError`, so the signal source was replaceable:
`utils.start_test_timer()`/`cancel_test_timer()` now use a daemon
`threading.Timer` (with a generation counter so a late fire can never
leak into a later test, and a flag reset at arm time). A naive swap alone
was *not* enough: `sys.monitoring` is process-wide, so the tracer also fired
on the timer thread's own lines and raised the `TimeoutError` *there*,
leaving the hung candidate running forever (caught by testing an actual
`while True` candidate, not just the happy path -- with `SIGALRM` the
handler happened to run on the thread that gets interrupted). `Tracer` now
records the thread that entered its `with` block and ignores events from
every other thread. That also closes a latent gap in the web UI, where
Flask/SSE threads could in principle have consumed the timeout flag. The
dead `signal` import/registration in `FaultLocalizator.py` was removed.
Added a smoke-test step to the release workflow that runs a real repair on
each OS before building, so this class of bug fails CI instead of shipping.

**Verified:** With `SIGALRM`/`setitimer`/`ITIMER_REAL` deleted from `signal`
(what Windows looks like to this code): the old code crashes at import
(reproduced), the new code completes a full repair. A candidate containing
`while True` behaves identically before (real `SIGALRM`) and after (timer):
the two hung tests time out at ~0.5s each, the passing test in between
still passes, flag reset to 0. Same hung candidate through the Flask worker
thread: test passes complete and Abort still works. Middle repairs; the
PasswordStrength/HappyNumber results match the earlier baselines. **Not**
verified on real Windows here -- the new CI smoke step is what will
exercise it on a `windows-latest` runner.

---

## Add Abort button + loading spinner; correct an overstated timeout claim

**Module:** `AbinModel.py`, `frontend/app.py`, `frontend/templates/index.html`, `frontend/DESKTOP_APP.md`, `presentation.md`

**Description:** A user reported a run showing repeated "Current test
timeout reached!" for several tests in a row and asked why it looked
stalled, plus asked for an abort/pause control and a visible
loading indicator. Traced the actual timeout mechanism to answer the
"why" properly: `signal.setitimer`'s handler (`utils.test_timeout_handler`)
only flips a shared flag (`config.TIMEOUT_SIGNAL_RECEIVED`); the real
interruption happens in `AbinCollector.collect()`, which polls that
flag on every traced line/call and raises `TimeoutError` from
*whichever thread is executing the candidate*. That's cooperative
polling on the correct thread, not signal delivery into a specific
thread -- so a genuinely hung (but ordinary Python) candidate is
already caught correctly even on the web UI's background thread. A
repeated "timeout reached" streak is the default 1-second-per-test
ceiling working as designed against a bad candidate, not a freeze --
just slow and, until now, gave no visual sense of progress.

This corrects an earlier claim (documented in `frontend/app.py`'s
docstring, `frontend/DESKTOP_APP.md`, and `presentation.md`) that a
background-thread run couldn't be reliably interrupted -- that
conclusion came from a synthetic test with no trace hooks active and
didn't reflect how this codebase's timeout actually works. Corrected
in all three places rather than left standing.

Added: a real Abort control (`AbinModel.cancel_event`, a
`threading.Event` checked at the top of `_search()` and inside the
hypothesis loop, so a recursive dive or a long inner loop both notice
cancellation within roughly one hypothesis's worth of test evaluation
-- there's no safe way to hard-kill a running thread mid-write). Wired
through a new `POST /abort/<run_id>` endpoint and an Abort button in
the UI. Added a CSS spinner next to "Live output" while a run is
active, addressing the narrower, real remaining gap (a C-level block
with no Python trace events, e.g. a long `time.sleep()`, which the
polling mechanism can't interrupt on any thread).

**Impact:** No behavior change for a normal, successful run. Fixes a
real gap for a hung/slow run: previously the only way out was closing
the app; now there's a bounded-latency Abort, and a spinner so a run
that's legitimately grinding through timeouts doesn't read as frozen.

**Fix:** See above.

**Verified:** Reproduced the actual mechanism by reading
`AbinCollector.collect()`/`AbinDebugger.__exit__` and cross-checking
against the user's own pasted log (which *did* keep advancing test to
test, consistent with cooperative polling working, not a true hang).
Confirmed the correctness fix doesn't affect the normal path
(`benchmarks/Middle.py`/`middle1` still repairs identically).
Confirmed cancellation end-to-end: set mid-run on a real search
(`PasswordStrength.py`, complexity 4), search stopped within ~2s of
the abort call instead of running to completion, `behavior` came back
`Undefined` and distinct from a normal "unable to repair" outcome.
Confirmed `POST /abort/<run_id>` 404s for an unknown/already-finished
run. Confirmed the spinner/Abort button render correctly (valid HTML,
`node --check`-clean JS) and don't appear during a normal completed run.

---

## Fix desktop app: CSV download stranding the window, and streaming freezes

**Module:** `frontend/desktop.py`, `frontend/templates/index.html`

**Description:** Two bugs specific to the desktop app (pywebview), not
the plain browser frontend:

1. **CSV download.** `<a download>`/`Content-Disposition: attachment`
   isn't honored by a bare pywebview window on macOS (WKWebView) --
   instead of saving a file, the single window just navigates to the
   raw CSV text, with no browser chrome to get back from. Fixed by
   exposing a `save_csv(csv_text, filename)` method on a
   `js_api`-bound `Api` class in `desktop.py`, which opens a native OS
   "Save As" dialog (`window.create_file_dialog(FileDialog.SAVE, ...)`)
   and writes the file directly -- the window never navigates away.
   The download link's click handler checks for `window.pywebview`
   and only takes this path inside the desktop app; a plain browser
   tab keeps the original `<a download>` behavior, which works fine
   there.
2. **Freezing during a run.** Measured a harder benchmark
   (`PasswordStrength.py`, complexity 4) streaming **~200 SSE
   messages/second** sustained for 10+ seconds. Every single one
   triggered `terminal.appendChild()` *and* a `scrollTop` read/write --
   a synchronous layout reflow per line, on every line, at that rate.
   That's the freeze. Fixed by queueing incoming lines and flushing
   them to the DOM (as one `DocumentFragment`, one `scrollTop`
   recalculation) at most once per animation frame via
   `requestAnimationFrame`, capping reflows to ~60/sec regardless of
   how fast the stream produces lines.

**Impact:** The Results panel's CSV download was unusable in the
packaged app (the whole point of that feature for a non-technical
user), and any repair run harder than the bundled toy examples visibly
froze the UI.

**Fix:** See above.

**Verified:** Confirmed the SSE flood rate directly (2714 lines over
13.75s on `PasswordStrength.py`, ~197 lines/sec) before fixing it.
Confirmed `window.pywebview.api.save_csv` is correctly exposed as a
callable function in a real pywebview window via `evaluate_js` (can't
automate the native OS save dialog itself, but verified the file-write
logic in isolation by mocking the dialog's return path and confirming
the written file's contents). Rebuilt `AbinDebugger.app`, re-ran the
same `PasswordStrength.py` load against the frozen app's own server --
identical stream output/duration, confirming the batching change
(pure client-side rendering, no backend change) doesn't alter results.

---

## Add a results panel (stats + CSV download) to the frontend, rewrite the README

**Module:** `frontend/app.py`, `frontend/templates/index.html`, `README.md`

**Description:** Added a "Results" panel to the web interface that
appears once a run finishes: status, hypotheses tried, run duration,
and a before/after "tests passing" comparison rendered as two small
bars. A "Download results (CSV)" link exports a `test_case,before,after`
table. Backend: `_execute_run` now times the run, computes pass counts
from `prev_observation`/`new_observation` by *position* (not by test
name -- a test that never got to execute is recorded under the generic
name `'UndefinedTest'` in the observation, so joining by name would
silently collapse multiple distinct tests into one row), stores the
rendered CSV in an in-memory `RUN_RESULTS` dict capped at 30 entries,
and serves it from a new `/download/<run_id>.csv` route.

Also rewrote `README.md` from scratch. The previous version described
a fictional architecture that doesn't match the code: a nonexistent
`repair_knowledge.db`/JSONB storage layer (the real file is
`patterns.db`, plain `TEXT` column), and an "AI/LLM Patch Generator
Plugin" that was explicitly designed against and rejected earlier in
favor of the minimal `inject_tests()` hook. The one accurate claim
(`sys.monitoring`/PEP 669 fault-localization tracing) was verified
against `model/debugger/Tracer.py` and kept. New version is written for
someone with zero context on the project: what problem it solves in
plain language, the three ways to run it (desktop app / web / CLI),
install + quick-start steps, and an accurate project layout.

**Impact:** N/A (new capability + documentation fix, no behavior
change to the repair engine itself).

**Fix:** N/A.

**Verified:** Full request/response cycle tested via curl: `/run` +
`/stream` produces a `stats` object matching the actual observation
counts (5/7 before, 7/7 after on `benchmarks/Middle.py`/`middle1`,
matching which tests flipped from FAILED to PASSED), `/download/<id>.csv`
returns the matching per-test table, and a nonexistent run_id 404s.
Confirmed the redesigned page still renders as valid HTML (strict
tag-balance check) with syntactically valid embedded JS (`node --check`).
README claims cross-checked against the actual `patterns.db` schema,
`cli.py`'s real flags, and `Tracer.py`'s real tracing mechanism rather
than carried over from the old document.

---

## Fix a malformed mined hypothesis aborting the whole generator, not just itself

**Module:** `model/HypothesisTester.py`

**Description:** `HypothesisTester.__init__` calls
`build_hypothesis_model()` directly, before `super().__init__()` and
long before `ModelTester`'s own `__enter__`/`__exit__` exception
isolation is active. Inside it, `HypothesisNodeTransformer._splice()`
does a raw `ast.parse(self.replacement_src, mode='exec')` on the mined
pattern's replacement text whenever the target statement isn't an
`If`/`While`/`For`/`AsyncFor` header. Some mined patterns aren't valid
standalone Python on their own (e.g. a bare `except KeyError as
KeyError:` with no enclosing `try`), so this raised an uncaught
`SyntaxError` from inside `HypothesisTester.__init__` -- unprotected by
`ModelTester`'s own exception handling, since `__enter__` is never
reached when the context-manager expression itself fails to construct.

**Impact:** The `SyntaxError` propagated all the way past the single
bad hypothesis, out of `EvaluationEngine.evaluate()`, out of the `for
hypothesis in hypotheses_generator:` loop, and was only finally caught
(and silently swallowed) by the *outer* `HypothesisGenerator.__exit__`
-- aborting the entire hypothesis generator for that candidate instead
of just skipping the one malformed hypothesis. Observed live: "An error
ocurred during the hypotheses generation. SyntaxError: invalid syntax"
right after testing a hypothesis whose text was an orphan `except`
clause, ending generation for that candidate early (`Total Number of
Hypotheses Generated` capped well short of a full search).

**Fix:** Wrapped the `transformer.visit(tree)` call in
`build_hypothesis_model()` in a `try/except SyntaxError`, returning
`None` -- the same sentinel already used for "couldn't locate the
target statement." `None` flows through the already-existing, already-
safe pathway: `ModelTester.__enter__` catches `compile(None, ...)`'s
`TypeError`, leaves `self.func` unset, and `model_testing()` reports
`UndefinedTest`/`FailedTest` for each test case and moves on -- the
same outcome any other failed-to-build candidate already gets.

**Verified:** Reproduced the exact failure directly
(`build_hypothesis_model(('except KeyError as KeyError:', 3, 0),
src)`) -- confirmed it raised uncaught before the fix and now returns
`None` cleanly. Confirmed a normal valid-syntax hypothesis still splices
correctly (unaffected). Re-ran the full `benchmarks/Middle.py`/
`middle1` repair end-to-end -- unaffected, same successful fix.

---

## Add ChatGPT/Gemini as AI test generation providers, redesign the frontend

**Module:** `model/misc/generate_test_cases.py`, `cli.py`, `frontend/app.py`, `frontend/templates/index.html`, `frontend/AbinDebugger.spec`, `requirements.txt`, `.env.example`

**Description:** AI-generated test cases were Claude-only. Added OpenAI
(ChatGPT) and Google (Gemini) as alternative providers, all normalized
to the same structured `TestCaseSuite` Pydantic output:
`client.beta.chat.completions.parse(response_format=...)` for OpenAI,
`client.models.generate_content(config=GenerateContentConfig(response_schema=...))`
for Gemini. `generate_test_cases()`/`generate_injectable_test_cases()`
now take a `provider` argument (`'anthropic' | 'openai' | 'gemini'`,
default `'anthropic'` for backward compatibility) alongside `model`,
threaded through `cli.py`'s new `--ai-provider` flag and the frontend.

Replaced the plain "Claude model" text field with a modal dialog
(provider cards + model field + API key field) opened via a
"Configure…" button next to the AI-test-case count, instead of a bare
inline field &mdash; matches the request for a more interactive
picker. The whole frontend was also restyled: minimalist, Render.com-inspired
(soft shadows, rounded corners, indigo accent, generous whitespace) with
small animations (panel fade-in, modal scale/fade transition, terminal
lines fading in, a pulsing "live" dot while a run is active) &mdash; no
new JS dependencies, still vanilla JS/CSS.

**Impact:** N/A (new capability + visual redesign, no behavior change
for existing Claude-only usage).

**Fix:** N/A. Current model IDs for fast-moving providers are inherently
best-effort (`DEFAULT_MODELS` in `generate_test_cases.py`, verified via
web search at the time of writing rather than guessed) &mdash; the
model field is always user-editable in both the CLI and the modal, and
a code comment flags this explicitly.

**Verified:** Anthropic path re-verified live end-to-end after the
provider-dispatch refactor (real API call, real generated test cases).
OpenAI and Gemini paths verified structurally &mdash; both fail at
exactly the same "missing API key" point Anthropic did before a key was
configured, confirming the call path is correct up to the actual
request; not live-verified against real OpenAI/Gemini accounts since no
keys for those are available here. Confirmed the redesigned
`index.html` renders (200, well-formed HTML via a strict tag-balance
check) and its extracted `<script>` passes `node --check` (valid JS,
not just balanced braces). Rebuilt the PyInstaller desktop app with the
new dependencies bundled and re-ran the same live end-to-end repair
against the frozen app's own server &mdash; unaffected.

---

## Add a packaged desktop app (PyInstaller + pywebview) for non-technical users

**Module:** `frontend/desktop.py` (new), `frontend/AbinDebugger.spec` (new), `frontend/app.py`, `.github/workflows/build-desktop.yml` (new), `requirements-desktop.txt` (new)

**Description:** Wraps the existing Flask frontend in a native window via
`pywebview` (`frontend/desktop.py`) and packages it with PyInstaller into
a double-click app for macOS (`AbinDebugger.app`) and Windows
(`AbinDebugger.exe`) &mdash; no Python, no terminal, no `pip install`.
Considered a Rust rewrite and an async (FastAPI) rewrite first and
rejected both: neither addresses the actual problem, which is
distribution/launch friction for a non-technical user, not runtime
performance; a Rust rewrite would mean reimplementing the entire
AST-based fault localization/search engine for zero functional gain.
PyInstaller bundles the unmodified Python app as-is.

`app.py` now distinguishes a read-only bundled resource root
(templates, `benchmarks/`, `patterns.db`) from a writable per-user data
directory (`~/.abindebugger`, for anything written at runtime), since a
frozen bundle can be read-only and gets wiped/re-extracted between
launches. `patterns.db`'s path is now set explicitly to the resource
root rather than relying on cwd-relative resolution.

**Impact:** Building and running the frozen app initially produced a
*worse* result than `cli.py`/the source frontend on the same
`benchmarks/Middle.py` input (`UNABLE TO REPAIR` instead of a
successful fix, with "Total Number of Hypotheses Generated: 0"): the
frozen app's fresh, empty `~/.abindebugger/patterns.db` silently
replaced the real 87MB, 31,402-row mined bug-fix pattern database at
the project root, starving `HypothesisGenerator` of every learned
pattern. Fixed by bundling `patterns.db` as a read-only resource
(confirmed via `HypothesisGenerator.py` it's SELECT-only outside of
`cli.py --mine`) and pointing `SQLITE_DB_PATH` at it explicitly.

**Fix:** Running the repair on a background thread (already true of the
live-terminal frontend) still means AbinModel's signal-based per-test
timeout doesn't reliably protect this UI, same caveat as before &mdash;
documented in `frontend/DESKTOP_APP.md` for the non-technical end user
too, not just the docstring.

**Verified:** Built `dist/AbinDebugger.app` on macOS via
`pyinstaller frontend/AbinDebugger.spec`, launched it standalone (not
from a dev shell), confirmed via `lsof` it opened a real native window
and bound its own local port, confirmed `cwd` was the writable
`~/.abindebugger` (not the read-only bundle) via the running process's
open file table, and drove a full `/run` + `/stream` request against
the frozen app's own server: identical successful repair on
`benchmarks/Middle.py`/`middle1` as `cli.py` and the source frontend.
Windows build is configured via `.github/workflows/build-desktop.yml`
(PyInstaller doesn't cross-compile) but not run here &mdash; needs
verification on an actual Windows machine or the CI job before handing
to the PI.

---

## Frontend: auto-detected inputs, in-page API key, live streaming terminal

**Module:** `frontend/app.py`, `frontend/templates/index.html`, `model/misc/generate_test_cases.py`

**Description:** Three usability changes to the frontend:
1. The free-text model/tests path fields are now `<select>` dropdowns
   auto-populated from `benchmarks/*.py`/`*.csv`, and the function field
   is auto-populated (via a new `/functions?model=...` endpoint that
   parses top-level `def`s with `ast`) from whichever model is selected.
2. Added an in-page Anthropic API key field (`type="password"`). It's
   sent only in that run's POST body, used to construct the Anthropic
   client for that call alone (`generate_test_cases.py`'s
   `_generate_suite`/`generate_injectable_test_cases`/`generate_test_cases`
   now take an optional `api_key` override), and is never written to
   disk, `.env`, or logged &mdash; falls back to `.env`'s
   `ANTHROPIC_API_KEY` when left blank.
3. Replaced the separate results page with a live terminal panel: `/run`
   now starts the debugging session on a background thread and returns
   a `run_id` immediately; `/stream/<run_id>` is a Server-Sent-Events
   endpoint that forwards `AbinLogging.debugging_logger`'s records (via
   a thread-filtered logging handler, so concurrent runs/tabs don't
   cross-talk) plus the final result to the browser in real time.

**Impact:** Running the actual repair on a background thread (needed so
the request/response cycle stays free for the SSE connection) means
`AbinModel`'s signal-based per-test timeout (`signal.setitimer`) no
longer reliably protects this UI: confirmed empirically that a
SIGALRM armed from a worker thread still fires, but on the *main*
thread, not the worker actually running the candidate. A genuinely
infinite-looping candidate can therefore hang a web UI run
indefinitely with no recovery short of restarting the server. `cli.py`
is unaffected (single-threaded, main-thread execution) and remains the
safe choice for untrusted/adversarial candidates.

**Fix:** N/A (new capability). Documented the timeout caveat directly
in `frontend/app.py`'s module docstring.

**Verified:** Loaded `/`, confirmed both dropdowns list every
`benchmarks/*.py`/`*.csv` file; `/functions?model=benchmarks/Middle.py`
returns `["middle1", "middle2"]`; drove `/run` + `/stream/<run_id>` via
curl end-to-end and got the full real-time hypothesis-by-hypothesis
search trace culminating in the same successful repair as `cli.py`.
Blanked `.env`'s `ANTHROPIC_API_KEY` and confirmed AI test generation
still succeeds when the key is supplied only via the in-page field
(and that `.env` itself is untouched afterward). Confirmed a
nonexistent model path now surfaces the real underlying error
("Unable to open the file...") in the stream before the final clean
error line, and produces no stray files.

---

## Fix frontend paths breaking when launched from outside the project root

**Module:** `frontend/app.py`, `frontend/templates/index.html`

**Description:** The frontend resolved form paths (and, transitively,
`config.py`'s `SQLITE_DB_PATH`) against the process's working directory.
Starting the server from inside `frontend/` (a natural thing to try,
since `app.py` lives there) silently broke both: the model path failed
to compile (surfacing as an opaque `'NoneType' object is not
subscriptable` from deep in `AbinModel._search`), and even when paths
happened to resolve, a wrong-directory `SQLITE_DB_PATH` starved the
hypothesis search of learned patterns, degrading a real repair into
"UNABLE TO REPAIR" with no error at all. Separately, the form's default
values were only `placeholder` hints (never actually submitted), so an
untouched form silently posted empty strings.

**Impact:** The exact repro a user hit: start the server, submit the
form with its shown defaults untouched, get `Debugging run failed:
'NoneType' object is not subscriptable`.

**Fix:** `app.py` now `chdir`s to the project root at import time
(`use_reloader=False` is required alongside it, since Werkzeug's
debug-mode reloader re-execs using a relative script path that breaks
once cwd has moved) and additionally resolves form paths against the
project root explicitly via a `resolve_path()` helper, so absolute
paths and any future cwd assumptions elsewhere in the codebase are
both covered. `index.html`'s model/tests/func inputs now use real
`value=` defaults instead of `placeholder=`.

**Verified:** Started the server both from the project root and from
inside `frontend/`; both now produce the same successful repair on
`benchmarks/Middle.py`/`middle1`, both correctly degrade to a clean
error page for a nonexistent model path, and `--generate-ai-tests`
still works live from either directory.

---

## Add a minimal Flask frontend mirroring `cli.py`

**Module:** `frontend/app.py`, `frontend/templates/*.html` (new), `requirements.txt`

**Description:** Added a single-file Flask app (`frontend/app.py`) that
exposes `cli.py`'s functionality (model/tests/func, complexity, schema,
`--generate-ai-tests`/`--ai-model`) as an HTML form instead of CLI flags.
It imports `cli` directly to reuse its `load_settings()` config wiring,
and calls the same `AbinModel`/`parse_csv_data`/
`generate_injectable_test_cases` functions the CLI uses &mdash; no
duplicated debugging logic. Flask over FastAPI/PyQt: the repair loop is
CPU-bound and blocking regardless of async support, so async buys
nothing here, and a browser form needs far less code than a desktop GUI
toolkit. The request blocks until the run finishes (spinner/wait, no
streaming) &mdash; acceptable for a single-user local tool.

**Impact:** N/A (new capability, additive only).

**Fix:** N/A (new feature). Wrapped `abin.start_auto_debugging()` and
CSV loading in try/except so a bad file path, missing function, or any
other runtime failure renders a clean error message instead of a raw
Flask debug traceback.

**Verified:** Ran the server (`python3 frontend/app.py`) and drove it
with `curl` end-to-end: the golden-path repair on `benchmarks/Middle.py`
(`middle1`) produces the identical fix `cli.py` produces; `--generate-ai-tests`
equivalent (`generate_ai_tests=2`) generates and injects real AI test
cases live (suite grows 7&rarr;9) and still repairs successfully; a
nonexistent model path, a nonexistent tests CSV, and a nonexistent
function name each render a clean error page (200) instead of an
unhandled 500/traceback.

---

## Fix `ANTHROPIC_API_KEY` from `.env` being ignored, add `.env.example`

**Module:** `model/misc/generate_test_cases.py`, `.env.example` (new)

**Description:** `load_dotenv()` doesn't override variables that already
exist in the process environment. Several tools (e.g. Claude Code
itself) export `ANTHROPIC_API_KEY` as an empty string into the shell,
so even after setting a real key in `.env`, `generate_test_cases.py`
kept picking up the blank shell value and failing authentication.

**Impact:** `--generate-ai-tests` / `generate_test_cases.py` silently
failed to authenticate for anyone with `ANTHROPIC_API_KEY` already
(even blankly) set in their shell &mdash; the `.env` key appeared to be
"not seen."

**Fix:** Changed `load_dotenv()` to `load_dotenv(override=True)` so
`.env` always wins for this module. Added `.env.example` documenting
the expected variables.

**Verified:** `python3 cli.py --model benchmarks/Middle.py --tests
benchmarks/Middle.csv --func middle1 --generate-ai-tests 3` now
generates and injects 3 real AI-authored test cases (suite grows
7&rarr;10) and completes a successful repair, using a real
`ANTHROPIC_API_KEY` in `.env` despite a blank `ANTHROPIC_API_KEY` also
being present in the shell environment.

---

## Wire AI test generation and `inject_tests()` into `cli.py`

**Module:** `cli.py`

**Description:** `generate_injectable_test_cases()` and
`AbinModel.inject_tests()` were only reachable by writing Python &mdash;
the headless CLI had no way to trigger either. Added `--generate-ai-tests
N` (and `--ai-model`) to `cli.py`: after loading the CSV test suite and
constructing the `AbinModel`, it generates `N` AI-authored test cases
(reusing `parsed_types` already produced by `parse_csv_data` for the
parameter-type map, so no extra flag is needed for types) and injects
them before `start_auto_debugging()` runs.

**Impact:** Without this, the AI test generator and `inject_tests()`
were dead ends from the CLI's perspective &mdash; usable only via a
one-off Python script.

**Fix:** Generation failures (e.g. missing `ANTHROPIC_API_KEY`) are
caught and reported as a clean CLI message; debugging continues with
the original test suite instead of crashing.

**Verified:** `cli.py --model benchmarks/Middle.py --tests
benchmarks/Middle.csv --func middle1 --generate-ai-tests 3` builds the
param-type map correctly, calls `generate_injectable_test_cases()`
correctly, fails cleanly (no traceback) on the intentionally-blank
`ANTHROPIC_API_KEY`, and the repair loop still completes successfully
on the original suite. Plain `cli.py` invocation (no `--generate-ai-tests`)
re-verified unaffected; also re-ran `PasswordStrength.py` and
`HappyNumber.py` benchmarks end-to-end with no crashes.

---

## Add AI-generated test case tooling and an `inject_tests()` lifecycle hook

**Module:** `AbinModel.py`, `model/misc/generate_test_cases.py` (new)

**Description:** Added a standalone module that calls the Claude API to
generate CSV test suites for a target function, using SDET methodology
(equivalence partitioning, boundary value analysis, MC/DC condition
coverage). `expected_output` is derived from what the function's name,
signature, and docstring say it *should* do, not by executing the
(possibly buggy) implementation, so bugs in the current code don't get
baked into the "expected" values. Added `AbinModel.inject_tests(new_tests)`
so a caller can append additional test cases (e.g. AI-generated ones,
via the new `generate_injectable_test_cases()`) after constructing an
`AbinModel` and before calling `start_auto_debugging()`.

**Impact:** Previously test ingestion was a one-time static load from a
single CSV at construction time, with no supported way to extend a
suite afterward. A broader subprocess/JSON "plugin hub" architecture was
considered and rejected as premature (no third-party plugin authors
exist yet, and it would add subprocess lifecycle, schema-versioning, and
cross-process debugging overhead) in favor of this minimal, low-risk
seam.

**Fix:** `inject_tests()` validates that the injected DataFrame has the
same (already-parsed) columns as `self.test_suite` &mdash; bare
parameter-name columns holding typed Python values, the shape
`AbinModel.parse_csv_data()` produces, not raw CSV cell text &mdash; then
concatenates and updates both `self.test_suite` and
`self.evaluation_engine.test_suite` (the latter holds its own separate
reference captured at construction time, so both must be kept in sync).

**Verified:** Constructed a real `AbinModel` against
`benchmarks/Middle.py`/`Middle.csv`, injected a synthetic test case, and
confirmed both `self.test_suite` and `self.evaluation_engine.test_suite`
reflect the appended row; confirmed a column-mismatch injection raises
`ValueError`. Confirmed `build_injectable_dataframe()`'s output column
shape matches `AbinModel.parse_csv_data()`'s real output for
`benchmarks/Middle.csv`.

---

## Fix "Hyphotesis" typo project-wide

**Module:** `AbinModel.py`, `model/HyphotesisTester.py` &rarr; `model/HypothesisTester.py`, `model/HypothesisRefinement.py`, `model/EvaluationEngine.py`

**Description:** "Hypothesis" was consistently misspelled "Hyphotesis"
across a module filename, a class name, and several attributes/methods
(`HyphotesisTester`, `hyphotesis_tester`, `bugfixing_hyphotesis`,
`hyphotesis_testing`, `hyphotesis_refinement`).

**Impact:** No functional effect (internally consistent), but confusing
for anyone reading the code or building on top of it &mdash; especially the
public-facing `bugfixing_hyphotesis` attribute reporting the final result.

**Fix:** Renamed the file (`git mv`) and every identifier consistently.
Left historical CHANGELOG entries as-is, since they're an accurate record
of the code as it existed at the time.

**Verified:** Full `Middle.py`/`HappyNumber.py` benchmarks unaffected;
`abin.bugfixing_hypothesis` correctly reports the winning fix.

---

## Remove unused get_ranked_candidates (missing self, would misroute args)

**Module:** `model/core/AbinDebugger.py`

**Description:** `get_ranked_candidates` was defined inside `AbinDebugger`
with no `self`/`cls` parameter and no `@staticmethod` decorator, so calling
it on an instance (`abin.get_ranked_candidates(...)`) would pass `self` as
the first positional argument (`target_func`), misrouting every argument.

**Finding:** Not reachable in practice: it has no callers anywhere in the
codebase.

**Fix:** Deleted the method instead of fixing a bug in dead code, along
with the `TargetVisitor`/`CallVisitor`/`FunctionVisitor`/`StatementVisitor`/
`ASTNode` imports that existed only to support it.

---

## Replace deprecated ast.Str docstring check with ast.Constant

**Module:** `model/FaultLocalizator.py` (`parse_model`)

**Description:** Docstring stripping checked `isinstance(node.value, ast.Str)`.
`ast.Str` was deprecated in Python 3.8 in favor of `ast.Constant`, kept
only as a compatibility shim, and is slated for removal in Python 3.14.

**Impact:** Not broken today (the compat shim still correctly
distinguishes string constants on 3.12), but emits a `DeprecationWarning`
on every check and will raise outright once this project moves to 3.14.

**Fix:** Replaced with `isinstance(node.value, ast.Constant) and
isinstance(node.value.value, str)`.

**Verified:** Ran under `-W error::DeprecationWarning` to confirm zero
warnings fire; a real docstring is still stripped correctly, and a bare
numeric expression statement (not a docstring) is correctly left alone.
Full `Middle.py` benchmark unaffected.

---

## Fix short-circuited predicate that silently dropped bound methods

**Module:** `model/core/AbinDebugger.py` (`get_all_func_names`)

**Description:** `getmembers(module, isfunction or ismethod)` &mdash; since
`isfunction` is itself a truthy function object, `isfunction or ismethod`
evaluates to `isfunction` alone at the `or` expression, before `getmembers`
is even called; `ismethod` is never consulted.

**Impact:** Any module-level bound method reference would be silently
excluded from the function names used to filter suspicious-ranking
events, since it's neither caught by `isfunction` nor ever checked
against `ismethod`.

**Fix:** Replaced the bare `isfunction or ismethod` with an actual
predicate function, `lambda obj: isfunction(obj) or ismethod(obj)`.

**Verified:** A module-level plain function and a module-level bound
method reference are both now found by `get_all_func_names` (only the
plain function was found before the fix). Full `Middle.py` benchmark
unaffected.

---

## Stop stripping string literals out of reconstructed logical lines

**Module:** `model/abstractor/PythonLLOC.py` (`logical_LOC`)

**Description:** When reconstructing a logical line of code from tokenize
output, every `STRING` token was unconditionally skipped, regardless of
whether it was a standalone docstring or part of a larger statement.

**Impact:** Any string literal embedded in a real statement (e.g.
`elif c == "x" or c == "y":`) got stripped out along with genuine
docstrings, producing broken text like `elif c == or c == :`. Verified
directly with that exact input.

**Fix:** Track the tokens on each logical line separately from the
reconstructed text. A line is only treated as a skippable
docstring/bare-string statement when its *entire* content is a single
`STRING` token (nothing else) &mdash; any string that's part of a larger
statement is now preserved.

**Verified:** The exact reproduction (`elif c == "x" or c == "y":`) now
reconstructs correctly; a true docstring-only line still correctly
returns `None`; plain code with no strings and code with embedded string
comparisons/assignments are all unaffected. Full `Middle.py`/
`HappyNumber.py`/`PasswordStrength.py` benchmarks unaffected.

---

## Remove unused clean_temporal_files (crashes if called, has no callers)

**Module:** `model/FaultLocalizator.py`

**Description:** `clean_temporal_files` used `with curr_dir.joinpath('temp') as temp_dir:`
&mdash; `pathlib.Path` doesn't implement the context manager protocol, so
calling this method would immediately crash with
`AttributeError: 'PosixPath' object has no attribute '__enter__'`.

**Finding:** Not reachable in practice: it has no callers anywhere in the
codebase. It existed to clean up the `temp/` directory from the old
disk-based candidate-writing workflow, which was already removed
(`model/HypothesisGenerator.py` no longer writes candidates to disk).

**Fix:** Deleted the method instead of fixing a bug in dead code, along
with the `pathlib`/`shutil` imports that existed only to support it.

---

## Compare typed test results instead of their string representations

**Module:** `AbinModel.py` (`parse_csv_data`), `model/core/ModelTester.py` (`model_testing`)

**Description:** Test assertions compared `str(test_result) == str(expected_output)`.
`expected_output` has no `:type` annotation in the CSV (unlike input-arg
columns, which already use `json.loads` for `list`/`tuple`/`dict`), so it
was always left as a raw string.

**Impact:** `str()`-comparison is both incorrect and formatting-fragile:
`str(1.0) != str(1)` and `str(True) != str(1)` despite being equal values,
and a sequence written as `"[1,2,3]"` in the CSV would never match a
function returning `[1, 2, 3]` (Python's own `str()` adds a space after
each comma) even though the values are identical.

**Fix:** Added `coerce_expected_output()`, applied to the whole
`expected_output` column in `parse_csv_data`: tries `ast.literal_eval` to
recover the real typed value (int/float/bool/None/list/tuple/dict/...),
falling back to the raw string when the cell isn't a valid literal (e.g.
unquoted text like a password-strength label). `model_testing` now
compares `test_result == expected_output` directly (wrapped in a
try/except, so an exotic `__eq__` can't crash the test loop) instead of
stringifying both sides.

**Verified:** All three failure modes above now pass correctly
(`[1,2,3]`-vs-`[1, 2, 3]`, `True`-vs-`"1"`, `1.0`-vs-`"1"`). Full
`Middle.py`/`HappyNumber.py`/`BitonicSort.py` benchmarks unaffected.

---

## Fix constant abstraction corrupted by deprecated ast.Num/ast.Str shims

**Module:** `model/abstractor/NodeMapper.py`, `NodeAbstractor.py`, `HypothesisAbductor.py`

**Description:** The identifier-attribute list used for abstraction was
hardcoded as `['id', 'n', 's', 'name', 'asname', 'module', 'attr', 'arg']`.
`ast.Num`/`ast.Str` (`.n`/`.s`) were deprecated in favor of `ast.Constant`
(`.value`) back in Python 3.8, but kept as compatibility shims that proxy
straight to `.value` &mdash; on Python 3.12 those shims make `hasattr(node, 'n')`
*and* `hasattr(node, 's')` both `True` for every `Constant` node.

**Impact:** Worse than "ignored": every numeric/string/bool/None constant
got abstracted *twice*. The first pass correctly mapped it to a label; the
second pass read that label back through the *other* shim (since both
proxy to the same `.value`), treated it as a brand new token, and
overwrote it with a second, wrong label &mdash; corrupting the identifier
mapping and the resulting pattern hexdigest for every constant. Verified
directly: abstracting the literal `42` produced `map_ids={'42':
'Constant0', 'Constant0': 'Constant1'}` and left `node.value` as the
string `'Constant1'` instead of a usable label for `42`.

**Fix:** Replaced `'n'`/`'s'` with `'value'` in all four occurrences of the
identifier list, guarded by a new `has_identifier_attr()` helper that only
treats `'value'` as an identifier on `ast.Constant` nodes specifically
(`.value` is also a plain child-node field on `Attribute`, `Subscript`,
`Return`, `Assign`, etc., which must never be abstracted the same way).
Also fixed the companion type-coercion logic in
`HypothesisAbductor.abduct_node`, which used to special-case node types
named `'Num'`/`'Bytes'` to restore a substituted string back to a real
int/float/complex/bytes &mdash; those never fire for a unified `Constant`
label, so also added explicit `None`/`bool` handling.

**Verified:** Abstracting `42`/`3.14`/`'hello'`/`True`/`None` each now
produces exactly one clean label with no corruption. A full abduction
round-trip (`return 1` &rarr; `return 99`-style fix pattern, offering
candidate tokens `1`/`42`/`100`) produces real integer literals
(`return 42`) rather than quoted strings (`return '42'`). Confirmed the
pre-fix code reproduces the exact corruption described above. Full
`Middle.py`/`HappyNumber.py` benchmarks unaffected (neither exercises
constant abstraction).

---

## Remove unused inspect.getsource()-based code

**Module:** `model/core/AbinDebugger.py`, `model/debugger/StatisticalDebugger.py`

**Description:** `AbinDebugger.get_model_ast` and `SpectrumDebugger.code()`
(plus its `_repr_html_`/`__str__`/`__repr__` wrappers) had no callers
anywhere in the codebase &mdash; `get_model_ast` is simply never invoked, and
`SpectrumDebugger`'s `__str__`/`__repr__` are fully shadowed in
`AbinDebugger`'s MRO by `RankingDebugger`'s (confirmed via `__mro__`
inspection), so `code()` could never actually run.

**Fix:** Deleted both, rather than keep unused surface area around. Also
removes the module's last usage of `cgitb` (deprecated since 3.11, removed
entirely in 3.13) and `inspect`, since nothing else in the file needed them.

---

## Pin candidate comparisons to a stable baseline instead of a drifting one

**Module:** `AbinModel.py` (`_search`)

**Description:** Candidate hypotheses are evaluated by comparing their test
observations against a baseline (`prev_observation`). Inside the sibling
hypothesis loop, that same variable was also being reassigned to whatever a
nested recursive dive (triggered by an earlier sibling's `Improvement`)
happened to return.

**Impact:** A sibling hypothesis tried *after* another one triggered a
recursive dive was compared against that unrelated deeper candidate's
leftover observation instead of the actual baseline, instead of the
original unpatched program's behavior &mdash; corrupting `Behavior`
classification (Improvement/Same/Worsened) for every subsequent sibling at
that search depth and making sequential runs non-deterministic.

**Fix:** Introduced `baseline_observation`, captured once per
localizator/model and left untouched by recursive calls; every hypothesis
evaluated against the *same* set of siblings now uses it. `prev_observation`
still tracks the current best result for return-value/refinement bookkeeping,
but is no longer conflated with the comparison baseline. The baseline is
only refreshed when a genuinely new starting point is drawn (a refinement
retry re-runs `model_testing()` on a different improvement candidate).

**Verified:** A targeted reproduction (two sibling hypotheses where the
first triggers a recursive dive returning a different observation shape)
confirmed the second sibling was compared against the dive's leftover
result pre-fix, and against the correct original baseline post-fix. Full
`Middle.py` benchmark (all three schemas) unaffected.

---

## Fix dangling SIGALRM leaking across sequential test runs

**Module:** `model/core/ModelTester.py` (`model_testing`), `model/core/AbinDebugger.py` (`__exit__`)

**Description:** The test-timeout timer (`signal.setitimer(ITIMER_REAL, TEST_TIMEOUT)`)
was armed inside `with debugger:` and disarmed (`setitimer(..., 0)`) on the
line right after the block, with no `try`/`finally` between them.

**Impact:** When a candidate patch caused a runtime exception, some
exception paths make `AbinDebugger.__exit__` return `False` (re-raising
instead of swallowing) &mdash; that skips the disarm line entirely, leaving the
OS alarm clock armed in the background. It then fires `SIGALRM`
asynchronously mid-way through a later, unrelated test, crashing it with a
spurious `TimeoutError`.

**Fix:** Wrapped the per-test-case execution in `try`/`finally`, so
`signal.setitimer(ITIMER_REAL, 0)` always runs regardless of which path
`__exit__` takes.

**Verified:** Reproduced the exact re-raise path (a `ModelTester` whose
target function doesn't exist, so no `call` event is ever captured) and
confirmed that before the fix the timer was left armed with ~5 seconds
still pending after the exception propagated; after the fix it's reliably
`(0.0, 0.0)` in every case. Full `Middle.py` benchmark unaffected.

---

## Upgrade SBL tracing to sys.monitoring (PEP 669) and fix function-wrapper cache

**Module:** `model/debugger/Tracer.py`, `model/debugger/StackInspector.py`, `model/debugger/Collector.py`, `model/debugger/AbinCollector.py`
**Requires:** Python 3.12+ (bumped from 3.9; see `.python-version`/`requirements.txt`)

**Description:** SBL instrumentation relied on legacy `sys.settrace` hooks, and
inside the tracing hooks `StackInspector.create_function` was caching by
`(function_name, lineno)` &mdash; a key that changes on almost every traced
line, so it failed to deduplicate and effectively created a new `FunctionType`
wrapper per line anyway.

**Impact:** `sys.settrace` hands a full frame to Python on every single event,
introducing a heavy execution penalty on iterative/recursive code. On top of
that, the ineffective cache meant thousands of redundant `FunctionType`
allocations per test run (measured: a `fib(20)` trace alone would have
produced 87,566 `FunctionType` objects for 2 actual functions), adding GC
pressure on longer benchmark runs.

**Fix:** Replaced `sys.settrace` with `sys.monitoring` (PEP 669) &mdash; the
project now requires Python 3.12+ for this. `sys.settrace` is kept only as a
defensive fallback if a monitoring tool slot can't be claimed. Fixed
`create_function`'s cache to key on the code object itself (unique per
compiled function, constant across every line of one execution, and safe
against cross-run collisions between independently-compiled candidate
models). Added `resolve_function()`, a cached combination of
`search_func`/`create_function`, and switched `CoverageCollector`/
`AbinCollector` to use it instead of duplicating that lookup on every event.
Caches are per-instance (not class-level), so they don't accumulate stale
entries across the lifetime of a long repair session.

Verified: `sys.monitoring` correctly active end-to-end (confirmed via tool-id
introspection), the SIGALRM test-timeout mechanism still interrupts correctly
under the new tracer, the cache fix reduces a `fib(20)` trace from 87,566
`FunctionType` allocations down to 2, and the full `Middle.py`/`HappyNumber.py`
benchmarks are unaffected.

---

## Extend fault localization to boolean sub-expressions

**Module:** `model/HypothesisGenerator.py`, `model/abstractor/SubExpressionVisitor.py`

**Description:** Spectrum-based localization (Ochiai) ranks suspiciousness
strictly at the Line-of-Code level, but AST pattern synthesis operates at
the AST node/sub-expression level.

**Impact:** If a faulty line contains a compound expression (e.g.
`if check(u) and authorize(p):`), Ochiai flags the entire line, but the
abduction engine had no way to target the specific sub-node that actually
holds the defect &mdash; a fix pattern only matched if it happened to cover
the *entire* line's structure.

**Fix:** Added `get_boolop_operands()`, which decomposes an `if`/`while`
test's boolean chain into its individual operands. `HypothesisGenerator`
now tries the whole-statement candidate first (unchanged default behavior)
and, only if that finds no matching patterns, falls back to matching each
operand individually, splicing the abducted fix back into a standalone
header line. Verified end-to-end with a pattern that only matches a single
operand of a two-operand `and` expression: the fallback correctly finds and
applies it while leaving the sibling operand untouched.

---

## Filter incompatible hypothesis candidates via lightweight symbol table

**Commit:** `704231f`
**Module:** `model/abstractor/HypothesisAbductor.py`, `model/HypothesisGenerator.py`

**Description:** Candidate identifiers were substituted into hypotheses via a
brute-force Cartesian product over every name of the right AST-node category,
with no regard for how the name is actually used (e.g. plugging an int
variable into a `Call.func` slot).

**Impact:** Every nonsensical combination still cost a full test-suite run
before failing with a `NameError`/`TypeError`, wasting significant execution
time on candidates that could never work.

**Fix:** Added `SymbolTable`, which walks the bugged program once and records
best-effort usage evidence per name (ever called, ever subscripted/iterated).
`HypothesisAbductor.infer_template_roles()` determines each abstract label's
structural role from the fix pattern's own AST shape, and `get_possible_ids()`
filters each candidate slot by role before the Cartesian product/test
evaluation stage.

---

## Fix RCE via unsafe eval() of AST pattern metadata

**Commit:** `c7fd06e`
**Module:** `model/abstractor/HypothesisAbductor.py`, `model/abstractor/Bugfix.py`

**Description:** AST nodes were reconstructed from stored pattern metadata
with `eval(dump_src, vars(ast), {})`.

**Impact:** Since `vars(ast)` has no `__builtins__` key, Python silently
injects the real `__builtins__` into it for `eval()`, so a crafted
`abstract_node` string (e.g. from a pattern mined off an untrusted public
repo via `--mine`) could call `__import__`/`open`/etc. and execute arbitrary
code &mdash; a critical Remote Code Execution vulnerability.

**Fix:** Added `SafeASTLiteral.safe_ast_literal_eval()`, which parses the
dump text with `ast.parse()` (pure syntax, nothing executes) and walks the
tree, reconstructing only `ast.AST` subclass calls and literals/lists/tuples.
Anything else raises `ValueError` instead of running.

---

## Fix tight coupling of search traversal and runtime evaluation

**Commit:** `55cfd4f`
**Module:** `AbinModel.py` (`start_auto_debugging`)

**Description:** DFS/BFS/A* search traversal, DB-backed hypothesis
generation, and test-suite evaluation were mixed into one monolithic
recursive method that mutated `self.bugfixing_hyphotesis`/`self.candidate`
on every stack frame.

**Impact:** On DFS backtracking, a parent frame's own (unrelated) hypothesis
could silently overwrite a child frame's actual winning fix before it
propagated back up.

**Fix:** Added `SearchSchema` (stateless DFS/BFS/A* traversal strategies) and
`EvaluationEngine` (pure candidate evaluation, no shared state). Split
`start_auto_debugging` into a thin public entry point and a private
`_search` that returns a pure `SearchResult` &mdash; including the actual
winning hypothesis/candidate/depth &mdash; instead of relying on instance
attributes mutated across recursive frames.

---

## Fix state mutation via disk scraping & dynamic import contamination

**Commit:** `4669e3c`
**Module:** `model/HypothesisGenerator.py`, `model/core/ModelTester.py`, `model/HyphotesisTester.py`

**Description:** To test candidate repair hypotheses, the engine wrote
physical temporary files to disk (`temp/model{N}.py`), guessed line
indentation with a regex (`re.split('\w', ...)`), and dynamically
re-imported the file via `importlib` spec loaders.

**Impact:** Running concurrent test suites or parallel debugging sessions on
the same machine caused race conditions where workers overwrote each other's
temporary disk files. Physical disk I/O per candidate also added latency,
and imported modules risked stale bytecode lingering in `sys.modules`.

**Fix:** Replaced the `SourceLoader`/`spec_from_loader`/`module_from_spec`
machinery in `ModelTester` with `compile()` + `exec()` into an isolated
`ModuleType` namespace (no disk I/O, nothing added to `sys.modules`). Replaced
the regex indentation guess in `ModelConstructor.build_hypothesis_model` with
an `ast.NodeTransformer` that splices the hypothesis into the parsed tree.
Removed the dead disk-writing methods in `HypothesisGenerator` that were
unreachable in the live pipeline.

---

## Replace MongoDB daemon dependency with embedded SQLite

**Module:** System-wide architecture (`AbinModel`, `AbinDriver`, `cli.py`)

**Description:** The repair pipeline relied on an external document database
daemon (`mongod` on port 27017) to store and query AST bug patterns.

**Impact:** Requiring developers or CI/CD pipelines to install, configure,
authenticate, and run a separate background database service just to debug
or repair a local Python script introduced excessive usability friction.
Inter-process communication over TCP loopback sockets was also far slower
than in-memory/local-file lookups.

**Fix:** Replaced MongoDB with embedded SQLite (`patterns.db`), using modern
SQLite's native JSON support (`json_extract`, `json_tree`) to index and query
pattern data from a portable, self-contained local file &mdash; no daemon
required.

---

## Headless CLI Orchestrator (decouple GUI)

**Module:** `AbinDriver.py` & Engine Orchestrator

**Description:** The engine was tightly coupled to desktop GUI components
(`pyqtSignalQueue`, `AbinView`).

**Impact:** A true CI/CD-ready or plugin-driven platform can't depend on a
graphical event loop.

**Fix:** Extracted the core repair loop out of the PyQt driver and into a
standalone CLI orchestrator (`cli.py`, using `argparse`). The PyQt interface
is relegated to a completely optional client that merely invokes the CLI.
