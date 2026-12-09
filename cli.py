import argparse
import sys
from pathlib import Path

import pandas as pd
import yaml

import logger as AbinLogging

# Initialize configurations before loading Model
import config as DebugController


def load_settings():
   config_path = Path(__file__).parent.joinpath("controller", "config.yml")
   if config_path.exists():
       with open(config_path, "r") as f:
           config_data = yaml.full_load(f)
           DebugController.APP_SETTINGS = config_data
   else:
       # Fallback defaults
       DebugController.APP_SETTINGS = {
           "SQLITE_DB_PATH": "patterns.db",
           "USER_PATTERNS_DB_PATH": "user_patterns.db",
           "SUSPICIOUSNESS_THRESHOLD": "0",
       }

   # Establish connection status blindly for CLI (assumes user has DB running)
   DebugController.DB_STATUS = DebugController.ConnectionStatus.Established

   # Configure timeout
   DebugController.TEST_TIMEOUT = float(
       DebugController.APP_SETTINGS.get("MAXIMUM_TEST_TIMEOUT", "1.0")
   )


load_settings()

from AbinModel import AbinModel, parse_csv_data
from model.HypothesisRefinement import AbductionSchema


def _count_or_auto(value):
   """ argparse type: a non-negative integer, or the word 'auto'. """
   if value.strip().lower() == "auto":
       return "auto"
   try:
       n = int(value)
   except ValueError:
       raise argparse.ArgumentTypeError("expected a number or 'auto'")
   if n < 0:
       raise argparse.ArgumentTypeError("must not be negative")
   return n


def main():
   parser = argparse.ArgumentParser(description="AbinDebugger CLI - Headless Mode")
   parser.add_argument(
       "--mine", type=str, help="Mine bug patterns from a GitHub repo (format: owner/repo) and insert into DB"
   )
   parser.add_argument(
       "--mine-popular", type=int, default=0, metavar="N",
       help="Mine the N most-starred Python repositories on GitHub (skipping ones already mined) into user_patterns.db",
   )
   parser.add_argument(
       "--mine-max-mb", type=int, default=300, help="With --mine-popular: skip repositories larger than this (MB)",
   )
   parser.add_argument(
       "--model", type=str, help="Path to defective .py file"
   )
   parser.add_argument(
       "--tests", type=str, help="Path to test suite .csv file"
   )
   parser.add_argument(
       "--func", type=str, help="Name of the target function to debug"
   )
   parser.add_argument(
       "--complexity", type=int, default=3, help="Max hypothesis complexity"
   )
   parser.add_argument(
       "--schema",
       type=str,
       default="DFS",
       choices=["DFS", "BFS", "A_STAR"],
       help="Search strategy",
   )
   parser.add_argument(
       "--generate-ai-tests", type=_count_or_auto, default=0, metavar="N|auto",
       help="Generate N additional AI-authored test cases (or 'auto': size it from the code's complexity, "
            "see --estimate-tests) (requires that "
            "provider's API key in .env) and inject them into the test "
            "suite before debugging",
   )
   parser.add_argument(
       "--estimate-tests", action="store_true",
       help="Print how many tests the target function needs (from its code and the suite's size) and exit",
   )
   parser.add_argument(
       "--ai-provider", type=str, default="anthropic",
       choices=["anthropic", "openai", "gemini"],
       help="LLM provider for --generate-ai-tests",
   )
   parser.add_argument(
       "--ai-collab", type=str, default=None, metavar="P1,P2,...",
       help="Let several providers (anthropic,openai,gemini) write the AI tests together, taking "
            "turns and avoiding each other's cases; overrides --ai-provider/--ai-model. "
            "Each provider's key comes from .env",
   )
   parser.add_argument(
       "--ai-model", type=str, default=None,
       help="Model to use for --generate-ai-tests "
            "(default: model.misc.generate_test_cases.DEFAULT_MODELS[--ai-provider])",
   )

   parser.add_argument(
       "--mutation", action="store_true",
       help="After the run, mutation-test the suite against the repaired program (or the "
            "program as given if there is no repair): score, per-test kills, minimal suite",
   )
   parser.add_argument(
       "--score-only", action="store_true",
       help="Skip the repair and only mutation-score the suite against the program as given "
            "(e.g. a benchmark); implies --mutation",
   )
   parser.add_argument(
       "--mutation-target", type=float, default=98.0, metavar="PCT",
       help="Target percentage: the minimal suite keeps at least this share of the kills, and "
            "AI rounds continue until the score reaches it (default 98)",
   )
   parser.add_argument(
       "--max-tests", type=int, default=None, metavar="N",
       help="Cap the minimal suite at N tests (e.g. 20) and report the score it reaches",
   )
   parser.add_argument(
       "--mutation-rounds", type=int, default=3, metavar="N",
       help="Max rounds of AI test generation aimed at surviving mutants (needs --generate-ai-tests; 1 = single pass)",
   )
   parser.add_argument(
       "--minimal-suite-out", type=str, default=None, metavar="PATH",
       help="Write the minimal suite as a CSV to PATH",
   )

   args = parser.parse_args()

   # Set up basic console logging (level controlled via .env / logger.py)
   import logging

   logging.basicConfig(level=AbinLogging.LOGGER_LEVEL, format="%(message)s")

   if args.mine_popular:
       import threading
       from model.misc import pattern_store
       from model.misc.mining_jobs import mine_repos, parse_repo
       from model.misc.popular_repos import fetch_popular
       user_db = DebugController.APP_SETTINGS.get("USER_PATTERNS_DB_PATH", "user_patterns.db")
       shipped_db = DebugController.APP_SETTINGS.get("SQLITE_DB_PATH", "patterns.db")
       already = [r["repo"] for r in pattern_store.pattern_summary(shipped_db, user_db)["repos"]]
       found, note = fetch_popular(args.mine_popular, args.mine_max_mb, already)
       if note:
           print(f"Note: {note}.")
       if not found:
           print("No repositories to mine.")
           sys.exit(1)
       print("Will mine: " + ", ".join(r["repo"] for r in found))
       result = mine_repos([parse_repo(r["repo"]) for r in found], user_db=user_db, shipped_db=shipped_db,
                           say=print, cancel_event=threading.Event())
       print(f"\n{result['inserted']} new pattern(s) from {len(result['mined'])} repositories; "
             f"{len(result['failed'])} failed.")
       return

   # Handle mining mode
   if args.mine:
       parts = args.mine.split('/')
       if len(parts) != 2:
           print("Error: --mine argument must be in format 'owner/repo' (e.g. psf/requests)")
           sys.exit(1)

       owner, repo = parts
       print(f"Mining bug commits from {owner}/{repo}... this may take a moment.")

       import model.misc.bug_mining as bug_mining
       import json
       import sqlite3

       repo_data, bugfixes_data = bug_mining.mineBugCommitsFromRepo(owner, repo)

       if bugfixes_data:
           print("Connecting to SQLite to insert patterns...")
           db_path = DebugController.APP_SETTINGS.get('SQLITE_DB_PATH', 'patterns.db')
           conn = sqlite3.connect(db_path)
           cursor = conn.cursor()
           cursor.execute("CREATE TABLE IF NOT EXISTS RepoData (data TEXT)")
           cursor.execute("CREATE TABLE IF NOT EXISTS BugPatterns (data TEXT)")
           cursor.execute("INSERT INTO RepoData (data) VALUES (?)", (json.dumps(repo_data),))
           for item in bugfixes_data:
               cursor.execute("INSERT INTO BugPatterns (data) VALUES (?)", (json.dumps(item),))
           conn.commit()
           conn.close()
           print(f"Successfully inserted {len(bugfixes_data)} bug patterns into SQLite!")
       else:
           print("No bugs found to insert.")
       return

   # If not mining, we need the standard arguments
   if not args.model or not args.tests or not args.func:
       print("Error: --model, --tests, and --func are required for debugging. Or use --mine to populate DB.")
       parser.print_help()
       sys.exit(1)

   # Load and parse tests
   print(f"Loading test suite from {args.tests}...")
   df = pd.read_csv(args.tests, keep_default_na=False)
   test_cases, parsed_types = parse_csv_data(df)

   args.ai_round_tests = args.generate_ai_tests if args.generate_ai_tests != "auto" else 0
   if args.estimate_tests or args.generate_ai_tests == "auto":
       import math
       from model.misc.test_estimator import OVERSAMPLE, estimate_tests
       with open(args.model, "r", encoding="utf-8") as f:
           est = estimate_tests(f.read(), args.func, dict(zip(parsed_types["input_args"], parsed_types["type"])),
                                existing=len(test_cases))
       print(f"Estimated test need for {args.func}(): about {est['recommended']} "
             f"(at least {est['minimum']}, thorough {est['thorough']})")
       for reason in est["reasons"]:
           print(f"  - {reason}")
       print(f"  Target to generate for: {est['target']} (recommended + {round((OVERSAMPLE - 1) * 100)}% for dropped cases); "
             f"the suite has {len(test_cases)}, so ask for {est['generate']} more.")
       if args.estimate_tests:
           return
       args.generate_ai_tests = est["generate"]
       args.ai_round_tests = max(3, math.ceil(est["target"] * 0.25))

   # Map schema enum
   schema_map = {
       "DFS": AbductionSchema.DFS,
       "BFS": AbductionSchema.BFS,
       "A_STAR": AbductionSchema.A_star,
   }

   # Run the model
   if not args.score_only:
       print(f"\nInitializing repair for function '{args.func}' in '{args.model}'...")
       print(f"Complexity: {args.complexity} | Schema: {args.schema}\n")
   print("-" * 50)

   raw_suite = df
   abin = AbinModel(
       function_name=args.func,
       bugged_file_path=args.model,
       test_suite=test_cases,
       max_complexity=args.complexity,
       abduction_schema=schema_map[args.schema],
   )

   if args.generate_ai_tests > 0:
       from model.misc.generate_test_cases import generate_frames

       param_types = dict(zip(parsed_types['input_args'], parsed_types['type']))
       participants = ai_participants(args)
       print(f"Generating {args.generate_ai_tests} AI-authored test case(s) via "
             + ", ".join(f"{p['provider']}/{p['model']}" for p in participants)
             + (" (taking turns)" if len(participants) > 1 else "") + "...")
       try:
           ai_tests, ai_tests_csv = generate_frames(
               args.model, args.func, param_types, args.generate_ai_tests, participants, progress=print)
       except Exception as e:
           print(f"Error: AI test generation failed ({e}). "
                 "Check ANTHROPIC_API_KEY in .env. Continuing without AI-generated tests.")
       else:
           abin.inject_tests(ai_tests)
           raw_suite = pd.concat([df, ai_tests_csv.reindex(columns=df.columns)], ignore_index=True)
           print(f"Injected {len(ai_tests)} AI-generated test case(s). "
                 f"Test suite size: {len(abin.test_suite)}\n")

   repaired_code = None
   if args.score_only:
       run_mutation(args, abin, raw_suite, None, parsed_types)
       return

   repaired_code, behavior, prev_observation, new_observation = (
       abin.start_auto_debugging()
   )

   print("-" * 50)
   # Valid must be checked first: the engine returns the unchanged source
   # for a program that already passes, which is not a repair.
   if behavior.name == "Valid":
       print("\nNO DEFECT FOUND. All tests passed on the original model.")
   elif repaired_code:
       print("\n SUCCESSFUL REPAIR! Found candidate fix:")
       print("=" * 40)
       print("\n".join(repaired_code))
       print("=" * 40)
   else:
       print("\nUNABLE TO REPAIR. No candidate hypotheses passed the test suite.")

   if args.mutation:
       is_repair = behavior.name != "Valid" and bool(repaired_code)
       run_mutation(args, abin, raw_suite, "\n".join(repaired_code) if is_repair else None, parsed_types)


def ai_participants(args):
   """ [{provider, model}] from --ai-collab (two or more providers) or --ai-provider/--ai-model. """
   from model.misc.generate_test_cases import DEFAULT_MODELS, PROVIDERS
   if args.ai_collab:
       names = [n.strip() for n in args.ai_collab.split(",") if n.strip()]
       bad = [n for n in names if n not in PROVIDERS]
       if bad or len(set(names)) < 2:
           print(f"Error: --ai-collab needs two or more of {', '.join(PROVIDERS)}.")
           sys.exit(1)
       return [{"provider": n, "model": DEFAULT_MODELS[n]} for n in dict.fromkeys(names)]
   return [{"provider": args.ai_provider, "model": args.ai_model or DEFAULT_MODELS[args.ai_provider]}]


def run_mutation(args, abin, raw_suite, repaired_source, parsed_types):
   """ Mutation analysis of the suite; prints ASCII only (the Windows console's
   legacy code page cannot encode arrows or box-drawing characters). """
   from model.misc import suite_analysis
   from model.misc.generate_test_cases import generate_frames

   if hasattr(sys.stdout, "reconfigure"):
       sys.stdout.reconfigure(errors="replace")  # source text in mutant descriptions may not fit the console's code page
   with open(args.model, "r", encoding="utf-8") as f:
       original = f.read()
   print("\nMutation testing the suite against "
         + ("the repaired program..." if repaired_source else "the program as given..."))
   generator = None
   if args.ai_round_tests > 0:
       param_types = dict(zip(parsed_types["input_args"], parsed_types["type"]))
       participants = ai_participants(args)
       generator = lambda extra: generate_frames(
           args.model, args.func, param_types, args.ai_round_tests, participants, extra, progress=print)
   data = suite_analysis.analyze(
       repaired_source or original, args.func, abin.test_suite, raw_suite,
       target=min(max(args.mutation_target, 1.0), 100.0) / 100.0, max_rounds=max(1, args.mutation_rounds),
       generator=generator, max_tests=args.max_tests, progress=print)
   print()
   for line in suite_analysis.summary_lines(data):
       print(line)
   print()
   print(f"{'test':<24}{'kills':>6}{'unique':>8}{'adds':>6}{'cumulative':>12}  keep")
   for t in data["tests"]:
       print(f"{t['name'][:23]:<24}{t['kills']:>6}{t['unique_kills']:>8}{'+' + str(t['marginal_kills']):>6}"
             f"{100 * t['cumulative_score']:>11.1f}%  {'yes' if t['keep'] else 'REMOVABLE'}")
   if data["survivors"]:
       print(f"\nSurviving mutants ({len(data['survivors'])}):")
       for s in data["survivors"][:20]:
           print("  " + s["description"])
   if args.minimal_suite_out:
       with open(args.minimal_suite_out, "w", encoding="utf-8", newline="") as f:
           f.write(data["pruned_csv"])
       print(f"\nWrote the minimal suite to {args.minimal_suite_out}")


if __name__ == "__main__":
   main()
