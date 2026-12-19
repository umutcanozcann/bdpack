"""ISO creation (xorriso) and size gate."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .i18n import _

from .tools import msyspath, resolve, run

SECTOR = 2048


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class IsoResult:
    path: Path
    bytes: int
    sectors: int


def make_iso(files: list[str | Path], out: str | Path, volume_label: str,
             max_bytes: int | None = None) -> IsoResult:
    """Build a UDF/ISO9660 image from the given files; delete it if over budget."""
    out = Path(out)
    if out.exists():
        out.unlink()
    exe = resolve("xorriso")
    label = "".join(ch if (ch.isalnum() or ch in "_-") else "_"
                    for ch in volume_label.upper())[:32] or "BDPACK"
    args = [exe, "-as", "mkisofs", "-iso-level", "2", "-J", "-joliet-long", "-r",
            "-V", label, "-o", msyspath(out)]
    args += [msyspath(f) for f in files]
    run(args)
    size = out.stat().st_size
    sectors = (size + SECTOR - 1) // SECTOR
    if max_bytes is not None and size > max_bytes:
        out.unlink(missing_ok=True)
        raise BudgetExceeded(_("ISO exceeds budget: {size:,} > {limit:,} bytes "
                                 "({sectors:,} sectors)").format(size=size, limit=max_bytes,
                                                                 sectors=sectors))
    return IsoResult(path=out, bytes=size, sectors=sectors)
