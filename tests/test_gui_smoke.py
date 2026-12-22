"""GUI smoke test — needs no screen (QT_QPA_PLATFORM=offscreen)."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from bdpack.capacity import MEDIA  # noqa: E402
from bdpack.gui import theme  # noqa: E402
from bdpack.gui.main_window import P_PLAN, MainWindow  # noqa: E402
from bdpack.pipeline import Progress  # noqa: E402


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    theme.apply(a)
    return a


def _record(part_bytes: list[int]) -> dict:
    """Imitation of a compression record (real sizes)."""
    parts = [{"name": f"{i + 1:04d}-chunk{i + 1:02d}.zip", "size": b, "offset": 0,
              "length": b, "raw_sha1": "0" * 40, "zip_sha1": "0" * 40}
             for i, b in enumerate(part_bytes)]
    return {"sources": [{"name": "a.zip", "size": sum(part_bytes) * 2, "sha1": "0" * 40,
                           "parts": parts}], "verified": True,
            "source_total_bytes": sum(part_bytes) * 2,
            "zip_total_bytes": sum(part_bytes), "source_info": []}


def test_seven_pages_in_new_flow(app):
    w = MainWindow()
    assert w.stack.count() == 7
    assert [w.nav.item(i).text().split("   ")[1] for i in range(7)] == [
        "New job", "Compression", "Disc plan", "Image build", "Verification",
        "Restore", "Read"]
    for i in range(7):
        w.nav.setCurrentRow(i)
        assert w.stack.currentIndex() == i


def test_no_decision_before_compression(app):
    """No plan before compression, build button disabled; no level/redundancy menu."""
    w = MainWindow()
    assert w.session.record is None and w.session.options == []
    assert not w.btn_build.isEnabled()
    assert not hasattr(w, "cmb_red")                 # the redundancy decision is made later
    assert w._zip_method() == "deflate_fast"          # default mx5
    w.cmb_zip.setCurrentIndex(1)
    assert w._zip_method() == "deflate"               # mx9 can be chosen


def test_options_from_real_compressed_sizes_and_user_choice(app):
    w = MainWindow()
    # 31 parts of ~1 GB ≈ 31 GB of compressed data
    w._set_record(_record([1_000_000_000] * 31))
    opts = w.session.options
    assert [o["discs"] for o in opts] == [2, 3, 4]
    assert opts[0]["recommended"]
    assert opts[0]["roots"] < opts[1]["roots"] < opts[2]["roots"]
    assert w.btn_build.isEnabled() and "2 data + 1 parity" in w.btn_build.text()
    assert len(w.chart.disks) == 3                              # 2 data + 1 suggested parity
    # recoverability: one curve per option, report_lines EXACT/MODEL, metric columns in the table
    assert len(w.chart_rec.curves) == 3 and w.chart_rec.sel == 0
    assert "EXACT" in w.lbl_rec.text() and "1 mm" in w.lbl_rec.text()
    assert w.tbl_opts.columnCount() == 9 and w.tbl_opts.item(0, 6).text().endswith("%")
    assert w.lbl_map.pixmap() is not None and not w.lbl_map.pixmap().isNull()
    for d in w.chart.disks:                          # disc full: data + margin + ECC
        assert d["data_bytes"] + d["ecc_bytes"] <= MEDIA["BD"] * 2048
    w.tbl_opts.selectRow(1)                          # the user picks 3 discs
    assert w.session.chosen == 1
    assert len(w.chart.disks) == 4 and "3 data + 1 parity" in w.btn_build.text()
    assert "3 discs" in w.chips["plan"].text()
    assert "two reads identical" in w.v_k_verify.text()


def test_old_verified_sha256_job_counts_as_verified(app):
    """Old job without a `verified` key: counts as verified if it has a source hash."""
    w = MainWindow()
    k = _record([1_000_000_000] * 3)
    del k["verified"]
    src = k["sources"][0]
    src["sha256"] = "ab" * 32
    del src["sha1"]
    w._set_record(k)
    assert "SHA-256" in w.v_k_verify.text()
    del src["sha256"]
    w._set_record(k)
    assert "NOT DONE" in w.v_k_verify.text()


def test_compress_panel_shows_read_and_check_steps(app):
    w = MainWindow()
    assert list(w.pz.steps) == ["hash", "zip", "check"]
    w.pz.update(Progress(1, 1, "hash", 0.5, "read 1"))
    assert "Read 1" in w.pz.lbl_stage.text()
    w.pz.update(Progress(1, 1, "check", 0.5, "round trip"))
    assert "Comparison" in w.pz.lbl_stage.text()


def test_unverified_compression_is_flagged(app):
    """An old compression made with verification off is clearly flagged on the plan page."""
    w = MainWindow()
    k = _record([1_000_000_000] * 3)
    k["verified"] = False
    w._set_record(k)
    assert "NOT DONE" in w.v_k_verify.text()


def test_progress_panel_never_goes_backwards(app):
    w = MainWindow()
    vals = []
    for stage, f in (("zip", 0.1), ("zip", 0.2), ("zip", 0.9), ("zip", 1.0)):
        w.pz.update(Progress(1, 1, stage, f, ""))
        vals.append(w.pz.big.value())
    assert vals == sorted(vals), vals
    w.pb.reset(discs=2)
    w.pb.update(Progress(2, 2, "ecc", 0.5, ""))
    assert "disc 2/2" in w.pb.lbl_stage.text()


def test_restore_page_widgets(app):
    """Restore page: device list by device path, live map, repair margin bar."""
    import numpy as np
    w = MainWindow()
    for i in range(w.cmb_drive.count()):                     # never a bare drive letter
        assert str(w.cmb_drive.itemData(i)).startswith(r"\\.\CdRom")
    m = np.zeros(1000, np.uint8)
    m[:400] = 1                                               # good
    m[400:420] = 3                                            # missing
    w.sector_map.set_map(m)
    assert w.sector_map._seg_prio.max() == 4                  # red segment present
    w.recovery_bar.set_values(30, 40)
    assert w.recovery_bar.history[-1] == pytest.approx(0.25)
    w.recovery_bar.set_values(45, 40)                         # over the limit
    assert w.recovery_bar.history[-1] < 0


@pytest.mark.parametrize("key,val", [("sha1", "ab" * 20), ("sha256", "cd" * 32)])
def test_verify_page_fills_from_real_results(app, tmp_path, key, val):
    """New jobs carry SHA-1, old (delivered) jobs SHA-256: both are shown."""
    w = MainWindow()
    (tmp_path / "production_record.txt").write_text("x", encoding="utf-8")
    discs = [{"disc": 1, "disc_total": 1, "path": str(tmp_path / "disc01-aug.iso"),
              key: val, "ecc": {"roots": 24, "bytes": 1}, "zip": {"bytes": 1},
              "seconds": 1.0}]
    w._fill_verify(discs)
    assert w.tbl_verify.rowCount() == 1
    assert w.tbl_verify.item(0, 2).text() == val
    assert w.btn_record.isEnabled() and w.btn_reverify.isEnabled()
    w._verify_one(1, {"sha_ok": True, "ecc_ok": False, "detail": ""})
    assert w.tbl_verify.item(0, 4).text() == "match"
    assert w.tbl_verify.item(0, 5).text() == "MISMATCH"


def test_worker_speeds_shown(app):
    w = MainWindow()
    ws = [{"part": 3, "processed": 50, "length": 100, "speed": 450_000.0, "source": "a"},
          {"part": 4, "processed": 10, "length": 100, "speed": 550_000.0, "source": "a"}]
    w.pz.update(Progress(1, 1, "zip", 0.3, "", workers=ws, chunks_done=2, chunks_total=10))
    assert len(w.pz.wgrid.items) == 2
    t = w.pz.lbl_workers.text()
    assert "2 workers" in t and "2 / 10 parts" in t and "1.0 MB/s" in t


def test_compressed_size_shown_live(app):
    w = MainWindow()
    ws = [{"part": 1, "processed": 400, "length": 1000, "output": 230, "speed": 1e6}]
    w.pz.update(Progress(1, 1, "zip", 0.4, "", bytes_done=10_000_000_000,
                         bytes_total=56_000_000_000, workers=ws, chunks_done=0,
                         chunks_total=4, out_bytes=5_700_000_000))
    t = w.pz.lbl_io.text()
    assert w.pz.lbl_io.isVisibleTo(w.pz)
    assert "compressed 5.70 GB" in t and "read 10.00 GB" in t
    assert "43.0% smaller" in t


def test_typed_output_dir_is_created_without_dialog(app, tmp_path):
    """A folder typed into the field but missing is created without asking (no dialog opens)."""
    w = MainWindow()
    target = tmp_path / "new" / "output"
    w.in_out.setText(str(target))
    assert w._ask_out_dir() is True
    assert target.is_dir()


def _pick_dir(monkeypatch, folder):
    from PySide6.QtWidgets import QFileDialog
    monkeypatch.setattr(QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: str(folder)))


def _capture_boxes(monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    shown = []
    for kind in ("warning", "information", "critical"):
        monkeypatch.setattr(QMessageBox, kind,
                            staticmethod(lambda *a, kind=kind, **k: shown.append((kind, a[1], a[2]))))
    return shown


def test_add_folder_includes_subfolders(app, tmp_path, monkeypatch):
    (tmp_path / "UFED" / "Dump").mkdir(parents=True)
    (tmp_path / "UFED" / "Dump" / "a.bin").write_bytes(b"x" * 10)
    (tmp_path / "UFED" / "report.ufd").write_bytes(b"y" * 5)
    w = MainWindow()
    _pick_dir(monkeypatch, tmp_path)
    shown = _capture_boxes(monkeypatch)
    w._add_dir()
    assert sorted(os.path.basename(s.path) for s in w.session.sources) == ["a.bin", "report.ufd"]
    assert all("/" not in s.path for s in w.session.sources)          # Windows paths
    assert w.lbl_src_total.text().startswith("2 files")
    assert shown == []
    w._add_dir()                                                       # same folder again
    assert len(w.session.sources) == 2 and shown[-1][1] == "Already added"


def test_add_folder_refuses_same_file_names(app, tmp_path, monkeypatch):
    for sub in ("phone1", "phone2"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "image.bin").write_bytes(b"z")
    w = MainWindow()
    _pick_dir(monkeypatch, tmp_path)
    shown = _capture_boxes(monkeypatch)
    w._add_dir()
    assert w.session.sources == []
    assert shown and shown[0][1] == "Files with the same name" and "image.bin" in shown[0][2]


def test_add_empty_folder_says_so(app, tmp_path, monkeypatch):
    (tmp_path / "empty_sub").mkdir()
    w = MainWindow()
    _pick_dir(monkeypatch, tmp_path)
    shown = _capture_boxes(monkeypatch)
    w._add_dir()
    assert w.session.sources == [] and shown[0][1] == "No files found"


def test_dvd_media_in_plan(app):
    w = MainWindow()
    labels = [w.cmb_medium.itemText(i) for i in range(w.cmb_medium.count())]
    assert any(t.startswith("DVD±R 4.7 GB") for t in labels)
    assert any(t.startswith("DVD±R DL 8.5 GB") for t in labels)
    w.cmb_medium.setCurrentIndex(labels.index(next(t for t in labels if t.startswith("DVD±R 4.7"))))
    assert w._selected_medium() == MEDIA["DVD"]
    w._set_record(_record([1_000_000_000] * 12))        # ≈12 GB → several DVDs
    o = w.session.options[0]
    assert o["discs"] >= 3 and "durability" in o
    assert "DVD±R 4.7 GB" in w.lbl_rec.text()
    assert w.lbl_map.pixmap() is not None and not w.lbl_map.pixmap().isNull()
    w.cmb_medium.setCurrentIndex(labels.index(next(t for t in labels if "DL 8.5" in t)))
    assert w._selected_medium() == MEDIA["DVD9"]
    assert "MODEL: not computed" in w.lbl_rec.text()
    assert w.lbl_map.text().startswith("No disc map for this medium")


def test_repair_progress_turns_lost_sectors_blue_live(app, tmp_path):
    """dvdisaster -f repairs RS03 ECC blocks in order; at p % every lost sector whose
    block index (sector mod layer) is below p is shown REPAIRED (blue) right away."""
    import numpy as np

    from bdpack import discread as R
    from bdpack.gui.workers import DiscReadWorker
    L = 1000
    w = DiscReadWorker(("image", str(tmp_path / "x.iso")), tmp_path)
    w.map = np.full(R.GF * L, R.GOOD, np.uint8)
    lost = np.arange(0, R.GF * L, 7)
    w.map[lost] = R.MISSING
    cb = w._fix_progress_cb()
    cb("Ecc progress:  25.0%")
    rep = np.flatnonzero(w.map == R.REPAIRED)
    assert rep.size and (rep % L < 250).all()
    assert ((w.map == R.MISSING) & (np.arange(w.map.size) % L < 250)).sum() == 0
    cb("Ecc progress: 100.0%")
    assert not (w.map == R.MISSING).any()
    from bdpack.gui.main_window import MainWindow
    win = MainWindow()
    assert win.chk_stop_repairable.isChecked() is True      # default: stop when repairable
    win.close()


def test_repair_bar_shows_rebuilt_sectors_rate_and_remaining_time(app, tmp_path):
    """While dvdisaster -f runs the Restore page shows its own bar: percent, rebuilt /
    lost sectors, threads, rate, elapsed and the remaining time from the measured rate
    ("measuring" until 1 %); Repaired / Missing follow live; at the end: finished."""
    import numpy as np

    from bdpack import discread as R
    from bdpack.gui.main_window import MainWindow
    from bdpack.gui.workers import DiscReadWorker
    L = 1000
    win = MainWindow()
    win.show()
    assert win.pb_fix.isHidden()                             # hidden until the repair starts
    w = DiscReadWorker(("image", str(tmp_path / "x.iso")), tmp_path, threads=8)
    got = []
    w.fix_progress.connect(got.append)
    w.fix_progress.connect(win._on_fix_progress)
    w.map = np.full(R.GF * L, R.GOOD, np.uint8)
    w.map[np.arange(0, R.GF * L, 5)] = R.MISSING
    total = int((w.map == R.MISSING).sum())
    cb = w._fix_progress_cb()
    assert not win.pb_fix.isHidden() and win.pb_fix.value() == 1000
    assert "measuring" in win.pb_fix.format()
    cb("Ecc progress:  50.0%")
    d = got[-1]
    assert d["total"] == total and d["threads"] == 8
    assert d["rebuilt"] == int((w.map == R.REPAIRED).sum()) and 0 < d["rebuilt"] < total
    assert d["eta_s"] is not None
    # counts down: 50 % still to rebuild, with the sectors left and the time left
    assert win.pb_fix.value() == 500
    assert f"50.0 % · {total - d['rebuilt']:,} sectors still to rebuild" in win.pb_fix.format()
    assert "left" in win.pb_fix.format()
    txt = win.lbl_fix_detail.text()
    assert f"of {total:,} rebuilt" in txt and "8 threads" in txt and "MB/s" in txt
    assert win.rd["repaired"].text() == f"{d['rebuilt']:,}"
    assert win.rd["missing"].text() == f"{total - d['rebuilt']:,}"
    cb("Ecc progress:  80.0%")
    assert win.pb_fix.value() == 200                          # always falling
    assert int(win.rd["missing"].text().replace(",", "")) < total - d["rebuilt"]
    win._on_fix_progress({"done": True, "ok": True, "pct": 100.0, "rebuilt": total,
                          "total": total, "elapsed_s": 75.0, "eta_s": 0, "threads": 8})
    assert win.pb_fix.value() == 0
    assert win.pb_fix.format() == f"0 % — all {total:,} lost sectors rebuilt in 1min 15s"
    assert "done" in win.lbl_fix.text() and win.rd["missing"].text() == "0"
    win.close()


def test_read_page_images_a_plain_disc_with_hashes_and_report(app, tmp_path):
    """The Read page images a disc without dvdisaster data (here a plain 6 MB file
    read like a DVD with one unreadable ECC block): zero-filled gaps, MD5/SHA-1/SHA-256
    of the image and a read report listing the unreadable range."""
    import hashlib
    import os
    import time as _t

    from bdpack import discread as R
    from bdpack.gui.main_window import P_READ
    src_file = tmp_path / "plain.bin"
    data = os.urandom(3000 * 2048)
    src_file.write_bytes(data)
    sim = R.SimulatedSource(src_file, bad=[(992, 1007)], kind="DVD", max_kbps=4_000_000,
                            bad_delay_s=0.0)
    w = MainWindow()
    w.nav.setCurrentRow(P_READ)
    image = tmp_path / "out" / "plain.iso"
    w._run_plain("", image, source=sim)
    t0 = _t.time()
    while w.worker_plain.isRunning() and _t.time() - t0 < 120:
        app.processEvents()
        _t.sleep(0.05)
    app.processEvents()
    got = image.read_bytes()
    assert len(got) == len(data)
    # one DVD ECC block (16 sectors, aligned) is unreadable — the rest is read exactly
    assert got[992 * 2048:1008 * 2048] == bytes(16 * 2048)            # zero-filled
    assert got[:992 * 2048] == data[:992 * 2048] and got[1008 * 2048:] == data[1008 * 2048:]
    assert w.pres["SHA-256"].text() == hashlib.sha256(got).hexdigest()
    rep = (tmp_path / "out" / "plain.iso.read_report.txt").read_text(encoding="utf-8")
    assert "992 -        1,007" in rep and "Not readable       : 16 sectors" in rep
    assert hashlib.md5(got).hexdigest() in rep
    w.close()


def test_read_page_stops_at_iso_end_and_the_image_opens(app, tmp_path):
    """An ISO 9660 disc whose drive capacity is larger than the file system: the Read
    page stops at the volume end, the image equals the ISO byte for byte, and 7-Zip
    opens it (listed in the result and the read report)."""
    import os
    import time as _t

    from bdpack import discread as R
    from bdpack.gui.main_window import P_READ
    from bdpack.iso import make_iso
    try:
        from bdpack.tools import resolve
        resolve("xorriso")
        resolve("7z")
    except Exception:
        pytest.skip("xorriso / 7z missing")
    (tmp_path / "src").mkdir()
    for i in range(3):
        (tmp_path / "src" / f"file{i}.bin").write_bytes(os.urandom(700_000))
    iso = tmp_path / "disc.iso"
    make_iso([tmp_path / "src"], iso, "PLAINTEST")
    disc = tmp_path / "disc_with_tail.bin"
    disc.write_bytes(iso.read_bytes() + os.urandom(400 * 2048))   # drive reports more
    sim = R.SimulatedSource(disc, kind="DVD", max_kbps=4_000_000, bad_delay_s=0.0)
    w = MainWindow()
    w.nav.setCurrentRow(P_READ)
    image = tmp_path / "out" / "plain.iso"
    w._run_plain("", image, source=sim)
    t0 = _t.time()
    while w.worker_plain.isRunning() and _t.time() - t0 < 180:
        app.processEvents()
        _t.sleep(0.05)
    app.processEvents()
    assert image.read_bytes() == iso.read_bytes()
    assert w.pres["opens"].text().startswith("yes")
    rep = (tmp_path / "out" / "plain.iso.read_report.txt").read_text(encoding="utf-8")
    assert "Image opens        : yes" in rep and "ISO 9660" in rep
    w.close()


def test_still_needed_bar_shows_with_the_stop_option(app):
    from types import SimpleNamespace
    w = MainWindow()
    assert w.chk_stop_repairable.isChecked()                  # default on → bar shown
    assert not w.pb_need.isHidden()
    w._set_need_bar(SimpleNamespace(need_sectors=250, need_total=1000))
    assert w.pb_need.value() == 250 and "25.0 %" in w.pb_need.format()
    w._set_need_bar(SimpleNamespace(need_sectors=0, need_total=1000))
    assert w.pb_need.value() == 0 and "reading stops" in w.pb_need.format()
    w.chk_stop_repairable.setChecked(False)
    assert w.pb_need.isHidden()


def test_rescue_edition_only_shows_restore_and_read(app, monkeypatch):
    """bdpack Rescue: the same program, only the menu changes — every page is still
    built, the other entries are hidden and the two visible ones renumbered."""
    from bdpack.gui.main_window import P_READ, P_RESTORE
    monkeypatch.setenv("BDPACK_EDITION", "rescue")
    w = MainWindow()
    visible = [w.nav.item(i).text() for i in range(w.nav.count()) if not w.nav.item(i).isHidden()]
    assert visible == ["1   Restore", "2   Read"]
    assert w.stack.count() == 7 and w.stack.currentIndex() == P_RESTORE
    assert w.windowTitle().startswith("bdpack Rescue")
    w.nav.setCurrentRow(P_READ)
    assert w.stack.currentIndex() == P_READ
    monkeypatch.setenv("BDPACK_EDITION", "full")
    w2 = MainWindow()
    assert all(not w2.nav.item(i).isHidden() for i in range(w2.nav.count()))


@pytest.mark.parametrize("language", ["en", "tr"])
def test_no_page_is_wider_than_the_window(language, tmp_path, monkeypatch):
    """No horizontal scroll bar at the default size nor in the smallest window."""
    from PySide6.QtWidgets import QApplication, QScrollArea

    from bdpack import i18n
    from bdpack.gui import theme
    from bdpack.gui.main_window import MainWindow
    monkeypatch.setenv("BDPACK_SETTINGS", str(tmp_path / "s.json"))
    monkeypatch.setattr(i18n, "_lang", language)
    app = QApplication.instance() or QApplication([])
    before = app.styleSheet()
    theme.apply(app)
    w = MainWindow()
    try:
        w.show()
        wide = []
        for size in ((1280, 860), (900, 640)):
            w.resize(*size)
            for i in range(w.nav.count()):
                w.nav.setCurrentRow(i)
                for _n in range(4):
                    app.processEvents()
                page = w.stack.currentWidget()
                for area in [page, *page.findChildren(QScrollArea)]:
                    if isinstance(area, QScrollArea) and area.horizontalScrollBar().maximum():
                        wide.append((size, w.title.text(), area.horizontalScrollBar().maximum()))
        assert not wide
    finally:
        w._drive_timer.stop()
        w.close()
        w.deleteLater()
        app.setStyleSheet(before)
