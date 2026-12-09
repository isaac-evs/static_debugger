"""
API keys for the LLM providers, saved once and used everywhere.

Where keys live: ~/.abindebugger/secrets.json (the user's home directory, never
inside the project, so it cannot be committed by accident). The file is created
readable by its owner only where the OS supports that (macOS/Linux); on Windows
it relies on the per-user profile folder's permissions. It is plain text, like
a .env file -- there is no encryption key it could be protected with that
the app itself would not have to keep next to it.

Resolution order for a provider's key: the key saved here, then the provider's
environment variable (including a .env file). The key is never logged.
"""
import json
import os
import tempfile
from pathlib import Path
from typing import Dict, Optional, Tuple

ENV_VARS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}
LABELS = {"anthropic": "Claude", "openai": "ChatGPT", "gemini": "Gemini"}


def secrets_path() -> Path:
    return Path.home() / ".abindebugger" / "secrets.json"


def _load() -> Dict[str, str]:
    try:
        data = json.loads(secrets_path().read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if k in ENV_VARS and isinstance(v, str) and v}
    except (OSError, ValueError):
        return {}


def _write(data: Dict[str, str]) -> None:
    path = secrets_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".secrets-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        try:
            os.chmod(tmp, 0o600)  # owner only (no-op beyond the read-only flag on Windows)
        except OSError:
            pass
        os.replace(tmp, path)  # atomic: a crash never leaves a half-written key file
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def clean_key(provider: str, key: str) -> str:
    """ Validates a pasted key. :raises ValueError: if it cannot be a key. """
    if provider not in ENV_VARS:
        raise ValueError("Unknown provider.")
    key = (key or "").strip().strip("\"'")
    if not key:
        raise ValueError("Paste the API key first.")
    if len(key) < 8 or len(key) > 400 or any(c.isspace() for c in key) or not key.isprintable():
        raise ValueError("That doesn't look like an API key (no spaces or line breaks, at least 8 characters).")
    return key


def save_key(provider: str, key: str) -> None:
    data = _load()
    data[provider] = clean_key(provider, key)
    _write(data)


def delete_key(provider: str) -> bool:
    data = _load()
    if provider not in data:
        return False
    del data[provider]
    _write(data)
    return True


def get_key(provider: str) -> Optional[str]:
    """ The key to use for `provider`: saved, else from the environment. """
    return _load().get(provider) or (os.environ.get(ENV_VARS.get(provider, ""), "").strip() or None)


def key_source(provider: str) -> Tuple[Optional[str], Optional[str]]:
    """ (source, key): source is "saved", "env" or None. """
    saved = _load().get(provider)
    if saved:
        return "saved", saved
    env = os.environ.get(ENV_VARS.get(provider, ""), "").strip()
    return ("env", env) if env else (None, None)


def mask(key: str) -> str:
    """ 'sk-ant-...a1b2': enough to recognise a key, not enough to use it. """
    if len(key) <= 12:
        return "•" * len(key)
    return f"{key[:6]}…{key[-4:]}"


def status() -> list:
    out = []
    for provider in ENV_VARS:
        source, key = key_source(provider)
        out.append({"provider": provider, "label": LABELS[provider], "source": source,
                    "masked": mask(key) if key else "", "env_var": ENV_VARS[provider]})
    return out


def check_key(provider: str, key: str) -> Tuple[bool, str]:
    """ Makes one cheap authenticated request (listing models) to see whether the
    provider accepts the key. Never includes the key in its message.
    :returns: (ok, message)
    """
    try:
        if provider == "anthropic":
            import anthropic
            anthropic.Anthropic(api_key=key, timeout=15, max_retries=0).models.list(limit=1)
        elif provider == "openai":
            from openai import OpenAI
            OpenAI(api_key=key, timeout=15, max_retries=0).models.list()
        elif provider == "gemini":
            from google import genai
            next(iter(genai.Client(api_key=key).models.list()), None)
        else:
            return False, "Unknown provider."
        return True, "The key works."
    except Exception as e:
        text = str(e).replace(key, "***")
        low = text.lower()
        if any(w in low for w in ("401", "403", "invalid", "authentication", "unauthorized", "api key", "permission")):
            return False, "The provider rejected this key."
        return False, f"Couldn't check the key: {text[:160]}"
