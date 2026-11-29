"""Minimal .env loader with no external dependency.

Existing environment variables always win (``setdefault`` semantics), so
deployments that already export configuration are unaffected. Values are
never logged; the file is optional and silently skipped when absent.
"""
import os
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def load_env(path: Path | str | None = None) -> int:
    """Parse KEY=VALUE lines into os.environ; returns the number loaded."""
    if path is None:
        path = Path(os.environ.get("ENV_FILE", ".env"))
    path = Path(path).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    if not path.is_file():
        return 0
    loaded = 0
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            continue
        key = key.strip()
        value = value.strip()
        if not _KEY.fullmatch(key) or not value:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key in os.environ:
            continue
        os.environ[key] = value
        loaded += 1
    return loaded
