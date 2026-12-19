"""dvdisaster RS03 augmentation, header parsing and verification."""
from __future__ import annotations

import shutil
import struct
from dataclasses import dataclass
from pathlib import Path

from .capacity import GF, redundancy_pct
from .i18n import _
from .tools import resolve, run

SECTOR = 2048


class AugmentError(RuntimeError):
    pass


@dataclass
class AugResult:
    path: Path
    payload_sectors: int
    image_sectors: int
    roots: int
    sectors_per_layer: int
    method: str

    @property
    def redundancy_pct(self) -> float:
        return redundancy_pct(self.roots)


def parse_header(path: str | Path, sector: int = 0) -> dict:
    """Parse the ECC header.

    In `.ecc` files the header is at sector 0; in an **augmented image** the
    header follows the data section directly (`sector = payload sector count`).
    """
    with open(path, "rb") as f:
        f.seek(sector * SECTOR)
        b = f.read(4096)
    if len(b) < 4096 or b[0:12] != b"*dvdisaster*":
        raise AugmentError(_("ECC header not found"))
    return {
        "method": b[12:16].decode("ascii", "replace"),
        "flags": int.from_bytes(b[16:20], "little"),
        "sectors": int.from_bytes(b[68:76], "little"),
        "dataBytes": struct.unpack("<i", b[76:80])[0],
        "eccBytes": struct.unpack("<i", b[80:84])[0],
        "creator": struct.unpack("<i", b[84:88])[0],
        "inLast": struct.unpack("<i", b[116:120])[0],
        "sectorsPerLayer": struct.unpack("<q", b[120:128])[0],
        "sectorsAddedByEcc": struct.unpack("<q", b[128:136])[0],
    }


def augment(iso: str | Path, out: str | Path, medium_sectors: int) -> AugResult:
    """Augment the ISO to `medium_sectors` (RS03, embedded ECC).

    dvdisaster grows the image in place, so it is copied first.
    """
    iso, out = Path(iso), Path(out)
    if out.exists():
        out.unlink()
    payload_sectors = (iso.stat().st_size + SECTOR - 1) // SECTOR
    shutil.copyfile(iso, out)
    exe = resolve("dvdisaster")
    run([exe, "-i", str(out), "-mRS03", "-n", str(medium_sectors), "-c",
         "--no-progress"])
    hdr = parse_header(out, sector=payload_sectors)
    if hdr["method"] != "RS03":
        raise AugmentError(_("unexpected codec: {codec}").format(codec=hdr["method"]))
    if hdr["sectors"] != payload_sectors:
        raise AugmentError(_("data size in header does not match: {found} != {expected}")
                           .format(found=hdr["sectors"], expected=payload_sectors))
    expected_layer = medium_sectors // GF
    if hdr["sectorsPerLayer"] != expected_layer:
        raise AugmentError(_("layer size does not match: {found} != {expected}").format(
            found=hdr["sectorsPerLayer"], expected=expected_layer))
    expected_image = GF * expected_layer
    actual_image = out.stat().st_size // SECTOR
    if actual_image != expected_image:
        raise AugmentError(_("image size does not match: {found} != {expected}").format(
            found=actual_image, expected=expected_image))
    roots = hdr["eccBytes"]
    if roots < 8:
        raise AugmentError(_("roots < 8 ({roots})").format(roots=roots))
    return AugResult(path=out, payload_sectors=payload_sectors,
                     image_sectors=actual_image, roots=roots,
                     sectors_per_layer=hdr["sectorsPerLayer"], method=hdr["method"])


def verify(path: str | Path, quick: bool = False) -> tuple[bool, str]:
    """ECC self-test.

    `quick=True` → `-tq`: reads only the header (seconds).
    A full `-t` reads the ECC blocks of augmented BD images layer by layer
    (strided I/O) and can take hours on an HDD; therefore the default
    verification is SHA-256 + `-tq`.
    """
    exe = resolve("dvdisaster")
    flag = "-tq" if quick else "-t"
    proc = run([exe, "-i", str(path), flag, "--no-progress"], check=False)
    ok = proc.returncode == 0
    tail = "\n".join(proc.stdout.strip().splitlines()[-6:])
    return ok, tail


def strip(path: str | Path, out: str | Path) -> Path:
    """Strip the ECC from an augmented image (returns the original ISO)."""
    exe = resolve("dvdisaster")
    out = Path(out)
    shutil.copyfile(path, out)
    run([exe, "-i", str(out), "-z", "--no-progress"])
    return out
