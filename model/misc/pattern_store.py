"""
Storage for bug-fix patterns mined through the UI.

The shipped patterns.db is treated as read-only: it is tracked in git, and in
the desktop app it lives inside the (possibly signed, possibly re-extracted)
bundle. Patterns mined by the user therefore go into a separate, writable
database that HypothesisGenerator reads alongside it, which also means a new
app release can replace the shipped database without losing anything the user
mined.
"""
import json
import os
import sqlite3
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Set

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS BugPatterns (data TEXT)",
    "CREATE TABLE IF NOT EXISTS MinedRepos ("
    " repo TEXT PRIMARY KEY, patterns_added INTEGER, commits_scanned INTEGER, mined_at TEXT)",
)


def _connect(path: str) -> sqlite3.Connection:
    return sqlite3.connect(path, timeout=30)


def known_commit_shas(db_path: str) -> Set[str]:
    """ Commit hashes already present in a patterns database (empty if the
    file or its BugPatterns table doesn't exist yet).
    :rtype: Set[str]
    """
    if not db_path or not os.path.exists(db_path):
        return set()
    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT json_extract(data, '$.commit_sha') FROM BugPatterns")
        return {sha for (sha,) in rows if sha}
    except sqlite3.OperationalError:
        return set()
    finally:
        conn.close()


def save_mined_patterns(user_db_path: str, repo: str, bugfixes: Iterable[dict], commits_scanned: int,
                        dedupe_against: Iterable[str] = ()) -> Dict[str, int]:
    """ Stores newly mined patterns, skipping any whose commit is already in
    the user database or in any database in `dedupe_against` (the shipped
    one). Without this, mining the same repo twice -- or one the shipped
    database already covers -- would insert the same fix again, and
    HypothesisGenerator counts repeats as extra evidence (count_similar).
    All-or-nothing: a failure leaves the database untouched.
    :returns: {"inserted": n, "duplicates": n}
    :rtype: Dict[str, int]
    """
    seen: Set[str] = set()
    for path in dedupe_against:
        seen |= known_commit_shas(path)
    seen |= known_commit_shas(user_db_path)

    rows: List[tuple] = []
    duplicates = 0
    for item in bugfixes:
        sha = item.get("commit_sha")
        if sha and sha in seen:
            duplicates += 1
            continue
        if sha:
            seen.add(sha)
        rows.append((json.dumps(item),))

    conn = _connect(user_db_path)
    try:
        with conn:
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.executemany("INSERT INTO BugPatterns (data) VALUES (?)", rows)
            conn.execute(
                "INSERT INTO MinedRepos (repo, patterns_added, commits_scanned, mined_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(repo) DO UPDATE SET patterns_added = patterns_added + excluded.patterns_added, "
                "commits_scanned = excluded.commits_scanned, mined_at = excluded.mined_at",
                (repo, len(rows), commits_scanned, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")),
            )
    finally:
        conn.close()
    return {"inserted": len(rows), "duplicates": duplicates}


def pattern_summary(main_db_path: str, user_db_path: str) -> dict:
    """ Counts for the UI: patterns shipped with the app, patterns the user
    has mined, and which repositories those came from.
    :rtype: dict
    """
    def count(path: str) -> int:
        if not path or not os.path.exists(path):
            return 0
        conn = _connect(path)
        try:
            return conn.execute("SELECT COUNT(*) FROM BugPatterns").fetchone()[0]
        except sqlite3.OperationalError:
            return 0
        finally:
            conn.close()

    repos: List[dict] = []
    if user_db_path and os.path.exists(user_db_path):
        conn = _connect(user_db_path)
        try:
            for repo, added, scanned, at in conn.execute(
                    "SELECT repo, patterns_added, commits_scanned, mined_at FROM MinedRepos ORDER BY mined_at DESC"):
                repos.append({"repo": repo, "patterns_added": added, "commits_scanned": scanned, "mined_at": at})
        except sqlite3.OperationalError:
            pass
        finally:
            conn.close()
    return {"bundled": count(main_db_path), "user": count(user_db_path), "repos": repos}
