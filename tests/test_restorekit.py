"""Restore kit — Windows tools only (PowerShell 5.1 + Explorer).

Needs the real tools (7-Zip, xorriso, dvdisaster, powershell); skipped otherwise.
"""
import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bdpack.budget import disc_budget  # noqa: E402
from bdpack.capacity import MEDIA  # noqa: E402
from bdpack.tools import resolve  # noqa: E402

PS = shutil.which("powershell")


def _tools_ok() -> bool:
    if os.name != "nt" or not PS:
        return False
    try:
        return all(Path(resolve(t)).exists() for t in ("7z", "xorriso", "dvdisaster"))
    except Exception:  # noqa: BLE001
        return False


needs_tools = pytest.mark.skipif(not _tools_ok(), reason="Windows/7z/xorriso/dvdisaster missing")


def _sha(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest()


def _extract_iso(iso: Path, dest: Path) -> None:
    """Extracts the disc's file system (7za cannot open ISO → xorriso)."""
    from bdpack.tools import env_with_tools, msyspath
    dest.mkdir(parents=True, exist_ok=True)
    subprocess.run([resolve("xorriso"), "-osirrox", "on", "-indev", msyspath(iso),
                    "-extract", "/", msyspath(dest)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   env=env_with_tools())
    for p in dest.rglob("*"):          # xorriso leaves read-only permissions
        os.chmod(p, 0o666 if p.is_file() else 0o777)


def _run_kit(disc: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(disc / "restore.ps1"), *args, "-Unattended"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL)


def _real_disc_with_same_part_names(built) -> str | None:
    """The kit searches every drive root for a missing part (by design: the user may
    insert the disc in any drive). A real bdpack disc in a drive whose parts have the
    same generic names (0003-chunk03.zip …) makes the missing-disc tests meaningless."""
    import string
    names = {p.name for d in built["discs"] for p in d.glob("*.zip")}
    for letter in string.ascii_uppercase:
        root = Path(f"{letter}:\\")
        try:
            if root.exists() and any((root / n).exists() for n in names):
                return f"{letter}:"
        except OSError:
            continue
    return None


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    if not _tools_ok():
        pytest.skip("tools missing")
    from bdpack.pipeline import build_all_discs

    root = tmp_path_factory.mktemp("kit")
    src = root / "evidence.bin"
    src.write_bytes(os.urandom(5 * 2**20))          # incompressible data: part ≈ source
    base = disc_budget(MEDIA["CD"], 10)
    # 3 MiB "disc": 5 parts (~1 MiB) are spread evenly over at least 2 discs
    budget = dataclasses.replace(base, data_bytes=3 * 2**20)
    res = build_all_discs([src], root / "work", budget, MEDIA["CD"], label="KITTEST",
                          method="deflate", threads=2, parallel=5, min_chunk_mib=1)
    discs = []
    for r in res:
        # each disc in its own parent folder: the kit must not find sibling folders
        d = root / f"drive{r['disc']}" / "disc"
        _extract_iso(Path(r["path"]), d)
        discs.append(d)
    return {"root": root, "src": src, "res": res, "discs": discs}


@needs_tools
def test_disc_layout_is_windows_native(built):
    d1 = built["discs"][0]
    names = {p.name for p in d1.iterdir()}
    assert {"RESTORE.cmd", "restore.ps1", "MANUAL-JOIN.cmd", "manifest.json",
            "README.txt"} <= names
    assert "restore.py" not in names                       # no Python needed
    assert not names & {"geri_yukle.ps1", "GERI-YUKLE.cmd", "ELLE-BIRLESTIR.cmd", "OKUBENI.txt"}
    readme = (d1 / "README.txt").read_text(encoding="utf-8-sig")
    assert "RESTORE INSTRUCTIONS" in readme and "MANUAL-JOIN.cmd" in readme
    for kit in ("RESTORE.cmd", "restore.ps1", "MANUAL-JOIN.cmd", "README.txt"):
        text = (d1 / kit).read_text(encoding="utf-8-sig")
        assert not set(text) & set("çğıöşüÇĞİÖŞÜ"), kit   # kit texts are English
        # (file names come from the manifest; in this test the source name is ASCII)
    assert (d1 / "restore.ps1").read_bytes()[:3] == b"\xef\xbb\xbf"   # BOM for PS 5.1
    man = json.loads((d1 / "manifest.json").read_text(encoding="utf-8"))
    assert man["format_version"] == 4 and "kaynaklar" not in json.dumps(man)
    parts = man["sources"][0]["parts"]
    assert len(built["res"]) >= 2
    assert len({p["disc"] for p in parts}) >= 2
    for p in parts:
        assert p["name"].endswith(".zip"), p               # no volumes (.001/.002)
        assert len(p["raw_sha1"]) == 40 and len(p["zip_sha1"]) == 40
        assert "raw_sha256" not in p and "zip_sha256" not in p
        assert set(p) == {"name", "size", "offset", "length", "raw_sha1", "zip_sha1", "disc"}
    assert sum(p["length"] for p in parts) == built["src"].stat().st_size
    zips = sorted(x for d in built["discs"] for x in d.glob("*.zip"))
    assert len(zips) == len(parts)
    for z in zips:
        with zipfile.ZipFile(z) as zf:
            info = zf.infolist()
            assert len(info) == 1
            assert info[0].compress_type == zipfile.ZIP_DEFLATED   # Explorer opens it
            assert ".part0" in info[0].filename


@needs_tools
def test_explorer_zip_engine_extracts_part(built, tmp_path):
    """Extract one part with Windows Explorer's own ZIP engine (Shell.Application)."""
    z = sorted(built["discs"][0].glob("*.zip"))[0]
    out = tmp_path / "explorer"
    out.mkdir()
    cmd = (f"$sh = New-Object -ComObject Shell.Application; "
           f"$sh.NameSpace('{out}').CopyHere($sh.NameSpace('{z}').Items(), 0x614); "
           f"Start-Sleep -Seconds 2")
    subprocess.run([PS, "-NoProfile", "-Command", cmd], check=True, timeout=120)
    got = list(out.iterdir())
    assert len(got) == 1 and ".part0" in got[0].name
    with zipfile.ZipFile(z) as zf:
        assert got[0].read_bytes() == zf.read(zf.infolist()[0])


@needs_tools
def test_kit_restores_from_separate_discs(built, tmp_path):
    d1, *rest = built["discs"]
    out = tmp_path / "restored"
    r = _run_kit(d1, "-Target", str(out), "-Search", ",".join(map(str, rest)))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "SHA-1 OK" in r.stdout
    assert _sha(out / "evidence.bin") == _sha(built["src"])
    record = (out / "restore_log.txt").read_text(encoding="utf-8-sig")
    assert "SHA-1 OK" in record


@needs_tools
def test_kit_missing_disc_stops_cleanly(built, tmp_path):
    drive = _real_disc_with_same_part_names(built)
    if drive:
        pytest.skip(f"a real bdpack disc with the same part names is in drive {drive}")
    d1 = built["discs"][0]
    out = tmp_path / "restored"
    r = _run_kit(d1, "-Target", str(out))
    assert r.returncode == 3, r.stdout + r.stderr
    assert "Part not found" in r.stdout
    assert not (out / "evidence.bin").exists()                 # no half-written file is left


@needs_tools
def test_parallel_zip_caps_chunk_size(tmp_path):
    from bdpack.parallel import parallel_zip
    src = tmp_path / "k.bin"
    src.write_bytes(os.urandom(3 * 2**20))
    chunks = parallel_zip(src, tmp_path / "p", workers=2, method="deflate",
                          min_chunk=2**20, max_chunk=600 * 1024)
    assert len(chunks) == 6                                 # independent of the worker count
    assert all(c.length <= 600 * 1024 for c in chunks)
    joined = b"".join(zipfile.ZipFile(c.parts[0]).read(f"k.bin.part{c.index:04d}")
                      for c in chunks)
    assert joined == src.read_bytes()


def _run_manual(disc: Path, target: Path, *search: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["cmd", "/c", str(disc / "MANUAL-JOIN.cmd"), str(target),
                           "/unattended", *map(str, search)],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL)


@needs_tools
def test_manual_join_without_powershell(built, tmp_path):
    d1, *rest = built["discs"]
    out = tmp_path / "manual"
    r = _run_manual(d1, out, *rest)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "SHA1 OK" in r.stdout
    assert _sha(out / "evidence.bin") == _sha(built["src"])
    assert not list(out.glob("*.partial"))


@needs_tools
def test_manual_join_missing_disc(built, tmp_path):
    drive = _real_disc_with_same_part_names(built)
    if drive:
        pytest.skip(f"a real bdpack disc with the same part names is in drive {drive}")
    out = tmp_path / "manual"
    r = _run_manual(built["discs"][0], out)
    assert r.returncode == 3, r.stdout + r.stderr
    assert not (out / "evidence.bin").exists()
    assert not list(out.glob("*.partial"))


@needs_tools
def test_kit_corrupt_part_never_gets_evidence_name(built, tmp_path):
    """Corrupt part: the ZIP CRC or the part hash catches it; no file with the evidence name appears."""
    bad = tmp_path / "corrupt"
    for d in built["discs"]:
        shutil.copytree(d, bad / d.parent.name)
    z = sorted((bad / "drive1").glob("*.zip"))[0]
    raw = bytearray(z.read_bytes())
    mid = len(raw) // 2
    raw[mid] ^= 0xFF                                       # a single byte in the compressed data
    z.write_bytes(bytes(raw))
    out = tmp_path / "restored"
    r = _run_kit(bad / "drive1", "-Target", str(out), "-Search", str(bad / "drive2"))
    assert r.returncode in (2, 5), r.stdout + r.stderr
    assert not (out / "evidence.bin").exists()
    assert "evidence.bin" not in {p.name for p in out.iterdir()}


@needs_tools
def test_production_record_and_image_hashes(built):
    work = Path(built["res"][0]["path"]).parent
    t = json.loads((work / "production_record.json").read_text(encoding="utf-8"))
    assert t["sources"][0]["sha1"] == _sha(built["src"])
    assert t["sources"][0]["read_mode"].startswith("uncached")
    assert t["tools"]["dvdisaster"]["version"].startswith("dvdisaster")
    assert len(t["discs"]) == len(built["res"])
    for d in built["res"]:
        aug = Path(d["path"])
        line = (work / f"{aug.name}.sha1").read_text(encoding="ascii").split()
        assert line[0] == _sha(aug) == d["sha1"]
        assert not (work / f"{aug.name}.sha256").exists()
        assert not (work / aug.name.replace("-aug", "")).exists()   # no intermediate ISO is left
    assert "PRODUCTION RECORD" in (work / "production_record.txt").read_text(encoding="utf-8-sig")


@needs_tools
def test_production_record_has_durability_metrics_and_chart(built):
    work = Path(built["res"][0]["path"]).parent
    t = json.loads((work / "production_record.json").read_text(encoding="utf-8"))
    txt = (work / "production_record.txt").read_text(encoding="utf-8-sig")
    assert "DURABILITY" in txt and "EXACT" in txt and "MODEL" in txt
    # the test builds CD-size images: no physical model, no disc map, reason stated
    assert "MODEL: not computed — CD test medium" in txt and "Disc map" not in txt
    assert "SOURCES" in txt and "[K1]" in txt and "rs03-fix.c:519" in txt and "[K6]" in txt
    assert "NOT VERIFIED" in txt                       # 24.0 mm secondary source
    assert [k["code"] for k in t["durability_sources"]] == [
        "K1", "K2", "K3", "K4", "K5", "K6", "K7"]
    for d, r in zip(t["discs"], built["res"]):
        dy = d["durability"]
        k = dy["exact"]
        L = d["ecc"]["header"]["sectorsPerLayer"]
        assert k["roots"] == d["ecc"]["roots"] and k["layer_sectors"] == L
        assert k["contiguous_sectors"] == d["ecc"]["roots"] * L
        assert dy["model"] == {"available": False, "reason": "CD test medium: no physical model"}
        assert (work / dy["chart"]).stat().st_size > 1000          # PNG written
        assert "disc_map" not in dy
        assert r["durability"]["exact"] == k


@needs_tools
@pytest.mark.parametrize("method,ctype", [("deflate_ultra", zipfile.ZIP_DEFLATED),
                                          ("deflate", zipfile.ZIP_DEFLATED),
                                          ("deflate_fast", zipfile.ZIP_DEFLATED),
                                          ("store", zipfile.ZIP_STORED)])
def test_every_gui_method_is_windows_native(tmp_path, method, ctype):
    """Every GUI option produces a ZIP with a method that Explorer/.NET/tar can open."""
    from bdpack.parallel import parallel_zip
    src = tmp_path / "k.bin"
    src.write_bytes(os.urandom(2**20) + bytes(2**20))     # half of it compresses
    chunks = parallel_zip(src, tmp_path / "p", workers=1, method=method,
                          min_chunk=2**20, max_chunk=None)
    with zipfile.ZipFile(chunks[0].parts[0]) as zf:
        info = zf.infolist()[0]
        assert info.compress_type == ctype
        assert zf.read(info) == src.read_bytes()[:chunks[0].length]


@needs_tools
def test_discs_are_balanced_and_filled_with_ecc(built):
    """Balanced distribution: the data difference between discs is at most one part;
    every image fills the medium (free space becomes ECC)."""
    res = built["res"]
    assert len({r["ecc"]["bytes"] for r in res}) == 1          # every image has the same size
    zips = [r["zip"]["bytes"] for r in res]
    work = Path(res[0]["path"]).parent
    part = max(p.stat().st_size for p in (work / "parts_iso").glob("*.zip"))
    assert max(zips) - min(zips) <= part


@needs_tools
def test_two_phase_decide_after_compression(tmp_path):
    """Compress first, then choose the disc count from the REAL size, then build."""
    from bdpack.pipeline import (build_discs, compress_sources, disc_options,
                                 load_record)
    src = tmp_path / "evidence.bin"
    src.write_bytes(os.urandom(3 * 2**20) + bytes(3 * 2**20))   # half of it compresses
    work = tmp_path / "work"
    record = compress_sources([src], work, label="TWOPHASE", parallel=3,
                             min_chunk_mib=1, max_chunk_mib=2)
    assert record["zip_total_bytes"] < src.stat().st_size         # it really compressed
    assert load_record(work) == record                             # record is on disk
    assert not list(work.glob("disc*"))                          # no disc yet
    opts = disc_options(record, MEDIA["CD"])
    assert opts[0]["recommended"] and opts[0]["discs"] == 1
    assert [o["discs"] for o in opts] == [1, 2, 3]
    roots = [o["roots"] for o in opts]
    assert roots == sorted(roots)                                # more discs → more ECC
    choice = opts[1]                                             # choose 2 discs
    res = build_discs(record, work, MEDIA["CD"], choice["groups"])
    assert len(res) == 2
    d1 = tmp_path / "s1" / "disc"
    d2 = tmp_path / "s2" / "disc"
    _extract_iso(Path(res[0]["path"]), d1)
    _extract_iso(Path(res[1]["path"]), d2)
    out = tmp_path / "restored"
    r = _run_kit(d1, "-Target", str(out), "-Search", str(d2))
    assert r.returncode == 0, r.stdout + r.stderr
    assert _sha(out / "evidence.bin") == _sha(src)
    # GUI path (29.11.2026): verification always on → SHA-1 in the manifest, the kit checks it
    man = json.loads((d1 / "manifest.json").read_text(encoding="utf-8"))
    assert man["sources"][0]["sha1"] == _sha(src)
    assert all(len(p["raw_sha1"]) == 40 for p in man["sources"][0]["parts"])
    assert "SHA-1 OK" in r.stdout
    assert record["verified"] and "read twice" in record["verification"]
    assert "uncached" in record["verification"]          # the measured mode is recorded
    manual_out = tmp_path / "manual"
    r2 = _run_manual(d1, manual_out, d2)
    assert r2.returncode == 0, r2.stdout + r2.stderr
    assert _sha(manual_out / "evidence.bin") == _sha(src)
    # everything in the job folder: the log exists, the temp folder was cleaned up
    log = (work / "bdpack_log.txt").read_text(encoding="utf-8")
    assert "COMPRESSION finished" in log and "DISC PRODUCTION finished" in log
    assert "command:" in log and "dvdisaster" in log
    assert not (work / "_tmp").exists()


@needs_tools
@pytest.mark.parametrize("variant", ["ps", "manual"])
def test_all_discs_copied_into_one_folder(built, tmp_path, variant):
    """The user copies the content of all discs into ONE folder (kit files are
    overwritten) and restores from there: it must come back exactly without asking for a disc."""
    one = tmp_path / "one_folder"
    for d in reversed(built["discs"]):            # reversed so the last disc is not written last
        shutil.copytree(d, one, dirs_exist_ok=True)
    out = tmp_path / "restored"
    if variant == "ps":
        r = _run_kit(one, "-Target", str(out))
    else:
        r = _run_manual(one, out)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _sha(out / "evidence.bin") == _sha(built["src"])
    assert "not found" not in r.stdout.lower()     # did not ask for a disc


@needs_tools
def test_parallel_zip_reports_worker_speed(tmp_path):
    from bdpack.parallel import parallel_zip
    src = tmp_path / "k.bin"
    # text-like data: many matches → the highest level is slow, workers can be observed
    import random
    rnd = random.Random(7)
    words = [bytes(rnd.choice(b"abcdefghijklmnopqrstuvwxyz") for _ in range(rnd.randint(3, 9)))
             for _ in range(5000)]
    buf = bytearray()
    while len(buf) < 64 * 2**20:
        buf += b" ".join(rnd.choice(words) for _ in range(4096)) + b"\n"
    # 4 parts x 16 MiB: the feeder writes in 8 MiB blocks; if the part were one block long
    # the counter would stay at 0 until the part finished and the test would fail by chance
    src.write_bytes(bytes(buf[:64 * 2**20]))
    seen = []
    parallel_zip(src, tmp_path / "p", workers=2, method="deflate_ultra",
                 min_chunk=2**20, max_chunk=16 * 2**20, worker_cb=seen.append)
    assert seen, "no worker info received"
    last_total = seen[-1]["total"]
    assert last_total == 4
    assert all(len(x["running"]) <= 2 for x in seen)          # at most 2 concurrent
    observed = [w for x in seen for w in x["running"] if w["processed"] > 0]
    # if a worker was observed while running its speed must be > 0 (a very fast run may go unobserved)
    assert all(w["speed"] > 0 for w in observed)
    assert observed or len(seen) <= 3
    assert seen[-1]["written"] > 0                           # compressed bytes are measured
    assert seen[-1]["written"] < seen[-1]["read"]          # text-like data shrinks


@needs_tools
@pytest.mark.parametrize("variant", ["ps", "manual"])
def test_english_kit_restores_turkish_file_name(tmp_path, variant):
    """Kit texts are English; a source file name with Turkish letters is still restored exactly."""
    from bdpack.pipeline import build_discs, compress_sources
    src = tmp_path / "kanıt_şüpheli Çağrı.bin"
    src.write_bytes(os.urandom(2 * 2**20 + 11))
    work = tmp_path / "work"
    record = compress_sources([src], work, parallel=2, min_chunk_mib=1, max_chunk_mib=1)
    n = len(record["sources"][0]["parts"])
    res = build_discs(record, work, MEDIA["CD"], [list(range(n))])
    disc = tmp_path / "s1" / "disc"
    _extract_iso(Path(res[0]["path"]), disc)
    out = tmp_path / "restored"
    r = _run_kit(disc, "-Target", str(out)) if variant == "ps" else _run_manual(disc, out)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _sha(out / src.name) == _sha(src)
    assert ("SHA-1 OK" if variant == "ps" else "SHA1 OK") in r.stdout
    assert not list(out.glob("*.partial"))


@needs_tools
@pytest.mark.parametrize("verify", [False, True])
def test_manual_join_keeps_trailing_ctrl_z(tmp_path, verify):
    """Bug found in real data (28.11.2026): when a part ended with 0x1A (Ctrl-Z),
    cmd '>>' dropped that byte → the restored file was 1 byte short."""
    from bdpack.pipeline import build_discs, compress_sources
    src = tmp_path / "ctrlz.bin"
    src.write_bytes(b"\x1a" * (3 * 2**20 + 7))          # every part ends with 0x1A
    work = tmp_path / "work"
    record = compress_sources([src], work, parallel=3, min_chunk_mib=1, max_chunk_mib=1,
                             verify=verify)
    n = len(record["sources"][0]["parts"])
    assert n >= 3
    res = build_discs(record, work, MEDIA["CD"], [list(range(n))])
    disc = tmp_path / "s1" / "disc"
    _extract_iso(Path(res[0]["path"]), disc)
    out = tmp_path / "manual"
    r = _run_manual(disc, out)
    assert r.returncode == 0, r.stdout + r.stderr
    got = out / "ctrlz.bin"
    assert got.stat().st_size == src.stat().st_size, r.stdout
    assert _sha(got) == _sha(src)
    assert "Part not found" not in r.stdout
    # the PowerShell kit also restores exactly from the same manifest (with / without hashes)
    ps_out = tmp_path / "ps"
    r2 = _run_kit(disc, "-Target", str(ps_out))
    assert r2.returncode == 0, r2.stdout + r2.stderr
    assert _sha(ps_out / "ctrlz.bin") == _sha(src)
    assert ("SHA-1 OK" if verify else "no digest recorded") in r2.stdout
    readme = (disc / "README.txt").read_text(encoding="utf-8-sig")
    assert ("read twice" in readme) == verify
    assert ("verification switched off" in readme) == (not verify)


@needs_tools
def test_manual_join_size_check_catches_loss(built, tmp_path):
    """Even on the path without SHA, missing bytes do not pass silently: the size check stops it."""
    d1, *rest = built["discs"]
    bad = tmp_path / "bad"
    shutil.copytree(d1, bad)
    man = json.loads((bad / "manifest.json").read_text(encoding="utf-8"))
    man["sources"][0]["sha1"] = None
    man["sources"][0]["size"] += 1                       # as if one byte were missing
    from bdpack.restorekit import manual_join_cmd
    (bad / "MANUAL-JOIN.cmd").write_bytes(
        manual_join_cmd(man).replace("\n", "\r\n").encode("utf-8"))
    r = _run_manual(bad, tmp_path / "out", *rest)
    assert r.returncode == 2, r.stdout + r.stderr
    assert "ERROR: Size mismatch" in r.stdout and "expected" in r.stdout
    assert not (tmp_path / "out" / "evidence.bin").exists()


@needs_tools
def test_unstable_source_read_stops_packaging(tmp_path, monkeypatch):
    """If the source differs between the two reads (G: ADATA incident) the job stops and no record is written."""
    import bdpack.tools as T
    from bdpack.pipeline import RECORD_NAME, compress_sources
    src = tmp_path / "evidence.bin"
    src.write_bytes(os.urandom(3 * 2**20 + 5))
    orig = T.UncachedReader.read
    state = {"n": 0}

    def corrupt_read(self):
        b = orig(self)
        state["n"] += 1
        if state["n"] == 1 and b:           # a single byte is corrupted in read 1
            b = b[:100] + bytes([b[100] ^ 0x01]) + b[101:]
        return b

    monkeypatch.setattr(T.UncachedReader, "read", corrupt_read)
    work = tmp_path / "work"
    with pytest.raises(RuntimeError, match="DIFFERED BETWEEN THE TWO READS"):
        compress_sources([src], work, parallel=3, min_chunk_mib=1, max_chunk_mib=1)
    assert not (work / RECORD_NAME).exists()
    log = (work / "bdpack_log.txt").read_text(encoding="utf-8")
    assert "READ MISMATCH" in log and "part 1 " in log      # only the corrupted part
    assert "part 2 " not in log


def test_source_device_error_stops_packaging_and_is_logged(tmp_path, monkeypatch):
    """Drive read error (WinError 1117, ADATA incident): the job stops, no record is written, it is logged."""
    import bdpack.tools as T
    from bdpack.pipeline import RECORD_NAME, compress_sources
    src = tmp_path / "evidence.bin"
    src.write_bytes(os.urandom(3 * 2**20 + 5))
    orig = T.UncachedReader.read
    state = {"n": 0}

    def device_error(self):
        state["n"] += 1
        if state["n"] == 2:                  # the drive fails on the 2nd block
            raise OSError(22, "I/O device error", None, 1117)
        return orig(self)

    monkeypatch.setattr(T.UncachedReader, "read", device_error)
    work = tmp_path / "work"
    with pytest.raises(RuntimeError, match="SOURCE UNREADABLE"):
        compress_sources([src], work, parallel=3, min_chunk_mib=1, max_chunk_mib=1)
    assert not (work / RECORD_NAME).exists()
    assert not list(work.glob("**/*.zip"))
    log = (work / "bdpack_log.txt").read_text(encoding="utf-8")
    assert "SOURCE UNREADABLE" in log and "evidence.bin" in log and "bytes " in log


@needs_tools
def test_first_read_chunk_hashes_match_feeder(tmp_path):
    """The part boundaries and hashes of read 1 are exactly those of the compression."""
    from bdpack.parallel import parallel_zip, plan_chunks
    from bdpack.pipeline import _first_read
    src = tmp_path / "k.bin"
    src.write_bytes(os.urandom(5 * 2**20 + 333))
    bounds = plan_chunks(src.stat().st_size, 4, 2**20, 2**20)
    whole, parts, mode = _first_read(src, bounds, None, 0, src.stat().st_size, 1, 1)
    assert whole == _sha(src)
    chunks = parallel_zip(src, tmp_path / "p", workers=4, method="store",
                          min_chunk=2**20, max_chunk=2**20)
    assert [(c.start, c.length) for c in chunks] == bounds
    assert [c.raw_hash for c in chunks] == parts


@needs_tools
def test_manual_join_catches_wrong_content(built, tmp_path):
    """A valid ZIP with different content (CRC matches): MANUAL-JOIN catches it with SHA-1,
    the file does not get the evidence name."""
    bad = tmp_path / "corrupt"
    for d in built["discs"]:
        shutil.copytree(d, bad / d.parent.name)
    z = sorted((bad / "drive1").glob("*.zip"))[0]
    with zipfile.ZipFile(z) as zf:
        info = zf.infolist()[0]
        data = bytearray(zf.read(info))
    data[len(data) // 2] ^= 0xFF
    z.unlink()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(info.filename, bytes(data))
    out = tmp_path / "manual"
    r = _run_manual(bad / "drive1", out, *[bad / d.parent.name for d in built["discs"][1:]])
    assert r.returncode == 2, r.stdout + r.stderr
    assert "SHA1 MISMATCH" in r.stdout
    assert not (out / "evidence.bin").exists()


@needs_tools
@pytest.mark.parametrize("variant", ["ps", "manual"])
def test_old_sha256_manifest_still_restores(built, tmp_path, variant):
    """Old-version (v4 and earlier) disc manifest: Turkish keys + sha256.
    The new kit reads both and checks with sha256."""
    from bdpack.restorekit import MANIFEST_KEYS_EN
    src = built["src"].read_bytes()
    one = tmp_path / "one"
    for d in reversed(built["discs"]):
        shutil.copytree(d, one, dirs_exist_ok=True)
    tr = {v: k for k, v in MANIFEST_KEYS_EN.items()}

    def to_turkish(o):
        if isinstance(o, dict):
            return {tr.get(k, k): to_turkish(v) for k, v in o.items()}
        return [to_turkish(v) for v in o] if isinstance(o, list) else o
    man = to_turkish(json.loads((one / "manifest.json").read_text(encoding="utf-8")))
    assert "kaynaklar" in man and "parcalar" in man["kaynaklar"][0]
    for s in man["kaynaklar"]:
        s.pop("sha1")
        s["sha256"] = hashlib.sha256(src).hexdigest()
        for p in s["parcalar"]:
            p.pop("ham_sha1")
            p.pop("zip_sha1")
            p["ham_sha256"] = hashlib.sha256(
                src[p["baslangic"]:p["baslangic"] + p["uzunluk"]]).hexdigest()
    (one / "manifest.json").write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
    from bdpack.restorekit import manual_join_cmd
    (one / "MANUAL-JOIN.cmd").write_bytes(
        manual_join_cmd(man).replace("\n", "\r\n").encode("utf-8"))
    out = tmp_path / "restored"
    r = _run_kit(one, "-Target", str(out)) if variant == "ps" else _run_manual(one, out)
    assert r.returncode == 0, r.stdout + r.stderr
    assert ("SHA-256 OK" if variant == "ps" else "SHA256 OK") in r.stdout
    assert _sha(out / "evidence.bin") == _sha(built["src"])
