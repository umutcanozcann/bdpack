"""Parity discs: rebuild whole lost discs of a set from the remaining ones.

RS03 (dvdisaster) repairs unreadable sectors inside one disc; it cannot bring back a
disc that is gone. Parity discs do: with m parity discs, ANY m discs of the set (data
or parity) may be lost.

Format (permanent once burned — do not change, only add):
  * D_i   = the ISO region of data disc i (the first `iso_bytes` bytes of its image, not
            the RS03 part), padded with zero bytes to the longest one;
  * P_k   = sum over i of c[k][i] * D_i, byte by byte in GF(2^8), polynomial 0x11D;
  * c     = Cauchy matrix 1/(x_k + y_i), x_k = n + k, y_i = i (counted from 0), every
            column divided by its first element. The first row is therefore all ones:
            the first parity disc is the plain XOR of the data discs. Every square
            submatrix is invertible, which is why any m losses can be solved.
  * every parity disc carries, in manifest.json, the coefficients themselves and the
    length and hash of every data ISO, so each one is sufficient on its own;
  * P_k is stored in files of at most 512 MiB (ISO 9660 level 2 allows < 4 GiB).

Survivors are hashed while they are used and a rebuilt disc is only accepted when its
hash matches the one recorded on the parity disc.

Published basis (the code here is written for bdpack; one parity disc per 7 data discs is
our own choice, not taken from these):
  * I. S. Reed, G. Solomon, "Polynomial Codes Over Certain Finite Fields", J. SIAM 8(2),
    300-304, 1960. doi:10.1137/0108018 - the code itself.
  * J. S. Plank, "A Tutorial on Reed-Solomon Coding for Fault-Tolerance in RAID-like
    Systems", Software: Practice & Experience 27(9), 995-1012, 1997 - use against lost
    disks. Its matrix was corrected in J. S. Plank, Y. Ding, same journal 35(2), 189-194,
    2005; that matrix is not used here.
  * J. S. Plank, L. Xu, "Optimizing Cauchy Reed-Solomon Codes for Fault-Tolerant Network
    Storage Applications", IEEE NCA 2006, 173-180. doi:10.1109/nca.2006.43 - Cauchy matrix.
  * H. P. Anvin, "The mathematics of RAID-6", 2004-2011 - same field and polynomial.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .i18n import _
from .tools import HASH_ALG, Aborted, new_hash

SECTOR = 2048
POLY = 0x11D
PIECE = 512 * 2**20          # size of one parity file on the disc
BLOCK = 16 * 2**20           # bytes of every disc processed per step
SLICE = 2**20                # cache-sized slice of the GF arithmetic
DISCS_PER_PARITY = 7         # recommendation: one parity disc per 7 data discs
MAX_PARITY = 8


# ---------------------------------------------------------------- GF(2^8)
_EXP = [0] * 510
_LOG = [0] * 256
_x = 1
for _k in range(255):
    _EXP[_k] = _EXP[_k + 255] = _x
    _LOG[_x] = _k
    _x = (_x << 1) ^ (POLY if _x & 0x80 else 0)


def gf_mul(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def gf_inv(a: int) -> int:
    if not a:
        raise ZeroDivisionError("0 has no inverse in GF(2^8)")
    return _EXP[255 - _LOG[a]]


def recommended(n: int) -> int:
    """Suggested number of parity discs: 2–6 discs → 1, 7–12 → 2, 13–18 → 3 …
    (a single disc gets none: its parity would just be a second copy)."""
    return min(MAX_PARITY, -(-n // DISCS_PER_PARITY)) if n >= 2 else 0


def coefficients(n: int, m: int) -> list[list[int]]:
    """m rows of n coefficients (see the module text)."""
    if n < 1 or m < 1 or n + m > 255:
        raise ValueError(_("parity: unsupported disc count ({n} + {m})").format(n=n, m=m))
    c = [[gf_inv((n + k) ^ i) for i in range(n)] for k in range(m)]
    return [[gf_mul(c[k][i], gf_inv(c[0][i])) for i in range(n)] for k in range(m)]


def invert(a: list[list[int]]) -> list[list[int]]:
    n = len(a)
    w = [list(r) + [int(i == j) for j in range(n)] for i, r in enumerate(a)]
    for c in range(n):
        p = next((r for r in range(c, n) if w[r][c]), None)
        if p is None:
            raise ValueError("singular matrix")
        w[c], w[p] = w[p], w[c]
        f = gf_inv(w[c][c])
        w[c] = [gf_mul(f, v) for v in w[c]]
        for r in range(n):
            if r != c and w[r][c]:
                g = w[r][c]
                w[r] = [v ^ gf_mul(g, u) for v, u in zip(w[r], w[c])]
    return [r[n:] for r in w]


def _table(c: int):
    """Product table of coefficient c for two bytes at a time (65536 × uint16)."""
    import numpy as np
    t = np.array([gf_mul(c, v) for v in range(256)], np.uint16)
    return (t[None, :] | (t[:, None] << 8)).reshape(-1).astype(np.uint16)


# ---------------------------------------------------------------- streams
@dataclass
class Stream:
    """One input of `combine`: `length` bytes made of consecutive file regions
    [(path, start, size)]; reads past the end return zero bytes."""
    name: str
    regions: list[tuple[str, int, int]]
    length: int
    sha: str = ""                   # expected hash ("" = not checked)

    def read_into(self, handles: dict, pos: int, buf: memoryview) -> int:
        """Fill `buf` from position `pos`; returns the number of real (hashed) bytes."""
        want = max(0, min(len(buf), self.length - pos))
        done = 0
        base = 0
        for path, start, size in self.regions:
            if done < want and base <= pos + done < base + size:
                off = pos + done - base
                n = min(want - done, size - off)
                f = handles.get(path)
                if f is None:
                    f = handles[path] = open(path, "rb", buffering=0)
                f.seek(start + off)
                while n:
                    got = f.readinto(buf[done:done + n])
                    if not got:
                        raise OSError(_("{name}: the file ends too early").format(name=self.name))
                    done += got
                    n -= got
            base += size
        if done < want:
            raise OSError(_("{name}: the file ends too early").format(name=self.name))
        buf[done:] = bytes(len(buf) - done)
        return done


@dataclass
class Sink:
    """One output of `combine`: the first `length` bytes, split into files of `piece`
    bytes named by `name(index)`."""
    name: Callable[[int], Path]
    length: int
    piece: int = 0                  # 0: a single file


def combine(inputs: list[Stream], rows: list[list[int]], sinks: list[Sink], *,
            cb: Callable[[int, int], None] | None = None,
            stop: Callable[[], bool] | None = None) -> list[dict]:
    """out_r = sum over j of rows[r][j] * inputs[j] in GF(2^8), in one streaming pass.

    Every input with a recorded hash is checked; a mismatch raises. Returns, per sink,
    {"sha", "files": [{"path", "size", "sha"}]}."""
    import numpy as np

    total = max(s.length for s in sinks)
    span = max([total] + [s.length for s in inputs])     # inputs are read (hashed) to the end
    size = min(BLOCK, max(2, span + span % 2))
    tabs = {c: _table(c) for r in rows for c in r if c > 1}
    bufs = [np.zeros(size, np.uint8) for _j in inputs]
    outs = [np.zeros(size, np.uint8) for _s in sinks]
    in_h = [new_hash() for _j in inputs]
    out_h = [new_hash() for _s in sinks]
    files: list[list[dict]] = [[] for _s in sinks]
    cur: list = [None] * len(sinks)                       # (file, hash, bytes left)
    handles: list[dict] = [{} for _j in inputs]

    def load(j: int, pos: int) -> None:
        mv = memoryview(bufs[j])
        n = inputs[j].read_into(handles[j], pos, mv)
        in_h[j].update(mv[:n])

    def calc(r: int, a: int, b: int) -> None:
        o = outs[r][a:b].view(np.uint16)
        o[:] = 0
        for j, c in enumerate(rows[r]):
            if c == 0:
                continue
            d = bufs[j][a:b].view(np.uint16)
            np.bitwise_xor(o, d if c == 1 else np.take(tabs[c], d), out=o)

    def store(r: int, pos: int) -> None:
        s = sinks[r]
        n = max(0, min(size, s.length - pos))
        mv = memoryview(outs[r])[:n]
        out_h[r].update(mv)
        while len(mv):
            if cur[r] is None:
                p = s.name(len(files[r]))
                files[r].append({"path": p, "size": 0, "sha": ""})
                cur[r] = [open(p, "wb", buffering=0), new_hash(), s.piece or s.length]
            f, h, left = cur[r]
            part = mv[:left]
            f.write(part)
            h.update(part)
            files[r][-1]["size"] += len(part)
            cur[r][2] -= len(part)
            mv = mv[len(part):]
            if cur[r][2] == 0:
                f.close()
                files[r][-1]["sha"] = h.hexdigest()
                cur[r] = None

    try:
        with ThreadPoolExecutor(max_workers=max(2, min(16, os.cpu_count() or 4))) as ex:
            for pos in range(0, span, size):
                if stop is not None and stop():
                    raise Aborted(_("job cancelled"))
                list(ex.map(lambda j: load(j, pos), range(len(inputs))))
                if pos < total:
                    list(ex.map(lambda t: calc(*t),
                                [(r, a, min(a + SLICE, size)) for r in range(len(sinks))
                                 for a in range(0, size, SLICE)]))
                    list(ex.map(lambda r: store(r, pos), range(len(sinks))))
                if cb:
                    cb(min(span, pos + size), span)
        for r in range(len(sinks)):
            if cur[r] is not None:                        # last, shorter piece
                cur[r][0].close()
                files[r][-1]["sha"] = cur[r][1].hexdigest()
                cur[r] = None
    finally:
        for c_ in cur:
            if c_ is not None:
                c_[0].close()
        for hs in handles:
            for f in hs.values():
                f.close()
    for s, h in zip(inputs, in_h):
        if s.sha and h.hexdigest() != s.sha.lower():
            raise RuntimeError(_(
                "{name}: the content does not match the hash recorded for it "
                "({got} ≠ {want}) — repair this image with dvdisaster first").format(
                name=s.name, got=h.hexdigest(), want=s.sha))
    return [{"sha": h.hexdigest(), "files": f} for h, f in zip(out_h, files)]


# ---------------------------------------------------------------- creating parity
def piece_name(k: int, i: int) -> str:
    return f"parity{k}-{i + 1:04d}.bin"


def make_parity(data: list[dict], m: int, folder: Path, *,
                cb: Callable[[int, int], None] | None = None,
                stop: Callable[[], bool] | None = None) -> list[dict]:
    """Compute m parity streams over the data discs into `folder`.

    `data`: per data disc, in disc order, {"path", "iso_bytes", "sha"} — `path` may be
    the augmented image, only its ISO region is used. Returns per parity disc the
    `parity` section of its manifest plus "files" (paths to put on the disc)."""
    n = len(data)
    rows = coefficients(n, m)
    length = max(d["iso_bytes"] for d in data)
    folder.mkdir(parents=True, exist_ok=True)
    inputs = [Stream(Path(d["path"]).name, [(str(d["path"]), 0, d["iso_bytes"])],
                     d["iso_bytes"], d["sha"]) for d in data]
    sinks = [Sink(lambda i, k=k: folder / piece_name(k, i), length, PIECE)
             for k in range(1, m + 1)]
    res = combine(inputs, rows, sinks, cb=cb, stop=stop)
    return [{"files": [f["path"] for f in r["files"]],
             "parity": {
                 "index": k, "count": m, "code": "reed-solomon gf(2^8)",
                 "polynomial": POLY, "coefficients": rows,
                 "length": length, HASH_ALG: r["sha"],
                 "files": [{"name": f["path"].name, "size": f["size"], HASH_ALG: f["sha"]}
                           for f in r["files"]],
                 "data_discs": [{"disc": i, "iso_bytes": d["iso_bytes"], HASH_ALG: d["sha"]}
                                for i, d in enumerate(data, 1)]}}
            for k, r in enumerate(res, 1)]


# ---------------------------------------------------------------- rebuilding
def parity_of(manifest: dict) -> tuple[int, int] | None:
    """(k, m) when the manifest belongs to a parity disc, else None."""
    p = manifest.get("parity")
    return (int(p["index"]), int(p["count"])) if isinstance(p, dict) else None


def missing_discs(have: set[int], n: int) -> list[int]:
    return [i for i in range(1, n + 1) if i not in have]


def rebuild(data_images: dict[int, str | Path], parity_images: dict[int, str | Path],
            out_dir: str | Path, *, label: str = "",
            cb: Callable[[int, int], None] | None = None,
            stop: Callable[[], bool] | None = None) -> dict[int, Path]:
    """Rebuild every missing data disc's ISO; returns {disc: path}.

    The images must already be repaired. A rebuilt file keeps the `.partial` extension
    until its hash matches the one recorded on the parity discs."""
    from .restore import IsoImage, read_manifest

    if not parity_images:
        raise RuntimeError(_("no parity disc has been read"))
    regions: dict[int, list] = {}
    par: dict[int, dict] = {}
    case = label
    for k, path in sorted(parity_images.items()):
        img = IsoImage(path)
        try:
            man = read_manifest(img)
            par[k] = man["parity"]
            case = case or str(man.get("case", ""))
            regions[k] = [(str(path), img.files[f["name"]].extent * SECTOR, f["size"])
                          for f in par[k]["files"]]
        finally:
            img.close()
    first = next(iter(par.values()))
    if any(p["data_discs"] != first["data_discs"] or p["coefficients"] != first["coefficients"]
           for p in par.values()):
        raise RuntimeError(_("the parity discs belong to different disc sets"))
    if first.get("polynomial") != POLY:
        raise RuntimeError(_("this parity disc uses an unknown code; update bdpack"))
    table = {int(d["disc"]): d for d in first["data_discs"]}
    n = len(table)
    lost = missing_discs(set(data_images), n)
    if not lost:
        return {}
    if len(lost) > len(par):
        raise RuntimeError(_(
            "{lost} discs are missing but only {have} parity disc(s) were read — read "
            "{more} more disc(s) of the set").format(lost=len(lost), have=len(par),
                                                     more=len(lost) - len(par)))
    use = sorted(par)[:len(lost)]
    known = [i for i in range(1, n + 1) if i not in lost]
    coef = first["coefficients"]
    inv = invert([[coef[k - 1][i - 1] for i in lost] for k in use])
    rows = []
    for r in range(len(lost)):
        row = []
        for i in known:                                   # inv × (known part of the equations)
            v = 0
            for q, k in enumerate(use):
                v ^= gf_mul(inv[r][q], coef[k - 1][i - 1])
            row.append(v)
        rows.append(row + inv[r])
    inputs = [Stream(_("disc {i}").format(i=i) + f" ({Path(data_images[i]).name})",
                     [(str(data_images[i]), 0, table[i]["iso_bytes"])],
                     table[i]["iso_bytes"], table[i][HASH_ALG]) for i in known]
    inputs += [Stream(_("parity disc {k}").format(k=k) + f" ({Path(parity_images[k]).name})",
                      regions[k], first["length"], par[k][HASH_ALG]) for k in use]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "_-. " else "_" for c in case) or "disc"
    finals = {i: out_dir / f"disc{i:02d}of{n:02d}_{safe}_rebuilt.iso" for i in lost}
    parts = {i: p.with_name(p.name + ".partial") for i, p in finals.items()}
    sinks = [Sink(lambda _i, p=parts[i]: p, table[i]["iso_bytes"]) for i in lost]
    try:
        res = combine(inputs, rows, sinks, cb=cb, stop=stop)
    except BaseException:
        for p in parts.values():
            p.unlink(missing_ok=True)
        raise
    for i, r in zip(lost, res):
        if r["sha"] != table[i][HASH_ALG].lower():
            raise RuntimeError(_(
                "disc {i}: the rebuilt image does not match its recorded hash "
                "({got} ≠ {want}); kept as {name}").format(
                i=i, got=r["sha"], want=table[i][HASH_ALG], name=parts[i].name))
        os.replace(parts[i], finals[i])
    return finals
