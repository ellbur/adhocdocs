"""API keys for hosted model providers, kept on the host, never in a matter.

An OpenCode session uses the Anthropic API. The key is the user's, stored per
OS account in the user's config directory (``$XDG_CONFIG_HOME/adhocdocs/
secrets.json`` on Linux and macOS, ``%LOCALAPPDATA%\\adhocdocs\\secrets.json``
on Windows), created with ``0600`` permissions on POSIX. It never goes into a
matter (which may be synced) or into the session container: the host's LLM
gateway (:mod:`adhocdocs.llm_gateway`) adds it to requests on their way out.

``ANTHROPIC_API_KEY`` in the host environment is a fallback when no key is
saved. Nothing here prints a key; callers get a configured/not-configured
status and, for the gateway, the value.
"""

import json
import os
import sys
from pathlib import Path

from .portable import WINDOWS

PROVIDERS = ("anthropic",)
ENV = {"anthropic": "ANTHROPIC_API_KEY"}


def secrets_path() -> Path:
    if WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "adhocdocs" / "secrets.json"


def _read() -> dict:
    try:
        data = json.loads(secrets_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> None:
    p = secrets_path()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_name(p.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=1)
        f.write("\n")
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def saved(provider: str = "anthropic") -> str | None:
    """The key saved for ``provider``, or None."""
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}: one of {', '.join(PROVIDERS)}")
    entry = _read().get(provider)
    if isinstance(entry, dict):
        return entry.get("api_key") or None
    return entry if isinstance(entry, str) and entry else None


def get(provider: str = "anthropic") -> str | None:
    """The saved key, else ``$ANTHROPIC_API_KEY`` for Anthropic."""
    return saved(provider) or os.environ.get(ENV.get(provider, ""), "") or None


def status(provider: str = "anthropic") -> dict:
    """Whether a key is configured, and where it comes from; never the key."""
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}: one of {', '.join(PROVIDERS)}")
    if saved(provider):
        source = "file"
    elif os.environ.get(ENV[provider]):
        source = "environment"
    else:
        source = None
    return {"provider": provider, "configured": source is not None, "source": source}


def set(provider: str, key: str) -> dict:
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}: one of {', '.join(PROVIDERS)}")
    key = (key or "").strip()
    if not key:
        raise ValueError("no key given")
    if any(c in key for c in "\r\n\0"):
        raise ValueError("a key is one line")
    data = _read()
    data[provider] = {"api_key": key}
    _write(data)
    return status(provider)


def clear(provider: str = "anthropic") -> dict:
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}: one of {', '.join(PROVIDERS)}")
    data = _read()
    data.pop(provider, None)
    _write(data)
    return status(provider)


def read_stdin() -> str:
    """Read a key from stdin: a pipe, or (without echo) a terminal."""
    if sys.stdin.isatty():
        import getpass
        return getpass.getpass("Anthropic API key: ")
    return sys.stdin.readline()


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="adhoc-key", description=__doc__)
    p.add_argument("action", choices=["set", "status", "clear"])
    p.add_argument("provider", nargs="?", default="anthropic", choices=PROVIDERS)
    a = p.parse_args(argv)
    if a.action == "set":
        result = set(a.provider, read_stdin())
    elif a.action == "clear":
        result = clear(a.provider)
    else:
        result = status(a.provider)
    print(json.dumps(result))


if __name__ == "__main__":
    main()