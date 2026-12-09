# AbinDebugger: See What the Repairer Sees

*Developer-advocate deck for software engineers and testers. Each slide has what goes on the slide, a visual, and speaker notes.*

---

## Slide 1: Title

**On the slide**
- AbinDebugger: automated Python repair, now with its reasoning visible
- What's new: results you can open, keep and reuse

**Visual:** The app window with all panels open: console on the left, Suspicious lines heatmap, Results, Repaired program.

**Speaker notes:** The engine could already find and fix single-function bugs. What was missing was visibility: everything it did was buried in a scrolling console. This release is about getting the important artifacts out of the console and into things you can inspect, download and reuse.

---

## Slide 2: The problem, and what shipped

**On the slide**
- Before: the fix, the generated tests and the engine's suspicions lived only in the console transcript
- Now: each is its own panel with its own download
  - Repaired program (`.py`)
  - AI-generated test cases (`.csv`)
  - Suspicious lines (heatmap)
  - Mine more patterns (from the UI)
- Also: the console is now white with black text

**Visual:** Left/right: a wall of console text vs. four separate panels.

**Speaker notes:** For a tester this matters a lot. A test suite or a patch that only exists inside a log can't be reviewed, diffed or put in version control. The rest of the talk goes through these in the order a user meets them, then two bugs we found along the way, then the roadmap.

---

## Slide 3: Repaired program as a file

**On the slide**
- New **Repaired program** panel + **Download .py**
- File is named `<model>_repaired.py` (name sanitized)
- Contains the whole module; only the target function is repaired
- Caveat: regenerated from the AST, so comments and the module docstring are not kept

**Visual:** The panel showing the fixed `middle1`, with the Download .py button.

**Speaker notes:** I verified this by executing the downloaded file against the benchmark's own test CSV: all 7 tests pass, including the two that failed before. The comment loss is a real limitation and I'd rather state it than have you find it. It follows from how patches are applied: the engine edits the syntax tree, then prints it back out.

---

## Slide 4: A bug the new panel exposed

**On the slide**
- Found while building it: a program that already passed every test was reported as **"SUCCESSFUL REPAIR"**
- Cause: the code checked "did we get source back?" before "was it already valid?"
- For a valid program the engine returns the unchanged source, so it looked like a repair
- Fix: check `Valid` first, in the UI and the CLI
- Result: **NO DEFECT FOUND**, and no bogus download

**Visual:** Before/after of the status line for a program with all tests passing.

**Speaker notes:** This had been wrong in the CLI the whole time. Nobody noticed because nobody had a reason to look at the "repaired" output of a program that didn't need repairing. Building a download button for it is what made it obvious: we'd have been offering unrepaired code as a repair.

---

## Slide 5: AI-generated tests, finally visible

**On the slide**
- Before: the LLM's test cases were injected into the suite but never shown
- Now: a table appears the moment they're generated, with **Download CSV**
- Shown before the search starts, so they're reviewable even if the repair fails or is aborted
- The CSV has the same shape as `benchmarks/*.csv`, so it works as a `--tests` file later
- Malformed rows (wrong number of inputs) are dropped, not passed through

**Visual:** The table with columns `test_cases, expected_output, x: int, ...` and the provider/model in the header.

**Speaker notes:** One LLM call produces two renderings of the same cases: the typed values the engine injects, and the CSV-shaped version for you. Cell values come from an LLM, so the table renders them as plain text, never as markup. I tested this with a stubbed LLM through the real server and round-tripped the export through the project's own CSV parser.

---

## Slide 6: Under the hood: one download bridge

**On the slide**
- Three downloads: results CSV, AI-test CSV, repaired `.py`
- Desktop app problem: macOS's embedded browser doesn't honor `download`. It navigates the only window to the raw text, with no way back
- Fix: a single `save_text()` that opens the native Save As dialog and picks the file-type filter from the extension
- A normal browser tab keeps the plain download link

**Visual:** Diagram: three buttons into one `save_text()` into the OS Save dialog.

**Speaker notes:** The bridge started life CSV-only. Adding a third download was the point to generalize it rather than copy it. The native dialog itself can't be automated in a test, so I tested the logic around it with a mocked dialog: right filter per extension, file written, cancel returns false.

---

## Slide 7: Suspicious lines, shown

**On the slide**
- The fault-localization heuristic (Ochiai) already scored every line, then threw the scores away and kept only the order
- Now they're kept and drawn: each executed line shaded by suspiciousness (0 to 1)
- `#1` to `#3` badges show the order the engine will try lines
- Appears as soon as localization finishes, before any fix is tried
- Dimmed lines were never executed by any test

**Visual:** The heatmap on `middle1`: lines 5 and 6 in strong red with badges, the rest pale or white, `middle2` dimmed.

**Speaker notes:** Two honest details worth saying aloud. First, lines can tie on score. On this benchmark the buggy `elif` and its `return` both score 1.0, so shading follows the score and the badge shows search order, which is not a statement of certainty. Second, the line numbers refer to the engine's normalized copy of your program, comments stripped, so they can differ from your editor. The panel says "normalized source" for that reason.

---

## Slide 8: Mining more patterns, from the UI

**On the slide**
- The engine learns from a database of single-line bug fixes. Now you can extend it: **Mine more…**
- Enter `owner/name` or a GitHub URL; it clones, keeps the usable fixes, adds the new ones
- Mined patterns go to a **separate** `user_patterns.db`; the built-in database is never modified
- Duplicates are skipped by commit hash
- Abort discards everything and removes the temporary clone
- Needs Git; large repositories take minutes; many repos yield few or none

**Visual:** The dialog with the repo field and the list of repos already mined.

**Speaker notes:** The built-in database is bundled inside the app, so writing into it was never an option. Keeping yours separate also means an app update can ship a new built-in database without losing what you mined. The dedupe matters because the engine counts repeated patterns as extra evidence, so mining the same repo twice would quietly inflate confidence. The honest proof: with an empty built-in database, a toy bug was unrepairable; after mining one synthetic repo through the endpoint, the same bug was repaired. Without the mined database it failed every time. A real small repo (`kennethreitz/records`) gave 4 patterns from 378 commits in about 3 seconds, so set expectations: yield varies a lot.

---

## Slide 9: What testing found: a flaky repair

**On the slide**
- Symptom: the same repair of a toy `add` function succeeded in only 8 of 20 runs, with the same input
- Cause: our Windows fix created a `threading.Timer` inside the traced region, so standard-library lines were recorded as coverage
- Candidates are matched by function *name*, so a target named `add` collided with `WeakSet.add` and got bogus candidates
- Fix: arm the timer before tracing starts
- After: 20 of 20, and the candidates are exactly the program's own lines

**Visual:** Candidate list before: `[add:88, add:86, add:85, add:2, add:1]`; after: `[add:2, add:1]`.

**Speaker notes:** This one is ours: the Windows fix replaced a C-level alarm, which produces no Python frames, with a Python thread, which does. It never showed on the shipped benchmarks because names like `middle1` don't collide with anything. It surfaced only because I ran the same repair repeatedly and saw it vary with the hash seed. Lesson for testers: if a result changes between identical runs, that is the bug report. I also confirmed the committed baseline had the same flakiness, so it wasn't caused by this release's new code. One related issue I did not fix: ties in suspiciousness are broken by set order, so which of two equal lines gets `#1` can differ between runs.

---

## Slide 10: Roadmap

**On the slide**
1. **Sep 30 (Done):** Poder visualizar los casos de pruebas generados por los LLMs (poder abrir los archivos y descargarlos)
2. **Sep 30 (Done):** Tener la posibilidad de ver separadamente o descargar el programa separado
3. **Oct 7 (planned): Done:** Tener la posibilidad de minar más patrones mediante la interfaz
4. **Oct 14 (planned): Done:** Qué es lo que dice la heurística en la localización de fallos independientemente de la consola. Delivered with item 5: the panel shows each line's Ochiai score and search order
5. **Oct 21 (planned): Done:** Implementar visualización de línea sospechosa

**Visual:** A five-row timeline with check marks.

**Speaker notes:** Items 3 to 5 landed after their planned dates; I'd say so rather than imply otherwise. Item 4 is the one I'd flag: the Suspicious lines panel shows what the heuristic says, outside the console, but if you meant a separate ranked view or an export of the scores, that part isn't built yet. Not verified: mining on real Windows and on a large real repository.
