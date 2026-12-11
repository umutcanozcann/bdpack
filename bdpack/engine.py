"""bdpack — job plan and build simulator.

Independent of Qt: the GUI (QTimer) and the CLI use the same classes.
Until the real commands are wired in, `BuildSim` produces deterministic
progress from measured rate constants, so the UI and ETA logic can be tested.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable

from .budget import Budget, disc_budget
from .capacity import MEDIA, redundancy_pct, roots_for_payload

MiB = 1024 * 1024

#: Measured/to-be-measured rates (bytes/s) — to be updated in the Task 14 pilot
RATES = {
    "zip": 38 * MiB,      # LZMA 64m, 8 threads (measured: 38 MB/s)
    "iso": 300 * MiB,     # xorriso, NVMe
    "ecc": 861 * MiB,     # dvdisaster RS03, 8 threads (measured)
    "burn": 9 * MiB,      # BD-R 2x
    "verify": 120 * MiB,  # read-back + CRC
}

STAGES = [
    ("zip", "ZIP creation"),
    ("iso", "ISO creation"),
    ("ecc", "Adding ECC (RS03)"),
    ("burn", "Burning"),
    ("verify", "Read-back and verification"),
]


@dataclass(frozen=True)
class Source:
    path: str
    bytes: int
    ratio: float = 0.60          # compressed / source
    sha256: str | None = None


@dataclass(frozen=True)
class DiscSpec:
    index: int
    total: int
    zip_bytes: int
    source_label: str
    roots: int
    ecc_bytes: int
    medium_bytes: int

    @property
    def redundancy_pct(self) -> float:
        return redundancy_pct(self.roots)


@dataclass
class JobPlan:
    budget: Budget
    discs: list[DiscSpec]
    total_source: int
    total_zip: int

    @property
    def ratio(self) -> float:
        return self.total_zip / self.total_source if self.total_source else 0.0


def plan_job(sources: Iterable[Source], medium: int = MEDIA["BD"],
             target_pct: float = 10.0, iso_overhead_mib: int = 32) -> JobPlan:
    """Distribute sources across discs (1 slice = 1 disc = 1 independent ZIP)."""
    srcs = [s for s in sources if s.bytes > 0]
    budget = disc_budget(medium, target_pct, iso_overhead_mib)
    total_source = sum(s.bytes for s in srcs)
    total_zip = int(sum(s.bytes * s.ratio for s in srcs))
    if total_zip == 0:
        return JobPlan(budget, [], 0, 0)

    # source boundaries (in compressed bytes)
    bounds: list[tuple[str, int, float, float]] = []
    acc = 0.0
    for src in srcs:
        z = src.bytes * src.ratio
        bounds.append((src.path, src.bytes, acc, acc + z))
        acc += z

    # Balanced plan: first the disc count, then the data is split evenly across
    # the discs; the space left free on each disc becomes ECC (the real build
    # applies the same rule at part level via budget.balance_groups).
    n_discs = -(-total_zip // budget.data_bytes)
    discs: list[DiscSpec] = []
    remaining = total_zip
    pos = 0.0
    idx = 1
    while remaining > 0:
        left = n_discs - idx + 1
        z = min(budget.data_bytes, -(-remaining // max(left, 1)))
        roots = max(8, roots_for_payload(z // 2048, medium))
        ecc = max(0, (medium - z // 2048) * 2048)
        discs.append(DiscSpec(
            index=idx,
            total=0,
            zip_bytes=z,
            source_label=_slice_label(bounds, pos, pos + z),
            roots=roots,
            ecc_bytes=ecc,
            medium_bytes=medium * 2048,
        ))
        remaining -= z
        pos += z
        idx += 1
    n = len(discs)
    discs = [DiscSpec(d.index, n, d.zip_bytes, d.source_label, d.roots,
                      d.ecc_bytes, d.medium_bytes) for d in discs]
    return JobPlan(budget, discs, total_source, total_zip)


def _slice_label(bounds, a: float, b: float) -> str:
    """Describe which source(s) the compressed range [a,b) maps to."""
    hits = [(p, size, sa, sb) for p, size, sa, sb in bounds if sb > a and sa < b]
    if not hits:
        return "—"
    if len(hits) == 1:
        p, size, sa, sb = hits[0]
        span = max(sb - sa, 1.0)
        f0 = (a - sa) / span
        f1 = (b - sa) / span
        g0, g1 = f0 * size / 1e9, f1 * size / 1e9
        return f"{p} {g0:.1f}–{g1:.1f} GB"
    return f"{hits[0][0]} … + {hits[-1][0]}"


@dataclass
class Snapshot:
    disc_index: int
    disc_total: int
    stage_index: int
    stage_key: str
    stage_label: str
    stage_done: int
    stage_bytes: int
    disc_done: int
    disc_bytes: int
    overall_done: int
    overall_bytes: int
    rate: float
    eta_seconds: float
    elapsed: float = 0.0
    log: list[str] = field(default_factory=list)

    @property
    def stage_fraction(self) -> float:
        return self.stage_done / self.stage_bytes if self.stage_bytes else 0.0

    @property
    def disc_fraction(self) -> float:
        return self.disc_done / self.disc_bytes if self.disc_bytes else 0.0

    @property
    def overall_fraction(self) -> float:
        return self.overall_done / self.overall_bytes if self.overall_bytes else 0.0


class BuildSim:
    """Deterministic build simulator (to be replaced once real commands are wired in)."""

    def __init__(self, plan: JobPlan, rates: dict[str, float] | None = None):
        self.plan = plan
        self.rates = rates or RATES
        self.disc_i = 0
        self.stage_i = 0
        self.stage_done = 0.0
        self._log: list[str] = []
        self.finished = False
        self.elapsed = 0.0
        self._stage_bytes_cache: tuple[int, int] | None = None

    # ---- helpers ----
    def _disc(self) -> DiscSpec:
        return self.plan.discs[self.disc_i]

    def _stage_bytes(self) -> int:
        d = self._disc()
        key = STAGES[self.stage_i][0]
        if key in ("zip", "iso"):
            return d.zip_bytes
        if key == "ecc":
            return max(d.ecc_bytes, 1)
        return d.medium_bytes

    def _disc_total_bytes(self) -> int:
        d = self._disc()
        return d.zip_bytes * 2 + max(d.ecc_bytes, 1) + d.medium_bytes * 2

    def _overall_total(self) -> int:
        return sum(d.zip_bytes * 2 + max(d.ecc_bytes, 1) + d.medium_bytes * 2
                   for d in self.plan.discs)

    def _overall_done(self) -> int:
        done = sum(d.zip_bytes * 2 + max(d.ecc_bytes, 1) + d.medium_bytes * 2
                   for d in self.plan.discs[: self.disc_i])
        done += sum(self._disc_stage_bytes(i) for i in range(self.stage_i))
        return done + int(self.stage_done)

    def _disc_stage_bytes(self, i: int) -> int:
        d = self._disc()
        key = STAGES[i][0]
        if key in ("zip", "iso"):
            return d.zip_bytes
        if key == "ecc":
            return max(d.ecc_bytes, 1)
        return d.medium_bytes

    def _eta(self) -> float:
        """Duration of all remaining stages (from measured rate constants)."""
        total = 0.0
        for di in range(self.disc_i, len(self.plan.discs)):
            d = self.plan.discs[di]
            for si, (key, _) in enumerate(STAGES):
                b = (d.zip_bytes if key in ("zip", "iso")
                     else d.ecc_bytes if key == "ecc" else d.medium_bytes)
                b = max(b, 1)
                done = 0.0
                if di == self.disc_i:
                    if si < self.stage_i:
                        done = b
                    elif si == self.stage_i:
                        done = self.stage_done
                total += (b - done) / self.rates[key]
        return max(0.0, total)

    # ---- progress ----
    def tick(self, dt: float) -> Snapshot:
        self.elapsed += dt
        if not self.plan.discs:
            self.finished = True
        elif not self.finished:
            remain = dt
            while remain > 1e-9 and not self.finished:
                key = STAGES[self.stage_i][0]
                total = self._stage_bytes()
                room = total - self.stage_done
                step = self.rates[key] * remain
                if step < room:
                    self.stage_done += step
                    remain = 0.0
                else:
                    self.stage_done = total
                    remain -= room / self.rates[key]
                    self._log.append(
                        f"D{self._disc().index}: {STAGES[self.stage_i][1]} done")
                    self.stage_i += 1
                    self.stage_done = 0.0
                    if self.stage_i >= len(STAGES):
                        self._log.append(f"D{self._disc().index}: verification PASSED")
                        self.stage_i = 0
                        self.disc_i += 1
                        if self.disc_i >= len(self.plan.discs):
                            self.finished = True
                            self.disc_i = len(self.plan.discs) - 1
                            self.stage_i = len(STAGES) - 1
                            self.stage_done = self._stage_bytes()
        return self.snapshot()

    def snapshot(self) -> Snapshot:
        di = min(self.disc_i, len(self.plan.discs) - 1) if self.plan.discs else 0
        if not self.plan.discs:
            return Snapshot(0, 0, 0, "zip", "ZIP creation", 0, 1, 0, 1, 0, 1, 0, 0, 0.0, [])
        stage_key, stage_label = STAGES[self.stage_i]
        return Snapshot(
            disc_index=di + 1,
            disc_total=len(self.plan.discs),
            stage_index=self.stage_i,
            stage_key=stage_key,
            stage_label=stage_label,
            stage_done=int(self.stage_done),
            stage_bytes=max(self._stage_bytes(), 1),
            disc_done=int(self._disc_done()),
            disc_bytes=max(self._disc_total_bytes(), 1),
            overall_done=int(self._overall_done()),
            overall_bytes=max(self._overall_total(), 1),
            rate=self.rates[stage_key],
            eta_seconds=self._eta(),
            elapsed=self.elapsed,
            log=list(self._log[-6:]),
        )

    def _disc_done(self) -> int:
        done = sum(self._disc_stage_bytes(i) for i in range(self.stage_i))
        return done + int(self.stage_done)
