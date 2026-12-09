"""
Finds popular Python repositories to mine, so they need not be typed in one by
one. Uses GitHub's public search API (no login needed; set GITHUB_TOKEN in the
environment for a higher rate limit). If the API cannot be reached, a built-in
list of well-known projects is used instead, and the caller is told.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Iterable, List, Tuple

FALLBACK = [
    "psf/requests", "pallets/flask", "django/django", "pandas-dev/pandas", "numpy/numpy",
    "scikit-learn/scikit-learn", "pallets/click", "encode/httpx", "fastapi/fastapi",
    "sqlalchemy/sqlalchemy", "pytest-dev/pytest", "psf/black", "scrapy/scrapy", "httpie/cli",
    "Textualize/rich", "pydantic/pydantic", "celery/celery", "boto/boto3", "matplotlib/matplotlib",
    "tornadoweb/tornado", "aio-libs/aiohttp", "pallets/jinja", "python-pillow/Pillow",
    "pallets/werkzeug", "python-attrs/attrs", "more-itertools/more-itertools",
]


# Many of the most-starred "Python" repositories are curated lists, books or
# courses: almost no Python source, hence no bug fixes to mine. Skip them by name.
_NOT_CODE = re.compile(r"awesome|books?\b|tutorial|primer|roadmap|interview|public-apis|cheatsheet|"
                       r"learning|course|skills?\\b|-skill|prompts|hellogithub|-list\b|^[^/]+/(?:python|py)$", re.IGNORECASE)


def fetch_popular(count: int, max_size_mb: int = 300, exclude: Iterable[str] = (),
                  timeout: float = 15.0) -> Tuple[List[dict], str]:
    """ The `count` most-starred Python repositories not in `exclude` and not
    larger than `max_size_mb` (cloning the full history of a huge repository
    takes very long).
    :returns: ([{"repo", "stars", "size_mb"}], note) -- `note` explains a
        fallback to the built-in list, and is "" otherwise.
    """
    skip = {e.lower() for e in exclude}
    found: List[dict] = []
    note = ""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "repo-miner"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        page = 1
        while len(found) < count and page <= 10:  # the search API serves at most 1,000 results
            query = urllib.parse.urlencode({"q": "language:python stars:>1000", "sort": "stars",
                                            "order": "desc", "per_page": 100, "page": page})
            req = urllib.request.Request(f"https://api.github.com/search/repositories?{query}", headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                items = json.loads(resp.read().decode("utf-8")).get("items", [])
            if not items:
                break
            for it in items:
                size_mb = it.get("size", 0) / 1024
                if (it["full_name"].lower() in skip or _NOT_CODE.search(it["full_name"]) or it.get("archived") or it.get("disabled")
                        or size_mb > max_size_mb):
                    continue
                found.append({"repo": it["full_name"], "stars": it.get("stargazers_count", 0),
                              "size_mb": round(size_mb)})
                if len(found) >= count:
                    break
            page += 1
    except urllib.error.HTTPError as e:
        note = ("GitHub's rate limit was reached (set GITHUB_TOKEN for more)" if e.code in (403, 429)
                else f"GitHub answered HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        note = f"couldn't reach GitHub ({getattr(e, 'reason', e)})"
    if note and not found:
        found = [{"repo": r, "stars": None, "size_mb": None} for r in FALLBACK if r.lower() not in skip][:count]
        note += "; using the built-in list of well-known projects"
    return found, note
