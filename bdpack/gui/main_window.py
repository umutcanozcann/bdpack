"""bdpack GUI — main window.

Flow (the decision is made AFTER compression, from the real size):
  1 New job        → case, sources, output folder, medium
  2 Compression    → read 1 SHA-1 (uncached) → ZIP + read 2 → comparison of the
                      two reads → round trip; if the reads differ the job stops
  3 Disc plan      → options from the real compressed size (fewest discs, +1, +2);
                      per-disc data / ECC view; THE USER DECIDES
  4 Image build    → per-disc ISO + RS03 ECC + restore kit with the chosen plan
  5 Verification   → image SHA-1s, dvdisaster -t, production record
  6 Restore        → repairing a damaged image with dvdisaster
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QPushButton, QSpinBox, QStackedWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..budget import disc_budget
from ..capacity import MEDIA
from ..engine import Source
from ..i18n import LANGS, N_, _, lang, num, percent, pgettext, set_lang, upper
from ..mmc import reason_text
from ..tools import resolve
from . import theme
from .widgets import (
    DiscPlanChart, Legend, ProgressPanel, RecoveryChart, ScaledImage, card, fmt_bytes,
    fmt_duration, hint, mono, stat, table,
)

from ..tools import hash_name, hash_key

PAGES = [N_("New job"), N_("Compression"), N_("Disc plan"), N_("Image build"),
         N_("Verification"), N_("Restore"), N_("Read")]
PAGE_DESC = [
    N_("Case details, source images, output folder and medium"),
    N_("Parallel ZIP (Deflate) — each source is read twice and verified with SHA-1"),
    N_("Disc count decision from the real compressed size — data and ECC per disc"),
    N_("Per-disc ISO + RS03 ECC + restore kit using the chosen plan"),
    N_("Verification of the built images and the production record"),
    N_("Read a disc adaptively, repair it with dvdisaster and restore the files"),
    N_("Image any BD / DVD / CD data disc with the same adaptive reader — no dvdisaster needed"),
]
P_NEW, P_ZIP, P_PLAN, P_BUILD, P_VERIFY, P_RESTORE, P_READ = range(7)
MIN_PCT = 10            # no plan goes below this redundancy (24 roots)


def pct(x: float, digits: int = 1) -> str:
    """Percentage format: 42.3% (Turkish: %42,3); x is a fraction."""
    return percent(x * 100, digits)


def _n_discs(n: int) -> str:
    """'1 disc' / '3 discs'."""
    return _("{n} disc").format(n=n) if n == 1 else _("{n} discs").format(n=n)


@dataclass
class Session:
    sources: list[Source] = field(default_factory=list)
    record: dict | None = None          # compression record (real sizes)
    options: list[dict] = field(default_factory=list)
    chosen: int = 0                    # selected plan (index into options)
    results: list[dict] = field(default_factory=list)


def folder_files(folder: str) -> tuple[list[str], list[str]]:
    """All files under `folder` (subfolders included, sorted) and the read errors."""
    errors: list[str] = []
    files: list[str] = []
    for root, dirs, names in os.walk(folder, onerror=lambda e: errors.append(str(e))):
        dirs.sort()
        files += [os.path.normpath(os.path.join(root, n)) for n in sorted(names)]
    return files, errors


def name_clashes(paths: list[str]) -> list[list[str]]:
    """Groups of paths that share a file name (case-insensitive, as on Windows)."""
    by_name: dict[str, list[str]] = {}
    for f in paths:
        by_name.setdefault(os.path.basename(f).lower(), []).append(f)
    return [v for v in by_name.values() if len(v) > 1]


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        from ..edition import edition, info
        self.edition, self.edition_info = edition(), info()
        self.setWindowTitle(_(self.edition_info["title"]))
        self.resize(1280, 860)
        self.session = Session()
        self.worker_zip = None
        self.worker_discs = None

        root = QWidget()
        root.setObjectName("root")
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addWidget(self._build_side())

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        rl.addWidget(self._build_top())
        rl.addWidget(self._build_update_bar())
        self.stack = QStackedWidget()
        for build in (self._build_new, self._build_zip, self._build_plan,
                      self._build_build, self._build_verify, self._build_restore,
                      self._build_read):
            self.stack.addWidget(build())
        rl.addWidget(self.stack, 1)
        h.addWidget(right, 1)
        self.setCentralWidget(root)
        self._apply_edition()
        self.worker_update = None
        self._tray = None
        self._update_info = None
        if not os.environ.get("BDPACK_NO_UPDATE_CHECK"):
            from .. import settings
            if settings.get("update_check"):
                QTimer.singleShot(2500, lambda: self._check_updates(manual=False))

    def _apply_edition(self) -> None:
        """Rescue edition: only the menu changes — every page is still built, the other
        entries are just hidden (and renumbered), the job chips at the top too."""
        pages = self.edition_info["pages"]
        if pages is None:
            self.nav.setCurrentRow(0)
            return
        n = 0
        for i in range(self.nav.count()):
            it = self.nav.item(i)
            it.setHidden(i not in pages)
            if i in pages:
                n += 1
                it.setText(f"{n}   {_(PAGES[i])}")
        for chip in getattr(self, "chips", {}).values():
            chip.setVisible(False)
        self.nav.setCurrentRow(pages[0])

    # ================================================================ skeleton
    def _build_side(self) -> QWidget:
        side = QWidget()
        side.setObjectName("side")
        side.setFixedWidth(224)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(14, 18, 14, 14)
        sl.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(10)
        logo = QLabel()
        png = Path(__file__).resolve().parents[2] / "assets" / "bdpack-64.png"
        if png.exists():
            from PySide6.QtGui import QPixmap
            logo.setPixmap(QPixmap(str(png)).scaled(38, 38, Qt.KeepAspectRatio,
                                                    Qt.SmoothTransformation))
        logo.setFixedSize(40, 40)
        head.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        brand = QLabel(self.edition_info["name"])
        brand.setObjectName("brand")
        sub = QLabel(_(self.edition_info["subtitle"]))
        sub.setObjectName("brandSub")
        sub.setWordWrap(True)          # the English subtitle is wider than the sidebar
        names.addWidget(brand)
        names.addWidget(sub)
        head.addLayout(names, 1)
        sl.addLayout(head)
        sl.addSpacing(14)
        sep = QFrame()
        sep.setObjectName("sideSep")
        sl.addWidget(sep)
        sl.addSpacing(8)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        for i, name in enumerate(PAGES):
            it = QListWidgetItem(f"{i + 1}   {_(name)}")
            it.setSizeHint(QSize(0, 38))
            self.nav.addItem(it)
        self.nav.currentRowChanged.connect(self._switch)
        sl.addWidget(self.nav, 1)
        sep2 = QFrame()
        sep2.setObjectName("sideSep")
        sl.addWidget(sep2)
        from .. import __version__
        # tool versions are not fixed text: they are read from the resolved exes
        self.side_foot = QLabel(f"{self.edition_info['name']} {__version__}\n"
                                + _("reading tool versions…"))
        self.side_foot.setObjectName("sideFoot")
        self.side_foot.setWordWrap(True)
        sl.addWidget(self.side_foot)
        # language and updates
        from .. import settings
        foot = QHBoxLayout()
        foot.setSpacing(6)
        self.cmb_lang = QComboBox()
        self.cmb_lang.setObjectName("sideCombo")
        for code, name in LANGS.items():
            self.cmb_lang.addItem(name, code)
        self.cmb_lang.setCurrentIndex(list(LANGS).index(lang()))
        self.cmb_lang.setToolTip(_("Interface language"))
        self.cmb_lang.currentIndexChanged.connect(self._language_changed)
        foot.addWidget(self.cmb_lang, 1)
        self.btn_update = QPushButton(_("Updates"))
        self.btn_update.setObjectName("sideButton")
        self.btn_update.setToolTip(_("Look for a newer bdpack release on GitHub"))
        self.btn_update.clicked.connect(lambda: self._check_updates(manual=True))
        foot.addWidget(self.btn_update)
        sl.addLayout(foot)
        from PySide6.QtWidgets import QCheckBox
        self.chk_update_auto = QCheckBox(_("Check for updates at start"))
        self.chk_update_auto.setObjectName("sideCheck")
        self.chk_update_auto.setChecked(bool(settings.get("update_check")))
        self.chk_update_auto.toggled.connect(lambda on: settings.set("update_check", bool(on)))
        sl.addWidget(self.chk_update_auto)
        QTimer.singleShot(400, self._load_tool_versions)
        return side

    # ================================================================ updates
    def _build_update_bar(self) -> QWidget:
        """Shown when GitHub has a newer release: version, what's new, download."""
        bar = QFrame()
        bar.setObjectName("updateBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(24, 8, 16, 8)
        h.setSpacing(10)
        self.lbl_update = QLabel("")
        self.lbl_update.setObjectName("updateText")
        self.lbl_update.setWordWrap(True)
        h.addWidget(self.lbl_update, 1)
        self.btn_update_notes = QPushButton(_("What's new"))
        self.btn_update_dl = QPushButton(_("Download"))
        self.btn_update_dl.setObjectName("primary")
        self.btn_update_skip = QPushButton(_("Skip this version"))
        self.btn_update_close = QPushButton("×")
        self.btn_update_close.setFixedWidth(36)
        self.btn_update_close.setStyleSheet("font-size: 18px; padding: 0px;")
        self.btn_update_close.setToolTip(_("Remind me at the next start"))
        for b in (self.btn_update_notes, self.btn_update_dl, self.btn_update_skip,
                  self.btn_update_close):
            h.addWidget(b)
        self.btn_update_notes.clicked.connect(lambda: self._open_url(
            (self._update_info or {}).get("url", "")))
        self.btn_update_dl.clicked.connect(self._download_update)
        self.btn_update_skip.clicked.connect(self._skip_update)
        self.btn_update_close.clicked.connect(lambda: bar.setVisible(False))
        bar.setVisible(False)
        self.update_bar = bar
        return bar

    def _check_updates(self, manual: bool) -> None:
        if self.worker_update is not None and self.worker_update.isRunning():
            return
        from .workers import UpdateWorker
        self._update_manual = manual
        if manual:
            self.btn_update.setEnabled(False)
            self.btn_update.setText(_("Checking…"))
        w = UpdateWorker()
        w.result.connect(self._on_update_result)
        w.failed.connect(self._on_update_failed)
        w.finished.connect(lambda: (self.btn_update.setEnabled(True),
                                    self.btn_update.setText(_("Updates"))))
        self.worker_update = w
        w.start()

    def _on_update_result(self, info) -> None:
        from .. import __version__, settings
        manual = getattr(self, "_update_manual", False)
        if info is None:
            if manual:
                QMessageBox.information(self, _("Updates"), _(
                    "You have the latest version ({version}).").format(version=__version__))
            return
        if not manual and settings.get("update_skip") == info["tag"]:
            return
        self._update_info = info
        name = self.edition_info["name"]
        self.lbl_update.setText(_(
            "{name} {new} is available — you have {old}.").format(
            name=name, new=info["version"], old=__version__))
        self.update_bar.setVisible(True)
        self._notify_update(info)

    def _on_update_failed(self, msg: str) -> None:
        if getattr(self, "_update_manual", False):
            QMessageBox.warning(self, _("Updates"), _(
                "GitHub could not be reached, so it is not known whether a newer version "
                "exists.\n\n{error}").format(error=msg))

    def _notify_update(self, info: dict) -> None:
        """Windows notification (system tray balloon); a click opens the download."""
        from PySide6.QtWidgets import QSystemTrayIcon
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        if self._tray is None:
            self._tray = QSystemTrayIcon(self.windowIcon(), self)
            self._tray.setToolTip(self.edition_info["name"])
            self._tray.messageClicked.connect(self._download_update)
            self._tray.activated.connect(lambda *_a: (self.showNormal(), self.raise_(),
                                                      self.activateWindow()))
        self._tray.show()
        self._tray.showMessage(
            _("{name} {new} is available").format(name=self.edition_info["name"],
                                                   new=info["version"]),
            _("Click to download the installer. You have {old}.").format(
                old=__import__("bdpack").__version__),
            self.windowIcon(), 15000)

    def _download_update(self) -> None:
        from .. import update
        if self._update_info:
            self._open_url(update.installer_url(self._update_info, self.edition))

    def _skip_update(self) -> None:
        from .. import settings
        if self._update_info:
            settings.set("update_skip", self._update_info["tag"])
        self.update_bar.setVisible(False)

    @staticmethod
    def _open_url(url: str) -> None:
        if url:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl(url))

    # ================================================================ language
    def _language_changed(self, idx: int) -> None:
        code = self.cmb_lang.itemData(idx)
        if not code or code == lang():
            return
        set_lang(code, save=True)
        from ..i18n import catalog
        # the question in the NEW language
        msg_en = N_("The interface language changes when bdpack starts again.\n"
                    "Restart now?")
        msg = catalog("tr").get(msg_en, msg_en) if code == "tr" else msg_en
        busy = self._busy()
        if busy:
            note_en = N_("The interface language changes at the next start of bdpack.")
            QMessageBox.information(self, LANGS[code],
                                    catalog("tr").get(note_en, note_en) if code == "tr"
                                    else note_en)
            return
        if QMessageBox.question(self, LANGS[code], msg) == QMessageBox.Yes:
            self._restart()

    def _restart(self) -> None:
        import sys

        from PySide6.QtCore import QProcess
        if getattr(sys, "frozen", False):
            prog, args, cwd = sys.executable, sys.argv[1:], str(Path(sys.executable).parent)
        else:
            prog, args = sys.executable, ["-m", "bdpack.gui", *sys.argv[1:]]
            cwd = str(Path(__file__).resolve().parents[2])
        if QProcess.startDetached(prog, args, cwd)[0]:
            self.close()

    def _build_top(self) -> QWidget:
        top = QWidget()
        top.setObjectName("top")
        th = QHBoxLayout(top)
        th.setContentsMargins(24, 12, 24, 12)
        tcol = QVBoxLayout()
        tcol.setSpacing(1)
        self.title = QLabel(_(PAGES[0]))
        self.title.setObjectName("pageTitle")
        self.subtitle = QLabel(_(PAGE_DESC[0]))
        self.subtitle.setObjectName("pageSub")
        tcol.addWidget(self.title)
        tcol.addWidget(self.subtitle)
        th.addLayout(tcol)
        th.addStretch(1)
        self.chips: dict[str, QLabel] = {}
        for key, text in (("case", _("Case —")), ("zip", _("no compression")),
                          ("plan", _("no plan selected"))):
            chip = QLabel(text)
            chip.setObjectName("chipAccent" if key == "case" else "chip")
            chip.setFixedHeight(26)
            self.chips[key] = chip
            th.addWidget(chip)
        return top

    def _switch(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        self.title.setText(_(PAGES[idx]))
        self.subtitle.setText(_(PAGE_DESC[idx]))

    def _load_tool_versions(self) -> None:
        from .. import __version__
        from ..tools import tool_info
        lines = [f"{self.edition_info['name']} {__version__}"]
        for k in ("dvdisaster", "7z", "xorriso"):
            info = tool_info(k)
            v = info.get("version", "-")
            short = {"dvdisaster": v.split(" build")[0],
                     "7z": v.split(":")[0].replace("7-Zip (a)", "7-Zip").strip(),
                     "xorriso": v.split(":")[0].replace("GNU ", "").strip()}[k]
            found = info.get("path", "-") != "-" and "error" not in info
            lines.append(short if found else _("{tool}: not found").format(tool=k))
        self.side_foot.setText("\n".join(lines))

    @staticmethod
    def _row(label: str, w: QWidget, extra: QWidget | None = None) -> QHBoxLayout:
        r = QHBoxLayout()
        lab = QLabel(label)
        lab.setObjectName("rowLabel")
        lab.setFixedWidth(120)
        r.addWidget(lab)
        r.addWidget(w, 1)
        if extra is not None:
            r.addWidget(extra)
        return r

    # ================================================================ 1) new job
    def _build_new(self) -> QWidget:
        page = QWidget()
        grid = QGridLayout(page)
        grid.setContentsMargins(24, 18, 24, 24)
        grid.setSpacing(14)

        c1, l1 = card(_("Case and operator"))
        self.in_case = QLineEdit()
        self.in_case.setPlaceholderText(_("e.g. 2026/1234"))
        self.in_case.textChanged.connect(self._refresh_chips)
        self.in_operator = QLineEdit()
        self.in_operator.setPlaceholderText(_("Full name · Registration no."))
        self.in_out = QLineEdit()
        self.in_out.setPlaceholderText(_("e.g. E:\\Evidence\\_BDPack\\2026-1234"))
        b = QPushButton(_("Browse…"))
        b.clicked.connect(self._pick_out_dir)
        l1.addLayout(self._row(_("Case no."), self.in_case))
        l1.addLayout(self._row(_("Operator"), self.in_operator))
        l1.addLayout(self._row(_("Output folder"), self.in_out, b))

        c2, l2 = card(_("Source images"))
        self.tbl_sources = table([_("File"), _("Size"), _("Location")], [], numeric={1})
        l2.addWidget(self.tbl_sources)
        rowb = QHBoxLayout()
        for text, fn in ((_("Add files…"), self._add_files), (_("Add folder…"), self._add_dir),
                         (_("Clear"), self._clear_form)):
            btn = QPushButton(text)
            btn.clicked.connect(fn)
            rowb.addWidget(btn)
        rowb.addStretch(1)
        self.lbl_src_total = QLabel(_("No sources"))
        self.lbl_src_total.setObjectName("statValue")
        rowb.addWidget(self.lbl_src_total)
        l2.addLayout(rowb)

        c3, l3 = card(_("Settings"))
        self.cmb_medium = QComboBox()
        self.cmb_medium.addItems([_("BD-R 25 GB — with DM (11,826,176 sectors)"),
                                  _("BD-R 25 GB — without DM (12,219,392 sectors)"),
                                  _("DVD±R 4.7 GB — single layer (2,295,104 sectors)"),
                                  _("DVD±R DL 8.5 GB — dual layer (4,171,712 sectors)"),
                                  _("CD — test (359,424 sectors)")])
        self.cmb_medium.currentIndexChanged.connect(self._refresh_new)
        self.cmb_medium.currentIndexChanged.connect(self._refresh_options)
        self.spn_workers = QSpinBox()
        self.spn_workers.setRange(1, 64)
        self.spn_workers.setValue(max(4, (os.cpu_count() or 8) - 2))
        # Measured (256 MiB sample): mx9 is only 0.44% smaller than mx5 and ~7x slower.
        # Both are Deflate: Windows Explorer and the kit on the disc can open them.
        self.cmb_zip = QComboBox()
        self.cmb_zip.addItems([_("ZIP · Deflate mx5 — fast (default)"),
                               _("ZIP · Deflate mx9 — smallest (~0.4% smaller, ~7x slower)")])
        zip_lbl = self.cmb_zip
        l3.addLayout(self._row(_("Medium"), self.cmb_medium))
        l3.addLayout(self._row(_("Compression"), zip_lbl))
        l3.addLayout(self._row(_("Parallel workers"), self.spn_workers))

        c4, l4 = card(_("What will happen?"))
        w, self.v_source = stat(_("Source total"), "—")
        l4.addWidget(w)
        w, self.v_budget = stat(_("Max data per disc ({pct}% ECC)").format(pct=MIN_PCT), "—")
        l4.addWidget(w)
        w, self.v_upper = stat(_("Without compression"), "—")
        l4.addWidget(w)
        info = hint(_("The disc count and ECC share are set AFTER compression, from the "
                      "real size; you make the decision on the Disc plan page."))
        info.setObjectName("infoBox")
        l4.addWidget(info)
        self.btn_compress = QPushButton(_("Start compression"))
        self.btn_compress.setObjectName("primary")
        self.btn_compress.clicked.connect(self._start_compress)
        l4.addWidget(self.btn_compress)
        self.btn_resume = QPushButton(_("Open previous compression…"))
        self.btn_resume.clicked.connect(self._open_previous)
        l4.addWidget(self.btn_resume)

        grid.addWidget(c1, 0, 0)
        grid.addWidget(c4, 0, 1, 2, 1)
        grid.addWidget(c2, 1, 0)
        grid.addWidget(c3, 2, 0, 1, 2)
        grid.setColumnStretch(0, 3)
        grid.setColumnStretch(1, 2)
        grid.setRowStretch(3, 1)
        self._fill_sources()
        self._refresh_new()
        return page

    def _zip_method(self) -> str:
        return {0: "deflate_fast", 1: "deflate"}.get(self.cmb_zip.currentIndex(),
                                                     "deflate_fast")

    def _selected_medium(self) -> int:
        return {0: MEDIA["BD"], 1: MEDIA["BD_NODM"], 2: MEDIA["DVD"], 3: MEDIA["DVD9"],
                4: MEDIA["CD"]}.get(
            self.cmb_medium.currentIndex(), MEDIA["BD"])

    def _refresh_new(self) -> None:
        b = disc_budget(self._selected_medium(), MIN_PCT)
        src = sum(s.bytes for s in self.session.sources)
        self.v_source.setText(fmt_bytes(src) if src else "—")
        self.v_budget.setText(fmt_bytes(b.data_bytes))
        self.v_upper.setText(_("at most {discs}").format(discs=_n_discs(-(-src // b.data_bytes)))
                             if src else "—")

    def _refresh_chips(self) -> None:
        case = self.in_case.text().strip() if hasattr(self, "in_case") else ""
        self.chips["case"].setText(_("Case {case}").format(case=case) if case else _("Case —"))
        k = self.session.record
        self.chips["zip"].setText(
            f"ZIP {fmt_bytes(k['zip_total_bytes'])}" if k else _("no compression"))
        o = self._chosen_option()
        self.chips["plan"].setText(f"{_n_discs(o['discs'])} · roots ≥ {o['roots']}"
                                   if o else _("no plan selected"))

    def _fill_sources(self) -> None:
        rows = [[os.path.basename(s.path), fmt_bytes(s.bytes), os.path.dirname(s.path)]
                for s in self.session.sources]
        t = self.tbl_sources
        t.setRowCount(len(rows))
        for r, vals in enumerate(rows):
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 1:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(r, c, it)
        t.setFixedHeight(46 + 34 * max(1, len(rows)))
        total = sum(s.bytes for s in self.session.sources)
        self.lbl_src_total.setText(
            (_("{n} file · {size}") if len(rows) == 1 else _("{n} files · {size}")).format(
                n=len(rows), size=fmt_bytes(total))
            if rows else _("No sources"))
        self._refresh_new()

    def _add_paths(self, paths: list[str]) -> int:
        """Adds files as sources; returns how many were added.

        The restore kit restores every source by its file name into one target
        folder, so two sources with the same name (case-insensitive) would collide.
        Such a batch is refused as a whole and the clashing paths are shown.
        """
        have = {os.path.normcase(s.path) for s in self.session.sources}
        new = []
        for f in paths:
            f = os.path.normpath(f)
            if os.path.isfile(f) and os.path.normcase(f) not in have:
                have.add(os.path.normcase(f))
                new.append(f)
        clash = name_clashes([s.path for s in self.session.sources] + new)
        if clash:
            shown = [os.path.basename(v[0]) + ":\n" + "\n".join("    " + x for x in v)
                     for v in clash[:8]]
            more = (_("\n… and {n} more names").format(n=len(clash) - 8)
                    if len(clash) > 8 else "")
            QMessageBox.warning(
                self, _("Files with the same name"),
                _("Nothing was added. The restore kit puts every source file into one "
                  "folder by its name, so these files would overwrite each other:\n\n")
                + "\n".join(shown) + more
                + _("\n\nRename them, or add the folders as separate jobs."))
            return 0
        for f in new:
            self.session.sources.append(Source(f, os.path.getsize(f)))
        self._fill_sources()
        return len(new)

    def _add_files(self) -> None:
        files, _unused = QFileDialog.getOpenFileNames(self, _("Select source images"))
        self._add_paths(files)

    def _add_dir(self) -> None:
        """Adds every file in the folder, subfolders included."""
        d = QFileDialog.getExistingDirectory(self, _("Select source folder"))
        if not d:
            return
        files, errors = folder_files(d)
        if errors:
            QMessageBox.warning(self, _("Folder could not be read completely"),
                                _("Some subfolders could not be read and were skipped:\n\n")
                                + "\n".join(errors[:10]))
        if not files:
            QMessageBox.information(self, _("No files found"), _(
                "No files were found in\n{folder}\n(subfolders included).").format(
                folder=os.path.normpath(d)))
            return
        known = {os.path.normcase(s.path) for s in self.session.sources}
        if all(os.path.normcase(f) in known for f in files):
            QMessageBox.information(self, _("Already added"),
                                    _("Every file in this folder is already in the list."))
            return
        self._add_paths(files)

    def _clear_form(self) -> None:
        if self._busy():
            return
        self.session = Session()
        for w in (self.in_case, self.in_operator, self.in_out):
            w.clear()
        self._fill_sources()
        self._set_record(None)

    def _pick_out_dir(self) -> None:
        cur = self.in_out.text().strip()
        d = QFileDialog.getExistingDirectory(
            self, _("Select output folder"), cur if cur and Path(cur).is_dir() else str(Path.home()))
        if d:
            self.in_out.setText(d)

    def _workdir(self) -> Path | None:
        t = self.in_out.text().strip()
        return Path(t) / "work" if t else None

    def _ask_out_dir(self) -> bool:
        """Uses the folder typed in the field; if it does not exist, creates it WITHOUT
        asking. The dialog opens only if the field is empty or the folder cannot be
        created."""
        cur = self.in_out.text().strip()
        if cur:
            try:
                Path(cur).mkdir(parents=True, exist_ok=True)
                return True
            except OSError as exc:
                QMessageBox.warning(self, _("Output folder"), _(
                    "Could not create the folder:\n{folder}\n\n{error}").format(folder=cur, error=exc))
        start = Path(cur) if cur else Path.home()
        while not start.is_dir() and start.parent != start:
            start = start.parent                        # nearest existing parent folder
        dlg = QFileDialog(self, _("Select the output folder"),
                          str(start if start.is_dir() else Path.home()))
        dlg.setFileMode(QFileDialog.Directory)
        dlg.setOption(QFileDialog.ShowDirsOnly, True)
        dlg.setOption(QFileDialog.DontUseNativeDialog, True)
        if dlg.exec() and dlg.selectedFiles():
            self.in_out.setText(dlg.selectedFiles()[0])
            return True
        return False

    # ============================================================ 2) compression
    def _build_zip(self) -> QWidget:
        self.pz = ProgressPanel(
            [("hash", _("Read 1 · SHA-1 (uncached)")),
             ("zip", _("ZIP · Deflate (parallel) · read 2")),
             ("check", _("Comparison of the two reads + round trip"))],
            _("Each source is first read without cache and its SHA-1 is taken, then it is "
              "read again while being compressed; if the two reads differ in any part the "
              "job stops and no faulty data is packed. Every ZIP is opened and its content "
              "compared with the source. The disc decision is made after this step, from "
              "the real compressed size."),
            workers=True)
        self.pz.btn_start.setText(_("Start compression"))
        self.pz.btn_start.clicked.connect(self._start_compress)
        self.pz.btn_stop.clicked.connect(self._stop)
        self.pz.btn_open.clicked.connect(self._open_out_dir)
        return self._scroll(self.pz)

    @staticmethod
    def _scroll(w: QWidget) -> QWidget:
        """Long page (e.g. 22 worker rows) must not be squeezed on a small screen: scrollable."""
        from PySide6.QtWidgets import QScrollArea
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setWidget(w)
        return sa

    def _start_compress(self) -> None:
        if self._busy():
            return
        if not self.session.sources:
            QMessageBox.information(self, _("Compression"), _("Add source files first."))
            return
        if not self._ask_out_dir():
            return
        work = self._workdir()
        from ..pipeline import RECORD_NAME, record_matches_sources, load_record
        if work.exists() and any(work.iterdir()):
            try:
                k = load_record(work)
                same = record_matches_sources(k, [s.path for s in self.session.sources])
            except Exception:  # noqa: BLE001
                k, same = None, False
            if k and same and QMessageBox.question(
                    self, _("Previous compression found"), _(
                        "This folder already contains a compression of the same sources "
                        "({size}).\nGo to the disc plan without compressing again?").format(
                        size=fmt_bytes(k['zip_total_bytes']))) == QMessageBox.Yes:
                self._set_record(k)
                self.nav.setCurrentRow(P_PLAN)
                return
            if QMessageBox.question(
                    self, _("Folder not empty"),
                    _("The output folder contains a previous or unfinished job.\n"
                      "Delete it and compress from scratch?")) != QMessageBox.Yes:
                return
            import shutil
            shutil.rmtree(work, ignore_errors=True)
        # Warn if source and output are on the same drive: when 22 workers read from and
        # write to the same disk (especially USB SSD/HDD) the disk is saturated
        # (28.11.2026, measured on G:: read latency 116 ms, queue 33, CPU ~4%).
        out_drive = os.path.splitdrive(os.path.abspath(self.in_out.text()))[0].upper()
        same = sorted({os.path.splitdrive(os.path.abspath(s.path))[0].upper()
                       for s in self.session.sources} & {out_drive})
        if same and QMessageBox.question(
                self, _("Same drive"), _(
                    "Source and output are on the same drive ({drive}). Parallel reading and "
                    "writing saturates the disk and the job becomes very slow.\nStart anyway? "
                    "(Recommended: choose an output folder on another drive.)").format(
                    drive=same[0])) != QMessageBox.Yes:
            return
        free = __import__("shutil").disk_usage(str(Path(self.in_out.text()))).free
        need = sum(s.bytes for s in self.session.sources)
        medium = self._selected_medium()
        images = -(-need // disc_budget(medium, MIN_PCT).data_bytes) * medium * 2048
        if free < need + images and QMessageBox.question(
                self, _("Free space"), _(
                    "In the worst case the compressed files need {zip} and the disc images "
                    "{images}, together {need}; {free} is free. Start anyway?").format(
                    zip=fmt_bytes(need), images=fmt_bytes(images),
                    need=fmt_bytes(need + images), free=fmt_bytes(free))
        ) != QMessageBox.Yes:
            return
        from ..tools import ABORT
        ABORT.clear()
        from .workers import CompressWorker
        self._set_record(None)
        self.pz.reset()
        self.pz.started()
        self.pz.add_log(_("output: {path}").format(path=work))
        self.nav.setCurrentRow(P_ZIP)
        self.worker_zip = CompressWorker(
            [s.path for s in self.session.sources], work,
            label=self.in_case.text().strip().replace("/", "-") or "BDPACK",
            operator=self.in_operator.text().strip(),
            parallel=self.spn_workers.value(), method=self._zip_method(), parent=self)
        self.worker_zip.progress.connect(self.pz.update)
        self.worker_zip.finished_ok.connect(self._compress_done)
        self.worker_zip.cancelled.connect(lambda: self._job_end(self.pz, N_("cancelled")))
        self.worker_zip.failed.connect(lambda m: self._job_fail(self.pz, m))
        self.worker_zip.start()

    def _compress_done(self, record: dict) -> None:
        self.pz.finished(N_("done"))
        z, s = record["zip_total_bytes"], record["source_total_bytes"]
        self.pz.add_log(_("DONE: {src} → {zip} · ratio {ratio:.3f}").format(
            src=fmt_bytes(s), zip=fmt_bytes(z), ratio=z / max(s, 1)))
        self._set_record(record)
        self.nav.setCurrentRow(P_PLAN)

    def _open_previous(self) -> None:
        """Opens a previously compressed job (output folder); does not compress again."""
        d = QFileDialog.getExistingDirectory(self, _("Output folder of a previous job"))
        if not d:
            return
        from ..pipeline import load_record
        work = Path(d) / "work" if (Path(d) / "work").is_dir() else Path(d)
        try:
            k = load_record(work)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, _("Could not open"), str(exc)[:400])
            return
        self.in_out.setText(str(work.parent))
        if k.get("case"):
            self.in_case.setText(k["case"])
        if k.get("operator"):
            self.in_operator.setText(k["operator"])
        self.session.sources = [Source(x["path"], x["size"]) for x in k.get("source_info", [])]
        self._fill_sources()
        self._set_record(k)
        self.nav.setCurrentRow(P_PLAN)

    # ============================================================ 3) disc plan
    def _build_plan(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(14)

        top = QBoxLayout(QBoxLayout.LeftToRight)   # stacks vertically in narrow windows
        self._plan_top = top
        top.setSpacing(14)
        c1, l1 = card(_("Actual compression result"))
        w, self.v_k_src = stat(_("Source"), "—")
        l1.addWidget(w)
        w, self.v_k_zip = stat(_("Compressed (measured)"), "—")
        l1.addWidget(w)
        w, self.v_k_ratio = stat(_("Ratio"), "—")
        l1.addWidget(w)
        w, self.v_k_parts = stat(_("Parts"), "—")
        l1.addWidget(w)
        w, self.v_k_verify = stat(_("Verification"), "—")
        l1.addWidget(w)
        c2, l2 = card(_("Options — choose one"))
        self.tbl_opts = table([_("Discs"), _("Data/disc (fullest)"), _("ECC (min)"),
                               _("roots (min)"), _("Redundancy"), _("Contiguous damage"),
                               _("Scattered loss"), _("Suggested parity"), ""], [],
                              numeric={0, 1, 2, 3, 4, 5, 6, 7}, stretch_col=8)
        self.tbl_opts.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_opts.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_opts.setFocusPolicy(Qt.StrongFocus)
        self.tbl_opts.itemSelectionChanged.connect(self._option_selected)
        l2.addWidget(self.tbl_opts)
        l2.addWidget(hint(_("Data is split evenly across the discs; all remaining space on "
                            "each disc becomes ECC. roots: number of unreadable sectors per ECC "
                            "block (255 sectors) that can be regenerated — a larger value "
                            "withstands more damage. Contiguous damage: the largest single run "
                            "of consecutive unreadable sectors in one area (guaranteed). "
                            "Scattered loss: the ratio of randomly scattered unreadable sectors "
                            "at which the repair probability is still 99.9%.")))
        top.addWidget(c1, 1)
        top.addWidget(c2, 4)
        v.addLayout(top)

        c3, l3 = card(_("Selected plan — data and ECC per disc"))
        l3.addWidget(Legend([(DiscPlanChart.DATA, _("data (ZIP parts)")),
                             (DiscPlanChart.PAY, _("ISO + restore kit share")),
                             (DiscPlanChart.PARITY, _("parity (rebuilds a lost disc)")),
                             (DiscPlanChart.ECC, _("ECC (RS03, all remaining space)"))]))
        from PySide6.QtWidgets import QCheckBox

        from .. import settings
        from ..parity import DISCS_PER_PARITY, MAX_PARITY
        pr = QHBoxLayout()
        self.chk_parity = QCheckBox(_("Add parity discs"))
        self.chk_parity.setChecked(bool(settings.get("parity")))
        self.chk_parity.toggled.connect(self._parity_toggled)
        self.spn_parity = QSpinBox()
        self.spn_parity.setRange(1, MAX_PARITY)
        self.spn_parity.valueChanged.connect(lambda _v: self._parity_changed())
        self.lbl_parity = QLabel("")
        self.lbl_parity.setWordWrap(True)
        self.lbl_parity.setStyleSheet("font-weight:600;")
        pr.addWidget(self.chk_parity)
        pr.addWidget(self.spn_parity)
        pr.addSpacing(10)
        pr.addWidget(self.lbl_parity, 1)
        l3.addLayout(pr)
        l3.addWidget(hint(_("ECC repairs scratches inside a disc; a parity disc replaces a disc "
                            "that is lost or cannot be repaired at all. Number of discs that may "
                            "be lost = number of parity discs. Suggested: 1 parity disc for "
                            "every {k} data discs. Keep the parity discs in a different place."
                            ).format(k=DISCS_PER_PARITY)))
        self.chart = DiscPlanChart()
        l3.addWidget(self.chart)
        hb = QHBoxLayout()
        hb.addStretch(1)
        self.btn_build = QPushButton(_("Build images with this plan"))
        self.btn_build.setObjectName("primary")
        self.btn_build.setEnabled(False)
        self.btn_build.clicked.connect(self._start_discs)
        hb.addWidget(self.btn_build)
        l3.addLayout(hb)
        v.addWidget(c3)

        c4, l4 = card(_("Recoverability — which damage can be repaired"))
        self.lbl_map = ScaledImage()
        l4.addWidget(self.lbl_map)
        self.chart_rec = RecoveryChart()
        l4.addWidget(self.chart_rec)
        self.lbl_rec_warn = QLabel("")
        self.lbl_rec_warn.setWordWrap(True)
        self.lbl_rec_warn.setStyleSheet("color:#b42318; font-weight:600;")
        self.lbl_rec_warn.setVisible(False)
        l4.addWidget(self.lbl_rec_warn)
        self.lbl_rec = mono("")
        self.lbl_rec.setWordWrap(True)
        l4.addWidget(self.lbl_rec)
        l4.addWidget(hint(_("EXACT lines are computed from the dvdisaster RS03 rule and this "
                            "plan's roots value. MODEL lines are computed from the medium's "
                            "physical values (Blu-ray white paper; ECMA-349 for DVD) and are not "
                            "measurements; dual-layer DVD has no physical model; the assumptions "
                            "are stated in the text. The same information is also written to "
                            "the production record.")))
        v.addWidget(c4)
        v.addStretch(1)
        return self._scroll(page)   # map + chart + text: scrolls in a small window

    def _set_record(self, record: dict | None) -> None:
        self.session.record = record
        if record:
            s, z = record["source_total_bytes"], record["zip_total_bytes"]
            self.v_k_src.setText(fmt_bytes(s))
            self.v_k_zip.setText(fmt_bytes(z))
            self.v_k_ratio.setText(num(z / max(s, 1), ".3f"))
            n = sum(len(x["parts"]) for x in record["sources"])
            self.v_k_parts.setText(_("{n} ZIP").format(n=n))
            from ..pipeline import record_verified
            alg = next((hash_key(s)[0] for s in record["sources"] if hash_key(s)[0]), None)
            self.v_k_verify.setText(_("two reads identical ({alg})").format(alg=hash_name(alg))
                                    if record_verified(record)
                                    else _("NOT DONE — compress again"))
        else:
            for w in (self.v_k_src, self.v_k_zip, self.v_k_ratio, self.v_k_parts,
                      self.v_k_verify):
                w.setText("—")
        self._refresh_options()

    def _refresh_options(self) -> None:
        if not hasattr(self, "tbl_opts"):
            return
        k = self.session.record
        from ..parity import recommended
        from ..pipeline import disc_options
        self.session.options = disc_options(k, self._selected_medium()) if k else []
        opts = self.session.options
        t = self.tbl_opts
        t.blockSignals(True)
        t.setRowCount(len(opts))
        for r, o in enumerate(opts):
            ecc_min = min(d["ecc_bytes"] for d in o["disc_details"])
            k = o["durability"]["exact"]
            vals = [str(o["discs"]), fmt_bytes(o["fullest_bytes"]), fmt_bytes(ecc_min),
                    str(o["roots"]), percent(o['redundancy_pct'], 0),
                    f"{fmt_bytes(k['contiguous_bytes'])} ({pct(k['contiguous_pct'] / 100)})",
                    pct(k["random_pct"]["0.999"] / 100),
                    f"+{recommended(o['discs'])}" if recommended(o["discs"]) else "—",
                    _("fewest discs") if o["recommended"] else ""]
            for c, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c < 8:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(r, c, it)
        t.setFixedHeight(46 + 34 * max(1, len(opts)))
        t.blockSignals(False)
        self.session.chosen = 0
        if opts:
            t.selectRow(0)
        self._option_selected()

    def _chosen_option(self) -> dict | None:
        o = self.session.options
        return o[self.session.chosen] if o and 0 <= self.session.chosen < len(o) else None

    def _option_selected(self) -> None:
        rows = {i.row() for i in self.tbl_opts.selectedItems()}
        if rows:
            self.session.chosen = min(rows)
        o = self._chosen_option()
        from ..parity import recommended
        if o and recommended(o["discs"]):              # a new plan starts from the suggestion
            self.spn_parity.blockSignals(True)
            self.spn_parity.setValue(recommended(o["discs"]))
            self.spn_parity.blockSignals(False)
        self._refresh_recovery(o)
        self._parity_changed()
        self._refresh_chips()

    def _parity_count(self) -> int:
        """Parity discs of the chosen plan (0: none, or a single data disc)."""
        o = self._chosen_option()
        return (self.spn_parity.value() if o and o["discs"] >= 2 and self.chk_parity.isChecked()
                else 0)

    def _parity_toggled(self, on: bool) -> None:
        from .. import settings
        settings.set("parity", bool(on))
        self._parity_changed()

    def _parity_changed(self) -> None:
        """Chart, explanation and build button for the chosen plan + parity discs."""
        from ..capacity import redundancy_pct, roots_for_payload
        from ..parity import recommended
        from ..pipeline import ISO_PAY
        o, m = self._chosen_option(), self._parity_count()
        n = o["discs"] if o else 0
        self.chk_parity.setEnabled(n >= 2)
        self.spn_parity.setEnabled(n >= 2 and self.chk_parity.isChecked())
        self.btn_build.setEnabled(o is not None and not self._busy())
        if not o:
            self.chart.set_plan([], 1, 0)
            self.lbl_parity.setText("")
            self.btn_build.setText(_("Build images with this plan"))
            return
        disks = list(o["disc_details"])
        if m:
            # as long as the fullest disc's ISO, plus its own file system
            d = o["fullest_bytes"]
            ps = (d + ISO_PAY + 2047) // 2048
            r = roots_for_payload(ps, self._selected_medium())
            disks += [{"data_bytes": d, "ecc_bytes": max(0, o["medium_bytes"] - ps * 2048),
                       "roots": r, "redundancy_pct": redundancy_pct(r), "parity": k}
                      for k in range(1, m + 1)]
        self.chart.set_plan(disks, o["medium_bytes"], ISO_PAY)
        if n < 2:
            text = _("A single disc needs no parity disc: burn a second copy instead.")
        elif m:
            text = _("{n} data + {m} parity = {total} discs. Any {m} of the {total} discs may be "
                     "lost: the data is rebuilt from the others.").format(n=n, m=m, total=n + m)
        else:
            text = _("Without parity, a lost disc cannot be brought back. Suggested for "
                     "{n} discs: {m} parity.").format(n=n, m=recommended(n))
        if m and m != recommended(n):
            text += " " + _("(suggested: {m})").format(m=recommended(n))
        self.lbl_parity.setText(text)
        self.btn_build.setText(
            _("Build {total} discs ({n} data + {m} parity)").format(total=n + m, n=n, m=m) if m
            else _("Build {discs} with this plan").format(discs=_n_discs(n)))

    def resizeEvent(self, ev) -> None:  # noqa: N802
        """Disc plan: the compression card sits above the options table when the
        window is too narrow for both side by side (no horizontal scroll bar)."""
        super().resizeEvent(ev)
        top = getattr(self, "_plan_top", None)
        if top is not None:
            want = (QBoxLayout.LeftToRight if self.width() >= 1600
                    else QBoxLayout.TopToBottom)
            if top.direction() != want:
                top.setDirection(want)

    def _refresh_recovery(self, o: dict | None) -> None:
        """Recoverability chart, metrics and warnings of the selected plan."""
        if not hasattr(self, "chart_rec"):
            return
        from ..capacity import layer_size
        from ..durability import curve, medium_kwargs, report_lines, summary
        opts = self.session.options or []
        if not o:
            self.chart_rec.set_curves([])
            self.lbl_rec.setText("")
            self.lbl_rec_warn.setVisible(False)
            return
        L = layer_size(self._selected_medium())
        curves = [(_("{discs} · roots {roots}").format(discs=_n_discs(x['discs']), roots=x['roots']),
                   curve(x["roots"], L),
                   x["durability"]["exact"]["contiguous_pct"]) for x in opts]
        self.chart_rec.set_curves(curves, self.session.chosen)
        ps = max(x.get("payload_sectors", 0) for x in o["disc_details"]) or None
        medium = self._selected_medium()
        mk = medium_kwargs(medium)
        key = (o["roots"], L, ps, medium)
        cache = self.__dict__.setdefault("_rec_cache", {})
        d = cache.get(key)
        if d is None:
            try:
                d = summary(o["roots"], L, radial=True, payload_sectors=ps, **mk)
            except Exception as exc:  # no numpy: exact metrics only
                d = summary(o["roots"], L, radial=False, payload_sectors=ps, **mk)
                d["warnings"].append(_("radial scratch model could not be computed: {error}").format(
                    error=exc))
            else:
                if d["model"].get("available"):
                    self._start_radial_lengths(key, d)
                else:
                    cache[key] = d
        self._show_map(d, o)
        self.lbl_rec.setText("\n".join(x.strip() for x in report_lines(d)
                                       if not x.lstrip().startswith("⚠")))
        w = d["warnings"]
        self.lbl_rec_warn.setText("\n".join(f"⚠ {u}" for u in w))
        self.lbl_rec_warn.setVisible(bool(w))

    def _show_map(self, d: dict, o: dict) -> None:
        """Durability map drawn on a disc diagram (matplotlib → QPixmap)."""
        from PySide6.QtGui import QPixmap
        from ..durability import disc_map
        if not d["model"].get("available", True):
            self.lbl_map.clear_image(_("No disc map for this medium — {reason}.").format(
                reason=d['model']['reason']))
            return
        t = (_("Fullest disc — {discs}-disc plan, RS03 roots {roots}").format(
                discs=o['discs'], roots=o['roots'])
             + ("" if "radial_1mm_length_mm" in d["model"]
                else _("  (computing radial scratch length…)")))
        try:
            png = disc_map(d, None, t, dpi=96)
        except Exception as exc:
            png = None
            self.lbl_map.setText(_("Could not draw the disc map: {error}").format(error=exc))
        if png:
            pm = QPixmap()
            pm.loadFromData(png)
            self.lbl_map.set_image(pm)   # scales to the card width, keeps its height

    def _start_radial_lengths(self, key: tuple, d: dict) -> None:
        """Radial scratch length search (a few s) runs in the background; the map is
        refreshed when it finishes."""
        import threading
        from PySide6.QtCore import QObject, Signal
        from ..durability import profile_for, radial_max_length

        if not hasattr(self, "_rec_sig"):
            class _Sig(QObject):
                done = Signal(object)
            self._rec_sig = _Sig()
            self._rec_sig.done.connect(self._radial_done)
        roots, L, _unused, medium = key
        prof = profile_for(medium)

        def work():
            try:
                d["model"]["radial_1mm_length_mm"] = {
                    "from_center": radial_max_length(roots, L, angles=12, prof=prof),
                    "from_edge": radial_max_length(roots, L, from_center=False, angles=12,
                                                   prof=prof),
                    "data_band_mm": round(d["model"]["image_end_r_mm"] - d["model"]["r0_mm"], 1)}
            except Exception:
                pass
            try:
                self._rec_sig.done.emit(key)
            except RuntimeError:   # window closed
                pass

        self._rec_cache[key] = d
        threading.Thread(target=work, daemon=True).start()

    def _radial_done(self, key: tuple) -> None:
        o = self._chosen_option()
        if o is None:
            return
        from ..capacity import layer_size
        ps = max(x.get("payload_sectors", 0) for x in o["disc_details"]) or None
        medium = self._selected_medium()
        if (o["roots"], layer_size(medium), ps, medium) == key:
            self._show_map(self._rec_cache[key], o)

    # ====================================================== 4) image build
    def _build_build(self) -> QWidget:
        self.pb = ProgressPanel(
            [("iso", _("ISO (parts + restore kit)")),
             ("ecc", _("RS03 ECC (all remaining space) + image SHA-256")),
             ("parity", _("Parity calculation (once, over all data discs)"))],
            _("Using the chosen plan, an ISO is created for each disc and dvdisaster fills "
              "the rest of the medium with ECC. This application does not burn discs."),
            disc_bar=True)
        self.pb.btn_start.setText(_("Back to disc plan"))
        self.pb.btn_start.clicked.connect(lambda: self.nav.setCurrentRow(P_PLAN))
        self.pb.btn_stop.clicked.connect(self._stop)
        self.pb.btn_open.clicked.connect(self._open_out_dir)
        return self._scroll(self.pb)

    def _start_discs(self) -> None:
        o = self._chosen_option()
        k = self.session.record
        if not o or not k or self._busy():
            return
        from ..pipeline import record_verified
        if not record_verified(k) and QMessageBox.warning(
                self, _("Unverified compression"),
                _("This compression was made with verification turned off: the two reads of "
                  "the source were not compared and the ZIPs were not checked against the "
                  "source. If there was a read error, faulty data goes onto the disc.\n\n"
                  "Recommended: compress again from the \"New job\" page.\n\n"
                  "Build images from this compression anyway?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        work = self._workdir()
        if work is None or not work.exists():
            QMessageBox.warning(self, _("Image build"), _("Working folder not found."))
            return
        plan = self._image_plan(work, k, o)
        if plan is None:
            return
        medium, groups, m, done, old = plan
        n, keep = len(groups), done["images"] if done else {}
        from ..resume import space
        need, free = space(work, k, groups, m, medium, keep, old)
        if free < need:                          # before anything is deleted
            QMessageBox.warning(self, _("Free space"), _(
                "The disc images need {need} in the working folder, {free} is available "
                "({missing} missing). Make room and start again; nothing was changed.\n\n"
                "{path}").format(need=fmt_bytes(need), free=fmt_bytes(free),
                                 missing=fmt_bytes(need - free), path=work))
            return
        for f in old:
            for side in (f.with_name(f.name + ".sha1"), f.with_name(f.name + ".sha256"), f):
                side.unlink(missing_ok=True)
        roots = disc_budget(medium, MIN_PCT).roots
        if keep:
            roots = min([roots, *(x["roots"] for x in keep.values())])
        from ..tools import ABORT
        ABORT.clear()
        from .workers import DiscsWorker
        self.pb.reset(discs=n + m, parity=bool(m))
        self.pb.started()
        self.pb.add_log(_("plan: {discs} · roots ≥ {roots}").format(discs=_n_discs(n),
                                                                       roots=roots)
                        + (_(" · + {m} parity").format(m=m) if m else ""))
        if keep:
            self.pb.add_log(_("continuing: {k} of {n} disc images are finished").format(
                k=len(keep), n=n))
        self.nav.setCurrentRow(P_BUILD)
        self.btn_build.setEnabled(False)
        self.worker_discs = DiscsWorker(k, work, medium, groups, min_roots=roots, parity=m,
                                        resume=bool(keep), parent=self)
        self.worker_discs.progress.connect(self.pb.update)
        self.worker_discs.finished_ok.connect(self._discs_done)
        self.worker_discs.cancelled.connect(lambda: self._job_end(self.pb, N_("cancelled")))
        self.worker_discs.failed.connect(self._discs_failed)
        self.worker_discs.start()

    def _image_plan(self, work: Path, k: dict, o: dict) -> tuple | None:
        """What to build: (medium, groups, parity, finished set or None, images to delete);
        None if the user cancelled. Continues an interrupted set when there is one."""
        from ..parity import recommended
        from ..resume import find
        m = self._parity_count()
        old = sorted([*work.glob("disc*-aug.iso"), *work.glob("parity*-aug.iso")])
        done = find(work, k) if old else None
        if done:
            n = done["discs"]
            pm = m if n == o["discs"] else (
                recommended(n) if n >= 2 and self.chk_parity.isChecked() else 0)
            pm = done["parity"] or pm            # the finished discs already mention them
            if len(done["images"]) < n or len(list(work.glob("parity*-aug.iso.sha1"))) < pm:
                answer = self._ask_resume(done, pm)
                if answer == "resume":
                    return done["medium"], done["groups"], pm, done, []
                if answer != "rebuild":
                    return None
                return self._selected_medium(), o["groups"], m, None, old
        if old and QMessageBox.question(
                self, _("Previous images"), _(
                    "The folder contains {n} disc image(s); rebuild with the chosen "
                    "plan?").format(n=len(old))) != QMessageBox.Yes:
            return None
        return self._selected_medium(), o["groups"], m, None, old

    def _ask_resume(self, done: dict, parity: int) -> str | None:
        """'resume', 'rebuild' or None (cancelled)."""
        have = ", ".join(str(i) for i in sorted(done["images"]))
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(_("Previous images"))
        box.setText(_("{k} of {n} disc images of this job are already finished "
                      "(disc {list}).").format(k=len(done["images"]), n=done["discs"], list=have))
        text = _("Continue: the finished images are checked with their SHA-1 and kept unchanged, "
                 "only the missing ones are built. Discs already burned from them stay valid.\n\n"
                 "Rebuild all: every image is deleted and built again with the chosen plan.")
        if parity:
            text += "\n\n" + _("Parity discs of the set: {m}").format(m=parity)
        box.setInformativeText(text)
        go = box.addButton(_("Continue"), QMessageBox.AcceptRole)
        again = box.addButton(_("Rebuild all"), QMessageBox.DestructiveRole)
        box.addButton(_("Cancel"), QMessageBox.RejectRole)
        box.setDefaultButton(go)
        box.exec()
        return {go: "resume", again: "rebuild"}.get(box.clickedButton())

    def _discs_failed(self, msg: str) -> None:
        work = self._workdir()
        if work is not None and any(work.glob("disc*-aug.iso.sha1")):
            msg = msg[:400] + "\n\n" + _("The finished disc images are kept. After solving the "
                                        "problem, start the image build again and choose "
                                        "\"Continue\".")
        self._job_fail(self.pb, msg)

    def _discs_done(self, res: list) -> None:
        self.pb.finished(N_("done"))
        self.session.results = res
        for d in res:
            self.pb.add_log(f"{Path(d['path']).name} · roots {d['ecc']['roots']} · "
                            f"{hash_name(hash_key(d)[0])} {(hash_key(d)[1] or '-')[:16]}…")
        self.pb.add_log(_("On each disc: {files}").format(
            files="RESTORE.cmd · restore.ps1 · MANUAL-JOIN.cmd · README.txt · manifest.json"))
        self._fill_verify(res)
        self._option_selected()
        self.nav.setCurrentRow(P_VERIFY)

    # ------------------------------------------------------------ shared job handling
    def _busy(self) -> bool:
        return any(w is not None and w.isRunning()
                   for w in (self.worker_zip, self.worker_discs,
                             getattr(self, "worker_read", None),
                             getattr(self, "worker_restore", None),
                             getattr(self, "worker_rebuild", None),
                             getattr(self, "worker_plain", None)))

    def _stop(self) -> None:
        if not self._busy():
            return
        if QMessageBox.question(self, _("Stop"), _("Stop the running job?\n"
                                                   "Partial output will not be used.")) != QMessageBox.Yes:
            return
        from ..tools import abort
        for p in (self.pz, self.pb):
            p.btn_stop.setEnabled(False)
            p.btn_stop.setText(_("Stopping…"))
        abort()

    def _job_end(self, panel: ProgressPanel, state: str) -> None:
        """`state` is the English msgid (N_): the panel translates it itself."""
        panel.finished(state)
        text = _(state)
        panel.add_log(upper(text))
        self._option_selected()

    def _job_fail(self, panel: ProgressPanel, msg: str) -> None:
        panel.finished(N_("ERROR"))
        panel.add_log(_("ERROR: {message}").format(message=msg.splitlines()[0][:200]))
        self._option_selected()
        QMessageBox.warning(self, _("Error"), msg[:600])

    def _open_out_dir(self) -> None:
        d = self._workdir()
        if d is None or not d.exists():
            QMessageBox.information(self, _("Output folder"), _("There is no output folder yet."))
            return
        os.startfile(str(d))  # noqa: S606 - Windows Explorer

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt name)
        """Terminate running 7z/xorriso/dvdisaster processes when the window closes."""
        if self._busy() and QMessageBox.question(
                self, _("Exit"), _("A job is running. Stop it and exit?")) != QMessageBox.Yes:
            event.ignore()
            return
        try:
            from ..tools import abort
            abort()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)

    # ============================================================ 5) verification
    def _build_verify(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(14)
        c1, l1 = card(_("Verification results"))
        self.tbl_verify = table([_("Disc"), _("Image"), _("Image SHA-1"), "roots",
                                 _("SHA-1 recheck"), "dvdisaster -t"], [], numeric={3},
                                stretch_col=2)
        l1.addWidget(self.tbl_verify)
        l1.addWidget(hint(_("The table is filled once image build finishes. \"Verify again\" "
                            "compares each image's SHA-1 with the recorded value and runs the "
                            "dvdisaster -t ECC self-test (may take a long time).")))
        c2, l2 = card(_("Verifications done during production"))
        w, self.v_roundtrip = stat(_("Compression verification"), "—")
        l2.addWidget(w)
        w, self.v_imgsha = stat(_("Image SHA-1 files (.sha1)"), "—")
        l2.addWidget(w)
        w, self.v_kit = stat(_("Restore kit (on each disc)"), "—")
        l2.addWidget(w)
        c3, l3 = card(_("Production record"))
        self.lbl_record = hint(_("The production record (production_record.txt / .json) is "
                                 "written to the working folder once image build finishes."))
        l3.addWidget(self.lbl_record)
        hb = QHBoxLayout()
        self.btn_reverify = QPushButton(_("Verify again"))
        self.btn_reverify.setEnabled(False)
        self.btn_reverify.clicked.connect(self._reverify)
        hb.addWidget(self.btn_reverify)
        self.btn_record = QPushButton(_("Open production record"))
        self.btn_record.setObjectName("primary")
        self.btn_record.setEnabled(False)
        self.btn_record.clicked.connect(self._open_record)
        hb.addWidget(self.btn_record)
        l3.addLayout(hb)
        for c in (c1, c2, c3):
            v.addWidget(c)
        v.addStretch(1)
        return page

    def _fill_verify(self, discs: list[dict]) -> None:
        t = self.tbl_verify
        t.setRowCount(len(discs))
        self._verify_rows = {}
        for r, d in enumerate(discs):
            vals = [_("Parity {k}").format(k=d["parity"]) if d.get("parity")
                    else f"{d['disc']} / {d['disc_total']}", Path(d["path"]).name,
                    hash_key(d)[1] or "—", str(d["ecc"]["roots"]), "—", "—"]
            for c, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c == 3:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                t.setItem(r, c, it)
            self._verify_rows[d["disc"]] = r
        t.setFixedHeight(46 + 34 * max(1, len(discs)))
        k = self.session.record or {}
        from ..pipeline import record_verified
        self.v_roundtrip.setText(_("two reads identical · round trip correct")
                                 if record_verified(k) else _("OFF — not verified"))
        self.v_imgsha.setText((_("{n} file written") if len(discs) == 1
                               else _("{n} files written")).format(n=len(discs)))
        self.v_kit.setText(" · ".join(("RESTORE.cmd", "MANUAL-JOIN.cmd", "README.txt")))
        self._record_path = Path(discs[0]["path"]).parent / "production_record.txt"
        self.lbl_record.setText(_("Record: {path}").format(path=self._record_path))
        self.btn_record.setEnabled(self._record_path.exists())
        self.btn_reverify.setEnabled(True)

    def _reverify(self) -> None:
        from .workers import VerifyWorker
        if not self.session.results:
            return
        self.btn_reverify.setEnabled(False)
        self.worker_verify = VerifyWorker(self.session.results, parent=self)
        self.worker_verify.one.connect(self._verify_one)
        self.worker_verify.done.connect(lambda: self.btn_reverify.setEnabled(True))
        self.worker_verify.start()

    def _verify_one(self, disc: int, res: dict) -> None:
        r = self._verify_rows.get(disc)
        if r is None:
            return

        def txt(ok):
            return "—" if ok is None else (_("match") if ok else _("MISMATCH"))
        sha = txt(res["sha_ok"]) if res["sha_ok"] is not None else res.get("detail", "—")
        ecc = txt(res["ecc_ok"]) if res["ecc_ok"] is not None else (
            res.get("detail", "—") if res["sha_ok"] is not None else "—")
        for c, val, ok in ((4, sha, res["sha_ok"]), (5, ecc, res["ecc_ok"])):
            it = QTableWidgetItem(val)
            if ok is False:
                it.setForeground(QColor(theme.BAD))
            elif ok is True:
                it.setForeground(QColor(theme.OK))
            self.tbl_verify.setItem(r, c, it)

    def _open_record(self) -> None:
        p = getattr(self, "_record_path", None)
        if p and Path(p).exists():
            os.startfile(str(p))  # noqa: S606

    # ========================================================== 6) restore
    def _build_restore(self) -> QWidget:
        """Read a disc adaptively, show its sectors live, repair with dvdisaster and
        restore the source files from the repaired images of the whole disc set."""
        from PySide6.QtWidgets import QCheckBox, QPlainTextEdit, QProgressBar
        from .widgets import RecoveryBar, SectorMap, ToggleLabel

        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(14)

        # ---- drive and options
        c1, l1 = card(_("Disc drive"))
        row = QHBoxLayout()
        self.cmb_drive = QComboBox()
        self.cmb_drive.setMinimumWidth(240)
        self.cmb_drive.currentIndexChanged.connect(lambda _i: self._refresh_drives())
        b_ref = QPushButton(_("Refresh"))
        b_ref.clicked.connect(self._refresh_drives)
        self.lbl_drive = QLabel("—")
        self.lbl_drive.setObjectName("hint")
        self.lbl_drive.setWordWrap(True)
        self.btn_direct = QPushButton(_("Direct USB access…"))
        self.btn_direct.setToolTip(_("Hand this USB drive to WinUSB: bdpack then talks to it "
                                     "directly (no Windows storage stack, no 64 KB limit, own "
                                     "timeouts and USB reset). Needs administrator rights."))
        self.btn_direct.clicked.connect(lambda: self._usb_switch("winusb"))
        self.btn_giveback = QPushButton(_("Give back to Windows…"))
        self.btn_giveback.clicked.connect(lambda: self._usb_switch("windows"))
        self.btn_direct.setVisible(False)
        self.btn_giveback.setVisible(False)
        row.addWidget(self.cmb_drive, 3)
        row.addWidget(b_ref)
        row.addWidget(self.btn_direct)
        row.addWidget(self.btn_giveback)
        row.addWidget(self.lbl_drive, 2)
        l1.addLayout(row)
        self.in_read_out = QLineEdit()
        self.in_read_out.setPlaceholderText(
            _("Folder for the disc images, e.g. D:\\Restore\\2026-1234"))
        b_out = QPushButton(_("Browse…"))
        b_out.clicked.connect(lambda: self._pick_dir_into(self.in_read_out,
                                                          _("Folder for disc images")))
        l1.addLayout(self._row(_("Image folder"), self.in_read_out, b_out))
        opt = QHBoxLayout()
        self.chk_stop_repairable = QCheckBox()
        stop_text = ToggleLabel(_("Stop reading as soon as dvdisaster can repair "
                                  "(faster read — but every unread sector must then "
                                  "be rebuilt by dvdisaster)"), self.chk_stop_repairable)
        self.chk_stop_repairable.setChecked(True)       # default: stop when repairable
        self.chk_stop_repairable.toggled.connect(self._need_bar_visible)
        self.spn_retries = QSpinBox()
        self.spn_retries.setRange(0, 20)
        self.spn_retries.setValue(3)
        opt.setSpacing(4)
        opt.addWidget(self.chk_stop_repairable)
        opt.addWidget(stop_text, 1)
        self.lbl_retries = QLabel(_("Retries in the last pass (simulated disc)"))
        opt.addWidget(self.lbl_retries)
        opt.addWidget(self.spn_retries)
        self.lbl_retries.setVisible(False)              # the drive reader never repeats a
        self.spn_retries.setVisible(False)              # failed block (leap strategy)
        from ..discread import cpu_threads
        ncpu = cpu_threads()
        self.spn_threads = QSpinBox()
        self.spn_threads.setRange(1, ncpu)
        self.spn_threads.setValue(ncpu)
        self.spn_threads.setToolTip(_("Threads dvdisaster uses to repair the image (-x). "
                                      "Fewer threads leave the PC more responsive."))
        l1.addLayout(opt)
        thr = QHBoxLayout()
        thr.addWidget(QLabel(_("Repair threads (this PC has {n} logical processors)").format(n=ncpu)))
        thr.addWidget(self.spn_threads)
        thr.addStretch(1)
        l1.addLayout(thr)
        btns = QHBoxLayout()
        self.btn_read = QPushButton(_("Read disc"))
        self.btn_read.setObjectName("primary")
        self.btn_read.clicked.connect(self._start_read)
        self.btn_read_stop = QPushButton(_("Stop"))
        self.btn_read_stop.setEnabled(False)
        self.btn_read_stop.clicked.connect(self._stop_read)
        self.btn_open_img = QPushButton(_("Repair an image file…"))
        self.btn_open_img.clicked.connect(self._start_image)
        btns.addWidget(self.btn_read)
        btns.addWidget(self.btn_read_stop)
        btns.addStretch(1)
        btns.addWidget(self.btn_open_img)
        l1.addLayout(btns)
        l1.addWidget(hint(_("The disc is read in aligned 32-sector blocks (one BD ECC cluster) "
                            "with the drive's retry count at 0 and strict error recovery (no "
                            "uncorrected data is ever accepted). Each read is timed: a fast block "
                            "is kept; a block that reads but takes 700 ms or more (the drive "
                            "re-read it internally — the edge of a scratch) is kept and the "
                            "reader leaps ahead; an unreadable block is never repeated, the reader "
                            "leaps. Leaps double up to 256 MB and shrink back after 32 fast "
                            "blocks in a row. Leapt-over areas are then swept again with shorter "
                            "leaps (512, 64, 32 sectors) so everything readable is collected; "
                            "dvdisaster -f only starts when every RS03 ECC block is within its "
                            "roots. Reading never writes to the disc.")))
        v.addWidget(c1)

        # ---- live map + statistics
        c2, l2 = card(_("Live sector map"))
        h2 = QHBoxLayout()
        h2.setSpacing(18)
        left = QVBoxLayout()
        self.sector_map = SectorMap()
        self.sector_map.setMinimumSize(320, 420)
        left.addWidget(self.sector_map, 1)
        left.addWidget(Legend(SectorMap.LEGEND))
        h2.addLayout(left, 3)
        right = QVBoxLayout()
        right.setSpacing(6)
        self.recovery_bar = RecoveryBar()
        right.addWidget(self.recovery_bar)
        # "Stop reading as soon as dvdisaster can repair": how much is still missing.
        # Falls with every useful sector read; at 0 % reading stops and the repair starts.
        self.lbl_need = QLabel(_("Still needed before dvdisaster can repair"))
        self.lbl_need.setObjectName("hint")
        self.pb_need = QProgressBar()
        self.pb_need.setRange(0, 1000)
        self.pb_need.setValue(1000)
        self.pb_need.setTextVisible(True)
        self.pb_need.setFormat(_("waiting for the RS03 parameters"))
        self.pb_need.setFixedHeight(28)
        self.pb_need.setStyleSheet(
            "QProgressBar { border: 1px solid #d8dde6; border-radius: 6px; background: #f4f6fa;"
            " text-align: center; font-size: 12px; font-weight: 600; color: #1f2937;"
            " min-height: 26px; max-height: 28px; }"
            "QProgressBar::chunk { border-radius: 5px; background: #d9822b; }")
        right.addWidget(self.lbl_need)
        right.addWidget(self.pb_need)
        # dvdisaster repair: its own bar with rebuilt sectors, rate and remaining time
        self.lbl_fix = QLabel(_("Still to rebuild by dvdisaster"))
        self.lbl_fix.setObjectName("hint")
        self.pb_fix = QProgressBar()
        self.pb_fix.setRange(0, 1000)
        self.pb_fix.setTextVisible(True)
        self.pb_fix.setFixedHeight(28)
        self.pb_fix.setStyleSheet(
            "QProgressBar { border: 1px solid #d8dde6; border-radius: 6px; background: #f4f6fa;"
            " text-align: center; font-size: 12px; font-weight: 600; color: #1f2937;"
            " min-height: 26px; max-height: 28px; }"
            "QProgressBar::chunk { border-radius: 5px; background: #5b8def; }")
        self.lbl_fix_detail = QLabel("")
        self.lbl_fix_detail.setObjectName("hint")
        self.lbl_fix_detail.setWordWrap(True)
        right.addWidget(self.lbl_fix)
        right.addWidget(self.pb_fix)
        right.addWidget(self.lbl_fix_detail)
        self._fix_bar_visible(False)
        right.addSpacing(8)
        self._need_bar_visible(self.chk_stop_repairable.isChecked())
        self.rd = {}
        for key, label in (("phase", N_("Phase")), ("pos", N_("Position")),
                           ("speed", N_("Read speed")),
                           ("drive", N_("Drive speed · read size")), ("good", N_("Good sectors")),
                           ("missing", N_("Missing sectors")), ("crc", N_("CRC errors")),
                           ("repaired", N_("Repaired")), ("errors", N_("Read errors")),
                           ("eta", N_("Pass 1 remaining"))):
            w, lab = stat(_(label), "—")
            self.rd[key] = lab
            right.addWidget(w)
        self.pb_read = QProgressBar()
        self.pb_read.setRange(0, 1000)
        self.pb_read.setTextVisible(False)
        right.addWidget(self.pb_read)
        self.txt_read_log = QPlainTextEdit()
        self.txt_read_log.setReadOnly(True)
        self.txt_read_log.setMinimumHeight(150)
        self.txt_read_log.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
        right.addWidget(self.txt_read_log, 1)
        h2.addLayout(right, 2)
        l2.addLayout(h2)
        v.addWidget(c2)

        # ---- disc set and restore
        c3, l3 = card(_("Disc set and restore"))
        self.tbl_set = table([_("Disc"), _("Status"), _("Image")], [], stretch_col=2)
        l3.addWidget(self.tbl_set)
        rb = QHBoxLayout()
        self.btn_rebuild = QPushButton(_("Rebuild missing disc"))
        self.btn_rebuild.setToolTip(_("Calculates the image of a lost disc from all the other "
                                      "discs and the parity disc(s); accepted only if its hash "
                                      "matches the recorded one."))
        self.btn_rebuild.setVisible(False)
        self.btn_rebuild.clicked.connect(self._start_rebuild)
        self.btn_restore_files = QPushButton(_("Restore files…"))
        self.btn_restore_files.setObjectName("primary")
        self.btn_restore_files.setEnabled(False)
        self.btn_restore_files.clicked.connect(self._start_restore_files)
        self.lbl_restore_state = QLabel(_("Read every disc of the set; the files are then "
                                          "restored and checked against manifest.json."))
        self.lbl_restore_state.setObjectName("hint")
        self.lbl_restore_state.setWordWrap(True)
        rb.addWidget(self.lbl_restore_state, 1)
        rb.addWidget(self.btn_rebuild)
        rb.addWidget(self.btn_restore_files)
        l3.addLayout(rb)
        self.pb_restore = QProgressBar()
        self.pb_restore.setRange(0, 1000)
        self.pb_restore.setTextVisible(False)
        l3.addWidget(self.pb_restore)
        self.tbl_restored = table([_("File"), _("Size"), _("Hash"), _("Result")], [], stretch_col=3)
        l3.addWidget(self.tbl_restored)
        v.addWidget(c3)
        v.addStretch(1)

        self.worker_read = None
        self.worker_restore = None
        self.worker_rebuild = None
        self.disc_images: dict[int, str] = {}
        self.parity_images: dict[int, str] = {}
        self.parity_count = 0
        self.rebuilt: set[int] = set()
        self._set_case = ""
        self.disc_count = 0
        self._map_timer = QTimer(self)
        self._map_timer.setInterval(250)
        self._map_timer.timeout.connect(self._tick_map)
        self._refresh_drives()
        self._drive_timer = QTimer(self)                 # notices a disc being inserted
        self._drive_timer.setInterval(3000)
        self._drive_timer.timeout.connect(self._poll_drives)
        self._drive_timer.start()
        return self._scroll(page)

    # ================================================================ read (plain disc)
    def _build_read(self) -> QWidget:
        """Images any data disc (BD / DVD / CD) with the restore reader's leap strategy:
        the same live sector map and statistics, no dvdisaster — the image, its hashes
        and a read report listing every unreadable sector range."""
        from PySide6.QtWidgets import QPlainTextEdit, QProgressBar
        from .widgets import SectorMap

        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(14)

        c1, l1 = card(_("Disc drive"))
        row = QHBoxLayout()
        self.cmb_pdrive = QComboBox()
        self.cmb_pdrive.setMinimumWidth(240)
        self.cmb_pdrive.currentIndexChanged.connect(lambda _i: self._refresh_pdrives())
        b_ref = QPushButton(_("Refresh"))
        b_ref.clicked.connect(self._refresh_pdrives)
        self.lbl_pdrive = QLabel("—")
        self.lbl_pdrive.setObjectName("hint")
        self.lbl_pdrive.setWordWrap(True)
        row.addWidget(self.cmb_pdrive, 3)
        row.addWidget(b_ref)
        row.addWidget(self.lbl_pdrive, 2)
        l1.addLayout(row)
        self.in_plain_out = QLineEdit()
        self.in_plain_out.setPlaceholderText(
            _("Folder for the image, e.g. D:\\Evidence\\2026-1234"))
        b_out = QPushButton(_("Browse…"))
        b_out.clicked.connect(lambda: self._pick_dir_into(self.in_plain_out,
                                                          _("Folder for the image")))
        l1.addLayout(self._row(_("Image folder"), self.in_plain_out, b_out))
        self.in_plain_name = QLineEdit()
        self.in_plain_name.setPlaceholderText(_("empty: disc_<date>_<time>.iso"))
        l1.addLayout(self._row(_("Image name"), self.in_plain_name))
        self.cmb_fill = QComboBox()
        self.cmb_fill.addItem(_("Zero-filled (forensic image convention)"), userData="zero")
        self.cmb_fill.addItem(_("dvdisaster dead-sector markers (for a later .ecc repair)"),
                              userData="marker")
        l1.addLayout(self._row(_("Unreadable sectors"), self.cmb_fill))
        btns = QHBoxLayout()
        self.btn_pread = QPushButton(_("Read disc"))
        self.btn_pread.setObjectName("primary")
        self.btn_pread.clicked.connect(self._start_plain)
        self.btn_pstop = QPushButton(_("Stop"))
        self.btn_pstop.setEnabled(False)
        self.btn_pstop.clicked.connect(self._stop_plain)
        btns.addWidget(self.btn_pread)
        btns.addWidget(self.btn_pstop)
        btns.addStretch(1)
        l1.addLayout(btns)
        l1.addWidget(hint(_("Reads BD, DVD and data CDs (2048-byte sectors) in their error-"
                            "correction units — BD 32 sectors, DVD 16, CD 16 then one by one in "
                            "the last sweep — with the drive's retry count at 0 and strict error "
                            "recovery. Each read is timed: slow (≥ 700 ms, the drive re-read it "
                            "internally) or unreadable blocks make the reader leap ahead; "
                            "leapt-over areas are swept again with shorter leaps so everything "
                            "readable is collected. With an ISO 9660 / UDF file system the "
                            "reader stops where the file system's data ends and trims the image "
                            "to that size, so it opens like the disc (Windows mount, 7-Zip). "
                            "No dvdisaster: unreadable sectors stay "
                            "zero-filled (or carry dead-sector markers) and are listed in the "
                            "read report with MD5, SHA-1 and SHA-256 of the image. Audio CD "
                            "tracks and CSS-encrypted DVD sectors cannot be read this way. "
                            "Reading never writes to the disc.")))
        v.addWidget(c1)

        c2, l2 = card(_("Live sector map"))
        h2 = QHBoxLayout()
        h2.setSpacing(18)
        left = QVBoxLayout()
        self.plain_map = SectorMap()
        self.plain_map.setMinimumSize(320, 420)
        left.addWidget(self.plain_map, 1)
        left.addWidget(Legend([("#3bb273", pgettext("report", "Read")), ("#d64541", _("Unreadable")),
                               ("#e2e6ee", _("Not read yet / leapt over / after the data end"))]))
        h2.addLayout(left, 3)
        right = QVBoxLayout()
        right.setSpacing(6)
        self.pr = {}
        for key, label in (("phase", N_("Phase")), ("pos", N_("Position")),
                           ("speed", N_("Read speed")),
                           ("drive", N_("Read size")), ("good", N_("Read sectors")),
                           ("bad", N_("Unreadable / not read yet")), ("errors", N_("Read errors")),
                           ("eta", N_("Sweep remaining"))):
            w, lab = stat(_(label), "—")
            self.pr[key] = lab
            right.addWidget(w)
        self.pb_plain = QProgressBar()
        self.pb_plain.setRange(0, 1000)
        self.pb_plain.setTextVisible(False)
        right.addWidget(self.pb_plain)
        self.txt_plain_log = QPlainTextEdit()
        self.txt_plain_log.setReadOnly(True)
        self.txt_plain_log.setMinimumHeight(150)
        self.txt_plain_log.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
        right.addWidget(self.txt_plain_log, 1)
        h2.addLayout(right, 2)
        l2.addLayout(h2)
        v.addWidget(c2)

        c3, l3 = card(_("Result"))
        self.pres = {}
        for key, label in (("image", N_("Image")), ("report", N_("Read report")),
                           ("area", N_("Data area")), ("opens", N_("Image opens")),
                           ("readable", "report|Read"), ("MD5", "MD5"), ("SHA-1", "SHA-1"),
                           ("SHA-256", "SHA-256")):
            w, lab = stat(pgettext(*label.split("|")) if "|" in label else _(label), "—")
            lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.pres[key] = lab
            l3.addWidget(w)
        v.addWidget(c3)
        v.addStretch(1)

        self.worker_plain = None
        self._plain_timer = QTimer(self)
        self._plain_timer.setInterval(250)
        self._plain_timer.timeout.connect(self._tick_plain)
        self._refresh_pdrives()
        return self._scroll(page)

    def _refresh_pdrives(self) -> None:
        from ..discread import optical_devices
        if self._read_busy():
            return
        cur = self.cmb_pdrive.currentData()
        try:
            devs = optical_devices()
        except Exception as exc:  # noqa: BLE001
            devs = []
            self.lbl_pdrive.setText(_("drive scan failed: {error}").format(error=exc))
        sig = [(d.path, d.describe()) for d in devs]
        if sig != getattr(self, "_pdrive_sig", None):
            self._pdrive_sig = sig
            self.cmb_pdrive.blockSignals(True)
            self.cmb_pdrive.clear()
            for d in devs:
                self.cmb_pdrive.addItem(d.describe(), d.path)
            i = self.cmb_pdrive.findData(cur)
            self.cmb_pdrive.setCurrentIndex(i if i >= 0 else 0)
            self.cmb_pdrive.blockSignals(False)
        self._pdevices = {d.path: d for d in devs}
        d = self._pdevices.get(self.cmb_pdrive.currentData())
        if not devs:
            self.lbl_pdrive.setText(_("no optical drive found"))
        elif d and d.ready:
            self.lbl_pdrive.setText(_("Disc present — press Read disc. Any BD / DVD / data CD; "
                                      "it does not need to be mounted."))
        elif d:
            self.lbl_pdrive.setText(_("{state} — insert a disc; the list refreshes by itself.").format(
                state=reason_text(d.state)))
        self.btn_pread.setEnabled(bool(d and d.ready) and not self._read_busy())

    def _plain_log(self, text: str) -> None:
        self.txt_plain_log.appendPlainText(time.strftime("%H:%M:%S ") + text)

    def _start_plain(self) -> None:
        if self._read_busy():
            return
        drive = self.cmb_pdrive.currentData()
        if not drive:
            QMessageBox.information(self, _("No drive"), _("No optical drive was found."))
            return
        out = self.in_plain_out.text().strip()
        if not out:
            self._pick_dir_into(self.in_plain_out, _("Folder for the image"))
            out = self.in_plain_out.text().strip()
        if not out:
            return
        name = self.in_plain_name.text().strip() or f"disc_{time.strftime('%Y%m%d_%H%M%S')}.iso"
        if not name.lower().endswith(".iso"):
            name += ".iso"
        image = Path(out) / name
        if image.exists() and not (image.with_name(image.name + ".map.npy")).exists():
            QMessageBox.warning(self, _("Image exists"), _(
                "{image} already exists and was not made by an interrupted bdpack read — "
                "choose another name.").format(image=image))
            return
        self._run_plain(drive, image)

    def _run_plain(self, drive: str, image: Path, source=None) -> None:
        from .workers import PlainReadWorker
        self.txt_plain_log.clear()
        self.plain_map.set_map(None)
        for lab in self.pres.values():
            lab.setText("—")
        self._plain_seen = 0
        w = PlainReadWorker(drive, image, fill=self.cmb_fill.currentData(), source=source,
                            parent=self)
        w.stats.connect(self._on_plain_stats)
        w.status.connect(self._on_plain_status)
        w.hashing.connect(lambda t: self.pr["phase"].setText(t))
        w.layout_ready.connect(lambda pl: self._plain_log(f"{pl[1]} · {pl[0].note}"))
        w.finished_read.connect(self._on_plain_done)
        w.failed.connect(self._on_plain_failed)
        self.worker_plain = w
        self.btn_pread.setEnabled(False)
        self.btn_pstop.setEnabled(True)
        self._plain_log(_("start · {drive} → {image}").format(drive=drive or _("simulated disc"),
                                                              image=image))
        w.start()
        self._plain_timer.start()

    def _stop_plain(self) -> None:
        if self.worker_plain is not None and self.worker_plain.isRunning():
            self.worker_plain.stop()
            self._plain_log(_("stop requested — finishing the current read; the image, "
                              "hashes and report are still written"))

    def _tick_plain(self) -> None:
        w = self.worker_plain
        if w is None:
            return
        if w.map is not None and self.plain_map.map is not w.map:
            self.plain_map.set_map(w.map)
        self.plain_map.refresh()
        wait = w.reader.waiting() if w.reader is not None else None
        if wait and wait[1] >= 1.0:
            self.pr["phase"].setText(_("waiting for the drive · sector {sector:,} · {s:.0f} s").format(
                sector=wait[0], s=wait[1]))
            self.plain_map.set_cursor(wait[0])

    def _on_plain_stats(self, st) -> None:
        from ..discread import fmt_eta
        c = st.counts
        self.pr["phase"].setText(st.phase)
        self.pr["pos"].setText(f"{num(st.pos, ',')} / {num(st.total, ',')} ({percent(100 * st.pos / max(1, st.total))})")
        self.pr["speed"].setText(num(st.mbps, ".1f") + " MB/s")
        self.pr["drive"].setText(_("{n} sectors").format(n=st.block))
        self.pr["good"].setText(num(c.get('good', 0), ","))
        self.pr["bad"].setText(num(c.get('missing', 0), ",") + " / "
                               + num(c.get('skipped', 0) + c.get('unread', 0), ","))
        self.pr["errors"].setText(num(st.errors, ","))
        self.pr["eta"].setText(fmt_eta(st.eta_s) if st.stage == "pass1" else "—")
        self.pb_plain.setValue(int(1000 * min(st.pos, st.total) / max(1, st.total)))
        self.plain_map.set_cursor(st.pos)
        seen = getattr(self, "_plain_seen", 0)
        for e in (st.events[seen:] if len(st.events) >= seen else st.events):
            self.txt_plain_log.appendPlainText(e)
        self._plain_seen = len(st.events)

    def _on_plain_status(self, text: str) -> None:
        self._plain_log(text)

    def _on_plain_failed(self, msg: str) -> None:
        self._plain_timer.stop()
        self._plain_log(_("ERROR: {message}").format(message=msg))
        self.pr["phase"].setText(_("error"))
        self.btn_pstop.setEnabled(False)
        self._refresh_pdrives()
        QMessageBox.critical(self, _("Reading failed"), msg)

    def _on_plain_done(self, info: dict) -> None:
        self._tick_plain()
        self._plain_timer.stop()
        self.btn_pstop.setEnabled(False)
        self._refresh_pdrives()
        if info.get("refused"):
            self._plain_log(_("the drive is not reading this disc: {reason} — nothing was "
                              "marked bad; try another drive").format(reason=info["refused"][:100]))
            self.pr["phase"].setText(_("drive not reading"))
            return
        self.pr["phase"].setText(_("stopped — partial image") if info.get("stopped") else _("done"))
        self.pb_plain.setValue(1000)
        self.pres["image"].setText(info["image"])
        self.pres["report"].setText(info["report"])
        self.pres["readable"].setText(
            _("{good:,} of {total:,} sectors ({pct:.4f}%) · unreadable {bad:,} in {ranges:,} ranges").format(
                good=info['good'], total=info['total'],
                pct=100 * info['good'] / max(1, info['total']), bad=info['bad'],
                ranges=info['ranges']))
        for k, v in info["digests"].items():
            self.pres[k].setText(v)
        fs = info.get("fs")
        self.pres["area"].setText(_("{found} sectors — read and imaged to sector {total:,} of "
                                    "{capacity:,}").format(found=fs['found'], total=info['total'],
                                                           capacity=fs['capacity']) if fs else
                                  _("no ISO 9660 / UDF volume found — whole capacity read"))
        self.pres["opens"].setText(info["opens"]["text"])
        self._plain_log(_("image {image} · report {report}").format(image=info['image'],
                                                                     report=info['report']))

    def _poll_drives(self) -> None:
        if self.stack.currentIndex() == P_RESTORE and not self._read_busy():
            self._refresh_drives()
        elif self.stack.currentIndex() == P_READ and not self._read_busy():
            self._refresh_pdrives()

    # ------------------------------------------------------------ helpers
    def _pick_dir_into(self, edit: QLineEdit, title: str) -> None:
        cur = edit.text().strip()
        d = QFileDialog.getExistingDirectory(self, title, cur if cur and Path(cur).is_dir()
                                             else str(Path.home()))
        if d:
            edit.setText(os.path.normpath(d))

    def _refresh_drives(self) -> None:
        r"""Optical drives by device path (\\.\CdRomN): drives without a letter and
        discs Windows could not mount are listed too; the disc is queried with
        SCSI commands only (TEST UNIT READY, GET CONFIGURATION, READ CAPACITY)."""
        from ..discread import optical_devices
        if self._read_busy():
            return
        cur = self.cmb_drive.currentData()
        try:
            devs = optical_devices()
        except Exception as exc:  # noqa: BLE001
            devs = []
            self.lbl_drive.setText(_("drive scan failed: {error}").format(error=exc))
        sig = [(d.path, d.describe()) for d in devs]
        if sig != getattr(self, "_drive_sig", None):
            self._drive_sig = sig
            self.cmb_drive.blockSignals(True)
            self.cmb_drive.clear()
            for d in devs:
                self.cmb_drive.addItem(d.describe(), d.path)
            i = self.cmb_drive.findData(cur)
            self.cmb_drive.setCurrentIndex(i if i >= 0 else 0)
            self.cmb_drive.blockSignals(False)
        self._devices = {d.path: d for d in devs}
        d = self._devices.get(self.cmb_drive.currentData())
        if not devs:
            self.lbl_drive.setText(_("no optical drive found"))
        elif d and d.ready:
            self.lbl_drive.setText(_("Disc present — press Read disc. (Read directly with SCSI "
                                     "commands; the disc does not need to be mounted.)"))
        elif d:
            self.lbl_drive.setText(_("{state} — insert a bdpack disc; the list refreshes "
                                     "by itself.").format(state=reason_text(d.state)))
        self.btn_read.setEnabled(bool(d and d.ready) and not self._read_busy())
        self.btn_direct.setVisible(bool(d and d.transport == "Windows" and d.usb_instance))
        self.btn_giveback.setVisible(bool(d and d.transport == "direct USB"))

    def _usb_switch(self, action: str) -> None:
        """Hands the selected USB drive to WinUSB or gives it back to Windows (UAC prompt)."""
        import threading
        d = getattr(self, "_devices", {}).get(self.cmb_drive.currentData())
        if not d or not d.usb_instance or self._read_busy():
            return
        if action == "winusb":
            text = _("bdpack will bind this USB drive to Windows' own WinUSB driver "
                     "(Microsoft-signed, inbox — no extra driver, no certificate, no test "
                     "signing) and then talk to it directly.\n\n"
                     "Device: {model}\n{instance}\n\n"
                     "While it is in direct mode Windows does not show it as a CD/DVD/BD "
                     "drive (no drive letter, other burning programs cannot see it). "
                     "'Give back to Windows' restores it.\n\nWindows will ask for "
                     "administrator rights. Continue?").format(model=d.model,
                                                               instance=d.usb_instance)
        else:
            text = _("The drive will be given back to Windows (its normal USB storage "
                     "driver is installed again).\n\nDevice: {model}\n{instance}"
                     "\n\nWindows will ask for administrator rights. Continue?").format(
                model=d.model, instance=d.usb_instance)
        if QMessageBox.question(self, _("Drive access"), text) != QMessageBox.Yes:
            return
        self.lbl_drive.setText(_("waiting for the administrator prompt…"))
        self.btn_direct.setEnabled(False)
        self.btn_giveback.setEnabled(False)
        self._usb_result = None

        def work():
            from ..usbswitch import run_elevated
            self._usb_result = run_elevated(action, d.usb_instance)

        threading.Thread(target=work, daemon=True).start()
        self._usb_timer = QTimer(self)
        self._usb_timer.setInterval(500)

        def poll():
            if self._usb_result is None:
                return
            self._usb_timer.stop()
            ok, msg = self._usb_result
            self.btn_direct.setEnabled(True)
            self.btn_giveback.setEnabled(True)
            self._read_log((_("direct USB: ") if action == "winusb" else "Windows: ") + msg)
            if not ok:
                QMessageBox.warning(self, _("Drive access"), msg)
            self._drive_sig = None
            QTimer.singleShot(2500, self._refresh_drives)    # let Windows re-enumerate

        self._usb_timer.timeout.connect(poll)
        self._usb_timer.start()

    def _read_log(self, text: str) -> None:
        self.txt_read_log.appendPlainText(time.strftime("%H:%M:%S ") + text)

    def _read_busy(self) -> bool:
        return any(w is not None and w.isRunning()
                   for w in (getattr(self, "worker_read", None),
                             getattr(self, "worker_restore", None),
                             getattr(self, "worker_rebuild", None),
                             getattr(self, "worker_plain", None)))

    def _image_folder(self) -> Path | None:
        t = self.in_read_out.text().strip()
        if not t:
            self._pick_dir_into(self.in_read_out, _("Folder for disc images"))
            t = self.in_read_out.text().strip()
        return Path(t) if t else None

    # ------------------------------------------------------------ reading
    def _start_read(self, _checked=False, source: tuple | None = None) -> None:
        if self._read_busy():
            return
        if source is None:
            drive = self.cmb_drive.currentData()
            if not drive:
                QMessageBox.information(self, _("No drive"), _("No optical drive was found."))
                return
            source = ("drive", drive)
        out = self._image_folder()
        if out is None:
            return
        self._run_read_worker(source, out)

    def _start_image(self) -> None:
        if self._read_busy():
            return
        img, _unused = QFileDialog.getOpenFileName(self, _("Image to repair"), "",
                                                   _("ISO (*.iso);;All files (*)"))
        if img:
            self._run_read_worker(("image", img), Path(img).parent)

    def _run_read_worker(self, source: tuple, out: Path) -> None:
        from .workers import DiscReadWorker
        self.txt_read_log.clear()
        self.recovery_bar.reset()
        self.pb_need.setValue(1000)
        self.pb_need.setFormat(_("waiting for the RS03 parameters"))
        self._fix_bar_visible(False)
        self.pb_fix.setValue(0)
        self.sector_map.set_map(None)
        self._log_seen = 0
        w = DiscReadWorker(source, out, stop_when_repairable=self.chk_stop_repairable.isChecked(),
                           max_retries=self.spn_retries.value(),
                           threads=self.spn_threads.value(), parent=self)
        w.stats.connect(self._on_read_stats)
        w.status.connect(self._on_read_status)
        w.layout_ready.connect(self._on_layout)
        w.fix_progress.connect(self._on_fix_progress)
        w.finished_read.connect(self._on_read_done)
        w.failed.connect(self._on_read_failed)
        self.worker_read = w
        self.btn_read.setEnabled(False)
        self.btn_open_img.setEnabled(False)
        self.btn_read_stop.setEnabled(True)
        self._read_log(_("start · {kind} {what}").format(
            kind=source[0], what=source[1] if source[0] != 'sim' else ''))
        w.start()
        self._map_timer.start()

    def _stop_read(self) -> None:
        w = self.worker_rebuild
        if w is not None and w.isRunning():
            w.stop()
            return
        if self.worker_read is not None and self.worker_read.isRunning():
            self.worker_read.stop()
            self._read_log(_("stop requested — finishing the current read"))

    def _tick_map(self) -> None:
        w = self.worker_read
        if w is None:
            return
        if w.map is not None and self.sector_map.map is not w.map:
            self.sector_map.set_map(w.map)
        self.sector_map.refresh()
        wait = w.reader.waiting() if w.reader is not None else None
        if wait and wait[1] >= 1.0:              # the drive has not answered yet
            self.rd["phase"].setText(_("waiting for the drive · sector {sector:,} · {s:.0f} s").format(
                sector=wait[0], s=wait[1]))
            self.sector_map.set_cursor(wait[0])

    def _on_layout(self, payload) -> None:
        lay, name = payload
        txt = (_("{name} · image {n:,} sectors").format(name=name, n=lay.image_sectors)
               + (_(" · RS03 roots {roots}, layer {layer:,}").format(roots=lay.roots, layer=lay.layer)
                  if lay.roots else "")
               + (_(" · label {label}").format(label=lay.label) if lay.label else ""))
        self.lbl_drive.setText(txt + (f"\n{lay.note}" if lay.note else ""))
        self._read_log(txt)
        if lay.note:
            self._read_log(lay.note)

    def _on_read_status(self, text: str) -> None:
        import re
        clean = "".join(ch for ch in text if ch.isprintable() and ord(ch) < 0x2500).strip()
        m = re.search(r"(Ecc progress|testing sectors|Ecc block test)\s*:\s*([\d.]+)%", clean)
        if m:                                   # dvdisaster progress: bar + phase, no log line
            label = {"Ecc progress": _("dvdisaster -f · repairing"),
                     "testing sectors": _("dvdisaster -t · testing sectors"),
                     "Ecc block test": _("dvdisaster -t · testing ECC blocks")}[m.group(1)]
            if m.group(1) == "Ecc progress":     # counts down like the bar
                self.rd["phase"].setText(_("{label} · {left:.1f} % left").format(
                    label=label, left=100 - float(m.group(2))))
            else:
                self.rd["phase"].setText(f"{label} {percent(float(m.group(2)))}")
            if m.group(1) != "Ecc progress":    # -f has its own bar (_on_fix_progress)
                self.pb_read.setValue(int(10 * float(m.group(2))))
            return
        if any(k in clean for k in ("repaired sectors:", "Ecc block test", "tested")):
            return                              # long per-block progress lists
        self.rd["phase"].setText(clean[:90])
        self._read_log(clean[:200])

    def _on_read_stats(self, st) -> None:
        from ..discread import fmt_eta
        c = st.counts
        self.rd["phase"].setText(st.phase)
        self.rd["pos"].setText(f"{num(st.pos, ',')} / {num(st.total, ',')} ({percent(100 * st.pos / max(1, st.total))})")
        self.rd["speed"].setText(num(st.mbps, ".1f") + " MB/s")
        self.rd["drive"].setText(_("{speed} · {n} sectors").format(speed=st.speed_label, n=st.block))
        self.rd["good"].setText(num(c.get('good', 0), ","))
        self.rd["missing"].setText(num(c.get('missing', 0) + c.get('skipped', 0), ","))
        self.rd["crc"].setText(num(c.get('CRC error', 0), ","))
        self.rd["repaired"].setText(num(c.get('repaired', 0), ","))
        self.rd["errors"].setText(num(st.errors, ","))
        self.rd["eta"].setText(fmt_eta(st.eta_s) if st.stage == "pass1" else "—")
        done = st.total - c.get("unread", st.total)
        self.pb_read.setValue(int(1000 * done / max(1, st.total)))
        self.recovery_bar.set_values(st.worst_block, st.roots)
        self._set_need_bar(st)
        self.sector_map.set_cursor(st.pos)
        new = st.events[getattr(self, "_log_seen", 0):] if len(st.events) >= getattr(
            self, "_log_seen", 0) else st.events
        for e in new:
            self.txt_read_log.appendPlainText(e)
        self._log_seen = len(st.events)

    def _fix_bar_visible(self, on: bool) -> None:
        for wdg in (self.lbl_fix, self.pb_fix, self.lbl_fix_detail):
            wdg.setVisible(on)

    def _on_fix_progress(self, d: dict) -> None:
        """Live dvdisaster -f progress: bar, rebuilt / lost sectors, rate, elapsed and the
        remaining time measured from the rate so far."""
        from ..discread import fmt_eta
        self._fix_bar_visible(True)
        pct, total, el = d.get("pct"), d.get("total", 0), d.get("elapsed_s", 0.0)
        rebuilt = d.get("rebuilt", 0)
        # counts DOWN like the "still needed" bar: 100 % of the lost sectors at the
        # start, 0 % when dvdisaster has rebuilt every one of them
        if d.get("done"):
            ok = d.get("ok")
            if ok:
                self.pb_fix.setValue(0)
                self.pb_fix.setFormat(_("0 % — all {n:,} lost sectors rebuilt in {time}").format(
                    n=total, time=fmt_eta(el)))
                self.lbl_fix.setText(_("Still to rebuild by dvdisaster — done"))
                self.lbl_fix_detail.setText(_("{threads} threads · {rate:.1f} MB/s").format(
                    threads=d.get('threads'), rate=rebuilt * 2048 / 1e6 / max(el, 1e-6)))
                self.rd["repaired"].setText(num(total, ","))
                self.rd["missing"].setText("0")
            else:
                self.pb_fix.setFormat(_("repair FAILED — see the log"))
                self.lbl_fix.setText(_("Still to rebuild by dvdisaster — repair failed"))
            return
        left_pct = max(0.0, 100.0 - (pct or 0.0))
        left = max(0, total - rebuilt)
        eta = d.get("eta_s")
        self.lbl_fix.setText(_("Still to rebuild by dvdisaster"))
        self.pb_fix.setValue(int(round(10 * left_pct)))
        self.pb_fix.setFormat(_("{pct:.1f} % · {n:,} sectors still to rebuild · ").format(
                                  pct=left_pct, n=left)
                              + (_("about {time} left").format(time=fmt_eta(eta)) if eta is not None
                                 else _("time left: measuring")))
        rate = rebuilt * 2048 / 1e6 / el if el > 0 else 0.0
        self.lbl_fix_detail.setText(_("{done:,} of {total:,} rebuilt · {threads} threads · "
                                      "{rate:.1f} MB/s · elapsed {time}").format(
            done=rebuilt, total=total, threads=d.get('threads'), rate=rate, time=fmt_eta(el)))
        self.rd["repaired"].setText(num(rebuilt, ","))
        self.rd["missing"].setText(num(left, ","))
        self.rd["eta"].setText("—")

    def _need_bar_visible(self, on: bool) -> None:
        self.lbl_need.setVisible(on)
        self.pb_need.setVisible(on)

    def _set_need_bar(self, st) -> None:
        """Share of the reading still needed before dvdisaster can repair: 100 % before
        anything is read, 0 % when every ECC block is within roots (reading stops)."""
        if st.need_sectors is None or not st.need_total:
            return
        pct = 100.0 * st.need_sectors / st.need_total
        self.pb_need.setValue(int(round(10 * pct)))
        self.pb_need.setFormat(
            _("{pct:.1f} % · {n:,} sectors still needed").format(pct=pct, n=st.need_sectors)
            if st.need_sectors
            else _("0 % — enough to repair: reading stops, dvdisaster starts"))

    def _on_read_failed(self, msg: str) -> None:
        self._map_timer.stop()
        self._read_log(_("ERROR: {message}").format(message=msg))
        self.rd["phase"].setText(_("error"))
        self._read_buttons()
        QMessageBox.critical(self, _("Reading failed"), msg)

    def _read_buttons(self) -> None:
        self.btn_read.setEnabled(True)
        self._refresh_drives()
        self.btn_open_img.setEnabled(True)
        self.btn_read_stop.setEnabled(False)

    def _on_read_done(self, info: dict) -> None:
        self._tick_map()
        self._map_timer.stop()
        self._read_buttons()
        if info.get("refused"):
            self._read_log(_("the drive is not reading this disc: {reason} — nothing was "
                             "marked bad; try another drive").format(reason=info["refused"][:100]))
            self.rd["phase"].setText(_("drive not reading"))
            return
        if info.get("not_repairable"):
            st = info.get("stats")
            worst = f"{st.worst_block}/{st.roots}" if st is not None else "?"
            self._read_log(_("reading finished but NOT repairable yet (worst ECC block "
                             "{worst}) — dvdisaster was not started; read the disc again "
                             "with another drive to collect more sectors · image {image}").format(
                worst=worst, image=info['image']))
            self.rd["phase"].setText(_("not repairable yet"))
            return
        if info.get("stopped"):
            self._read_log(_("stopped — partial image kept: {image} (Read disc "
                             "continues where it stopped only for the same file)").format(
                image=info['image']))
            self.rd["phase"].setText(_("stopped"))
            return
        ok = info.get("fix_ok")
        self.rd["phase"].setText(_("repaired — all sectors") if ok else _("repair FAILED"))
        self._read_log(info.get("repaired", "") or "")
        self._read_log((_("dvdisaster: all sectors repaired") if ok else
                        _("dvdisaster could NOT repair every sector — read the disc again "
                          "(other drive, cleaned disc) to collect more sectors"))
                       + _(" · image {image}").format(image=info['image']))
        if self.worker_read and self.worker_read.map is not None:
            from ..discread import REPAIRED
            self.rd["repaired"].setText(num(int((self.worker_read.map == REPAIRED).sum()), ","))
            self.rd["crc"].setText(num(info.get('crc', 0), ","))
        if ("disc" in info or "parity" in info) and ok:
            if info["discs"] != self.disc_count or info.get("case", "") != self._set_case:
                if self.disc_count:                     # another set: do not mix the two
                    self._read_log(_("this disc belongs to another set — the list starts again"))
                self.disc_images, self.parity_images = {}, {}
                self.parity_count = 0
                self.rebuilt = set()
            self.disc_count = info["discs"]
            self.parity_count = max(self.parity_count, info.get("parity_count", 0))
            if "parity" in info:
                self.parity_images[info["parity"]] = info["image"]
            else:
                self.disc_images[info["disc"]] = info["image"]
                self.rebuilt.discard(info["disc"])
            self._fill_disc_set(info.get("case", ""))
        elif "manifest_error" in info:
            self._read_log(_("manifest.json could not be read: {error}").format(
                error=info["manifest_error"]))

    def _fill_disc_set(self, case: str) -> None:
        self._set_case = case
        n, m = self.disc_count, self.parity_count
        t = self.tbl_set
        t.setRowCount(n + m)
        left = [i for i in range(1, n + 1) if i not in self.disc_images]
        for i in range(1, n + 1):
            img = self.disc_images.get(i)
            for c, val in enumerate([f"{i} / {n}",
                                     _("rebuilt from parity — hash matches") if i in self.rebuilt
                                     else _("read and repaired") if img else
                                     _("not read yet — insert this disc"), img or ""]):
                t.setItem(i - 1, c, QTableWidgetItem(val))
        for k in range(1, m + 1):
            img = self.parity_images.get(k)
            for c, val in enumerate([_("Parity {k}").format(k=k), _("read and repaired") if img
                                     else _("needed only if a disc is lost"), img or ""]):
                t.setItem(n + k - 1, c, QTableWidgetItem(val))
        t.setFixedHeight(46 + 34 * max(1, n + m))
        have = len(self.parity_images)
        busy = self._read_busy()
        self.btn_restore_files.setEnabled(not left and not busy)
        self.btn_rebuild.setVisible(bool(left) and m > 0)
        self.btn_rebuild.setEnabled(0 < len(left) <= have and not busy)
        if not left:
            text = _("Case {case}: all {n} disc(s) ready — restore the files.").format(
                case=case, n=n)
        else:
            text = _("Case {case}: insert disc {i} of {n} and press Read disc.").format(
                case=case, i=left[0], n=n)
            which = ", ".join(str(i) for i in left)
            if m and len(left) <= have:
                text += " " + _("If disc {which} is lost: press Rebuild missing disc.").format(
                    which=which)
            elif m and len(left) <= m:
                text += " " + _("If disc {which} is lost: read {more} parity disc(s) "
                                "instead.").format(which=which, more=len(left) - have)
            elif m:
                text += " " + _("Up to {m} lost disc(s) can be rebuilt from parity.").format(m=m)
        self.lbl_restore_state.setText(text)

    # ------------------------------------------------------------ rebuilding a lost disc
    def _start_rebuild(self) -> None:
        from .workers import RebuildWorker
        if self._read_busy():
            return
        out = Path(next(iter(self.parity_images.values()))).parent
        w = RebuildWorker(self.disc_images, self.parity_images, out, parent=self)
        w.progress.connect(self._on_rebuild_progress)
        w.finished_ok.connect(self._on_rebuilt)
        w.failed.connect(self._on_rebuild_failed)
        w.cancelled.connect(lambda: self._rebuild_ended(_("rebuild stopped")))
        self.worker_rebuild = w
        self.btn_rebuild.setEnabled(False)
        self.btn_read.setEnabled(False)
        self.btn_open_img.setEnabled(False)
        self.btn_read_stop.setEnabled(True)
        self._read_log(_("rebuilding the missing disc(s) from parity …"))
        w.start()

    def _on_rebuild_progress(self, frac: float, speed: float, eta) -> None:
        self.pb_restore.setValue(int(1000 * frac))
        self.lbl_restore_state.setText(_("rebuilding: {left} left · {speed}/s · {eta}").format(
            left=percent(100 * (1 - frac)), speed=fmt_bytes(speed),
            eta=_("remaining {time}").format(time=fmt_duration(eta)) if eta is not None
            else _("measuring the remaining time")))

    def _rebuild_ended(self, log: str) -> None:
        self.worker_rebuild.wait()                  # emitted from run(): let the thread end
        self._read_log(log)
        self._read_buttons()
        self.pb_restore.setValue(0)
        self._fill_disc_set(self._set_case)

    def _on_rebuilt(self, made: dict) -> None:
        for i, p in made.items():
            self.disc_images[i] = str(p)
            self.rebuilt.add(i)
        self._rebuild_ended("\n".join(
            _("disc {i} rebuilt from parity, hash matches: {path}").format(i=i, path=p)
            for i, p in sorted(made.items())))

    def _on_rebuild_failed(self, msg: str) -> None:
        self._rebuild_ended(_("ERROR: {message}").format(message=msg))
        QMessageBox.critical(self, _("Rebuild failed"), msg)

    # ------------------------------------------------------------ restoring
    def _start_restore_files(self) -> None:
        from .workers import RestoreWorker
        if self._read_busy():
            return
        target = QFileDialog.getExistingDirectory(self, _("Restore the files into"))
        if not target:
            return
        images = [self.disc_images[i] for i in sorted(self.disc_images)]
        w = RestoreWorker(images, target, parent=self)
        w.progress.connect(self._on_restore_progress)
        w.finished_restore.connect(self._on_restore_done)
        w.failed.connect(lambda m: (self.lbl_restore_state.setText(
            _("restore FAILED: {error}").format(error=m)),
                                    self.btn_restore_files.setEnabled(True)))
        self.worker_restore = w
        self.btn_restore_files.setEnabled(False)
        self.lbl_restore_state.setText(_("restoring…"))
        w.start()

    def _on_restore_progress(self, text: str, frac: float) -> None:
        self.pb_restore.setValue(int(1000 * frac))
        self.lbl_restore_state.setText(text[:140])

    def _on_restore_done(self, results: list) -> None:
        t = self.tbl_restored
        t.setRowCount(len(results))
        for r, x in enumerate(results):
            res = (_("OK — hash matches the manifest") if x.ok and x.expected else
                   _("restored — NOT verified (no hash)") if x.ok else _("HASH MISMATCH"))
            for c, val in enumerate([x.name, fmt_bytes(x.size),
                                     f"{x.alg} {x.actual}" if x.alg else x.actual,
                                     res + (f" · {x.note}" if x.note else "")]):
                it = QTableWidgetItem(val)
                if c == 3:
                    it.setForeground(QColor("#1f8f5f" if x.ok and x.expected else
                                            "#b7791f" if x.ok else "#c23b3b"))
                t.setItem(r, c, it)
        t.setFixedHeight(46 + 34 * max(1, len(results)))
        ok = all(x.ok for x in results)
        self.lbl_restore_state.setText(
            _("{n} file(s) restored · ").format(n=len(results))
            + (_("every hash matches") if ok else _("SEE THE MISMATCHES"))
            + _(" · log: restore_log.txt in the target folder"))
        self.btn_restore_files.setEnabled(True)
