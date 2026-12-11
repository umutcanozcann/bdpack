"""BD-R burning, disc inspection and read-back.

Parts that need no disc can be checked with `dry_run`; a real burn requires
a blank BD-R in the drive (pilot step).
"""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from .dvdisaster import verify
from .tools import resolve, run

BD_PROFILES = ("BD-R", "BD-RE", "BD-ROM")


@dataclass
class MediumInfo:
    device: str
    present: bool
    medium_type: str | None = None
    profile: str | None = None
    disc_status: str | None = None
    used_sectors: int | None = None
    blank_sectors: int | None = None
    raw: str = ""

    @property
    def is_blank(self) -> bool:
        """Blank disc: dvdisaster reports 'empty'/'blank' or used sectors are ~0."""
        if not self.present:
            return False
        status = (self.disc_status or "").lower()
        if "blank" in status or "empty" in status:
            return True
        return self.used_sectors in (0, 1)

    @property
    def is_blank_bdr(self) -> bool:
        return self.present and self.medium_type == "BD-R" and self.is_blank


def medium_info(device: str = "K:") -> MediumInfo:
    exe = resolve("dvdisaster")
    proc = run([exe, "-d", device, "--medium-info"], check=False)
    out = proc.stdout
    info = MediumInfo(device=device, present="no medium present" not in out, raw=out)
    if not info.present:
        return info
    m = re.search(r"Medium type:\s+(\S+)", out)
    if m:
        info.medium_type = m.group(1)
    m = re.search(r"Drive profile:\s+(.+)", out)
    if m:
        info.profile = m.group(1).strip()
    m = re.search(r"Disc status:\s+(.+)", out)
    if m:
        info.disc_status = m.group(1).strip()
    m = re.search(r"Used sectors:\s+(\d+)", out)
    if m:
        info.used_sectors = int(m.group(1))
    m = re.search(r"Blank capacity:\s+(\d+)", out)
    if m:
        info.blank_sectors = int(m.group(1))
    return info


def write_command(device: str, image: str | Path, speed: int | None = 4,
                  eject: bool = True) -> list[str]:
    """xorriso burn command. `speed` limits the write speed (BD 1x≈4.5 MB/s)."""
    exe = resolve("xorriso")
    cmd = [exe, "-as", "cdrecord", "-v", f"dev={device}"]
    if speed:
        cmd.append(f"speed={speed}")
    if eject:
        cmd.append("-eject")
    cmd.append(str(image))
    return cmd


def write_image(device: str, image: str | Path, dry_run: bool = False,
                allow_rewritable: bool = False, speed: int | None = 4,
                eject: bool = True) -> list[str]:
    """Burn the image to BD-R (or BD-RE if explicitly allowed)."""
    cmd = write_command(device, image, speed=speed, eject=eject)
    if dry_run:
        return cmd
    info = medium_info(device)
    if not info.present:
        raise RuntimeError(f"{device}: no disc in drive")
    if info.medium_type not in BD_PROFILES:
        raise RuntimeError(f"{device}: expected BD medium, found {info.medium_type}")
    if info.medium_type == "BD-RE":
        if not allow_rewritable:
            raise RuntimeError(
                "BD-RE detected; evidence burning requires BD-R. "
                "For testing use --allow-rewritable / 'Burn to BD-RE (test)'.")
    elif not info.is_blank_bdr:
        raise RuntimeError(
            f"{device}: disc is not blank ({info.used_sectors} sectors used) — "
            "burn stopped")
    run(cmd)
    return cmd


def read_back(device: str, out: str | Path) -> Path:
    """Read an image back from the disc (for verification)."""
    exe = resolve("dvdisaster")
    out = Path(out)
    out.unlink(missing_ok=True)
    run([exe, "-d", device, "-i", str(out), "-r", "--no-progress"])
    return out


def verify_disc(device: str, reference: str | Path, workdir: str | Path) -> tuple[bool, str]:
    """Read the disc back, test ECC with `-t` and compare SHA-1."""
    from .tools import hash_file

    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    check = read_back(device, work / "check.iso")
    ok_ecc, tail = verify(check)
    same = hash_file(check) == hash_file(reference)
    ok = ok_ecc and same
    msg = (f"ECC test: {'OK' if ok_ecc else 'FAILED'} · "
           f"SHA-1: {'match' if same else 'MISMATCH'}")
    return ok, msg + "\n" + tail
