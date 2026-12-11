"""bdpack — dvdisaster RS03 capacity math (single source of truth).

The formulas are taken from the dvdisaster 0.79.10 source and were verified
exactly against two real files (see INCELEME-RAPORU.md §5):

  * test/r3.ecc      : 10,240 sectors, 10%  -> 2,215,936 bytes
  * test/bd25.ecc    : 12,000,000 sectors, 10% -> 2,553,401,344 bytes
"""
from __future__ import annotations

import math

GF = 255

#: predefined medium sizes in dvdisaster (sectors of 2048 bytes)
MEDIA: dict[str, int] = {
    "CD": 351 * 1024,
    "DVD": 2_295_104,
    "DVD9": 4_171_712,
    "BD": 11_826_176,
    "BD_NODM": 12_219_392,
    "BDXL3": 47_305_728,
    "BDXL3_NODM": 48_878_592,
    "BDXL4": 60_403_712,
    "BDXL4_NODM": 62_500_864,
}


def roots_for_pct(pct: float) -> int:
    """Redundancy percent -> number of roots (C round(): half rounds up)."""
    return int((GF * pct) / (100.0 + pct) + 0.5)


def roots_at_least(pct: float) -> int:
    """Smallest number of roots that **guarantees** the target redundancy (rounds up).

    For a `-n 10%` request dvdisaster picks 23 roots (actual redundancy 9.91%).
    The planner uses 24 roots so it never falls below the declared ratio.
    """
    return math.ceil(GF * pct / (100.0 + pct))


def layer_size(medium_sectors: int) -> int:
    """RS03 layer size: L = floor(M / 255)."""
    return medium_sectors // GF


def payload_max(medium_sectors: int, roots: int) -> int:
    """Maximum data (sectors) that fits in an augmented image with `roots`."""
    return (GF - roots - 1) * layer_size(medium_sectors) - 2


def redundancy_pct(roots: int) -> float:
    """Actual redundancy percent: 100 * roots / (255 - roots)."""
    return 100.0 * roots / (GF - roots)


def roots_for_payload(payload_sectors: int, medium_sectors: int) -> int:
    """Number of roots dvdisaster will pick for the given payload (augmentation)."""
    l = layer_size(medium_sectors)
    ndata = -(-(payload_sectors + 2) // l)  # ceil
    ndata = max(ndata, 84)
    ndata += 1  # CRC layer
    return GF - ndata


def ecc_file_bytes(data_sectors: int, pct: float) -> int:
    """Size of an RS03 `.ecc` file (separate-file mode)."""
    r = roots_for_pct(pct)
    nd = GF - r
    spl = (data_sectors + nd - 2) // (nd - 1)
    return 4096 + 2048 * (r + 1) * spl
