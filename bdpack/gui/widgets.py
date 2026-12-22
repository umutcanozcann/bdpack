"""bdpack GUI — reusable visual components."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QProgressBar, QSizePolicy, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..i18n import N_, _, num, percent, upper

MONO = "font-family: Consolas, 'Cascadia Mono', monospace; font-size: 11px;"


def fmt_bytes(n: float) -> str:
    for unit, k in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if abs(n) >= k:
            return f"{num(n / k, '.2f')} {unit}"
    return f"{int(n)} B"


def fmt_duration(sec: float) -> str:
    sec = max(0, int(round(sec)))
    if sec < 60:
        return _("{sec} s").format(sec=sec)
    if sec < 3600:
        return _("{m} min").format(m=sec // 60)
    h, m = divmod(sec // 60, 60)
    return _("{h} h {m:02d} min").format(h=h, m=m)


def fmt_clock(sec: float) -> str:
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def card(title: str = "") -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    shadow = QGraphicsDropShadowEffect(f)
    shadow.setBlurRadius(18)
    shadow.setOffset(0, 2)
    shadow.setColor(QColor(17, 28, 48, 22))
    f.setGraphicsEffect(shadow)
    lay = QVBoxLayout(f)
    lay.setContentsMargins(18, 14, 18, 16)
    lay.setSpacing(9)
    lay.setAlignment(Qt.AlignTop)
    if title:
        t = QLabel(upper(title))
        t.setObjectName("cardTitle")
        lay.addWidget(t)
    return f, lay


def hint(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("hint")
    lab.setWordWrap(True)
    return lab


def mono(text: str = "") -> QLabel:
    lab = QLabel(text)
    lab.setStyleSheet(MONO)
    return lab


def stat(label: str, value: str = "", color: str | None = None) -> tuple[QWidget, QLabel]:
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 2, 0, 2)
    a = QLabel(label)
    a.setObjectName("rowLabel")
    b = QLabel(value)
    b.setObjectName("statValue")
    if color:
        b.setStyleSheet(f"color:{color};font-weight:650;")
    h.addWidget(a)
    h.addStretch(1)
    h.addWidget(b)
    return w, b


def table(headers: list[str], rows: list[list[str]], numeric: set[int] = frozenset(),
          stretch_col: int = 0) -> QTableWidget:
    from PySide6.QtWidgets import QHeaderView

    t = QTableWidget(len(rows), len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setSelectionMode(QTableWidget.NoSelection)
    t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setShowGrid(False)
    t.setWordWrap(False)
    t.verticalHeader().setDefaultSectionSize(34)
    t.setAlternatingRowColors(True)
    t.setFocusPolicy(Qt.NoFocus)
    t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    t.horizontalHeader().setHighlightSections(False)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setSectionResizeMode(stretch_col, QHeaderView.Stretch)
    for r, values in enumerate(rows):
        for c, v in enumerate(values):
            it = QTableWidgetItem(v)
            if c in numeric:
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            t.setItem(r, c, it)
    t.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    t.setFixedHeight(46 + 34 * max(1, len(rows)))
    return t


class StepRow(QWidget):
    """A single step of the pipeline: status dot + mini progress bar + text on the right."""

    def __init__(self, name: str, detail: str = "", parent=None):
        super().__init__(parent)
        self._name = name
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 5, 0, 5)
        h.setSpacing(10)

        self.dot = QLabel("○")
        self.dot.setObjectName("dotIdle")
        self.dot.setFixedWidth(16)
        self.dot.setAlignment(Qt.AlignCenter)
        h.addWidget(self.dot)

        col = QVBoxLayout()
        col.setSpacing(4)
        top = QHBoxLayout()
        self.name = QLabel(name)
        self.name.setObjectName("stageName")
        top.addWidget(self.name)
        top.addStretch(1)
        self.right = QLabel(detail)
        self.right.setStyleSheet(MONO + "color: palette(mid);")
        top.addWidget(self.right)
        col.addLayout(top)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(5)
        col.addWidget(self.bar)
        h.addLayout(col, 1)

    def set_state(self, state: str, fraction: float | None = None,
                  right: str | None = None) -> None:
        self.dot.setText({"ok": "✓", "run": "●", "idle": "○"}.get(state, "○"))
        self.dot.setObjectName({"ok": "dotOk", "run": "dotRun", "idle": "dotIdle"}[state])
        # the style must be re-applied when objectName changes
        self.dot.style().unpolish(self.dot)
        self.dot.style().polish(self.dot)
        if fraction is not None:
            pct = max(0.0, min(1.0, fraction))
            self.bar.setValue(int(pct * 1000))
            self.bar.setObjectName("ok" if pct >= 0.999 else "")
            self.bar.style().unpolish(self.bar)
            self.bar.style().polish(self.bar)
        if right is not None:
            self.right.setText(right)


class DiscBar(QWidget):
    """Segmented progress bar showing the whole disc set."""

    def __init__(self, count: int, parent=None):
        super().__init__(parent)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        self.bars: list[QProgressBar] = []
        for _i in range(max(count, 1)):
            b = QProgressBar()
            b.setRange(0, 1000)
            b.setValue(0)
            b.setTextVisible(False)
            b.setFixedHeight(8)
            h.addWidget(b, 1)
            self.bars.append(b)

    def set_progress(self, index: int, fraction: float) -> None:
        for i, b in enumerate(self.bars):
            if i < index:
                b.setValue(1000)
            elif i == index:
                b.setValue(int(max(0.0, min(1.0, fraction)) * 1000))
            else:
                b.setValue(0)


class ProgressPanel(QWidget):
    """Long-job progress panel: stage rows, big bar, session summary, log.

    Remaining time is computed ONLY from the measured speed (remaining bytes of
    the current stage ÷ the measured speed of that stage); no estimate is shown
    for later stages.
    """

    def __init__(self, steps: list[tuple[str, str]], info: str, disc_bar: bool = False,
                 workers: bool = False, parent=None):
        super().__init__(parent)
        import time as _t
        from PySide6.QtWidgets import QPushButton
        self._time = _t
        # "parity" is not a per-disc stage: it runs once, after the data discs
        self.keys = [k for k, _n in steps if k != "parity"]
        self.names = dict(steps)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 18, 24, 24)
        v.setSpacing(14)
        banner = hint(info)
        banner.setObjectName("infoBox")
        v.addWidget(banner)

        top = QHBoxLayout()
        top.setSpacing(14)
        c1, l1 = card(_("Progress"))
        self.lbl_stage = QLabel(_("ready"))
        self.lbl_stage.setObjectName("stageName")
        l1.addWidget(self.lbl_stage)
        self.big = QProgressBar()
        self.big.setObjectName("big")
        self.big.setRange(0, 1000)
        self.big.setTextVisible(False)
        l1.addWidget(self.big)
        self.lbl_file = QLabel(_("file: —"))
        l1.addWidget(self.lbl_file)
        self.lbl_bytes = mono("—")
        l1.addWidget(self.lbl_bytes)
        self.lbl_io = QLabel("")
        self.lbl_io.setObjectName("statValue")
        self.lbl_io.setVisible(False)
        l1.addWidget(self.lbl_io)
        r = QHBoxLayout()
        self.lbl_pct = QLabel(percent(0))
        self.lbl_pct.setObjectName("bigPct")
        self.lbl_eta = QLabel(_("stage remaining: —"))
        self.lbl_eta.setObjectName("bigEta")
        r.addWidget(self.lbl_pct)
        r.addStretch(1)
        r.addWidget(self.lbl_eta)
        l1.addLayout(r)
        self.discbar = None
        self._disc_lay = l1
        self._has_discs = disc_bar
        if disc_bar:
            self.lbl_disc = QLabel(_("disc —"))
            self.lbl_disc.setObjectName("rowLabel")
            l1.addWidget(self.lbl_disc)
            self.discbar = DiscBar(1)
            l1.addWidget(self.discbar)

        c2, l2 = card(_("Session"))
        st, self.v_elapsed = stat(_("Elapsed"), "00:00:00")
        l2.addWidget(st)
        st, self.v_speed = stat(_("Current speed"), "—")
        l2.addWidget(st)
        st, self.v_state = stat(_("Status"), _("waiting"))
        l2.addWidget(st)
        self.btn_start = QPushButton(_("Start"))
        self.btn_start.setObjectName("primary")
        l2.addWidget(self.btn_start)
        hb = QHBoxLayout()
        self.btn_stop = QPushButton(_("Stop"))
        self.btn_stop.setObjectName("danger")
        self.btn_stop.setEnabled(False)
        hb.addWidget(self.btn_stop)
        self.btn_open = QPushButton(_("Open output folder"))
        hb.addWidget(self.btn_open)
        l2.addLayout(hb)
        top.addWidget(c1, 3)
        top.addWidget(c2, 2)
        v.addLayout(top)

        self.wgrid = None
        if workers:
            cw, lw = card(_("Parallel workers"))
            self.lbl_workers = QLabel("—")
            self.lbl_workers.setObjectName("statValue")
            lw.addWidget(self.lbl_workers)
            self.wgrid = WorkerGrid()
            lw.addWidget(self.wgrid)
            self._wcard = cw
        c3, l3 = card(_("Stages"))
        self.steps: dict[str, StepRow] = {}
        for key, label in steps:
            sr = StepRow(label, _("waiting"))
            self.steps[key] = sr
            l3.addWidget(sr)
        v.addWidget(c3)
        if self.wgrid is not None:
            v.addWidget(self._wcard)

        c4, l4 = card(_("Log"))
        self.log = QLabel("")
        self.log.setObjectName("logView")
        self.log.setWordWrap(True)
        self.log.setMinimumHeight(96)
        self.log.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.log.setTextInteractionFlags(Qt.TextSelectableByMouse)
        l4.addWidget(self.log)
        v.addWidget(c4)
        v.addStretch(1)
        self._lines: list[str] = []
        from PySide6.QtCore import QTimer
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._on_tick)
        self._last_event = 0.0
        self.reset()

    def _on_tick(self) -> None:
        """Once per second even without events: elapsed time and the 'waiting for data' notice."""
        if not self.t0:
            return
        now = self._time.time()
        self.v_elapsed.setText(fmt_clock(now - self.t0))
        idle = now - (self._last_event or self.t0)
        if idle >= 5:
            self.lbl_eta.setText(_("waiting for data ({s} s) — disk may be slow/busy").format(
                s=int(idle)))

    def reset(self, discs: int = 1, parity: bool = False) -> None:
        self.t0 = None
        if "parity" in self.steps:
            self.steps["parity"].setVisible(parity)
        self._mark = None
        self._last_overall = 0.0
        self.big.setValue(0)
        self.lbl_pct.setText(percent(0))
        self.lbl_stage.setText(_("ready"))
        self.lbl_file.setText(_("file: —"))
        self.lbl_bytes.setText("—")
        self.lbl_eta.setText(_("stage remaining: —"))
        self.v_elapsed.setText("00:00:00")
        self.v_speed.setText("—")
        self.v_state.setText(_("waiting"))
        self.lbl_io.setText("")
        self.lbl_io.setVisible(False)
        for sr in self.steps.values():
            sr.set_state("idle", 0.0, _("waiting"))
        if self._has_discs:
            self._disc_lay.removeWidget(self.discbar)
            self.discbar.deleteLater()
            self.discbar = DiscBar(max(1, discs))
            self._disc_lay.addWidget(self.discbar)
            self.lbl_disc.setText(_("disc {i} / {n}").format(i=0, n=discs))
        self._lines = []
        self.log.setText("")
        if getattr(self, "wgrid", None) is not None:
            self.wgrid.set_workers([])
            self.lbl_workers.setText("—")

    def started(self) -> None:
        self.t0 = self._time.time()
        self._last_event = self.t0
        self._tick.start()
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.btn_stop.setText(_("Stop"))
        self.v_state.setText(_("running"))

    def finished(self, state: str) -> None:
        self._tick.stop()
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setText(_("Stop"))
        self.v_state.setText(_(state))

    def add_log(self, line: str) -> None:
        self._lines.append(line)
        self.log.setText("\n".join(self._lines[-8:]))

    def update(self, p) -> None:
        if p.stage not in self.steps:
            return
        self._last_event = self._time.time()
        par = p.stage == "parity"
        idx = 0 if par else self.keys.index(p.stage)
        frac = 0.0 if p.fraction is None else max(0.0, min(1.0, p.fraction))
        n = len(self.keys)
        disc_total = max(1, getattr(p, "disc_total", 1))
        within = frac * 0.3 if par else (idx + frac) / n
        overall = ((p.disc - 1) + within) / disc_total if self._has_discs else within
        overall = max(overall, self._last_overall)          # the bar never goes backwards
        self._last_overall = overall
        self.big.setValue(int(overall * 1000))
        self.lbl_pct.setText(percent(overall * 100))
        self.lbl_stage.setText(_(self.names[p.stage]) + (
            _(" · disc {i}/{n}").format(i=p.disc, n=disc_total) if self._has_discs else ""))
        if par:
            self.steps["parity"].set_state("ok" if frac >= 1.0 else "run", frac,
                                           _("done") if frac >= 1.0 else percent(frac * 100))
        for i, k in enumerate(self.keys):
            if par or i < idx:                    # parity runs after every data disc
                self.steps[k].set_state("ok", 1.0, _("done"))
            elif i == idx:
                self.steps[k].set_state(
                    "run", frac if p.fraction is not None else None,
                    _("running…") if p.fraction is None
                    else percent(frac * 100))
            else:
                self.steps[k].set_state("idle", 0.0, _("waiting"))
        if self._has_discs:
            self.discbar.set_progress(p.disc - 1, within)
            self.lbl_disc.setText(_("disc {i} / {n}").format(i=p.disc, n=disc_total))
        if getattr(p, "file", ""):
            self.lbl_file.setText(_("file: {name}").format(name=p.file))
        bt = getattr(p, "bytes_total", 0)
        bd = min(getattr(p, "bytes_done", 0), bt) if bt else 0
        sp = getattr(p, "speed_bps", 0.0)
        now = self._time.time()
        mk = self._mark
        if bt and not sp and mk and mk[2] == p.stage and bd >= mk[0] and now - mk[1] >= 0.5:
            sp = (bd - mk[0]) / (now - mk[1])
        if bt and (not mk or mk[2] != p.stage or now - mk[1] >= 2):
            self._mark = (bd, now, p.stage)
        if bt:
            self.lbl_bytes.setText(f"{fmt_bytes(bd)} / {fmt_bytes(bt)}"
                                   + (f"  ·  {fmt_bytes(sp)}/s" if sp else ""))
        if sp > 1e5:
            self.v_speed.setText(f"{fmt_bytes(sp)}/s")
            if bt:
                self.lbl_eta.setText(_("stage remaining {time}").format(
                    time=fmt_duration((bt - bd) / sp)))
        else:
            self.lbl_eta.setText(_("stage remaining: measuring"))
        if self.t0:
            self.v_elapsed.setText(fmt_clock(now - self.t0))
        ob = getattr(p, "out_bytes", 0)
        if p.stage == "zip" and ob and bd:
            # read (source) → written (ZIP). Because running workers have not yet
            # written all their data to disk, the current ratio may look slightly optimistic.
            r_ = ob / bd
            self.lbl_io.setVisible(True)
            self.lbl_io.setText(_(
                "read {read}  →  compressed {out}  ·  current ratio {ratio:.3f}  ·  "
                "{smaller:.1f}% smaller  ·  {saved} saved").format(
                read=fmt_bytes(bd), out=fmt_bytes(ob), ratio=r_, smaller=(1 - r_) * 100,
                saved=fmt_bytes(max(0, bd - ob))))
        ws = getattr(p, "workers", None)
        if self.wgrid is not None and ws is not None:
            self.wgrid.set_workers(ws)
            tot = sum(w["speed"] for w in ws)
            avg = tot / len(ws) if ws else 0.0
            self.lbl_workers.setText(_(
                "{n} workers running  ·  {done} / {total} parts done  ·  "
                "total {mbps:.1f} MB/s  ·  avg {avg:.2f} MB/s per worker").format(
                n=len(ws), done=p.chunks_done, total=p.chunks_total, mbps=tot / 1e6,
                avg=avg / 1e6))


class DiscPlanChart(QWidget):
    """Draws the chosen disc plan: each disc = one horizontal bar.

    Blue = compressed data (ZIP parts), green = RS03 ECC (all remaining space),
    thin grey strip = ISO file system + restore kit share.
    The bar length is the whole medium (BD-R / DVD±R); proportions are to scale.
    """

    DATA = "#2f6fdb"
    ECC = "#1f8f5f"
    PAY = "#c3cad6"
    PARITY = "#8a5bd6"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.disks: list[dict] = []
        self.medium = 1
        self.pay = 0
        self.setMinimumHeight(80)

    def set_plan(self, disks: list[dict], medium_bytes: int, pay_bytes: int) -> None:
        self.disks = list(disks)
        self.medium = max(1, medium_bytes)
        self.pay = pay_bytes
        self.setMinimumHeight(40 + 58 * max(1, len(self.disks)))
        self.update()

    def paintEvent(self, _ev) -> None:  # noqa: N802
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QFont, QPainter, QPen

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        if not self.disks:
            p.setPen(QColor("#6a7385"))
            p.drawText(self.rect(), Qt.AlignCenter,
                       _("The disc plan appears here once compression finishes."))
            return
        left, right = 92, 16
        bar_w = max(50, w - left - right)
        f = QFont(self.font())
        y = 8
        for i, d in enumerate(self.disks, 1):
            data, ecc = d["data_bytes"], d["ecc_bytes"]
            # label
            f.setBold(True)
            p.setFont(f)
            p.setPen(QColor("#18202e"))
            p.drawText(QRectF(0, y, left - 8, 26), Qt.AlignVCenter | Qt.AlignLeft,
                       _("Parity {k}").format(k=d["parity"]) if d.get("parity")
                       else _("Disc {i}").format(i=i))
            # bar
            x = left
            parts = [(data, self.PARITY if d.get("parity") else self.DATA), (self.pay, self.PAY), (ecc, self.ECC)]
            p.setPen(Qt.NoPen)
            total = sum(v for v, _ in parts) or 1
            scale = bar_w / max(self.medium, total)
            for val, col in parts:
                seg = val * scale
                if seg <= 0:
                    continue
                p.setBrush(QColor(col))
                p.drawRect(QRectF(x, y + 2, seg, 22))
                x += seg
            p.setPen(QPen(QColor("#cfd6e2"), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(left, y + 2, bar_w, 22), 4, 4)
            # caption
            f.setBold(False)
            p.setFont(f)
            p.setPen(QColor("#39445a"))
            txt = _("{data} parity  ·  ≈{ecc} ECC  ·  roots {roots} (repairs {roots} unreadable "
                    "sectors per block)  ·  redundancy {red:.0f}%").format(
                data=fmt_bytes(data), ecc=fmt_bytes(ecc), roots=d["roots"],
                red=d["redundancy_pct"]) if d.get("parity") else _("{data} data  ·  ≈{ecc} ECC  ·  roots {roots} (repairs {roots} unreadable "
                    "sectors per block)  ·  redundancy {red:.0f}%").format(
                data=fmt_bytes(data), ecc=fmt_bytes(ecc), roots=d["roots"],
                red=d["redundancy_pct"])
            p.drawText(QRectF(left, y + 27, bar_w, 20), Qt.AlignVCenter | Qt.AlignLeft, txt)
            y += 58
        p.end()


class ScaledImage(QLabel):
    """Image that shrinks to the available width (keeps aspect ratio, never upscales).

    Used for the disc map: a fixed 1200 px pixmap would force a horizontal scroll
    bar in narrow windows. The minimum height follows the scaled image so the
    layout never squeezes it under the widgets below.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._orig = None
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)

    def clear_image(self, text: str) -> None:
        """Shows a one-line message instead of an image."""
        from PySide6.QtGui import QPixmap
        self._orig = None
        self._shown = None
        self.setPixmap(QPixmap())
        self.setText(text)
        self.setWordWrap(True)
        self.setFixedHeight(48)

    def set_image(self, pm) -> None:
        self._orig = pm
        self._shown = None          # new image: always repaint, even at the same size
        self._rescale()

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._rescale()

    def _rescale(self) -> None:
        if self._orig is None or self._orig.isNull():
            return
        w = self.width()
        pm = self._orig
        if 0 < w < pm.width():
            pm = pm.scaledToWidth(w, Qt.SmoothTransformation)
        key = (self._orig.cacheKey(), pm.width())
        if getattr(self, "_shown", None) != key:
            self.setPixmap(pm)
            self._shown = key
        if self.height() != pm.height():
            self.setFixedHeight(pm.height())


class Legend(QWidget):
    """Chart legend: colour box + text; wraps to further lines in a narrow window."""

    GAP_X, GAP_Y = 16, 6

    def __init__(self, items: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self.items: list[QWidget] = []
        for color, text in items:
            item = QWidget(self)
            h = QHBoxLayout(item)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(8)
            box = QLabel()
            box.setFixedSize(12, 12)
            box.setStyleSheet(f"background:{color}; border-radius:3px;")
            h.addWidget(box)
            lab = QLabel(_(text))         # translated here: callers pass N_() tables too
            lab.setObjectName("hint")
            h.addWidget(lab)
            self.items.append(item)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFixedHeight(18)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._place()

    def showEvent(self, ev) -> None:  # noqa: N802  (the style sheet's font is known now)
        super().showEvent(ev)
        self._place()

    def _place(self) -> None:
        x = y = line = 0
        for item in self.items:
            size = item.sizeHint()
            if x and x + size.width() > self.width():
                x, y, line = 0, y + line + self.GAP_Y, 0
            item.setGeometry(x, y, size.width(), size.height())
            x += size.width() + self.GAP_X
            line = max(line, size.height())
        if self.height() != y + line:
            self.setFixedHeight(y + line)


class ToggleLabel(QLabel):
    """Wrapping text of a check box (QCheckBox itself cannot wrap); a click toggles it."""

    def __init__(self, text: str, check, parent=None):
        super().__init__(text, parent)
        self._check = check
        check.setAccessibleName(text)
        self.setWordWrap(True)

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.LeftButton and self.rect().contains(ev.position().toPoint()):
            self._check.click()


class RecoveryBar(QWidget):
    """Live RS03 repair margin: how many more lost sectors the worst ECC block can take.

    full  = no damage; the bar drops as the worst ECC block approaches `roots`;
    empty = the worst block has reached `roots`; red over-limit hatch = not yet
    repairable (later passes retry exactly those blocks).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.roots = None
        self.worst = None
        self.history: list[float] = []
        self.setMinimumHeight(78)

    def set_values(self, worst: int | None, roots: int | None) -> None:
        self.worst, self.roots = worst, roots
        if worst is not None and roots:
            self.history.append(max(-0.25, (roots - worst) / roots))
            self.history = self.history[-400:]
        self.update()

    def reset(self) -> None:
        self.worst = self.roots = None
        self.history = []
        self.update()

    def paintEvent(self, _ev) -> None:  # noqa: N802
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        bar = QRectF(0, 22, w, 24)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#eef1f6"))
        p.drawRoundedRect(bar, 6, 6)
        f = QFont(self.font())
        f.setBold(True)
        p.setFont(f)
        if self.roots is None or self.worst is None:
            p.setPen(QColor("#6a7385"))
            p.drawText(QRectF(0, 0, w, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       _("Repair margin (RS03): waiting for data"))
            p.end()
            return
        margin = (self.roots - self.worst) / self.roots
        col = ("#3bb273" if margin > 0.5 else "#e0a100" if margin > 0.2 else
               "#e5731b" if margin >= 0 else "#d64541")
        if margin > 0:
            p.setBrush(QColor(col))
            p.drawRoundedRect(QRectF(0, 22, w * margin, 24), 6, 6)
        elif margin < 0:
            p.setBrush(QColor("#d64541"))
            p.drawRoundedRect(bar, 6, 6)
        p.setPen(QColor(col))
        if margin >= 0:
            txt = _("Repair margin {pct:.0f}% — worst ECC block {worst}/{roots} lost · "
                    "{more} more sectors per block can be lost").format(
                pct=margin * 100, worst=self.worst, roots=self.roots,
                more=self.roots - self.worst)
        else:
            txt = _("NOT repairable yet — worst ECC block {worst}/{roots}: {over} over the "
                    "limit; those blocks are re-read later").format(
                worst=self.worst, roots=self.roots, over=self.worst - self.roots)
        # narrow window: a shorter wording, then elided — the full text stays as tooltip
        from PySide6.QtGui import QFontMetrics
        fm = QFontMetrics(f)
        self.setToolTip(txt)
        if fm.horizontalAdvance(txt) > w:
            txt = (_("Repair margin {pct:.0f}% · worst ECC block {worst}/{roots}").format(
                       pct=margin * 100, worst=self.worst, roots=self.roots)
                   if margin >= 0 else
                   _("NOT repairable yet · worst ECC block {worst}/{roots} (+{over})").format(
                       worst=self.worst, roots=self.roots, over=self.worst - self.roots))
            txt = fm.elidedText(txt, Qt.ElideRight, int(w))
        p.drawText(QRectF(0, 0, w, 20), Qt.AlignLeft | Qt.AlignVCenter, txt)
        # history sparkline under the bar
        if len(self.history) > 1:
            y0, hh = 52, max(10, h - 54)
            path = QPainterPath()
            for i, v in enumerate(self.history):
                x = w * i / (len(self.history) - 1)
                y = y0 + hh * (1 - max(0.0, v))
                path.moveTo(QPointF(x, y)) if i == 0 else path.lineTo(QPointF(x, y))
            p.setPen(QPen(QColor("#8a93a6"), 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        p.end()


class SectorMap(QWidget):
    """Live sector map of a disc read (dvdisaster style rings of segments).

    Segments have equal arc length on rings of equal width, so every segment
    covers the same area — and on a CLV disc the same number of sectors. The
    spiral order is kept: innermost ring first, each ring clockwise from 12
    o'clock. A segment takes the colour of its worst sector; grey until all of
    its sectors have been read.
    """

    # priority per state (discread: UNREAD, GOOD, CRC, MISSING, REPAIRED, SKIPPED)
    PRIO = (2, 0, 3, 4, 1, 2)
    COLORS = ("#3bb273", "#2f6fdb", "#e2e6ee", "#f2b705", "#d64541")   # by priority
    LEGEND = [("#3bb273", N_("Good sectors")), ("#f2b705", N_("Sectors with CRC errors")),
              ("#d64541", N_("Missing sectors")), ("#2f6fdb", N_("Repaired by dvdisaster")),
              ("#e2e6ee", N_("Not read yet"))]           # translated by Legend

    def __init__(self, parent=None):
        super().__init__(parent)
        self.map = None
        self.cursor = -1
        self.segments = 2400
        self._paths = []
        self._starts = None
        self._seg_prio = None
        self._geom = None
        self.setMinimumSize(360, 360)

    def set_map(self, arr) -> None:
        self.map = arr
        self._starts = None
        self.refresh()

    def set_cursor(self, sector: int) -> None:
        self.cursor = sector

    def refresh(self) -> None:
        import numpy as np
        if self.map is None or self.map.size == 0:
            self._seg_prio = None
            self.update()
            return
        n = self.map.size
        if self._starts is None or self._starts[-1] >= n:
            self._starts = (np.arange(self.segments, dtype=np.int64) * n) // self.segments
        prio = np.asarray(self.PRIO, np.uint8)[self.map]
        self._seg_prio = np.maximum.reduceat(prio, self._starts)
        self.update()

    def _build(self, w: int, h: int) -> None:
        import math

        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QPainterPath
        side = min(w, h) - 8
        cx, cy = w / 2, h / 2
        r_out = side / 2
        r_in = r_out * 0.22
        rings = 26
        width = (r_out - r_in) / rings
        mids = [r_in + (i + 0.5) * width for i in range(rings)]
        total_len = sum(2 * math.pi * m for m in mids)
        per = [max(6, round(self.segments * 2 * math.pi * m / total_len)) for m in mids]
        per[-1] += self.segments - sum(per)                 # exact total
        paths = []
        for i, cnt in enumerate(per):
            r1, r2 = r_in + i * width + 0.6, r_in + (i + 1) * width - 0.6
            step = 360.0 / cnt
            for k in range(cnt):
                a0 = 90 - k * step                           # clockwise from 12 o'clock
                p = QPainterPath()
                p.arcMoveTo(QRectF(cx - r2, cy - r2, 2 * r2, 2 * r2), a0)
                p.arcTo(QRectF(cx - r2, cy - r2, 2 * r2, 2 * r2), a0, -step + 0.35)
                p.arcTo(QRectF(cx - r1, cy - r1, 2 * r1, 2 * r1), a0 - step + 0.35, step - 0.35)
                p.closeSubpath()
                paths.append(p)
        self._paths = paths
        self._geom = (w, h, QPointF(cx, cy), r_in)

    def paintEvent(self, _ev) -> None:  # noqa: N802
        from PySide6.QtGui import QColor, QPainter, QPen
        w, h = self.width(), self.height()
        if self._geom is None or self._geom[:2] != (w, h) or len(self._paths) != self.segments:
            self._build(w, h)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cols = [QColor(c) for c in self.COLORS]
        pr = self._seg_prio
        p.setPen(QPen(QColor("#c5ccd8"), 0.5))
        cur = -1
        if self.map is not None and self.cursor >= 0 and self.map.size:
            cur = min(self.segments - 1, self.cursor * self.segments // self.map.size)
        for k, path in enumerate(self._paths):
            p.setBrush(cols[int(pr[k])] if pr is not None and k < pr.size else cols[2])
            p.drawPath(path)
        if 0 <= cur < len(self._paths):
            p.setPen(QPen(QColor("#18202e"), 2.2))
            p.setBrush(Qt.NoBrush)
            p.drawPath(self._paths[cur])
        c, r_in = self._geom[2], self._geom[3]
        p.setPen(QPen(QColor("#c5ccd8"), 1))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(c, r_in * 0.55, r_in * 0.55)
        p.end()


class RecoveryChart(QWidget):
    """Recoverability chart: unreadable sector ratio → repair probability.

    Each option is one curve (randomly scattered loss, binomial calculation; see
    durability.p_recover_random). The selected option is drawn thick; the dashed
    vertical line is its single contiguous damage limit (roots/255).
    """

    COLORS = ["#2f6fdb", "#d9822b", "#1f8f5f", "#8a4fd0", "#c23b3b"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.curves: list[tuple[str, list[tuple[float, float]], float]] = []
        self.sel = 0
        self.setMinimumHeight(230)

    def set_curves(self, curves: list[tuple[str, list[tuple[float, float]], float]],
                   selected: int = 0) -> None:
        self.curves = list(curves)
        self.sel = selected
        self.update()

    def paintEvent(self, _ev) -> None:  # noqa: N802
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QFont, QPainter, QPainterPath, QPen

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.curves:
            p.setPen(QColor("#6a7385"))
            p.drawText(self.rect(), Qt.AlignCenter,
                       _("The recoverability chart appears here once compression finishes."))
            return
        L, R, T, B = 52, 16, 10, 40
        w, h = self.width() - L - R, self.height() - T - B
        xmax = max(pts[-1][0] for _l, pts, _m in self.curves) or 1.0
        X = lambda v: L + w * v / xmax  # noqa: E731
        Y = lambda v: T + h * (1 - v)   # noqa: E731
        f = QFont(self.font())
        f.setPointSizeF(max(7.0, f.pointSizeF() - 1))
        p.setFont(f)
        p.setPen(QPen(QColor("#e3e8f0"), 1))
        for i in range(5):
            y = Y(i / 4)
            p.drawLine(QPointF(L, y), QPointF(L + w, y))
            p.setPen(QColor("#6a7385"))
            p.drawText(QRectF(0, y - 8, L - 6, 16), Qt.AlignRight | Qt.AlignVCenter,
                       percent(i * 25, 0))
            p.setPen(QPen(QColor("#e3e8f0"), 1))
        step = 5 if xmax > 20 else (2 if xmax > 8 else 1)
        v = 0
        while v <= xmax + 1e-9:
            x = X(v)
            p.setPen(QPen(QColor("#e3e8f0"), 1))
            p.drawLine(QPointF(x, T), QPointF(x, T + h))
            p.setPen(QColor("#6a7385"))
            p.drawText(QRectF(x - 20, T + h + 2, 40, 14), Qt.AlignCenter, percent(v, 0))
            v += step
        p.drawText(QRectF(L, T + h + 18, w, 16), Qt.AlignCenter,
                   _("unreadable sector ratio (randomly scattered)  →  vertical: repair "
                     "probability  ·  dashed line: single contiguous damage limit of the "
                     "selected plan"))
        order = [i for i in range(len(self.curves)) if i != self.sel] + [self.sel]
        for i in order:
            if i >= len(self.curves):
                continue
            label, pts, lim = self.curves[i]
            col = QColor(self.COLORS[i % len(self.COLORS)])
            path = QPainterPath(QPointF(X(pts[0][0]), Y(pts[0][1])))
            for a, b in pts[1:]:
                path.lineTo(QPointF(X(a), Y(b)))
            p.setPen(QPen(col, 3 if i == self.sel else 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            if i == self.sel and lim <= xmax:
                p.setPen(QPen(col, 1.2, Qt.DashLine))
                p.drawLine(QPointF(X(lim), T), QPointF(X(lim), T + h))
        # legend
        y = T + 4
        for i, (label, _p, _m) in enumerate(self.curves):
            col = QColor(self.COLORS[i % len(self.COLORS)])
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRect(QRectF(L + w - 190, y + 4, 12, 4 if i != self.sel else 6))
            p.setPen(QColor("#18202e"))
            f.setBold(i == self.sel)
            p.setFont(f)
            p.drawText(QRectF(L + w - 172, y - 2, 172, 16), Qt.AlignLeft | Qt.AlignVCenter,
                       label)
            y += 16
        p.end()


class WorkerGrid(QWidget):
    """Parallel 7z workers: part number, mini bar, percentage and speed per worker.

    Speed is the source bytes fed to that worker divided by the time elapsed since
    the worker started (measured, not estimated). Drawn in two columns.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[dict] = []
        self.setMinimumHeight(30)

    def set_workers(self, items: list[dict]) -> None:
        self.items = sorted(items, key=lambda w: w.get("part", 0))
        rows = -(-len(self.items) // 2)
        self.setMinimumHeight(max(30, 8 + rows * 26))
        self.update()

    def paintEvent(self, _ev) -> None:  # noqa: N802
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QFont, QPainter

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.items:
            p.setPen(QColor("#6a7385"))
            p.drawText(self.rect(), Qt.AlignVCenter | Qt.AlignLeft, _("no workers running"))
            return
        f = QFont(self.font())
        f.setPointSizeF(max(7.5, f.pointSizeF() - 0.5))
        p.setFont(f)
        col_w = (self.width() - 16) / 2
        for k, w in enumerate(self.items):
            col, row = k % 2, k // 2
            x = col * (col_w + 16)
            y = 4 + row * 26
            frac = w["processed"] / max(1, w["length"])
            p.setPen(QColor("#18202e"))
            p.drawText(QRectF(x, y, 70, 20), Qt.AlignVCenter | Qt.AlignLeft,
                       _("part {n}").format(n=w["part"]))
            bx, bw = x + 72, max(40, col_w - 72 - 210)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#e8ecf3"))
            p.drawRoundedRect(QRectF(bx, y + 6, bw, 8), 4, 4)
            p.setBrush(QColor("#2f6fdb"))
            p.drawRoundedRect(QRectF(bx, y + 6, max(2.0, bw * min(1.0, frac)), 8), 4, 4)
            p.setPen(QColor("#39445a"))
            ratio = (_("  ·  ratio {r:.2f}").format(r=w["output"] / w["processed"])
                     if w.get("output") and w.get("processed") else "")
            p.drawText(QRectF(bx + bw + 8, y, 200, 20), Qt.AlignVCenter | Qt.AlignLeft,
                       f"{percent(frac * 100):>6}  ·  {num(w['speed'] / 1e6, '5.2f')} MB/s" + ratio)
        p.end()
