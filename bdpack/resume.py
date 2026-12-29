"""Continue an interrupted disc production.

A finished image is recognised by what is inside it: the manifest in the image must
describe the same compression (every part with its offsets and hashes), the image must
fill the medium, carry an RS03 header and have the `.sha1` file that is written last.
Before it is kept, `build_discs(resume=True)` also compares its SHA-1. Finished images are
only read, so discs that were already burned from them stay valid.
"""
from __future__ import annotations

import hashlib
import shutil
import struct
from pathlib import Path
from typing import Callable

from .capacity import GF, MEDIA, layer_size
from .tools import HASH_ALG

SECTOR = 2048


def _parts(sources: list[dict]) -> list[dict]:
    return [p for s in sources for p in s["parts"]]


def _plain(sources: list[dict]) -> list:
    """The sources without the disc numbers: identifies one compression."""
    return [(s["name"], s["size"], s.get("sha1") or s.get("sha256"),
             [(p["name"], p["size"], p["offset"], p["length"],
               p.get("zip_sha1") or p.get("zip_sha256")) for p in s["parts"]])
            for s in sources]


def inspect(path: str | Path) -> dict | None:
    """Quick look at `discNN-aug.iso` (no hashing); None if it is not a finished image."""
    from .dvdisaster import parse_header
    from .restore import IsoImage, disc_of, read_manifest
    path = Path(path)
    try:
        sha = path.with_name(f"{path.name}.{HASH_ALG}").read_text(encoding="ascii").split()[0]
        img = IsoImage(path)
        try:
            man = read_manifest(img)
            sectors = struct.unpack("<I", img._sector(16)[80:84])[0]
        finally:
            img.close()
        if man.get("role") == "parity":
            return None
        disc, total = disc_of(man)
        hdr = parse_header(path, sector=sectors)
        size = path.stat().st_size
        discs = [p["disc"] for p in _parts(man["sources"])]
        groups = [[j for j, d in enumerate(discs) if d == i] for i in range(1, total + 1)]
        if path.name != f"disc{disc:02d}-aug.iso" or size % SECTOR or not all(groups):
            return None
        return {"path": path, "disc": disc, "discs": total, "sha": sha, "header": hdr,
                "iso_bytes": sectors * SECTOR, "sectors": size // SECTOR,
                "roots": hdr["eccBytes"], "groups": groups,
                "parity": int(man.get("parity_count") or 0), "sources": man["sources"]}
    except (OSError, ValueError, KeyError, IndexError, TypeError, RuntimeError, struct.error):
        return None


def fills(image_sectors: int, medium_sectors: int) -> bool:
    """dvdisaster rounds an augmented image down to whole RS03 layers."""
    return image_sectors == layer_size(medium_sectors) * GF


def find(work: str | Path, record: dict) -> dict | None:
    """Finished images of this compression in `work`, or None.

    → {"groups", "discs", "medium", "parity", "images": {disc: inspect() result}};
    "parity" is the number of parity discs the images mention (0: none).
    """
    want = _plain(record["sources"])
    sets: dict[str, dict] = {}
    for p in sorted(Path(work).glob("disc*-aug.iso")):
        x = inspect(p)
        if x is None or _plain(x["sources"]) != want:
            continue
        medium = next((m for m in MEDIA.values() if fills(x["sectors"], m)), None)
        if medium is None:
            continue
        s = sets.setdefault(repr((x["groups"], medium)), {
            "groups": x["groups"], "discs": x["discs"], "medium": medium,
            "parity": 0, "images": {}})
        s["images"][x["disc"]] = x
        s["parity"] = max(s["parity"], x["parity"])
    return max(sets.values(), key=lambda s: len(s["images"]), default=None)


def hashes(path: Path, iso_bytes: int, tick: Callable[[int, int], None] | None = None
           ) -> tuple[str, str]:
    """(hash of the ISO region, hash of the whole image) in one read."""
    iso, full, done = hashlib.new(HASH_ALG), hashlib.new(HASH_ALG), 0
    total = path.stat().st_size
    with open(path, "rb") as f:
        while blk := f.read(8 * 2**20):
            if done < iso_bytes:
                iso.update(blk[:iso_bytes - done])
            full.update(blk)
            done += len(blk)
            if tick:
                tick(done, total)
    return iso.hexdigest(), full.hexdigest()


def space(work: str | Path, record: dict, groups: list[list[int]], parity: int,
          medium_sectors: int, keep=(), old=()) -> tuple[int, int]:
    """(bytes needed, bytes available) in the work folder to build the images that are not
    in `keep`. Images that will be replaced, and those in `old`, count as available."""
    work = Path(work)
    sizes = [p["size"] for p in _parts(record["sources"])]
    n = len(groups)
    need = (n - len(keep) + parity) * medium_sectors * SECTOR
    if parity:                                   # the parity files, before they are in an ISO
        need += parity * (max(sum(sizes[j] for j in g) for g in groups) + 4 * 2**20)
    stems = ([f"disc{i:02d}" for i in range(1, n + 1) if i not in keep]
             + [f"parity{k:02d}" for k in range(1, parity + 1)])
    gone = {work / f"{s}{end}" for s in stems for end in ("-aug.iso", ".iso")} | set(old)
    return need, (shutil.disk_usage(work).free
                  + sum(f.stat().st_size for f in gone if f.exists()))
