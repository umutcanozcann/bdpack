"""Per-user settings of the program (interface language, update check).

Stored as JSON in %APPDATA%\\bdpack\\settings.json — or in the file named by the
environment variable BDPACK_SETTINGS (tests, portable use). A missing or broken
file means defaults; settings never affect a job's results.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS = {
    "language": None,           # None: from the Windows display language
    "update_check": True,       # look for a newer release on GitHub at start
    "parity": True,             # disc plan: add the suggested number of parity discs
    "update_skip": "",          # a release tag the user chose to skip
}


def path() -> Path:
    p = os.environ.get("BDPACK_SETTINGS", "").strip()
    if p:
        return Path(p)
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "bdpack" / "settings.json"


def load() -> dict:
    data = dict(DEFAULTS)
    try:
        stored = json.loads(path().read_text(encoding="utf-8"))
        if isinstance(stored, dict):
            data.update({k: v for k, v in stored.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return data


def get(key: str):
    return load().get(key, DEFAULTS.get(key))


def set(key: str, value) -> None:  # noqa: A001 (module-level API: settings.set)
    data = load()
    data[key] = value
    p = path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass
