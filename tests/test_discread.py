"""Adaptive disc reader + restore from images (simulated damaged disc, real dvdisaster)."""
import hashlib
import os
import shutil
from pathlib import Path

import numpy as np
import pytest

from bdpack import discread as R
from bdpack.tools import ToolMissing, resolve


def _tools_ok():
    try:
        for t in ("7z", "xorriso", "dvdisaster"):
            resolve(t)
        return True
    except ToolMissing:
        return False


needs_tools = pytest.mark.skipif(not _tools_ok(), reason="7z/xorriso/dvdisaster missing")


def _sha1(p):
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


@pytest.fixture(scope="module")
def disc(tmp_path_factory):
    """A real bdpack CD-size disc image built from 560 MiB of random data (≈ 85% full,
    RS03 roots ≈ 50 — a realistic redundancy; tiny images get roots 169, and
    dvdisaster then needs very long to decode blocks near that limit)."""
    from bdpack.budget import disc_budget
    from bdpack.capacity import MEDIA
    from bdpack.pipeline import build_all_discs
    root = tmp_path_factory.mktemp("rd")
    src = root / "evidence.bin"
    with open(src, "wb") as f:
        for _ in range(560):
            f.write(os.urandom(2**20))
    res = build_all_discs([src], root / "out", disc_budget(MEDIA["CD"], 10), MEDIA["CD"],
                          label="RDTEST", verify=True)
    img = Path(res[0]["path"])
    return {"root": root, "src": src, "img": img, "sha1": _sha1(img)}


def _sim(img, bad, **kw):
    kw.setdefault("speed_scale", 4.0)
    return R.SimulatedSource(img, bad=bad, kind="CD", max_kbps=4_000_000,
                             bad_delay_s=0.0, **kw)


def test_dead_sector_marker_layout():
    b = R.dead_sector(1234)
    assert len(b) == 2048 and R.is_dead_sector(b)
    assert b[0x160:0x165] == b"1234\0" and b[0x1b0:0x1b4] == b"none"


@needs_tools
def test_pass_1_runs_in_fast_mode_and_later_passes_do_not(disc, tmp_path):
    """Regression: `p is not self.pass1` was always true (new bound method per access),
    so the drive's retries were restored before pass 1 had read a single sector."""
    src = _sim(disc["img"], [(5000, 9000)])
    modes = []
    src.fast = False

    def set_fast(on):
        src.fast = on
        modes.append(on)
        return f"fast {on}"
    src.set_fast = set_fast
    seen = []
    orig = src.read

    def read(lba, n):
        seen.append(src.fast)
        return orig(lba, n)
    src.read = read
    lay = R.detect_layout(src)
    before = len(seen)                                  # detect_layout's own reads
    R.Reader(src, tmp_path / "r.iso", lay, stop_when_repairable=False).run()
    assert modes[0] is True and modes[1] is False
    first_pass_reads = seen[before:before + 100]
    assert first_pass_reads and all(first_pass_reads)


@needs_tools
def test_stopped_pass_1_is_not_called_repairable(disc, tmp_path):
    """Regression (real disc, 10.12.2026): pass 1 stopped after 57k of 11.8M sectors said
    'repairable NOW: worst 1/128' because never-read sectors were not counted as lost."""
    import threading
    src = _sim(disc["img"], [(5000, 5100)])
    lay = R.detect_layout(src)
    stop = threading.Event()
    reads = [0]
    orig = src.read

    def read(lba, n):
        reads[0] += 1
        if reads[0] > 40:
            stop.set()
        return orig(lba, n)
    src.read = read
    st = R.Reader(src, tmp_path / "s.iso", lay, stop=stop).run()
    assert st.repairable is False
    assert not any("repairable NOW" in e for e in st.events)
    assert any("stopped early" in e or "NOT repairable" in e for e in st.events)


@needs_tools
def test_fast_pass_alone_is_enough_and_never_slows_down(disc, tmp_path):
    bad = [(5000, 6000), (90000, 90400), (200000, 200050)]
    src = _sim(disc["img"], bad)
    lay = R.detect_layout(src)
    assert lay.roots and lay.layer and lay.label == "RDTEST"
    out = tmp_path / "read.iso"
    st = R.Reader(src, out, lay).run()
    assert st.repairable and st.worst_block <= lay.roots
    assert set(src.speed_log) == {None}                       # pass 1 stayed at maximum
    assert not any(e[9:].startswith("pass 2") for e in st.events)
    assert any("can already repair" in e for e in st.events)
    assert R.is_dead_sector(open(out, "rb").read()[5000 * 2048:5001 * 2048])
    t = R.dvd_test(out)
    assert sum(b - a + 1 for a, b in t["missing_ranges"]) == st.counts["missing"]
    assert R.dvd_fix(out)["ok"] and _sha1(out) == disc["sha1"]


@needs_tools
def test_header_damaged_roots_come_from_the_crc_layer(disc):
    src = _sim(disc["img"], [(16, 16)])
    lay = R.detect_layout(src)
    full = R.detect_layout(_sim(disc["img"], []))
    assert (lay.roots, lay.layer, lay.image_sectors) == (full.roots, full.layer, full.image_sectors)
    assert "CRC layer" in lay.note


@needs_tools
def test_over_the_limit_blocks_are_re_read_slowly_until_repairable(disc, tmp_path):
    lay = R.detect_layout(_sim(disc["img"], []))
    L, r = lay.layer, lay.roots
    # a zone of (roots + 10) whole layers: 49 of 50 drive blocks fail three times
    # (pass 1, pass 2 and its narrowing read) and read in pass 3
    a, b = 3 * L, (3 + r + 10) * L - 1
    assert 3 + r + 10 <= 255
    flaky = {s: 3 for s in range(a, b + 1) if (s // 16) % 50}
    src = _sim(disc["img"], [], flaky=flaky, speed_scale=2000)
    out = tmp_path / "read.iso"
    st = R.Reader(src, out, lay).run()
    assert any(e[9:].startswith("pass 3") for e in st.events)
    assert src.speed_log[-1] == R.SPEEDS["CD"][-1] * R.ONE_X["CD"]     # slowest in pass 3
    assert st.repairable
    assert R.dvd_fix(out)["ok"] and _sha1(out) == disc["sha1"]


@needs_tools
def test_restore_from_image_verifies_hashes(disc, tmp_path):
    from bdpack.restore import IsoImage, restore
    iso = IsoImage(disc["img"])
    assert "manifest.json" in iso.files and iso.label == "RDTEST"
    iso.close()
    res = restore([disc["img"]], tmp_path / "out")
    assert len(res) == 1 and res[0].ok and res[0].expected and res[0].alg == "SHA1"
    assert _sha1(tmp_path / "out" / "evidence.bin") == _sha1(disc["src"])
    assert "SHA1 OK" in (tmp_path / "out" / "restore_log.txt").read_text(encoding="utf-8")


@needs_tools
def test_restore_needs_every_disc_of_the_set(disc, tmp_path):
    import json

    from bdpack.restore import read_manifest, IsoImage
    m = read_manifest(IsoImage(disc["img"]))
    assert m["disc"] == "1/1"
    with pytest.raises(FileNotFoundError):
        from bdpack.restore import restore
        restore([tmp_path / "missing.iso"], tmp_path / "o")


@needs_tools
def test_gui_restore_page_reads_repairs_and_restores(disc, tmp_path):
    """Restore page end to end: simulated damaged disc → live map → repair → restore."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import time

    from PySide6.QtWidgets import QApplication
    from bdpack.gui.main_window import P_RESTORE, MainWindow
    app = QApplication.instance() or QApplication([])
    w = MainWindow()
    w.nav.setCurrentRow(P_RESTORE)
    w.in_read_out.setText(str(tmp_path / "images"))
    src = _sim(disc["img"], [(3000, 3400), (100000, 100200)])
    w._start_read(source=("sim", src))
    t0 = time.time()
    while (w.worker_read.isRunning() or time.time() - t0 < 1) and time.time() - t0 < 600:
        app.processEvents()
        time.sleep(0.02)
    for _ in range(50):
        app.processEvents()
    assert w.disc_images == {1: str(tmp_path / "images" / "disc01of01_RDTEST.iso")}
    assert w.sector_map._seg_prio is not None and w.recovery_bar.roots
    assert int((w.worker_read.map == R.REPAIRED).sum()) >= 602      # bad + skipped zones
    assert w.btn_restore_files.isEnabled()
    assert _sha1(w.disc_images[1]) == disc["sha1"]
    from bdpack.gui.workers import RestoreWorker
    rw = RestoreWorker([w.disc_images[1]], str(tmp_path / "files"))
    rw.finished_restore.connect(w._on_restore_done)
    rw.run()                                  # synchronously in this thread
    app.processEvents()
    assert w.tbl_restored.item(0, 3).text().startswith("OK — hash matches")
    assert _sha1(tmp_path / "files" / "evidence.bin") == _sha1(disc["src"])


def _kill(img, sectors):
    with open(img, "r+b") as f:
        for s in sectors:
            f.seek(s * 2048)
            f.write(R.dead_sector(s))


@needs_tools
@pytest.mark.parametrize("crc_layer_dead", [False, "partly"])
def test_endgame_header_dead_and_whole_layers_lost_up_to_roots(disc, tmp_path, crc_layer_dead):
    """The real disc's ECC header is unreadable. dvdisaster must still rebuild the image
    bit-exactly when the header sector and whole layers are lost — up to roots − 1
    erasures per ECC block — with the CRC layer intact or 90 % lost. (With the header
    AND the whole CRC layer lost dvdisaster stops: "No error correction data recognized
    in image" — so a header-less disc must have its CRC layer read first.)"""
    src = _sim(disc["img"], [])
    lay = R.detect_layout(src)
    L, r, iso = lay.layer, lay.roots, lay.iso_sectors
    img = tmp_path / "endgame.iso"
    shutil.copyfile(disc["img"], img)
    crc_layer = 254 - r
    dead_layers = [crc_layer] if crc_layer_dead else []
    for li in range(1, 255):                     # keep layer 0 (PVD) readable
        if len(dead_layers) >= r - 1:
            break
        if li != crc_layer and li != iso // L:
            dead_layers.append(li)
    sectors = {iso}                              # the ECC header
    for li in dead_layers:
        if li == crc_layer and crc_layer_dead == "partly":
            # 90 % of the CRC layer lost; every 10th sector survives
            sectors.update(x for x in range(li * L, (li + 1) * L) if x % 10)
        else:
            sectors.update(range(li * L, (li + 1) * L))
    _kill(img, sorted(sectors))
    per_block = np.zeros(L, int)
    for s in sectors:
        per_block[s % L] += 1
    assert per_block.max() <= r                  # exactly at the edge, never over
    fix = R.dvd_fix(img)
    assert fix["ok"], " | ".join(fix["lines"][-6:])
    assert _sha1(img) == disc["sha1"]


@needs_tools
def test_layer_mode_reads_cheapest_layers_and_stops_when_repairable(disc, tmp_path):
    """Layer mode: whole RS03 layers in the given order; reading stops as soon as every
    ECC block is within roots, so the unlisted rest is never touched; the map and the
    failed-sector list survive a resume (failed sectors are not read again)."""
    src = _sim(disc["img"], [])
    lay = R.detect_layout(src)
    L, r = lay.layer, lay.roots
    bad = [(3 * L + 100, 3 * L + 400)]                     # damage inside layer 3
    src = _sim(disc["img"], bad)
    order = list(range(254, -1, -1))                       # any order
    out = tmp_path / "layers.iso"
    st = R.Reader(src, out, lay, layer_order=order).run()
    assert st.repairable
    assert any("no further reading needed" in e for e in st.events)
    m = np.load(str(out) + ".map.npy")
    read_layers = {int(i) // L for i in np.flatnonzero(m == R.GOOD)}
    assert len(read_layers) < 255 and len(read_layers) >= 255 - r
    assert R.dvd_fix(out)["ok"] and _sha1(out) == disc["sha1"]


@needs_tools
def test_resume_keeps_failed_sectors_failed(disc, tmp_path):
    import threading
    src = _sim(disc["img"], [(1000, 1100)])
    lay = R.detect_layout(src)
    out = tmp_path / "res.iso"
    stop = threading.Event()
    orig, calls = src.read, [0]

    def read(lba, n):
        calls[0] += 1
        if calls[0] > 3000:                    # CD test medium: 1-sector reads
            stop.set()
        return orig(lba, n)
    src.read = read
    R.Reader(src, out, lay, stop=stop, layer_order=[0, 1, 2]).run()
    failed = np.load(str(out) + ".failed.npy")
    assert failed[1000:1100].all()
    seen = []

    def read2(lba, n):
        seen.append((lba, n))
        return orig(lba, n)
    src.read = read2
    R.Reader(src, out, lay, layer_order=[0]).run()
    assert not any(a < 1100 and a + n > 1000 for a, n in seen)


# ---------------------------------------------------------------- leap strategy
def _bd_sim(img, **kw):
    """The CD fixture read like a BD drive: 32-sector blocks."""
    kw.setdefault("speed_scale", 4.0)
    return R.SimulatedSource(img, kind="BD", max_kbps=4_000_000, bad_delay_s=0.0, **kw)


def _gaps(lat):
    """(kind of a read, distance to the next read) along the leap sweep."""
    return [(a[2], b[0] - a[0]) for a, b in zip(lat, lat[1:])]


@needs_tools
def test_leap_slow_block_leaps_and_fill_makes_it_bit_exact(disc, tmp_path):
    """A block that reads correctly but slowly (hidden internal re-reads) is kept and
    followed by a leap; the first read after a leap (the seek) is never judged slow;
    the fill pass then reads what was leapt over until dvdisaster can repair."""
    lay = R.detect_layout(_sim(disc["img"], []))
    src = _bd_sim(disc["img"], slow=[(20000, 20031)], bad=[(150000, 150500)],
                  slow_delay_s=0.06)
    out = tmp_path / "leap.iso"
    rd = R.Reader(src, out, lay, strategy="leap", slow_s=0.03, leap0=64, leap_max=1024,
                  clean_needed=8)
    st = rd.run()
    kinds = [k for _l, _t, k in rd.latencies]
    assert kinds[0] == "seek"                                  # spin-up read exempt
    slow = [x for x in rd.latencies if x[2] == "slow"]
    assert slow and slow[0][0] == 20000
    i = rd.latencies.index(slow[0])
    assert rd.latencies[i + 1][0] >= 20000 + 32 + 64           # kept, then leapt
    assert rd.latencies[i + 1][2] == "seek"
    assert any(x[2] == "bad" for x in rd.latencies)
    assert st.repairable
    # the sweep stops by itself once every ECC block is within roots
    assert any("the sweep stops here" in e for e in st.events)
    assert int((rd.map == R.GOOD).sum()) < rd.N
    fix = R.dvd_fix(out)
    assert fix["ok"] and _sha1(out) == disc["sha1"]


def test_leap_length_doubles_and_resets_after_a_clean_run(disc, tmp_path):
    lay = R.detect_layout(_sim(disc["img"], []))
    # two failing blocks right after each other, a long clean stretch, then another
    src = _bd_sim(disc["img"], bad=[(32000, 32031), (32000 + 32 + 64, 32000 + 32 + 64 + 31),
                                    (60000, 60031)])
    rd = R.Reader(src, tmp_path / "j.iso", lay, strategy="leap", leap0=64, leap_max=4096,
                  clean_needed=8, stop_when_repairable=False)
    stop_after = []

    def cb(st):
        if st.phase.startswith("layers"):
            stop_after.append(1)
            rd.stop.set()                                      # leap sweep is enough here
    rd.cb = cb
    rd.run()
    g = {a[0]: b[0] - a[0] for a, b in zip(rd.latencies, rd.latencies[1:])}
    assert g[32000] == 32 + 64                                 # first leap: leap0
    assert g[32000 + 96] == 32 + 128                           # second in a row: doubled
    assert g[60000] == 32 + 64                                 # clean run reset it


def test_leap_stops_when_the_drive_refuses_every_read(disc, tmp_path):
    """A drive that cannot focus (04/09/xx, instant) must not turn the whole disc into
    'skipped': the sweep stops, reports it, and marks nothing bad."""
    lay = R.detect_layout(_sim(disc["img"], []))
    src = _bd_sim(disc["img"], refuse=True)
    rd = R.Reader(src, tmp_path / "r.iso", lay, strategy="leap")
    st = rd.run()
    assert rd.drive_refused and "04/09/02" in rd.drive_refused
    assert st.phase == "drive not reading"
    assert int((rd.map == R.MISSING).sum()) == 0 and int((rd.map == R.SKIPPED).sum()) == 0
    assert not rd.failed.any()
    assert st.repairable is not True


@needs_tools
def test_full_read_refines_leapt_areas_instead_of_stopping(disc, tmp_path):
    """Read everything the drive can give: no early stop; the leapt-over areas get
    refine sweeps with shorter leaps, so the clean parts between damage are read."""
    lay = R.detect_layout(_sim(disc["img"], []))
    src = _bd_sim(disc["img"], bad=[(40000, 40031), (200000, 200031)])
    rd = R.Reader(src, tmp_path / "full.iso", lay, strategy="leap", leap0=4096,
                  stop_when_repairable=False)
    st = rd.run()
    assert not any("the sweep stops here" in e for e in st.events)
    assert any(e[9:].startswith("refine sweep 1/") for e in st.events)
    # everything except the two unreadable blocks ends up read
    assert int((rd.map == R.GOOD).sum()) == rd.N - 64
    assert R.dvd_fix(tmp_path / "full.iso")["ok"]


def test_plain_cd_read_loses_only_the_bad_sector(tmp_path):
    """Read page, CD: 16-sector reads first, then a last sweep sector by sector — a single
    unreadable sector costs that sector only; zero fill; no RS03 verdicts."""
    import os
    f = tmp_path / "cd.bin"
    data = os.urandom(4000 * 2048)
    f.write_bytes(data)
    src = R.SimulatedSource(f, bad=[(1005, 1005)], kind="CD", max_kbps=4_000_000,
                            bad_delay_s=0.0)
    out = tmp_path / "cd.iso"
    rd = R.Reader(src, out, R.plain_layout(src), strategy="leap", stop_when_repairable=False,
                  fill="zero", block=16)
    st = rd.run()
    got = out.read_bytes()
    assert R.unreadable_ranges(rd.map) == [(1005, 1005)]
    assert got[1005 * 2048:1006 * 2048] == bytes(2048)
    assert got[:1005 * 2048] == data[:1005 * 2048] and got[1006 * 2048:] == data[1006 * 2048:]
    assert st.repairable is not True and not any("RS03" in e for e in st.events)


def test_plain_read_stops_at_the_udf_partition_end(tmp_path):
    """Read page: a UDF volume (anchor at 256 → partition descriptor start 300, length
    700) on a disc the drive reports as 1,500 sectors: reading stops at sector 1,000 and
    the image is trimmed to exactly 1,000 sectors; nothing after it is read."""
    import os
    import struct as st_
    img = bytearray(os.urandom(1500 * 2048))
    avdp = bytearray(2048)
    avdp[0:2] = st_.pack("<H", 2)
    avdp[16:24] = st_.pack("<II", 2 * 2048, 32)          # main VDS: 2 sectors at 32
    img[256 * 2048:257 * 2048] = avdp
    pd = bytearray(2048)
    pd[0:2] = st_.pack("<H", 5)
    pd[188:196] = st_.pack("<II", 300, 700)
    img[32 * 2048:33 * 2048] = pd
    term = bytearray(2048)
    term[0:2] = st_.pack("<H", 8)
    img[33 * 2048:34 * 2048] = term
    img[16 * 2048:17 * 2048] = bytes(2048)               # no ISO 9660 PVD
    f = tmp_path / "udf.bin"
    f.write_bytes(bytes(img))
    src = R.SimulatedSource(f, kind="DVD", max_kbps=4_000_000, bad_delay_s=0.0)
    seen = []
    orig = src.read

    def read(lba, n):
        seen.append(lba + n)
        return orig(lba, n)
    src.read = read
    out = tmp_path / "udf.iso"
    rd = R.Reader(src, out, R.plain_layout(src), strategy="leap", stop_when_repairable=False,
                  fill="zero")
    rd.run()
    assert rd.N == 1000 and rd.fs_info["found"] == "UDF 1,000"
    assert out.stat().st_size == 1000 * 2048
    assert out.read_bytes() == bytes(img[:1000 * 2048])
    assert max(seen) <= 1000


@needs_tools
def test_still_needed_falls_to_zero_then_reading_stops(disc, tmp_path):
    """'Stop as soon as dvdisaster can repair': the still-needed share only ever falls,
    reaches exactly 0 when every ECC block is within roots, reading stops there (not at
    the end of the disc) and the image is repairable."""
    lay = R.detect_layout(_sim(disc["img"], []))
    src = _bd_sim(disc["img"], bad=[(60000, 60031)])
    seen = []
    rd = R.Reader(src, tmp_path / "need.iso", lay, strategy="leap", leap0=64,
                  stop_when_repairable=True,
                  cb=lambda st: seen.append(st.need_sectors) if st.need_sectors is not None else None)
    st = rd.run()
    assert seen and seen[0] > 0 and seen[-1] == 0
    assert all(b <= a for a, b in zip(seen, seen[1:]))           # never rises
    assert st.need_total == lay.layer * (255 - lay.roots)
    assert int((rd.map == R.GOOD).sum()) < rd.N                   # stopped early
    assert R.dvd_fix(tmp_path / "need.iso")["ok"]


@needs_tools
def test_undamaged_image_counts_as_repaired(disc, tmp_path):
    """A disc read without a single bad sector: dvdisaster -f says "Good! All sectors are
    already present." — that is a success, not a failed repair."""
    img = tmp_path / "clean.iso"
    shutil.copyfile(disc["img"], img)
    fix = R.dvd_fix(img)
    assert fix["ok"]
    assert _sha1(img) == disc["sha1"]
