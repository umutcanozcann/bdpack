"""Interface language: English (the source text) or Turkish.

Every text a user sees is written in English in the code and passed through `_()`:

    _("Read disc")                                  → "Diski oku" in Turkish
    _("{n:,} sectors still needed").format(n=k)     → placeholders are named, so a
                                                       translation may reorder them
Module-level tables use `N_()` (marks the text, returns it unchanged) and are
translated where they are shown: `_(PAGES[i])`. A word with two meanings gets a
context: `pgettext("report", "Read")` → catalog key "report|Read".

The Turkish texts are JSON files bdpack/locale/tr/*.json (msgid → translation), one
per module, merged at the first use. A msgid without a translation is shown in
English. What is written onto a disc (restore kit, manifest.json) and file names /
JSON keys are never translated, so a disc reads the same in both languages.

Language: environment variable BDPACK_LANG (en | tr), else settings "language" (the
choice made in the program), else the installer's choice (language.txt next to
bdpack.exe), else the Windows display language (Turkish → tr, anything else → en). It is read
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


def installed_lang() -> str | None:
    """The language chosen in the installer (language.txt next to bdpack.exe)."""
    if not getattr(sys, "frozen", False):
        return None
    try:
        code = (Path(sys.executable).resolve().parent / "language.txt").read_text(
            encoding="utf-8").strip().lower()
    except OSError:
        return None
    return code if code in LANGS else None


def lang() -> str:
    global _lang
    if _lang is None:
        env = os.environ.get("BDPACK_LANG", "").strip().lower()
        if env in LANGS:
            _lang = env
        else:
            from . import settings
            stored = settings.get("language")
            _lang = (stored if stored in LANGS else installed_lang() or system_lang())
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


def tr_number(s: str) -> str:
    """12,345.67 → 12.345,67 (Turkish digit grouping and decimal comma)."""
    return s.replace(",", "\0").replace(".", ",").replace("\0", ".")


class _Formatter(__import__("string").Formatter):
    """str.format with Turkish number separators for int/float fields."""

    def format_field(self, value, format_spec):
        out = super().format_field(value, format_spec)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out = tr_number(out)
        return out


_FMT = _Formatter()


def num(x, spec: str = "") -> str:
    """A number in the interface language: num(12345, ",") → 12,345 / 12.345."""
    s = format(x, spec)
    return tr_number(s) if lang() == "tr" else s


def percent(value: float, digits: int = 1) -> str:
    """value already in percent: 42.3% in English, %42,3 in Turkish."""
    s = f"{value:.{digits}f}"
    return f"%{tr_number(s)}" if lang() == "tr" else f"{s}%"


class Text(str):
    """A translated text whose .format() writes numbers the Turkish way
    ("{n:,} sectors" → "4.000 sektör", "{p:.1f} %" → "0,5 %")."""

    def format(self, *args, **kw):  # noqa: A003
        return _FMT.vformat(str(self), args, kw)


def _(text: str) -> str:
    code = lang()
    if code == "en" or not text:
        return text
    return Text(catalog(code).get(text, text))


def N_(text: str) -> str:  # noqa: N802 (gettext convention)
    return text


def pgettext(context: str, text: str) -> str:
    """The same English word with different meanings: _("Read") is a page name, a
    report label "Okunan" is pgettext("report", "Read"). Catalog key: "context|text"."""
    code = lang()
    if code == "en" or not text:
        return text
    cat = catalog(code)
    return Text(cat.get(f"{context}|{text}") or cat.get(text, text))


def tr(text: str, **kw) -> str:
    """_() + str.format in one call: tr("{n} discs", n=3)."""
    return _(text).format(**kw) if kw else _(text)


def upper(text: str) -> str:
    """Capitals in the interface language: Turkish i → İ (str.upper() gives I)."""
    return text.replace("i", "İ").upper() if lang() == "tr" else text.upper()
