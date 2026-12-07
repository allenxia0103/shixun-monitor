from __future__ import annotations

import os
from pathlib import Path


def load_env(path: str | Path | None = None, override: bool = False) -> bool:
    """Load simple KEY=VALUE pairs from .env into os.environ."""
    env_path = Path(path) if path else Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return False

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        if not override and key in os.environ:
            continue
        os.environ[key] = value.strip().strip("'").strip('"')

    return True
