"""Interface language: English (the source text) or Turkish.

Every text a user sees is written in English in the code and passed through `_()`:

    _("Read disc")                                  → "Diski oku" in Turkish
    _("{n:,} sectors still needed").format(n=k)     → placeholders are named, so a
                                                       translation may reorder them
Module-level tables use `N_()` (marks the text, returns it unchanged) and are
translated where they are shown: `_(PAGES[i])`.

The Turkish texts are JSON files bdpack/locale/tr/*.json (msgid → translation), one
per module, merged at the first use. A msgid without a translation is shown in
English. What is written onto a disc (restore kit, manifest.json) and file names /
JSON keys are never translated, so a disc reads the same in both languages.

Language: environment variable BDPACK_LANG (en | tr), else settings "language",
else the Windows display language (Turkish → tr, anything else → en). It is read
once per process; a change in the settings applies at the next start.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

LANGS = {"en": "English", "tr": "Türkçe"}
_lang: str | None = None
_cat: dict[str, dict[str, str]] = {}


def locale_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "bdpack" / "locale"   # noqa: SLF001
    return Path(__file__).resolve().with_name("locale")


def system_lang() -> str:
    """Turkish if the Windows display language is Turkish (LANG_TURKISH = 0x1F)."""
    try:
        import ctypes
        if (ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF) == 0x1F:
            return "tr"
        return "en"
    except Exception:  # noqa: BLE001 (not Windows)
        import locale
        loc = (locale.getlocale()[0] or "").lower()
        return "tr" if loc.startswith(("tr", "turkish")) else "en"


def lang() -> str:
    global _lang
    if _lang is None:
        env = os.environ.get("BDPACK_LANG", "").strip().lower()
        if env in LANGS:
            _lang = env
        else:
            from . import settings
            stored = settings.get("language")
            _lang = stored if stored in LANGS else system_lang()
    return _lang


def set_lang(code: str, save: bool = True) -> None:
    """Choose the language. `save` stores it for the next start; the running process
    switches too (texts already on screen keep their language until rebuilt)."""
    global _lang
    if code not in LANGS:
        raise ValueError(code)
    if save:
        from . import settings
        settings.set("language", code)
    _lang = code


def catalog(code: str = "tr") -> dict[str, str]:
    if code not in _cat:
        merged: dict[str, str] = {}
        d = locale_dir() / code
        for f in sorted(d.glob("*.json")) if d.is_dir() else []:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            merged.update({k: v for k, v in data.items() if isinstance(v, str) and v})
        _cat[code] = merged
    return _cat[code]


def _(text: str) -> str:
    code = lang()
    if code == "en" or not text:
        return text
    return catalog(code).get(text, text)


def N_(text: str) -> str:  # noqa: N802 (gettext convention)
    return text


def tr(text: str, **kw) -> str:
    """_() + str.format in one call: tr("{n} discs", n=3)."""
    return _(text).format(**kw) if kw else _(text)
