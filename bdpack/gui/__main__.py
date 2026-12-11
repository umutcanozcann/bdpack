"""bdpack GUI entry point:  python -m bdpack.gui

Optional pre-fill (when opened from a shortcut or a script):
    python -m bdpack.gui --source A.zip --source B.pdf --output Z:\\job --case 2026/1234
                         [--operator "Full Name · Reg. no"] [--start]
`--source` may also be a folder (the files inside it are added). With `--start`
compression starts automatically once the window opens.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .. import winjob
from . import theme
from .main_window import MainWindow

ASSETS = Path(__file__).resolve().parents[2] / "assets"


def _args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="bdpack.gui", add_help=True)
    ap.add_argument("--source", action="append", default=[])
    ap.add_argument("--output", default="")
    ap.add_argument("--case", default="")
    ap.add_argument("--operator", default="")
    ap.add_argument("--start", action="store_true")
    return ap.parse_known_args(argv)[0]


def _guard_streams() -> None:
    """Under pythonw sys.stdout/stderr are None; they are bound to an empty stream
    so that code writing to them fails silently. Errors and Qt warnings go to the
    job log."""
    import io
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, io.StringIO())

    from .. import tools

    def hook(exc_type, exc, tb):
        import threading
        import time
        import traceback
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        if tools.JOB_DIR is not None:
            tools.dlog("UNCAUGHT EXCEPTION:\n" + text)
        else:
            # No job folder yet (e.g. while adding sources): keep the error anyway.
            try:
                log = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "bdpack"
                log.mkdir(parents=True, exist_ok=True)
                with open(log / "bdpack_gui_errors.log", "a", encoding="utf-8") as f:
                    f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
            except OSError:
                pass
        if threading.current_thread() is threading.main_thread():
            try:
                from PySide6.QtWidgets import QApplication, QMessageBox
                if QApplication.instance() is not None:
                    QMessageBox.critical(None, "bdpack — unexpected error",
                                         f"{exc_type.__name__}: {exc}")
            except Exception:  # noqa: BLE001
                pass
    sys.excepthook = hook
    import threading
    threading.excepthook = lambda a: hook(a.exc_type, a.exc_value, a.exc_traceback)
    try:
        from PySide6.QtCore import qInstallMessageHandler

        def qt_msg(mode, ctx, msg):
            tools.dlog(f"Qt[{int(mode) if hasattr(mode, '__int__') else mode}] {msg}")
        qInstallMessageHandler(qt_msg)
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    a = _args(sys.argv[1:])
    _guard_streams()
    # when the GUI closes, child processes such as 7z/xorriso/dvdisaster close too
    winjob.install()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("bdpack")
    ico = ASSETS / "bdpack.ico"
    if ico.exists():
        app.setWindowIcon(QIcon(str(ico)))
    theme.apply(app)
    w = MainWindow()
    paths: list[str] = []
    for k in a.source:
        if os.path.isdir(k):
            paths += [os.path.join(k, n) for n in sorted(os.listdir(k))]
        else:
            paths.append(k)
    if paths:
        w._add_paths(paths)
    if a.output:
        Path(a.output).mkdir(parents=True, exist_ok=True)
        w.in_out.setText(a.output)
    if a.case:
        w.in_case.setText(a.case)
    if a.operator:
        w.in_operator.setText(a.operator)
    w.show()
    if a.start and paths and a.output:
        QTimer.singleShot(800, w._start_compress)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
