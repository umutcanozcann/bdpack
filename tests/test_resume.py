"""Interrupted disc production: free-space check, continuing, finished images untouched."""
import os
import shutil
import sys
from collections import namedtuple
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bdpack import pipeline, resume  # noqa: E402
from bdpack.capacity import MEDIA  # noqa: E402
from test_parity import win  # noqa: E402,F401
from test_restorekit import _sha, needs_tools  # noqa: E402

CD = MEDIA["CD"]
GROUPS = [[0, 1], [2, 3], [4, 5]]
Usage = namedtuple("Usage", "total used free")


@pytest.fixture(scope="module")
def broken_master(tmp_path_factory):
    """Disc 1 finished, disc 2 failed while dvdisaster was growing the image."""
    d = tmp_path_factory.mktemp("resume")
    src = d / "evidence.bin"
    src.write_bytes(os.urandom(6 * 2**20 - 99))
    work = d / "work"
    rec = pipeline.compress_sources([src], work, label="RES", parallel=3, min_chunk_mib=1,
                                    max_chunk_mib=1)
    assert len(rec["sources"][0]["parts"]) == 6
    real = pipeline._popen

    def full(args, *a, **k):
        if "disc02-aug.iso" in str(args):
            with open(args[2], "ab") as f:
                f.write(b"\0" * 5_000_000)
            raise RuntimeError("Failed expanding the image: No space left on device")
        return real(args, *a, **k)
    pipeline._popen = full
    try:
        with pytest.raises(RuntimeError, match="No space left"):
            pipeline.build_discs(rec, work, CD, GROUPS)
    finally:
        pipeline._popen = real
    return src, work


@pytest.fixture
def broken(broken_master, tmp_path):
    src, work = broken_master
    shutil.copytree(work, tmp_path / "job" / "work")
    return src, tmp_path / "job" / "work"


def _state(p: Path) -> tuple:
    return p.stat().st_mtime_ns, _sha(p)


@needs_tools
def test_failed_image_is_removed_and_the_set_is_continued(broken, tmp_path):
    from bdpack.restore import restore
    src, work = broken
    assert sorted(p.name for p in work.glob("*.iso*")) == ["disc01-aug.iso",
                                                          "disc01-aug.iso.sha1"]
    rec = pipeline.load_record(work)
    found = resume.find(work, rec)
    assert found["groups"] == GROUPS and found["medium"] == CD and list(found["images"]) == [1]
    before = _state(work / "disc01-aug.iso")
    kit = (work / "restore01" / "manifest.json").read_bytes()
    res = pipeline.build_discs(rec, work, CD, GROUPS, resume=True)
    assert _state(work / "disc01-aug.iso") == before
    assert (work / "restore01" / "manifest.json").read_bytes() == kit
    assert [r["disc"] for r in res] == [1, 2, 3] and [r.get("kept") for r in res] == [
        True, None, None]
    import json
    js = json.loads((work / "production_record.json").read_text(encoding="utf-8"))
    assert js["parameters"]["kept_images"] == [1] and len(js["discs"]) == 3
    out = restore([r["path"] for r in res], tmp_path / "out")
    assert out[0].ok and out[0].actual == _sha(src)


@needs_tools
def test_kept_entry_equals_the_entry_of_a_normal_build(broken):
    _src, work = broken
    rec = pipeline.load_record(work)
    a = pipeline.build_discs(rec, work, CD, GROUPS)
    b = pipeline.build_discs(rec, work, CD, GROUPS, resume=True)
    for x, y in zip(a, b):
        assert y.pop("kept") is True
        for k in ("seconds",):
            x.pop(k), y.pop(k)
        assert x == y


@needs_tools
def test_parity_can_be_added_to_a_finished_set(broken, tmp_path):
    from bdpack import parity
    _src, work = broken
    rec = pipeline.load_record(work)
    pipeline.build_discs(rec, work, CD, GROUPS, resume=True)
    before = [_state(work / f"disc0{i}-aug.iso") for i in (1, 2, 3)]
    res = pipeline.build_discs(rec, work, CD, GROUPS, parity=1, resume=True)
    assert [_state(work / f"disc0{i}-aug.iso") for i in (1, 2, 3)] == before
    path = {r["disc"]: r["path"] for r in res if not r.get("parity")}
    lost = path.pop(2)
    made = parity.rebuild(path, {1: res[3]["path"]}, tmp_path)
    assert _sha(made[2]) == res[1]["iso"]["sha1"] and Path(lost).exists()


@needs_tools
def test_damaged_or_foreign_images_are_not_kept(broken, tmp_path):
    _src, work = broken
    rec = pipeline.load_record(work)
    # another distribution, another medium
    assert pipeline._finished_images(work, rec, [[0], [1, 2, 3], [4, 5]], 0, CD, 8) == {}
    assert pipeline._finished_images(work, rec, GROUPS, 0, MEDIA["DVD"], 8) == {}
    # another compression of a different source
    other = {**rec, "sources": [{**rec["sources"][0], "size": 1}]}
    assert resume.find(work, other) is None
    # one flipped byte in a finished image
    img = work / "disc01-aug.iso"
    good = _sha(img)
    with open(img, "r+b") as f:
        f.seek(3_000_000)
        b = f.read(1)
        f.seek(3_000_000)
        f.write(bytes([b[0] ^ 1]))
    res = pipeline.build_discs(rec, work, CD, GROUPS, resume=True)
    assert "kept" not in res[0] and _sha(img) == res[0]["sha1"]
    assert good                                       # (the time in the manifest differs)
    # without its hash file an image counts as unfinished
    (work / "disc02-aug.iso.sha1").unlink()
    assert sorted(resume.find(work, rec)["images"]) == [1, 3]


@needs_tools
def test_no_space_is_reported_before_anything_changes(broken, monkeypatch):
    _src, work = broken
    rec = pipeline.load_record(work)
    before = {p: p.stat().st_mtime_ns for p in work.rglob("*") if p.is_file()}
    one = CD * 2048
    monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(0, 0, 2 * one - 1))
    # continuing needs two images; from scratch three, and the old one makes room
    assert resume.space(work, rec, GROUPS, 0, CD, {1: 0}) == (2 * one, 2 * one - 1)
    need, free = resume.space(work, rec, GROUPS, 0, CD)
    assert need == 3 * one and free == 2 * one - 1 + (work / "disc01-aug.iso").stat().st_size
    for again in (True, False):
        with pytest.raises(RuntimeError, match="not enough free space"):
            pipeline.build_discs(rec, work, CD, GROUPS, resume=again)
    assert {p: p.stat().st_mtime_ns for p in work.rglob("*") if p.is_file()} == before


# ---------------------------------------------------------------- GUI
@pytest.fixture
def gui(win, broken, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QMessageBox

    import bdpack.gui.workers as W
    _src, work = broken
    win.in_out.setText(str(work.parent))
    win.cmb_medium.setCurrentIndex(4)
    win._set_record(pipeline.load_record(work))
    win.chk_parity.setChecked(False)
    win.said, win.jobs = [], []

    class Fake:
        def __init__(self, *a, **k):
            win.jobs.append((a, k))

        def __getattr__(self, _n):
            return type("S", (), {"connect": lambda *_a: None, "__call__": lambda *_a: False})()
    monkeypatch.setattr(W, "DiscsWorker", Fake)
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, t, m, *a: win.said.append((t, m)))
    return win, work


@needs_tools
def test_gui_continue_uses_the_plan_of_the_finished_images(gui, monkeypatch):
    win, work = gui                                                       # noqa: F811
    assert win._chosen_option()["discs"] == 1            # the table would suggest one disc
    monkeypatch.setattr(win, "_ask_resume", lambda d, m: "resume")
    win._start_discs()
    (a, k), = win.jobs
    assert a[2:] == (CD, GROUPS) and k["resume"] is True and k["parity"] == 0
    assert (work / "disc01-aug.iso").exists() and not win.said


@needs_tools
def test_gui_cancel_rebuild_and_no_space(gui, monkeypatch):
    win, work = gui                                                       # noqa: F811
    img = work / "disc01-aug.iso"
    monkeypatch.setattr(win, "_ask_resume", lambda d, m: None)
    win._start_discs()
    assert not win.jobs and img.exists()
    for answer in ("resume", "rebuild"):
        monkeypatch.setattr(win, "_ask_resume", lambda d, m, a=answer: a)
        with monkeypatch.context() as c:
            c.setattr(shutil, "disk_usage", lambda p: Usage(0, 0, 0))
            c.setattr(resume, "SECTOR", 2048 * 4)        # more than the old image frees
            c.setattr(resume, "find", lambda *_a, _f=resume.find: found)
            found = {"groups": GROUPS, "discs": 3, "medium": CD, "parity": 0,
                     "images": {1: {"roots": 30}}}
            win._start_discs()
        assert not win.jobs and img.exists() and win.said[-1][0] == "Free space"
    win._start_discs()
    assert len(win.jobs) == 1 and win.jobs[0][1]["resume"] is False
    assert not img.exists() and not (work / "disc01-aug.iso.sha1").exists()


@needs_tools
def test_gui_question_and_failure_text(gui, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win, work = gui                                                       # noqa: F811
    seen = {}

    def fake_exec(box):
        seen["text"] = box.text()
        seen["buttons"] = [b.text() for b in box.buttons()]
        seen["default"] = box.defaultButton().text()
        box.defaultButton().click()
        return 0
    monkeypatch.setattr(QMessageBox, "exec", fake_exec)
    rec = win.session.record
    assert win._ask_resume(resume.find(work, rec), 0) == "resume"
    assert "1 of 3" in seen["text"] and seen["default"] == "Continue"
    assert set(seen["buttons"]) == {"Continue", "Rebuild all", "Cancel"}
    win._discs_failed("No space left on device")
    assert "are kept" in win.said[-1][1]
