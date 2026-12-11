"""bdpack — disc budget (including ISO overhead)."""
from __future__ import annotations

from dataclasses import dataclass

from .capacity import payload_max, redundancy_pct, roots_at_least

SECTOR = 2048


@dataclass(frozen=True)
class Budget:
    medium: int            # sectors
    target_pct: float
    roots: int
    payload_sectors: int   # sectors reserved for the ISO
    data_bytes: int        # usable ZIP bytes after ISO overhead
    overhead_bytes: int

    @property
    def payload_bytes(self) -> int:
        return self.payload_sectors * SECTOR

    @property
    def actual_pct(self) -> float:
        return redundancy_pct(self.roots)


def disc_budget(medium: int, target_pct: float, iso_overhead_mib: int = 32) -> Budget:
    """Compressed-data budget per disc.

    The ISO overhead (UDF/xorriso padding + manifest) is subtracted and the
    result is rounded down to a multiple of 2048, so the ISO never exceeds
    the budget.
    """
    roots = max(8, roots_at_least(target_pct))
    pm = payload_max(medium, roots)
    overhead = iso_overhead_mib * 1024 * 1024
    usable = (pm * SECTOR - overhead) // SECTOR * SECTOR
    if usable <= 0:
        raise ValueError("medium too small")
    return Budget(
        medium=medium,
        target_pct=target_pct,
        roots=roots,
        payload_sectors=pm,
        data_bytes=usable,
        overhead_bytes=overhead,
    )


def min_discs(sizes: list[int], cap: int) -> int:
    """Minimum number of discs needed for ordered parts (each disc at most `cap`)."""
    n, cur = 1, 0
    for sz in sizes:
        if sz > cap:
            raise ValueError("a single part is larger than the disc budget")
        if cur and cur + sz > cap:
            n, cur = n + 1, 0
        cur += sz
    return n


def balance_groups(sizes: list[int], cap: int, n: int | None = None) -> list[list[int]]:
    """Distribute ordered parts across discs in a BALANCED way; return index lists.

    1) Find the minimum number of discs needed (each disc at most `cap` bytes).
    2) Split the data evenly over these discs: target per disc = remaining data
       ÷ remaining discs. A part is taken if it brings the disc closer to the
       target.
    This way the first discs are not filled to the brim while the last one
    stays nearly empty; the freed space on each disc goes to ECC (dvdisaster -n
    medium size), so protection is spread evenly across discs.
    Part order is preserved (on restore, order = byte order).
    """
    if any(sz > cap for sz in sizes):
        raise ValueError("a single part is larger than the disc budget")
    if not sizes:
        return []
    # 1) disc count: the minimum if not given; otherwise at least that many
    n = max(min_discs(sizes, cap), n or 0)
    n = min(n, len(sizes))                    # no more discs than parts
    while True:
        groups: list[list[int]] = []
        i = 0
        ok = True
        for k in range(n):
            rest = sizes[i:]
            if k == n - 1:
                if sum(rest) > cap:
                    ok = False
                groups.append(list(range(i, len(sizes))))
                i = len(sizes)
                break
            target = sum(rest) / (n - k)
            later_cap = (n - k - 1) * cap
            g: list[int] = []
            csum = 0
            while i < len(sizes):
                sz = sizes[i]
                must = sum(sizes[i:]) > later_cap          # otherwise it won't fit in later discs
                closer = abs(csum + sz - target) <= abs(csum - target)
                if csum + sz <= cap and (not g or must or closer):
                    g.append(i)
                    csum += sz
                    i += 1
                else:
                    break
            if not g:
                ok = False
                break
            groups.append(g)
        if ok and i == len(sizes):
            return groups
        n += 1                                                # does not happen in practice; safety net
