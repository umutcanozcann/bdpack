"""Turkish interface: every text passed to _() / N_() / tr() has a translation with the
same placeholders, the catalog has no stale entries, and the update check works."""
import ast
import json
import re
import string
from pathlib import Path

import pytest

os = __import__("os")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    from bdpack.gui import theme
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


ROOT = Path(__file__).resolve().parents[1] / "bdpack"
# written onto discs or command line only: never translated
SKIP = {"restorekit.py", "cli.py", "i18n.py"}


def msgids() -> dict[str, str]:
    """msgid → first 'file:line' that uses it."""
    found: dict[str, str] = {}
    for f in sorted(ROOT.rglob("*.py")):
        if f.name in SKIP:
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id in ("_", "N_", "tr") and node.args):
                a = node.args[0]
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    found.setdefault(a.value, f"{f.relative_to(ROOT)}:{node.lineno}")
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "pgettext" and len(node.args) >= 2
                    and all(isinstance(x, ast.Constant) for x in node.args[:2])):
                key = f"{node.args[0].value}|{node.args[1].value}"
                found.setdefault(key, f"{f.relative_to(ROOT)}:{node.lineno}")
    return found


def fields(s: str) -> set[str]:
    return {name for _t, name, _f, _c in string.Formatter().parse(s) if name is not None}


def test_every_text_has_a_turkish_translation_with_the_same_placeholders():
    from bdpack.i18n import catalog
    cat = catalog("tr")
    ids = msgids()
    assert len(ids) > 50
    missing = [f"{where}: {m!r}" for m, where in ids.items() if m not in cat]
    assert not missing, "no Turkish text for:\n" + "\n".join(missing[:40])
    bad = [f"{ids[m]}: {m!r} → {cat[m]!r}" for m in ids
           if m in cat and fields(m.split("|", 1)[-1] if "|" in m else m) != fields(cat[m])]
    assert not bad, "placeholders differ:\n" + "\n".join(bad[:40])


def test_catalog_has_no_stale_entries():
    from bdpack.i18n import catalog
    stale = sorted(set(catalog("tr")) - set(msgids()))
    assert not stale, "translations nobody uses:\n" + "\n".join(map(repr, stale[:40]))


def test_same_english_text_has_one_translation_across_catalogs():
    """Catalogs are merged; a msgid translated differently in two files would make one
    of the places wrong — such words need a context (pgettext)."""
    seen: dict[str, tuple[str, str]] = {}
    clash = []
    for f in sorted((ROOT / "locale" / "tr").glob("*.json")):
        for k, v in json.loads(f.read_text(encoding="utf-8")).items():
            if k in seen and seen[k][1] != v:
                clash.append(f"{k!r}: {seen[k][0]}={seen[k][1]!r} vs {f.name}={v!r}")
            seen.setdefault(k, (f.name, v))
    assert not clash, "\n".join(clash)


def test_catalog_files_are_valid_json_without_duplicate_keys():
    for f in sorted((ROOT / "locale" / "tr").glob("*.json")):
        pairs = json.loads(f.read_text(encoding="utf-8"), object_pairs_hook=list)
        keys = [k for k, _v in pairs]
        assert len(keys) == len(set(keys)), f.name


def test_translation_falls_back_to_english_and_switches(monkeypatch):
    from bdpack import i18n
    assert i18n.lang() == "en" and i18n._("Download") == "Download"
    monkeypatch.setattr(i18n, "_lang", "tr")
    assert i18n._("Download") == "İndir"
    assert i18n._("a text without translation") == "a text without translation"
    assert i18n.tr("You have the latest version ({version}).", version="0.4.0") == \
        "En son sürümü kullanıyorsunuz (0.4.0)."


def test_language_setting_is_stored(monkeypatch, tmp_path):
    from bdpack import i18n, settings
    monkeypatch.setenv("BDPACK_SETTINGS", str(tmp_path / "s.json"))
    monkeypatch.setattr(i18n, "_lang", None)
    monkeypatch.delenv("BDPACK_LANG", raising=False)
    i18n.set_lang("tr")
    assert settings.get("language") == "tr"
    monkeypatch.setattr(i18n, "_lang", None)
    assert i18n.lang() == "tr"
    monkeypatch.setattr(i18n, "_lang", "en")


# ------------------------------------------------------------------ update check
class _Resp:
    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


RELEASE = {"tag_name": "v9.1.0", "html_url": "https://github.com/umutcanozcann/bdpack/releases/tag/v9.1.0",
           "body": "notes", "assets": [
               {"name": "bdpack-9.1.0-setup.exe", "browser_download_url": "https://x/full.exe"},
               {"name": "bdpack-rescue-9.1.0-setup.exe", "browser_download_url": "https://x/rescue.exe"},
               {"name": "SHA256SUMS.txt", "browser_download_url": "https://x/sums"}]}


def test_update_check_reads_the_latest_release_and_picks_the_edition_installer():
    from bdpack import __version__, update
    seen = {}

    def opener(req, timeout):
        seen["url"], seen["ua"], seen["timeout"] = req.full_url, req.get_header("User-agent"), timeout
        return _Resp(RELEASE)
    info = update.latest(opener=opener)
    assert seen["url"] == "https://api.github.com/repos/umutcanozcann/bdpack/releases/latest"
    assert seen["ua"] == f"bdpack/{__version__}"           # nothing else about the user
    assert info["version"] == "9.1.0" and update.is_newer(info["tag"], __version__)
    assert update.installer_url(info, "full") == "https://x/full.exe"
    assert update.installer_url(info, "rescue") == "https://x/rescue.exe"


@pytest.mark.parametrize("tag, cur, newer", [("v0.4.0", "0.3.3", True), ("v0.3.3", "0.3.3", False),
                                             ("v0.3.10", "0.3.9", True), ("v0.3", "0.3.0", False),
                                             ("garbage", "0.3.3", False)])
def test_version_compare(tag, cur, newer):
    from bdpack import update
    assert update.is_newer(tag, cur) is newer


def test_newer_release_shows_the_bar_and_skip_is_remembered(app, monkeypatch, tmp_path):
    from bdpack import settings
    from bdpack.gui.main_window import MainWindow
    monkeypatch.setenv("BDPACK_SETTINGS", str(tmp_path / "s.json"))
    w = MainWindow()
    assert w.update_bar.isHidden()
    info = {"tag": "v9.1.0", "version": "9.1.0", "url": "u", "notes": "", "assets": {}}
    w._update_manual = False
    w._on_update_result(info)
    assert not w.update_bar.isHidden() and "9.1.0 is available" in w.lbl_update.text()
    w._skip_update()
    assert settings.get("update_skip") == "v9.1.0" and w.update_bar.isHidden()
    w._on_update_result(info)                      # skipped at start: stays hidden
    assert w.update_bar.isHidden()
    w.close()


def test_no_bare_english_ui_text_left_in_gui_calls():
    """setText / QLabel / QPushButton / QMessageBox … called with a plain English literal
    (not wrapped in _()) would stay English in the Turkish interface."""
    widgets = {"QLabel", "QPushButton", "QCheckBox", "QGroupBox", "QRadioButton", "QAction"}
    methods = {"setText", "setToolTip", "setPlaceholderText", "setWindowTitle", "setTitle",
               "setFormat", "addItem", "setStatusTip", "information", "warning", "critical",
               "question", "setHorizontalHeaderLabels", "getOpenFileName", "getOpenFileNames",
               "getExistingDirectory", "getSaveFileName"}
    bare = []
    for f in sorted((ROOT / "gui").glob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = (node.func.id if isinstance(node.func, ast.Name) else
                    node.func.attr if isinstance(node.func, ast.Attribute) else "")
            if name not in widgets | methods:
                continue
            for a in node.args:
                vals = [a] if isinstance(a, (ast.Constant, ast.JoinedStr)) else []
                if isinstance(a, (ast.List, ast.Tuple)):
                    vals = [e for e in a.elts if isinstance(e, (ast.Constant, ast.JoinedStr))]
                for v in vals:
                    text = (v.value if isinstance(v, ast.Constant) else
                            "".join(x.value for x in v.values if isinstance(x, ast.Constant)))
                    if isinstance(text, str) and re.search(r"[A-Za-z]{3,}", text) and \
                            not re.fullmatch(r"[A-Za-z0-9_.\-/\\ :*();]+\.(exe|iso|zip|json|txt|png)\)?|\*\.\w+.*", text):
                        bare.append(f"{f.name}:{node.lineno}: {text[:60]!r}")
    assert not bare, "untranslated UI text:\n" + "\n".join(bare[:60])


def test_turkish_capitals(monkeypatch):
    from bdpack import i18n
    monkeypatch.setattr(i18n, "lang", lambda: "tr")
    assert i18n.upper("birini seçin") == "BİRİNİ SEÇİN"
    monkeypatch.setattr(i18n, "lang", lambda: "en")
    assert i18n.upper("disc drive") == "DISC DRIVE"
