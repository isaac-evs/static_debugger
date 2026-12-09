"""
Mining GitHub repositories for bug-fix patterns: clone, scan, store, clean up.
Shared by the web app and the CLI, for one repository or many in a row.
"""
import gc
import os
import re
import shutil
import stat
import subprocess
import threading
from pathlib import Path
from typing import Callable, Iterable, List, Tuple

from model.misc import pattern_store

_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_GIT_PROGRESS = re.compile(r"^(Receiving objects|Resolving deltas):\s+(\d+)%")


def parse_repo(text: str) -> Tuple[str, str]:
    """ Accepts "owner/name" or a pasted github.com URL; the result is used in a
    clone URL and as a directory name, so it is validated strictly.
    :rtype: Tuple[str, str]
    """
    t = re.sub(r"^(?:https?://)?(?:www\.)?github\.com/", "", (text or "").strip(), flags=re.IGNORECASE).rstrip("/")
    if t.lower().endswith(".git"):
        t = t[:-4]
    parts = t.split("/")
    if (len(parts) != 2 or not _OWNER_RE.match(parts[0]) or not _NAME_RE.match(parts[1])
            or set(parts[1]) == {"."}):
        raise ValueError("Enter a GitHub repository as owner/name, for example psf/requests.")
    return parts[0], parts[1]


def parse_repo_list(text: str) -> List[Tuple[str, str]]:
    """ Several repositories separated by commas, spaces or newlines (duplicates removed).
    :rtype: List[Tuple[str, str]]
    """
    out: List[Tuple[str, str]] = []
    for token in re.split(r"[,\s]+", (text or "").strip()):
        if token:
            pair = parse_repo(token)
            if pair not in out:
                out.append(pair)
    if not out:
        raise ValueError("Enter a GitHub repository as owner/name, for example psf/requests.")
    return out


def clone_repo(owner: str, name: str, dest: Path, say: Callable[[str], None],
               cancel_event: threading.Event) -> bool:
    """ `git clone` as a subprocess (rather than letting PyDriller do it
    invisibly) so it can report progress, be cancelled, and fail with a readable
    message. Returns False if cancelled.
    :rtype: bool
    """
    proc = subprocess.Popen(
        ["git", "clone", "--single-branch", "--no-tags", "--progress",
         f"https://github.com/{owner}/{name}.git", str(dest)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace",
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},  # fail instead of waiting for a login nobody can type
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # no console flash in the windowed app
    )
    tail, last_bucket = [], {}

    def read_progress():
        for raw in proc.stderr:  # git redraws progress with \r; text mode turns each redraw into a line
            line = raw.strip()
            match = _GIT_PROGRESS.match(line)
            if match:
                phase, pct = match.group(1), int(match.group(2))
                if pct // 25 != last_bucket.get(phase):  # 0/25/50/75/100%, not every redraw
                    last_bucket[phase] = pct // 25
                    say(f"  git: {phase} {pct}%")
            elif line:
                tail.append(line)

    reader = threading.Thread(target=read_progress, daemon=True)
    reader.start()
    # Poll instead of blocking on the pipe: after terminate(), a child of git
    # that outlives it keeps the pipe open, and cancelling must not wait for that.
    while reader.is_alive():
        if cancel_event.wait(0.2):
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            return False
    returncode = proc.wait()
    if cancel_event.is_set():
        return False
    if returncode != 0:
        detail = " ".join(tail[-3:])
        if "terminal prompts disabled" in detail or "not found" in detail.lower():
            raise RuntimeError(f"Repository {owner}/{name} was not found on GitHub (or it is private).")
        raise RuntimeError(f"git clone failed: {detail or f'exit code {returncode}'}")
    return True


def remove_clone(repo_dir: Path, owner: str, name: str, say: Callable[[str], None]) -> None:
    """ Deletes a clone this job created. Refuses to touch anything that isn't
    exactly <cwd>/topRepositories/<owner>/<name>. """
    expected = (Path(os.getcwd()) / "topRepositories" / owner / name).resolve()
    if repo_dir.resolve() != expected:
        return
    gc.collect()  # drop GitPython's handles on the repo first (Windows can't delete open files)

    def clear_readonly_and_retry(func, path, _exc):  # git marks pack files read-only
        os.chmod(path, stat.S_IWRITE)
        func(path)
    try:
        shutil.rmtree(repo_dir, onexc=clear_readonly_and_retry)
    except OSError as e:
        say(f"Note: couldn't remove the temporary copy at {repo_dir} ({e}); it is safe to delete by hand.")
        return
    for leftover in (repo_dir.parent, repo_dir.parent.parent):  # <owner>, then topRepositories itself
        try:
            leftover.rmdir()  # only ever removes an EMPTY directory
        except OSError:
            break


def mine_repos(repos: Iterable[Tuple[str, str]], *, user_db: str, shipped_db: str,
               say: Callable[[str], None], cancel_event: threading.Event) -> dict:
    """ Mines each repository in turn and stores its new patterns in `user_db`.

    One repository failing (not found, clone error, ...) is reported and the
    next one is tried. Each repository is saved as soon as it is finished, so
    aborting keeps everything completed so far and discards only the one in
    progress. Clones this job created are removed afterwards; pre-existing
    ones never are.
    :returns: {"inserted", "duplicates", "commits_scanned", "mined": [{repo, inserted}],
               "failed": [{repo, error}], "aborted"}
    """
    # Imported here, not at module top: GitPython refuses to import at all
    # when there is no git executable, and that must not break the repair
    # features for someone who never mines.
    from model.misc import bug_mining
    repos = list(repos)
    total = {"inserted": 0, "duplicates": 0, "commits_scanned": 0, "mined": [], "failed": [], "aborted": False}
    for n, (owner, name) in enumerate(repos, 1):
        if cancel_event.is_set():
            break
        repo = f"{owner}/{name}"
        prefix = f"[{n}/{len(repos)}] " if len(repos) > 1 else ""
        repo_dir = Path(os.getcwd()) / "topRepositories" / owner / name
        we_cloned = False
        try:
            if repo_dir.exists():
                say(f"{prefix}Using the existing local copy of {repo}.")
            else:
                say(f"{prefix}Cloning {repo} from GitHub (large repositories can take several minutes)...")
                we_cloned = True
                repo_dir.parent.mkdir(parents=True, exist_ok=True)
                if not clone_repo(owner, name, repo_dir, say, cancel_event):
                    break
            say(f"{prefix}Scanning {repo} for single-line bug fixes...")
            repo_data, bugfixes = bug_mining.mineBugCommitsFromRepo(owner, name, should_stop=cancel_event.is_set)
            if cancel_event.is_set():
                break
            saved = pattern_store.save_mined_patterns(
                user_db, repo, bugfixes, repo_data["no_commits"], dedupe_against=[shipped_db])
            total["inserted"] += saved["inserted"]
            total["duplicates"] += saved["duplicates"]
            total["commits_scanned"] += repo_data["no_commits"]
            total["mined"].append({"repo": repo, "inserted": saved["inserted"]})
            say(f"{prefix}{repo}: {saved['inserted']} new pattern(s)"
                + (f", {saved['duplicates']} already known" if saved["duplicates"] else "")
                + f" ({repo_data['no_commits']} commits scanned).")
        except Exception as e:
            total["failed"].append({"repo": repo, "error": str(e)})
            say(f"[error] {repo}: {e}" + (" -- moving on." if n < len(repos) else ""))
        finally:
            if we_cloned:
                if repo_dir.exists():
                    remove_clone(repo_dir, owner, name, say)
                else:  # a failed clone leaves the empty <owner> folder we created
                    try:
                        repo_dir.parent.rmdir()
                    except OSError:
                        pass
    total["aborted"] = cancel_event.is_set()
    return total
