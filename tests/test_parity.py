"""Parity discs: GF(2^8) maths, rebuilding whole lost discs, the on-disc rebuild script."""
import hashlib
import itertools
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bdpack import parity as P  # noqa: E402
from bdpack.capacity import MEDIA  # noqa: E402
from test_restorekit import _extract_iso, _sha, needs_tools  # noqa: E402


def test_recommended_count_grows_with_the_set():
    want = {1: 0, 2: 1, 6: 1, 7: 1, 8: 2, 10: 2, 14: 2, 15: 3, 21: 3, 22: 4, 25: 4, 49: 7, 50: 8, 60: 8}
    assert {n: P.recommended(n) for n in want} == want


def test_first_row_is_xor_and_every_loss_can_be_solved():
    for n in (2, 6, 7, 10, 25):
        c = P.coefficients(n, 3)
        assert c[0] == [1] * n
        for s in (1, 2, 3):
            for cols in itertools.combinations(range(n), min(s, n)):
                for rs in itertools.combinations(range(3), len(cols)):
                    a = [[c[r][x] for x in cols] for r in rs]
                    inv = P.invert(a)
                    for i in range(len(a)):
                        for j in range(len(a)):
                            v = 0
                            for k in range(len(a)):
                                v ^= P.gf_mul(a[i][k], inv[k][j])
                            assert v == int(i == j)
    with pytest.raises(ValueError):
        P.coefficients(250, 6)


def test_coefficients_are_frozen():
    """Burned discs depend on these values: they must never change."""
    blob = json.dumps(P.coefficients(10, 4)).encode()
    assert hashlib.sha1(blob).hexdigest() == "3f44d23b6166fbabea380cf146747a0f553ff83c"


def test_parity_stream_against_plain_python(tmp_path, monkeypatch):
    """The numpy path equals a byte-by-byte calculation; odd lengths, several pieces."""
    monkeypatch.setattr(P, "PIECE", 10_000)
    monkeypatch.setattr(P, "BLOCK", 4096)
    data, raw = [], []
    for i, size in enumerate((30_001, 25_000, 1)):
        b = os.urandom(size)
        raw.append(b)
        (tmp_path / f"{i}").write_bytes(b + b"ECC DATA THAT MUST BE IGNORED")
        data.append({"path": tmp_path / f"{i}", "iso_bytes": size,
                     "sha": hashlib.sha1(b).hexdigest()})
    made = P.make_parity(data, 2, tmp_path / "p")
    c = P.coefficients(3, 2)
    for k, m in enumerate(made):
        got = b"".join(p.read_bytes() for p in m["files"])
        assert [p.stat().st_size for p in m["files"]] == [10_000, 10_000, 10_000, 1]
        want = bytearray(30_001)
        for i, b in enumerate(raw):
            for x, v in enumerate(b):
                want[x] ^= P.gf_mul(c[k][i], v)
        assert got == bytes(want)
        assert m["parity"]["sha1"] == hashlib.sha1(want).hexdigest()
    data[1]["sha"] = "0" * 40
    with pytest.raises(RuntimeError, match="does not match"):
        P.make_parity(data, 1, tmp_path / "q")


@pytest.fixture(scope="module")
def pset(tmp_path_factory):
    """3 data discs of unequal length + 2 parity discs."""
    from bdpack.pipeline import build_discs, compress_sources
    d = tmp_path_factory.mktemp("parity")
    src = d / "evidence.bin"
    src.write_bytes(os.urandom(5 * 2**20 + 77))
    work = d / "work"
    rec = compress_sources([src], work, label="PARSET", parallel=3, min_chunk_mib=1,
                           max_chunk_mib=1)
    n = len(rec["sources"][0]["parts"])
    seen = []
    res = build_discs(rec, work, MEDIA["CD"], [[0], [1, 2], list(range(3, n))], parity=2,
                      cb=seen.append)
    return {"src": src, "work": work, "res": res, "seen": seen, "record": rec,
            "data": {r["disc"]: r["path"] for r in res if not r.get("parity")},
            "par": {r["parity"]: r["path"] for r in res if r.get("parity")}}


@needs_tools
def test_set_with_parity_is_built(pset):
    assert [Path(r["path"]).name for r in pset["res"]] == [
        "disc01-aug.iso", "disc02-aug.iso", "disc03-aug.iso",
        "parity01-aug.iso", "parity02-aug.iso"]
    assert len({r["iso"]["bytes"] for r in pset["res"][:3]}) > 1            # unequal lengths
    assert any(p.stage == "parity" and p.fraction == 1.0 for p in pset["seen"])
    assert not (pset["work"] / "parity_parts").exists()
    txt = (pset["work"] / "production_record.txt").read_text(encoding="utf-8-sig")
    assert "Parity disc 2/2" in txt and "any 2 of these 5 discs may be lost" in txt
    js = json.loads((pset["work"] / "production_record.json").read_text(encoding="utf-8"))
    assert js["parameters"]["disc_count"] == 3 and js["parameters"]["parity_discs"] == 2
    from bdpack.dvdisaster import verify
    assert verify(Path(pset["par"][2]))[0]                    # the parity disc has its own RS03


@needs_tools
@pytest.mark.parametrize("lost", [c for k in (1, 2) for c in
                                  itertools.combinations(("1", "2", "3", "P1", "P2"), k)])
def test_any_two_lost_discs_are_rebuilt_and_restored(pset, tmp_path, lost):
    from bdpack.restore import restore
    data = {i: p for i, p in pset["data"].items() if str(i) not in lost}
    par = {k: p for k, p in pset["par"].items() if f"P{k}" not in lost}
    if not par:
        with pytest.raises(RuntimeError, match="no parity disc"):
            P.rebuild(data, par, tmp_path)
    else:
        made = P.rebuild(data, par, tmp_path)
        assert sorted(made) == [i for i in (1, 2, 3) if str(i) in lost]
        for i, p in made.items():
            r = pset["res"][i - 1]
            assert _sha(p) == r["iso"]["sha1"] and p.stat().st_size == r["iso"]["bytes"]
        data.update(made)
    assert not list(tmp_path.glob("*.partial"))
    out = restore([str(data[i]) for i in sorted(data)], tmp_path / "files")
    assert out[0].ok and out[0].actual == _sha(pset["src"])


@needs_tools
def test_too_many_lost_or_damaged_survivor_is_refused(pset, tmp_path):
    with pytest.raises(RuntimeError, match="2 discs are missing but only 1"):
        P.rebuild({1: pset["data"][1]}, {2: pset["par"][2]}, tmp_path / "a")
    bad = tmp_path / "bad.iso"
    b = bytearray(Path(pset["data"][1]).read_bytes())
    b[100 * 2048] ^= 1
    bad.write_bytes(b)
    with pytest.raises(RuntimeError, match=r"disc 1 \(bad.iso\).*does not match"):
        P.rebuild({1: bad, 2: pset["data"][2]}, {1: pset["par"][1]}, tmp_path / "b")
    assert not list((tmp_path / "b").iterdir())                   # nothing wrong is left behind


@needs_tools
def test_script_on_the_parity_disc_rebuilds_without_bdpack(pset, tmp_path):
    for k in (1, 2):
        _extract_iso(Path(pset["par"][k]), tmp_path / f"P{k}")
    names = {p.name for p in (tmp_path / "P1").iterdir()}
    assert names == {"README.txt", "manifest.json", "rebuild.py", "parity1-0001.bin"}
    readme = (tmp_path / "P1" / "README.txt").read_text(encoding="utf-8-sig")
    assert "PARITY DISC 1 OF 2" in readme and "@" not in readme
    r = subprocess.run([sys.executable, "-I", str(tmp_path / "P1" / "rebuild.py"),
                        "--out", str(tmp_path / "o"), "--parity", str(tmp_path / "P1"),
                        str(tmp_path / "P2"), f"2={pset['data'][2]}"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    for i in (1, 3):
        assert _sha(tmp_path / "o" / f"disc{i:02d}_rebuilt.iso") == pset["res"][i - 1]["iso"]["sha1"]


@needs_tools
def test_data_disc_readme_mentions_parity(pset, tmp_path):
    _extract_iso(Path(pset["data"][1]), tmp_path / "d")
    t = (tmp_path / "d" / "README.txt").read_text(encoding="utf-8-sig")
    assert "IF A WHOLE DISC IS LOST" in t and "Any 2 of the\n5 discs" in t and "@" not in t
    assert json.loads((tmp_path / "d" / "manifest.json").read_text("utf-8"))["parity_count"] == 2


@needs_tools
def test_impossible_requests_fail_before_the_long_job(pset, tmp_path):
    from bdpack.pipeline import build_discs
    n = len(pset["record"]["sources"][0]["parts"])
    with pytest.raises(RuntimeError, match="at least 2 data discs"):
        build_discs(pset["record"], tmp_path, MEDIA["CD"], [list(range(n))], parity=1)
    with pytest.raises(RuntimeError, match="free space"):
        build_discs(pset["record"], tmp_path, MEDIA["BDXL4"] * 10**4, [[0], list(range(1, n))],
                    parity=1)


# ---------------------------------------------------------------- GUI
@pytest.fixture
def win(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("BDPACK_SETTINGS", str(tmp_path / "settings.json"))
    from PySide6.QtWidgets import QApplication
    from bdpack.gui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    w = MainWindow()
    w._app = app
    yield w
    w._drive_timer.stop()
    w.deleteLater()


def _record(n_parts: int, size: int) -> dict:
    parts = [{"name": f"{i:04d}.zip", "size": size, "offset": i * size, "length": size}
             for i in range(n_parts)]
    return {"source_total_bytes": n_parts * size, "zip_total_bytes": n_parts * size,
            "verified": True, "sources": [{"name": "a", "size": n_parts * size, "sha1": "0" * 40,
                                           "parts": parts}]}


def test_plan_page_states_the_suggestion(win):
    from bdpack import settings
    win._set_record(_record(400, 512 * 2**20))                  # about 200 GiB on BD-R 25
    o = win._chosen_option()
    n, m = o["discs"], P.recommended(o["discs"])
    assert n > 7 and m == 2 and win._parity_count() == 2         # on by default, as suggested
    assert f"{n} data + 2 parity = {n + 2} discs" in win.lbl_parity.text()
    assert f"Any 2 of the {n + 2} discs" in win.lbl_parity.text()
    assert win.btn_build.text() == f"Build {n + 2} discs ({n} data + 2 parity)"
    assert win.tbl_opts.item(0, 7).text() == "+2" and len(win.chart.disks) == n + 2
    win.spn_parity.setValue(3)
    assert "(suggested: 2)" in win.lbl_parity.text() and win._parity_count() == 3
    win.chk_parity.setChecked(False)
    assert win._parity_count() == 0 and "Suggested for" in win.lbl_parity.text()
    assert settings.get("parity") is False
    win.chk_parity.setChecked(True)
    win._set_record(_record(2, 2**20))                           # a single disc
    assert win._chosen_option()["discs"] == 1 and win._parity_count() == 0
    assert not win.chk_parity.isEnabled() and "second copy" in win.lbl_parity.text()


@needs_tools
def test_restore_page_rebuilds_a_lost_disc(win, pset, tmp_path):
    """Disc 2 is lost: read discs 1, 3 and a parity disc, rebuild, restore."""
    import time

    from bdpack.gui.workers import DiscReadWorker, RestoreWorker

    def read(path):
        x = DiscReadWorker(("image", path), tmp_path)
        x.finished_read.connect(win._on_read_done)
        win.worker_read = x
        x.run()
    read(pset["data"][1])
    assert win.tbl_set.rowCount() == 5 and not win.btn_rebuild.isHidden()
    assert not win.btn_rebuild.isEnabled()
    read(pset["data"][3])
    assert "read 1 parity disc(s) instead" in win.lbl_restore_state.text()
    read(pset["par"][2])
    assert win.btn_rebuild.isEnabled() and not win.btn_restore_files.isEnabled()
    assert "If disc 2 is lost" in win.lbl_restore_state.text()
    win._start_rebuild()
    t0 = time.time()
    while 2 not in win.disc_images and time.time() - t0 < 60:
        win._app.processEvents()
        time.sleep(0.01)
    assert "hash matches" in win.tbl_set.item(1, 1).text()
    assert win.btn_restore_files.isEnabled() and win.btn_rebuild.isHidden()
    made = Path(win.disc_images[2])
    assert _sha(made) == pset["res"][1]["iso"]["sha1"]
    made.replace(tmp_path / made.name)                            # shared fixture folder stays clean
    win.disc_images[2] = str(tmp_path / made.name)
    rw = RestoreWorker([win.disc_images[i] for i in (1, 2, 3)], str(tmp_path / "files"))
    rw.finished_restore.connect(win._on_restore_done)
    rw.run()
    assert win.tbl_restored.item(0, 3).text().startswith("OK — hash matches")


@needs_tools
def test_cli_rebuild(pset, tmp_path, capsys):
    from bdpack.cli import main
    assert main(["rebuild", "--out", str(tmp_path), "--images", pset["data"][2], pset["par"][1],
                 pset["data"][3]]) == 0
    assert "disc 1 rebuilt, SHA-1 OK" in capsys.readouterr().out


def test_parity_added_after_the_set_was_burned(win):
    """Data discs without `parity_count` (older sets) + a parity disc made later."""
    def done(**k):
        win._on_read_done({"fix_ok": True, "crc": 0, "repaired": "", "discs": 3, "case": "OLD", **k})
    done(disc=1, parity_count=0, image="1.iso")
    assert win.btn_rebuild.isHidden() and win.tbl_set.rowCount() == 3
    done(parity=1, parity_count=1, image="p1.iso")
    assert win.tbl_set.rowCount() == 4 and win.disc_images == {1: "1.iso"}
    assert not win.btn_rebuild.isEnabled()                       # two missing, one parity disc
    done(disc=3, parity_count=0, image="3.iso")
    assert win.btn_rebuild.isEnabled() and win.parity_count == 1
