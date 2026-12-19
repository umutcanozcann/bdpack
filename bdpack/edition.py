"""Which edition of the program runs: the same code, only the visible menu differs.

full    "bdpack"         — every page: new job, compression, disc plan, image build,
                           verification, restore, read
rescue  "bdpack Rescue"  — only Restore and Read (reading damaged discs, dvdisaster
                           repair, restoring files, imaging any data disc)

The edition comes from the environment variable BDPACK_EDITION, else from a file
`edition.txt` next to bdpack.exe (installed build) or next to the bdpack package
(source tree), else "full".
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .i18n import N_, _

# subtitle / title are English msgids, translated by info(); names are never translated
EDITIONS = {
    "full": {"name": "bdpack", "subtitle": N_("FORENSIC EVIDENCE ARCHIVING"),
             "title": N_("bdpack — forensic evidence archiving"), "pages": None},
    "rescue": {"name": "bdpack Rescue", "subtitle": N_("DISC RESTORE AND READ"),
               "title": N_("bdpack Rescue — disc restore and read"), "pages": (5, 6)},
}


def edition() -> str:
    e = os.environ.get("BDPACK_EDITION", "").strip().lower()
    if e in EDITIONS:
        return e
    here = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[1])
    f = here / "edition.txt"
    try:
        e = f.read_text(encoding="utf-8").strip().lower()
    except OSError:
        e = ""
    return e if e in EDITIONS else "full"


def info() -> dict:
    """The running edition, subtitle and title in the interface language."""
    d = dict(EDITIONS[edition()])
    d["subtitle"], d["title"] = _(d["subtitle"]), _(d["title"])
    return d
