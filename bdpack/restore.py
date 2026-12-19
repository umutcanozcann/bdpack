"""bdpack — restore source files directly from (repaired) disc images.

No mounting and no extraction to a temporary folder: the ISO 9660 / Joliet
directory of each image is parsed, every ZIP part is read in place from its
extent inside the image, decompressed and written to its byte range of the
source file. Every part is checked against its raw hash and every source file
against its whole-file hash from manifest.json; a file is renamed from
`.partial` to its real name only when the whole-file hash matches.
"""
from __future__ import annotations

import hashlib
import io
import json
import struct
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .i18n import _
from .tools import Aborted

SECTOR = 2048


# ---------------------------------------------------------------- ISO 9660 / Joliet
@dataclass
class IsoFile:
    name: str
    extent: int      # first sector
    size: int


class IsoImage:
    """Root directory of an ISO 9660 image (Joliet names when present)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.f = open(self.path, "rb")
        self.files: dict[str, IsoFile] = {}
        self.label = ""
        root = None
        joliet = False
        for s in range(16, 32):
            d = self._sector(s)
            if d[1:6] != b"CD001":
                break
            t = d[0]
            if t == 1 and root is None:
                root = d[156:190]
                self.label = d[40:72].decode("ascii", "replace").strip()
            elif t == 2 and d[88:91] in (b"%/@", b"%/C", b"%/E"):
                root, joliet = d[156:190], True
            elif t == 255:
                break
        if root is None:
            raise ValueError(_("{name}: no ISO 9660 volume descriptor").format(
                name=self.path.name))
        ext, size = struct.unpack("<I", root[2:6])[0], struct.unpack("<I", root[10:14])[0]
        self._read_dir(ext, size, joliet)

    def _sector(self, n: int) -> bytes:
        self.f.seek(n * SECTOR)
        return self.f.read(SECTOR)

    def _read_dir(self, ext: int, size: int, joliet: bool) -> None:
        self.f.seek(ext * SECTOR)
        data = self.f.read(size)
        i = 0
        while i < len(data):
            ln = data[i]
            if ln == 0:                                   # rest of this sector is padding
                i = (i // SECTOR + 1) * SECTOR
                continue
            rec = data[i:i + ln]
            flags = rec[25]
            nlen = rec[32]
            raw = rec[33:33 + nlen]
            i += ln
            if raw in (b"\x00", b"\x01") or flags & 0x02:  # . / .. / subdirectories
                continue
            name = raw.decode("utf-16-be" if joliet else "ascii", "replace")
            name = name.split(";")[0]
            if not joliet and name.endswith("."):
                name = name[:-1]
            e, sz = struct.unpack("<I", rec[2:6])[0], struct.unpack("<I", rec[10:14])[0]
            if flags & 0x80 and name in self.files:       # multi-extent file
                self.files[name].size += sz
            else:
                self.files[name] = IsoFile(name, e, sz)

    def open(self, name: str) -> io.BufferedReader:
        f = self.files[name]
        return io.BufferedReader(_Window(self.path, f.extent * SECTOR, f.size), 1 << 20)

    def read(self, name: str) -> bytes:
        with self.open(name) as f:
            return f.read()

    def close(self) -> None:
        self.f.close()


class _Window(io.RawIOBase):
    """Read-only, seekable view of a byte range of a file."""

    def __init__(self, path: Path, start: int, size: int):
        self.f = open(path, "rb")
        self.start, self.size, self.pos = start, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, off: int, whence: int = 0) -> int:
        self.pos = {0: off, 1: self.pos + off, 2: self.size + off}[whence]
        return self.pos

    def readinto(self, b) -> int:
        n = max(0, min(len(b), self.size - self.pos))
        if n == 0:
            return 0
        self.f.seek(self.start + self.pos)
        data = self.f.read(n)
        b[:len(data)] = data
        self.pos += len(data)
        return len(data)

    def close(self) -> None:
        self.f.close()
        super().close()


# ---------------------------------------------------------------- manifest
def read_manifest(img: IsoImage) -> dict:
    from .restorekit import manifest_en
    return manifest_en(json.loads(img.read("manifest.json").decode("utf-8-sig")))


def disc_of(manifest: dict) -> tuple[int, int]:
    a, b = str(manifest.get("disc", "1/1")).split("/")
    return int(a), int(b)


def _digest(d: dict, prefix: str = "") -> tuple[str, str]:
    for alg in ("sha1", "sha256"):
        if d.get(prefix + alg):
            return alg, d[prefix + alg].lower()
    return "", ""


# ---------------------------------------------------------------- restore
@dataclass
class Result:
    name: str
    size: int
    alg: str
    expected: str
    actual: str
    ok: bool
    path: str
    note: str = ""


def restore(images: list[str | Path], target: str | Path,
            cb: Callable[[str, float], None] | None = None,
            stop=None) -> list[Result]:
    """Restores every source in the manifests of `images` into `target`.

    `cb(text, fraction)` reports progress. Raises if a disc of the set is missing.
    """
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    log = open(target / "restore_log.txt", "a", encoding="utf-8")

    def say(text: str, frac: float) -> None:
        log.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
        log.flush()
        if cb:
            cb(text, frac)

    isos = [IsoImage(p) for p in images]
    by_disc: dict[int, IsoImage] = {}
    manifest = None
    for iso in isos:
        m = read_manifest(iso)
        i, n = disc_of(m)
        by_disc[i] = iso
        manifest = manifest or m
    n_discs = disc_of(manifest)[1]
    missing = [i for i in range(1, n_discs + 1) if i not in by_disc]
    sources = manifest["sources"]
    need = {p["disc"] for s in sources for p in s["parts"]}
    if set(need) - set(by_disc):
        raise RuntimeError(_("disc image(s) missing: {which} of {n}").format(
            which=sorted(set(need) - set(by_disc)), n=n_discs))
    total = sum(s["size"] for s in sources) or 1
    done = 0
    results: list[Result] = []
    say(_("restore started · {n} source file(s) · discs {discs} of {total}").format(
        n=len(sources), discs=", ".join(str(i) for i in sorted(by_disc)), total=n_discs)
        + (_(" (not needed: {missing})").format(missing=missing) if missing else ""), 0.0)
    for s in sources:
        alg, want = _digest(s)
        out = target / s["name"]
        partial = out.with_name(out.name + ".partial")
        whole = hashlib.new(alg or "sha1")
        note = ""
        with open(partial, "wb") as fo:
            fo.truncate(s["size"])
            for p in sorted(s["parts"], key=lambda x: x["offset"]):
                if stop is not None and stop.is_set():
                    raise Aborted(_("restore cancelled"))
                iso = by_disc[p["disc"]]
                palg, pwant = _digest(p, "raw_")
                ph = hashlib.new(palg or "sha1")
                with zipfile.ZipFile(iso.open(p["name"])) as z:
                    entry = z.infolist()[0]
                    fo.seek(p["offset"])
                    with z.open(entry) as zi:
                        got = 0
                        while True:
                            b = zi.read(4 << 20)
                            if not b:
                                break
                            fo.write(b)
                            ph.update(b)
                            whole.update(b)
                            got += len(b)
                            done += len(b)
                            say_frac = done / total
                            if cb:
                                cb(_("{file} · {part} (disc {disc})").format(
                                    file=s["name"], part=p["name"], disc=p["disc"]), say_frac)
                if got != p["length"]:
                    raise RuntimeError(_("{part}: {got:,} bytes, expected {want:,}").format(
                        part=p["name"], got=got, want=p["length"]))
                if pwant and ph.hexdigest() != pwant:
                    raise RuntimeError(_("{part}: {alg} MISMATCH ({got} ≠ {want})").format(
                        part=p["name"], alg=palg.upper(), got=ph.hexdigest(), want=pwant))
                say(_("  {part} disc {disc} → offset {offset:,} · ").format(
                    part=p["name"], disc=p["disc"], offset=p["offset"])
                    + (_("{alg} OK").format(alg=palg.upper()) if pwant
                       else _("no part hash in manifest")),
                    done / total)
        actual = whole.hexdigest()
        ok = (not want) or actual == want
        if ok:
            if out.exists():
                same = hashlib.new(alg or "sha1")
                with open(out, "rb") as fx:
                    for b in iter(lambda: fx.read(8 << 20), b""):
                        same.update(b)
                if same.hexdigest() == actual:
                    partial.unlink()
                    note = _("identical file already present")
                else:
                    note = _("a different file with this name exists; kept as .partial")
                    out = partial
            else:
                partial.replace(out)
        else:
            out = partial
            note = _("whole-file hash MISMATCH; kept as .partial")
        if not want:
            note = (note + "; " if note else "") +                 _("NOT VERIFIED — the manifest has no hash (compression verification was off)")
        results.append(Result(s["name"], s["size"], alg.upper(), want, actual, ok, str(out), note))
        say(f"{s['name']}: " + ((_("{alg} OK ") if ok else _("{alg} MISMATCH ")).format(
            alg=alg.upper()) if want else "")
            + actual
            + (f" ({note})" if note else ""), done / total)
    for iso in isos:
        iso.close()
    say(_("restore finished"), 1.0)
    log.close()
    return results
