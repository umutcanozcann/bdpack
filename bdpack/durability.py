"""bdpack — disc durability metrics (RS03 + Blu-ray physical model).

THERE ARE TWO SEPARATE LEVELS OF CONFIDENCE; they are never mixed in the output:

EXACT (dvdisaster source code + this disc's header; tested by experiment)
  * RS03 divides the image into 255 equal "layers"; layer size L = ⌊medium/255⌋.
    Sector s lies in layer s // L and in ECC block s % L (rs03-common.c
    RS03SectorIndex: layer*L + n in the augmented image).
  * One ECC block repairs at most `roots` unreadable / CRC-failed sectors
    (rs03-fix.c: erasure_count > nroots → not repairable).
  * Experiment (CD size, roots 41, L 1,409; 08.12.2026): 41 sectors at the same
    position were repaired, 42 were not; 57,769 (= r·L) contiguous sectors were
    repaired, 57,770 were not.

MODEL (Blu-ray physical assumptions; source + assumption are stated)
  * Source: Blu-ray Disc Founders, "White Paper Blu-ray Disc Format,
    1.A Physical Format Specifications for BD-RE", August 2004:
      - track pitch 0.32 µm; shortest mark (2T) 0.149 µm for 25 GB; total
        efficiency 81.7%; CLV (p. 12, Table 2.3.2.1)
      - 17PP: 2 source bits → 3 channel bits (p. 24, Figure 2.4.1.2)
      - ECC block of 64 KB user data; LDC 248/216 (32 parity), 496 rows,
        4 picket columns (pp. 26–27)
  * The data zone start radius of 24.0 mm is not in the white paper; a web search
    summary gives 24.0–58.0 mm from patent publications (patent text could not
    be read, NOT VERIFIED). Consistency check (not an independent verification):
    12,219,392 sectors × sector track length, starting at 24.0 mm, end at 58.0 mm.
  * The 81.7% "total efficiency" was interpreted as user bits / source bits (the
    sector track length ≈ 2.24 mm follows from this interpretation). The white
    paper covers BD-RE; track pitch and ECC format were assumed identical for BD-R.
  * Inner-edge experiment (CD size, 08.12.2026): sectors 0–7,044 of the image
    (including fingerprint sectors 0 and 16) and 2 sectors of the ECC header were
    erased; dvdisaster -f repaired all of them, SHA-1 identical to the original
    image.
  * The drive's own (LDC/BIS) correction: the white paper gives no mm value.
    The model computes two scenarios: "drive corrects nothing" (worst case) and
    the ≈7 mm burst correction found in the literature (single source, not
    verified).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .i18n import N_, _, lang

GF = 255
SECTOR = 2048

# ---------------------------------------------------------------- physical model
SOURCE_WP = ("Blu-ray Disc Founders, White Paper Blu-ray Disc Format, "
             "1.A Physical Format Specifications for BD-RE, August 2004")
TRACK_PITCH_MM = 0.32e-3          # WP p. 12
MIN_MARK_MM = 0.149e-3            # 2T, 25 GB, WP p. 12
CHANNEL_BIT_MM = MIN_MARK_MM / 2  # T
CODE_RATE = 2 / 3                 # 17PP, WP p. 24
TOTAL_EFF = 0.817                 # WP p. 12 (user bits / source bits, assumption)
CLUSTER_SECTORS = 32              # 64 KB ECC block, WP p. 26
R0_MM = 24.0                      # data zone start (patent publications)
BD25_SECTORS = 12_219_392         # dvdisaster BD_NODM (25 GB single layer)
DRIVE_BURST_LIT_MM = 7.0          # literature, single source — scenario only

#: Track length (mm) of one 2048-byte sector ≈ 2.24
SECTOR_MM = SECTOR * 8 / TOTAL_EFF / CODE_RATE * CHANNEL_BIT_MM
CLUSTER_MM = CLUSTER_SECTORS * SECTOR_MM
#: Sectors per mm² of surface (CLV: density per area is constant)
SECTORS_PER_MM2 = 1.0 / (SECTOR_MM * TRACK_PITCH_MM)


@dataclass(frozen=True)
class Profile:
    """Physical layout of one single-layer medium type (CLV, one spiral inside out)."""

    key: str                 # "BD" | "DVD"
    name: str                # shown in the record
    track_pitch_mm: float
    sector_mm: float         # track length of one 2048-byte sector
    cluster_sectors: int     # the drive's own ECC block, read as a whole
    cluster_label: str
    r0_mm: float             # data zone start radius
    full_sectors: int        # capacity used for the outer-radius consistency check
    source: str
    source_codes: str        # codes in SOURCES
    assumptions: str         # profile-specific part of the "Assumptions" line

    @property
    def cluster_mm(self) -> float:
        return self.cluster_sectors * self.sector_mm

    @property
    def sectors_per_mm2(self) -> float:
        return 1.0 / (self.sector_mm * self.track_pitch_mm)

    def radius_mm(self, sector: float) -> float:
        return math.sqrt(self.r0_mm ** 2 + sector / (self.sectors_per_mm2 * math.pi))

    def sectors_inside(self, r_mm: float) -> float:
        return max(0.0, math.pi * (r_mm ** 2 - self.r0_mm ** 2) * self.sectors_per_mm2)


BD = Profile(
    key="BD", name=N_("Blu-ray BD-R 25 GB single layer"),
    track_pitch_mm=TRACK_PITCH_MM, sector_mm=SECTOR_MM, cluster_sectors=CLUSTER_SECTORS,
    cluster_label="64 KB", r0_mm=R0_MM, full_sectors=BD25_SECTORS, source=SOURCE_WP,
    source_codes="K1, K4",
    assumptions=N_("data starts at 24.0 mm (not in the white paper; patent value from a web "
                   "search summary, not verified; 58.0 mm is only a consistency check); 81.7% "
                   "total efficiency was interpreted as user/source bits; BD-RE white paper "
                   "values were applied to BD-R; the BD-R spare area (ISA) was not taken into "
                   "account; the drive's own LDC/BIS correction was ignored (≈7 mm in the "
                   "literature, single source, not verified)"))

#: DVD+R 4.7 GB (ECMA-349 4th edition, June 2008)
SOURCE_ECMA349 = ("ECMA-349 4th Edition, June 2008 — Data Interchange on 120 mm and 80 mm "
                  "Optical Disk using +R Format, Capacity: 4,7 and 1,46 Gbytes per Side")
DVD_TRACK_PITCH_MM = 0.74e-3            # §14.3, p. 43
DVD_CHANNEL_BIT_MM = 133.3e-6           # §30.1, p. 96
DVD_SECTOR_CHANNEL_BITS = 26 * (32 + 1456)   # §13.6, p. 39: 13 rows × 2 Sync Frames
DVD = Profile(
    key="DVD", name=N_("DVD±R 4.7 GB single layer"),
    track_pitch_mm=DVD_TRACK_PITCH_MM,
    sector_mm=DVD_SECTOR_CHANNEL_BITS * DVD_CHANNEL_BIT_MM,   # ≈ 5.16 mm
    cluster_sectors=16, cluster_label="32 KB", r0_mm=24.0, full_sectors=2_295_104,
    source=SOURCE_ECMA349, source_codes="K6",
    assumptions=N_("data starts at 24.000 mm and the lead-out starts at 58.000 mm at full "
                   "capacity (ECMA-349 p. 67); DVD+R values (ECMA-349) were applied to DVD-R "
                   "as well (ECMA-359 was not read); the drive's own RS-PC correction "
                   "(RS(208,192) × RS(182,172)) was ignored"))

PROFILES = {"BD": BD, "DVD": DVD}

#: medium sectors (dvdisaster -n) → physical profile; other media get no physical model
_MEDIUM_PROFILE = {11_826_176: "BD", 12_219_392: "BD", 2_295_104: "DVD"}
_NO_MODEL_REASON = {
    4_171_712: N_("dual-layer DVD: Layer 1 runs from the outer radius inward (ECMA-382 "
                  "p. 11) and the layer split depends on the shifted Middle Zone, which is "
                  "optional (ECMA-382 p. 13), so the sector-to-radius mapping is not known"),
    359_424: N_("CD test medium: no physical model"),
}


def profile_for(medium_sectors: int | None) -> Profile | None:
    """Physical profile of a medium size, or None when no model applies."""
    k = _MEDIUM_PROFILE.get(medium_sectors or 0)
    return PROFILES[k] if k else None


def no_model_reason(medium_sectors: int | None) -> str:
    return _NO_MODEL_REASON.get(medium_sectors or 0,
                                N_("no physical model for this medium size"))


def medium_kwargs(medium_sectors: int | None) -> dict:
    """`summary` keyword arguments for a medium size: its profile or the reason why none."""
    p = profile_for(medium_sectors)
    return {"prof": p} if p else {"prof": None, "no_model": no_model_reason(medium_sectors)}


def radius_mm(sector: float) -> float:
    """Distance (mm) of a sector (LBA) from the centre on BD; spiral runs inside out."""
    return BD.radius_mm(sector)


def sectors_inside(r_mm: float) -> float:
    """Number of BD sectors in the ring between R0 and r."""
    return BD.sectors_inside(r_mm)


#: SOURCES section of the production record (code: identical in text and JSON)
SOURCES: list[dict] = [
    {"code": "K1", "kind": N_("document"),
     "source": SOURCE_WP,
     "copy": N_("White_paper_Blu-ray_Disc_Format.pdf, 33 pages, SHA-1 "
                "447948347a426c5f0c472fe97a089fb19ea8e9c4 (copy read on 08.12.2026)"),
     "used": [
         N_("p. 12 Table 2.3.2.1: track pitch 0.32 µm; shortest mark (2T) 0.149 µm for "
            "25 GB; total efficiency 81.7%; rotation CLV"),
         N_("p. 24 Figure 2.4.1.2: 17PP code, 2 source bits → 3 channel bits"),
         N_("pp. 26–27 Section 2.4.2: ECC block of 64 KB user data; LDC 248/216 "
            "(32 parity), 496 rows, 4 picket columns, BIS 62/30"),
     ]},
    {"code": "K2", "kind": N_("source code"),
     "source": N_("dvdisaster 0.79.10 patchlevel 6 source code (BlueRaywDVDisaster/src)"),
     "used": [
         N_("src/rs03-common.c:354–357 RS03SectorIndex: in the augmented image "
            "sector = layer × L + index"),
         N_("src/rs03-common.c:578: layer size L = medium capacity / 255"),
         N_("src/rs03-fix.c:487: a readable sector with a CRC mismatch counts as an erasure"),
         N_("src/rs03-fix.c:519: if the erasure count > roots, the ECC block is not repairable"),
         N_("documentation/codec-specs/rs03.tex:28–31: 255 layers (data + 1 CRC + ECC); "
            "an ECC block takes one byte from each layer"),
     ]},
    {"code": "K3", "kind": N_("experiment"),
     "source": N_("bdpack limit experiment, 08.12.2026 — CD-size (359,424 sectors) "
                  "random-data image, dvdisaster 0.79.10 RS03, roots 41, L 1,409; in "
                  "every run: clean copy → dvdisaster --debug --erase → -f → SHA-1 "
                  "comparison"),
     "used": [
         N_("41 sectors at the same position (41 separate layers) erased → repaired; "
            "42 → not repaired"),
         N_("57,769 contiguous sectors (= roots × L) erased → repaired; 57,770 → not "
            "repaired"),
         N_("sectors 0–7,044 (including fingerprint sectors 0 and 16) erased → repaired"),
         N_("2 sectors of the ECC header (299,615–299,616) erased → repaired"),
         N_("both together (7,047 sectors) erased → repaired (no extra option needed)"),
     ]},
    {"code": "K4", "kind": N_("secondary, not verified"),
     "source": N_("USPTO patent publications US 8,335,143 / 8,014,251 / 8,018,808 "
                  "(https://image-ppubs.uspto.gov/dirsearch-public/print/downloadPdf/8335143); "
                  "the search summary attributed the value to one of these; which one "
                  "could not be determined"),
     "used": [
         N_("data zone 24.0–58.0 mm: taken from a web search summary; the patent PDF is "
            "a scanned image only, so its text could not be read; value NOT VERIFIED"),
         N_("consistency check (not an independent verification): with the sector track "
            "length computed from K1, 12,219,392 sectors starting at 24.0 mm end at "
            "58.0 mm"),
     ]},
    {"code": "K5", "kind": N_("secondary, not verified"),
     "source": N_("A patent publication in a web search summary (publication number "
                  "could not be determined)"),
     "used": [
         N_("the Blu-ray drive's own burst correction ≈7 mm; mentioned only in the "
            "assumptions note, used in no calculation"),
     ]},
    {"code": "K6", "kind": N_("standard"),
     "source": SOURCE_ECMA349,
     "copy": N_("docs/sources/ECMA-349_4th_edition_june_2008.pdf, 169 pages, SHA-1 "
                "d26a7ecd85e4dbb664da5f0e219ac385f663ac52 (copy read on 09.12.2026)"),
     "used": [
         N_("§14.3 p. 43: track pitch 0.74 µm ± 0.03 µm"),
         N_("§30.1 p. 96: average Channel bit length 133.3 nm ± 1.4 nm"),
         N_("§13.6 p. 39: Physical Sector = 13 rows × 2 Sync Frames; Sync Frame = 32-bit "
            "SYNC Code + 1,456 Channel bits → 38,688 Channel bits per sector (≈ 5.16 mm)"),
         N_("§13.3 p. 37: ECC Block = 16 sectors, RS(208,192,17) × RS(182,172,11)"),
         N_("p. 67 (layout table): Data Zone starts at 24.000 mm, 2,295,104 sectors max, "
            "lead-out starts at 58.000 mm at full capacity"),
     ]},
    {"code": "K7", "kind": N_("standard"),
     "source": "ECMA-382 2nd Edition, June 2010 — 120 mm (8,54 Gbytes per side) and 80 mm "
               "(2,66 Gbytes per side) DVD Recordable Disk for Dual Layer (DVD-R for DL)",
     "copy": N_("docs/sources/ECMA-382_2nd_edition_june_2010.pdf, 204 pages, SHA-1 "
                "767da892f99ea76670dec5a5906350e25c33ca6a (copy read on 09.12.2026)"),
     "used": [
         N_("p. 11: blocks run from the inner to the outer radius on Layer 0 and from the "
            "outer to the inner radius on Layer 1"),
         N_("p. 13: the shifted Middle Zone is an optional, size-dependent addition — the "
            "layer split is not fixed; therefore no physical model is computed for "
            "dual-layer DVD"),
     ]},
]


def sources_lines() -> list[str]:
    """Lines of the production record SOURCES section."""
    L = []
    for k in SOURCES:            # the JSON keeps the English texts; translated here
        L.append(f"  [{k['code']}] ({_(k['kind'])}) {_(k['source'])}")
        if k.get("copy"):
            L.append(_("       Copy: {copy}").format(copy=_(k["copy"])))
        for u in k["used"]:
            L.append(f"       - {_(u)}")
    L.append(_("  Which value comes from where: RS03 rules K2, their experimental test K3; "
               "Blu-ray: track pitch, sector track length, 64 KB drive block K1, 24.0 mm start "
               "K4, ≈7 mm K5; DVD: track pitch, sector track length, 32 KB drive block, "
               "24.000/58.000 mm K6; no model for dual-layer DVD K7."))
    return L


# ---------------------------------------------------------------- exact metrics
def _log_binom_tail(n: int, k: int, p: float) -> float:
    """log P(X > k), X ~ Binom(n, p)."""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return 0.0
    lp, lq = math.log(p), math.log1p(-p)
    terms = [math.lgamma(n + 1) - math.lgamma(j + 1) - math.lgamma(n - j + 1)
             + j * lp + (n - j) * lq for j in range(k + 1, n + 1)]
    if not terms:
        return -math.inf
    m = max(terms)
    return m + math.log(sum(math.exp(t - m) for t in terms))


def p_recover_random(roots: int, L: int, loss: float) -> float:
    """Probability that the whole disc is repairable when a fraction `loss` of the
    sectors is unreadable independently and at random:
    (1 − P(Binom(255,loss) > roots))^L."""
    q = math.exp(_log_binom_tail(GF, roots, loss))
    if q >= 1.0:
        return 0.0
    return math.exp(L * math.log1p(-q))


def random_loss_for(roots: int, L: int, target: float) -> float:
    """Largest random loss fraction for which the repair probability stays ≥ target."""
    lo, hi = 0.0, 1.0
    for _i in range(60):
        mid = (lo + hi) / 2
        if p_recover_random(roots, L, mid) >= target:
            lo = mid
        else:
            hi = mid
    return lo


def contiguous_ok(n_sectors: float, roots: int, L: int) -> tuple[bool, int]:
    """How many times a contiguous loss of n sectors hits one block at worst alignment."""
    hits = math.ceil(n_sectors / L) if n_sectors > 0 else 0
    return hits <= roots, hits


# ---------------------------------------------------------------- radial scratch
def radial_scratch(roots: int, L: int, width_mm: float, *,
                   r_from: float | None = None, r_to: float | None = None,
                   drive_burst_mm: float = 0.0, angles: int = 24,
                   prof: Profile = BD) -> dict:
    """Model of a scratch running outward from the centre (radial).

    The scratch lies within the radius band [r_from, r_to] and is `width_mm` wide
    along the track. The drive reads its own ECC block (BD 64 KB = 32 sectors,
    DVD 32 KB = 16 sectors) as a whole: if the scratch overlaps a block's track
    segment by more than `drive_burst_mm`, all sectors of that block count as
    unreadable (0 → the drive corrects nothing, worst case).
    Returns: the maximum loss falling into one RS03 block at the worst angle, and
    repairability.
    """
    import numpy as np

    cs = prof.cluster_sectors
    n_img = GF * L
    nclu = -(-n_img // cs)
    c = np.arange(nclu, dtype=np.float64)
    s0 = c * cs
    r = np.sqrt(prof.r0_mm ** 2 + s0 / (prof.sectors_per_mm2 * math.pi))
    theta = (2 * math.pi * (r - prof.r0_mm) / prof.track_pitch_mm) % (2 * math.pi)
    span = prof.cluster_mm / r                    # angular length of the block
    r_from = prof.r0_mm if r_from is None else r_from
    r_to = float(r[-1]) + 1.0 if r_to is None else r_to
    band = (r >= r_from) & (r <= r_to)
    half = (width_mm / 2) / r
    worst, worst_lost = 0, 0
    sec_off = np.arange(cs)
    for a in range(angles):
        phi = 2 * math.pi * a / angles
        d = (phi - half - theta) % (2 * math.pi)  # scratch start, relative to block
        ov = np.zeros_like(r)
        for shift in (0.0, -2 * math.pi):
            st = d + shift
            ov += np.clip(np.minimum(span, st + 2 * half) - np.maximum(0.0, st), 0, None)
        lost = band & (ov * r > drive_burst_mm)
        idx = np.nonzero(lost)[0]
        if idx.size == 0:
            continue
        secs = (idx[:, None] * cs + sec_off[None, :]).ravel()
        secs = secs[secs < n_img]
        cnt = np.bincount(secs % L, minlength=L)
        m = int(cnt.max())
        if m > worst:
            worst, worst_lost = m, int(secs.size)
    return {"width_mm": width_mm, "r_from": r_from, "r_to": min(r_to, float(r[-1])),
            "drive_correction_mm": drive_burst_mm, "max_per_block": worst,
            "lost_sectors": worst_lost, "repairable": worst <= roots}


def radial_max_length(roots: int, L: int, *, width_mm: float = 1.0,
                      from_center: bool = True, drive_burst_mm: float = 0.0,
                      angles: int = 24, prof: Profile = BD) -> float:
    """Longest radial scratch that remains repairable (mm, 0.1 mm resolution).

    `from_center`: the scratch runs outward from the inner edge of the data zone
    (24 mm); otherwise it runs inward from the outer edge of the image.
    """
    r_end = prof.radius_mm(GF * L)
    span = r_end - prof.r0_mm

    def ok(ln: float) -> bool:
        kw = (dict(r_from=prof.r0_mm, r_to=prof.r0_mm + ln) if from_center
              else dict(r_from=r_end - ln, r_to=r_end + 1.0))
        return radial_scratch(roots, L, width_mm, drive_burst_mm=drive_burst_mm,
                              angles=angles, prof=prof, **kw)["repairable"]

    if ok(span):
        return round(span, 1)
    lo, hi = 0.0, span
    while hi - lo > 0.1:
        mid = (lo + hi) / 2
        if ok(mid):
            lo = mid
        else:
            hi = mid
    return round(lo, 1)


# ---------------------------------------------------------------- summary
TARGETS = (0.999, 0.99, 0.5)
CENTER_SCRATCH_MM = 1.0


def summary(roots: int, L: int, *, radial: bool = True, full: bool = False,
            payload_sectors: int | None = None, angles: int = 24,
            prof: Profile | None = BD, no_model: str = "") -> dict:
    """All metrics for one disc (JSON-serialisable).

    `prof`  : physical profile (BD / DVD); None → only the EXACT metrics, the model
              part records `no_model` as the reason.
    `radial`: centre 1 mm radial scratch check (numpy; ~1 s).
    `full`  : also search for the longest radial scratch (for the production
              record; ~10–30 s).
    """
    n_img = GF * L
    rl = roots * L
    d: dict = {
        "exact": {
            "roots": roots, "layer_sectors": L, "ecc_blocks": L,
            "image_sectors": n_img,
            "block_tolerance_pct": round(100 * roots / GF, 2),
            "any_pattern_guarantee_sectors": roots,
            "worst_case_fatal_sectors": roots + 1,
            "contiguous_sectors": rl, "contiguous_bytes": rl * SECTOR,
            "contiguous_pct": round(100 * rl / n_img, 2),
            "multi_scratch": {str(k): (roots // k) * L for k in (2, 4, 8) if roots // k},
            "random_pct": {f"{t:.3f}": round(100 * random_loss_for(roots, L, t), 2)
                             for t in TARGETS},
        },
        "warnings": [],
    }
    if prof is None:
        d["model"] = {"available": False,
                      "reason": _(no_model) if no_model else _("no physical model for this medium")}
        return d
    r0 = prof.r0_mm
    r_end = prof.radius_mm(n_img)
    d["model"] = {
        "available": True, "profile": prof.key, "medium": prof.name,
        "source": prof.source, "source_codes": prof.source_codes,
        "assumptions": prof.assumptions, "cluster_label": prof.cluster_label,
        "cluster_sectors": prof.cluster_sectors,
        "sector_track_mm": round(prof.sector_mm, 3),
        "ecc_block_track_mm": round(prof.cluster_mm, 1),
        "track_pitch_um": round(prof.track_pitch_mm * 1000, 2), "r0_mm": r0,
        "image_end_r_mm": round(r_end, 2),
        "data_end_r_mm": (round(prof.radius_mm(payload_sectors), 2)
                          if payload_sectors else None),
        "ring_inner_mm": round(prof.radius_mm(rl) - r0, 2),
        "ring_outer_mm": round(r_end - prof.radius_mm(n_img - rl), 2),
    }
    # Innermost 1 mm ring (circumferential scratch / stain along the track)
    n_ring = prof.sectors_inside(r0 + CENTER_SCRATCH_MM)
    ok, hits = contiguous_ok(n_ring, roots, L)
    d["model"]["center_ring_1mm"] = {"sectors": int(n_ring), "per_block": hits,
                                      "repairable": ok}
    if not ok:
        d["warnings"].append(_(
            "Damage to the innermost 1 mm ring ({sectors} sectors) hits one ECC "
            "block {hits} times; roots {roots} is insufficient — NOT RECOVERABLE.").format(
            sectors=fmt_num(int(n_ring)), hits=hits, roots=roots))
    if radial:
        rs = radial_scratch(roots, L, CENTER_SCRATCH_MM, r_from=r0,
                            r_to=r0 + CENTER_SCRATCH_MM, prof=prof)
        d["model"]["center_radial_1mm"] = rs
        if not rs["repairable"]:
            d["warnings"].append(_(
                "A 1 mm × 1 mm radial scratch in the innermost zone, if the drive cannot "
                "apply its own correction, hits one ECC block {hits} "
                "times; roots {roots} is insufficient — MAY NOT BE RECOVERABLE.").format(
                hits=rs["max_per_block"], roots=roots))
    if full:
        d["model"]["radial_1mm_length_mm"] = {
            "from_center": radial_max_length(roots, L, angles=angles, prof=prof),
            "from_edge": radial_max_length(roots, L, from_center=False, angles=angles,
                                           prof=prof),
            "data_band_mm": round(r_end - r0, 1)}
    return d


def curve(roots: int, L: int, steps: int = 60) -> list[tuple[float, float]]:
    """Recoverability curve: (random loss %, repair probability)."""
    top = min(100.0, 100 * roots / GF * 1.25)
    return [(top * i / steps, p_recover_random(roots, L, top * i / steps / 100))
            for i in range(steps + 1)]


def fmt_num(x: float, nd: int | None = None) -> str:
    """Number with the separators of the interface language: 12,345.67 in English,
    12.345,67 in Turkish (nd=None: integer formatting)."""
    s = f"{x:,}" if nd is None else f"{x:,.{nd}f}"
    if lang() == "tr":
        s = s.replace(",", "\0").replace(".", ",").replace("\0", ".")
    return s


def _fmt(x: float, nd: int = 2) -> str:
    return fmt_num(x, nd)


def _int(x: float) -> str:
    return fmt_num(int(round(x)))


def report_lines(d: dict) -> list[str]:
    """Human-readable lines for the production record (in the interface language)."""
    k, m = d["exact"], d["model"]
    gb = k["contiguous_bytes"] / 1e9
    ok = lambda b: _("REPAIRABLE") if b else _("NOT REPAIRABLE")  # noqa: E731
    L = [
        _("  EXACT (dvdisaster RS03 rule, with this disc's roots and layer values; the rule "
          "was tested by experiment on 08.12.2026 on a CD-size test image — roots 41)"),
        _("    RS03 roots {roots} · layer {layer} sectors · "
          "{blocks} ECC blocks (each 255 sectors, interleaved over 255 layers)").format(
            roots=k["roots"], layer=_int(k["layer_sectors"]), blocks=_int(k["ecc_blocks"])),
        _("    Repairable loss per block      : {roots}/255 sectors "
          "({pct}%)").format(roots=k["roots"], pct=_fmt(k["block_tolerance_pct"])),
        _("    Guaranteed contiguous damage   : {sectors} sectors = "
          "{gb} GB = {pct}% of the image").format(
            sectors=_int(k["contiguous_sectors"]), gb=_fmt(gb), pct=_fmt(k["contiguous_pct"])),
    ]
    for n, s in k["multi_scratch"].items():
        L.append(_("    {n} separate contiguous damages  : at most {sectors} sectors each "
                   "({gb} GB)").format(n=n, sectors=_int(s), gb=_fmt(s * SECTOR / 1e9)))
    r = k["random_pct"]
    L += [
        _("    Randomly scattered loss        : up to {p999}% → repair probability "
          "≥ 99.9% · {p99}% → ≥ 99% · {p50}% → 50% (calculation: "
          "sector losses are assumed independent of each other; not tested by experiment)"
          ).format(p999=_fmt(r["0.999"]), p99=_fmt(r["0.990"]), p50=_fmt(r["0.500"])),
        _("    Guaranteed for every pattern   : only {guarantee} "
          "sectors; at worst placement, if {fatal} sectors "
          "({kb} KB) fall into the same block, that block "
          "is not repairable.").format(guarantee=k["any_pattern_guarantee_sectors"],
                                       fatal=k["worst_case_fatal_sectors"],
                                       kb=k["worst_case_fatal_sectors"] * 2),
    ]
    if not m.get("available", True):
        L.append(_("  MODEL: not computed — {reason}.").format(reason=m["reason"]))
        for u in d["warnings"]:
            L.append(_("  ⚠ WARNING: {text}").format(text=u))
        return L
    cl = m.get("cluster_label", "64 KB")
    L += [
        _("  MODEL ({medium}; calculated from physical values in "
          "{codes}; not a measurement)").format(medium=_(m.get("medium", "Blu-ray")),
                                                codes=m.get("source_codes", "K1, K4")),
        _("    Source: {source}").format(source=m["source"]),
        _("    Track pitch {pitch} µm · sector track length ≈ "
          "{sector} mm · {cluster} drive block ≈ "
          "{block} mm · data starts at {r0} mm, "
          "image ends at ≈ {end} mm").format(
            pitch=_fmt(m["track_pitch_um"]), sector=_fmt(m["sector_track_mm"]), cluster=cl,
            block=_fmt(m["ecc_block_track_mm"], 1), r0=_fmt(m["r0_mm"], 1),
            end=_fmt(m["image_end_r_mm"], 1)),
        _("    Ring damage (circumferential scratch/stain along the track): repairable up "
          "to a width of {inner_um} µm ({inner} mm) "
          "at the inner edge, {outer_um} µm "
          "({outer} mm) at the outer edge").format(
            inner_um=_int(m["ring_inner_mm"] * 1000), inner=_fmt(m["ring_inner_mm"]),
            outer_um=_int(m["ring_outer_mm"] * 1000), outer=_fmt(m["ring_outer_mm"])),
    ]
    h = m["center_ring_1mm"]
    L.append(_("    Innermost 1 mm ring            : {sectors} sectors, hits one "
               "block at most {hits} times → {verdict}").format(
                 sectors=_int(h["sectors"]), hits=h["per_block"], verdict=ok(h["repairable"])))
    rs = m.get("center_radial_1mm")
    if rs:
        L.append(_("    Innermost 1×1 mm radial scratch (no drive correction): hits one block "
                   "at most {hits} times → {verdict}").format(
                     hits=rs["max_per_block"], verdict=ok(rs["repairable"])))
    t = m.get("radial_1mm_length_mm")
    if t:
        L.append(_("    1 mm wide radial scratch (no drive correction), maximum: "
                   "{center} mm outward from the centre, "
                   "{edge} mm inward from the edge "
                   "(data band {band} mm)").format(
                     center=_fmt(t["from_center"], 1), edge=_fmt(t["from_edge"], 1),
                     band=_fmt(t["data_band_mm"], 1)))
    L += [
        _("    REPAIRABLE: after dvdisaster has read and repaired the disc image (-f). A disc "
          "whose first sectors are unreadable may not open in Windows; in that case "
          "RESTORE.cmd is run from the repaired image. Inner-edge experiment (CD-size test "
          "image): sectors 0–7,044 (including 0 and 16) and the ECC header were erased, "
          "dvdisaster -f repaired all of them."),
        _("    Assumptions: {assumptions}; the drive reads its "
          "{cluster} block as a whole and a block touched by the scratch counts as entirely "
          "unreadable (in reality the drive itself corrects narrow scratches).").format(
            assumptions=_(m.get("assumptions", BD.assumptions)), cluster=cl),
    ]
    for u in d["warnings"]:
        L.append(_("  ⚠ WARNING: {text}").format(text=u))
    return L


def chart_png(d: dict, path, title: str = "") -> bool:
    """Writes the recoverability chart as PNG (False if matplotlib is missing)."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return False
    k = d["exact"]
    roots, L = k["roots"], k["layer_sectors"]
    pts = curve(roots, L, 120)
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=120)
    ax.plot([x for x, _y in pts], [100 * y for _x, y in pts], color="#2a6fdb", lw=2,
            label=_("randomly scattered loss"))
    ax.axvline(k["contiguous_pct"], color="#d9822b", ls="--", lw=1.5,
               label=_("single contiguous damage limit {pct}%").format(
                   pct=_fmt(k["contiguous_pct"])))
    x99 = k["random_pct"]["0.999"]
    ax.axvline(x99, color="#2e9e5b", ls=":", lw=1.5,
               label=_("99.9% repair limit {pct}%").format(pct=_fmt(x99)))
    ax.set_xlabel(_("Unreadable sector fraction (%)"))
    ax.set_ylabel(_("Repair probability (%)"))
    ax.set_ylim(-3, 103)
    if lang() == "tr":                           # decimal comma on the axes too
        from matplotlib.ticker import FuncFormatter
        dec = FuncFormatter(lambda v, _pos: f"{v:g}".replace(".", ","))
        ax.xaxis.set_major_formatter(dec)
        ax.yaxis.set_major_formatter(dec)
    ax.set_title(title or _("Recoverability — RS03 roots {roots}").format(roots=roots))
    ax.grid(alpha=0.3)
    ax.legend(loc="lower left", fontsize=8)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return True


def disc_map(d: dict, path=None, title: str = "", dpi: int = 120):
    """Durability map drawn on a disc diagram (radii to scale, BD or DVD profile).

    If `path` is given, writes a PNG and returns True; otherwise returns the PNG
    bytes. False / None if matplotlib is missing or the medium has no physical
    model (dual-layer DVD, CD test medium).
    """
    if not d.get("model", {}).get("available", True):
        return None if path is None else False
    try:
        import io
        import textwrap

        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Circle, Rectangle, Wedge
    except Exception:
        return None if path is None else False
    k, m = d["exact"], d["model"]
    r0, r_end = m["r0_mm"], m["image_end_r_mm"]
    r_dat = m.get("data_end_r_mm") or None
    fig = plt.figure(figsize=(12.5, 6.2), dpi=dpi)
    ax = fig.add_axes([0.0, 0.04, 0.61, 0.86])
    ax.set_aspect("equal")
    ax.set_xlim(-62, 110)
    ax.set_ylim(-62, 62)
    ax.axis("off")
    ring = lambda r1, r2, **kw: Wedge((0, 0), r2, 0, 360, width=r2 - r1, **kw)  # noqa: E731
    ax.add_patch(Circle((0, 0), 60, fc="#eef1f6", ec="#8a93a6", lw=1.2))        # schematic
    ax.add_patch(ring(r0, 58.0, fc="#dfe4ec", ec="none"))                         # empty area
    if r_dat:
        ax.add_patch(ring(r0, r_dat, fc="#2f6fdb", ec="none", alpha=0.85))
        ax.add_patch(ring(r_dat, r_end, fc="#1f8f5f", ec="none", alpha=0.85))
    else:
        ax.add_patch(ring(r0, r_end, fc="#5b8fd9", ec="none", alpha=0.85))
    # repairable ring widths
    ax.add_patch(ring(r0, r0 + m["ring_inner_mm"], fc="none", ec="#ff9f1c", lw=0,
                      hatch="////", alpha=0.9))
    ax.add_patch(ring(r_end - m["ring_outer_mm"], r_end, fc="none", ec="#ff9f1c", lw=0,
                      hatch="\\\\", alpha=0.9))
    for r in (r0 + m["ring_inner_mm"], r_end - m["ring_outer_mm"]):
        ax.add_patch(Circle((0, 0), r, fc="none", ec="#d9822b", lw=1.6, ls="--"))
    # innermost 1 mm ring
    h = m["center_ring_1mm"]
    ax.add_patch(ring(r0, r0 + 1.0, fc="#18202e" if h["repairable"] else "#c23b3b",
                      ec="none", alpha=0.9))
    ax.add_patch(Circle((0, 0), 7.5, fc="white", ec="#8a93a6", lw=1))           # hole
    ax.add_patch(Circle((0, 0), r0, fc="none", ec="#8a93a6", lw=0.8, ls=":"))
    # radial scratch lengths (1 mm wide; drawn thicker so they are visible)
    t = m.get("radial_1mm_length_mm")
    if t:
        ax.add_patch(Rectangle((-0.9, r0), 1.8, t["from_center"], fc="#c23b3b", ec="none"))
        ax.add_patch(Rectangle((-0.9, -r_end), 1.8, t["from_edge"], fc="#c23b3b", ec="none"))
        ax.annotate(_("1 mm radial scratch\noutward from centre\nmax "
                      "{mm} mm").format(mm=_fmt(t["from_center"], 1)),
                    (0, r0 + t["from_center"]), (-62, 54), fontsize=8, color="#c23b3b",
                    ha="left", va="center",
                    arrowprops=dict(arrowstyle="->", color="#c23b3b", lw=0.9))
        ax.annotate(_("1 mm radial scratch\ninward from edge\nmax {mm} mm").format(
                        mm=_fmt(t["from_edge"], 1)),
                    (0, -r_end + t["from_edge"]), (-62, -54), fontsize=8, color="#c23b3b",
                    ha="left", va="center",
                    arrowprops=dict(arrowstyle="->", color="#c23b3b", lw=0.9))
    marks = [(r0, _("data start {mm} mm").format(mm=_fmt(r0, 1)), 25)]
    if r_dat:
        marks.append((r_dat, _("ZIP data ends {mm} mm").format(mm=_fmt(r_dat, 1)), 10))
    marks += [(r_end, _("image (ECC) ends {mm} mm").format(mm=_fmt(r_end, 1)), -5),
              (60, _("disc edge 60 mm (schematic)"), -20)]
    for i, (r, txt, deg) in enumerate(marks):
        a = math.radians(deg)
        ax.annotate(txt, (r * math.cos(a), r * math.sin(a)), (64, 36 - 14 * i),
                    fontsize=7.5, color="#39445a", va="center",
                    arrowprops=dict(arrowstyle="-", color="#8a93a6", lw=0.6))
    # right panel: legend and key facts
    tx = fig.add_axes([0.62, 0.04, 0.37, 0.86])
    tx.axis("off")
    lines = [
        ("#2f6fdb", _("ZIP data (ISO)") if r_dat else _("data + ECC")),
        ("#1f8f5f", "RS03 ECC"),
        ("#dfe4ec", _("empty (not written)")),
        ("#ff9f1c", _("ring damage repairable: inner {inner} mm, "
                      "outer {outer} mm").format(inner=_fmt(m["ring_inner_mm"]),
                                                 outer=_fmt(m["ring_outer_mm"]))),
        ("#18202e" if h["repairable"] else "#c23b3b",
         _("innermost 1 mm ring: {hits} per block → {verdict}").format(
             hits=h["per_block"],
             verdict=_("REPAIRABLE") if h["repairable"] else _("NOT REPAIRABLE"))),
    ]
    if t:
        lines.append(("#c23b3b", _("1 mm wide radial scratch: longest repairable length")))
    y = 0.97
    for col, txt in lines:
        tx.add_patch(Rectangle((0.0, y - 0.025), 0.05, 0.035, fc=col, ec="#8a93a6", lw=0.5,
                               transform=tx.transAxes))
        tx.text(0.08, y - 0.008, txt, fontsize=8.5, va="center", transform=tx.transAxes)
        y -= 0.06
    r = k["random_pct"]
    note = textwrap.wrap(_(
        "To scale ({medium}): radii from {codes} values (track {pitch} µm, sector "
        "≈{sector} mm). Disc outline and hole are schematic. The radial scratch model "
        "ignores the drive's own correction (worst case). Not a measurement.").format(
        medium=_(m.get("medium", "Blu-ray")), codes=m.get("source_codes", "K1"),
        pitch=_fmt(m["track_pitch_um"]), sector=_fmt(m["sector_track_mm"])), 58)
    facts = [
        _("RS03 roots {roots} · {roots}/255 per block "
          "({pct}%)").format(roots=k["roots"], pct=_fmt(k["block_tolerance_pct"])),
        _("Single contiguous damage: {gb} GB "
          "({pct}%)").format(gb=_fmt(k["contiguous_bytes"] / 1e9), pct=_fmt(k["contiguous_pct"])),
        _("Scattered loss: {pct}% → repair ≥ 99.9%").format(pct=_fmt(r["0.999"])),
        _("Worst placement: {n} sectors corrupt one block").format(
            n=k["worst_case_fatal_sectors"]),
        "",
    ] + note
    y -= 0.03
    for f in facts:
        tx.text(0.0, y, f, fontsize=8.5, color="#6a7385" if f in note else "#18202e",
                transform=tx.transAxes)
        y -= 0.045
    for u in d.get("warnings", []):
        for j, part in enumerate(textwrap.wrap(u, 68)):
            tx.text(0.0, y, ("⚠ " if j == 0 else "   ") + part, fontsize=8, color="#c23b3b",
                    transform=tx.transAxes)
            y -= 0.04
        y -= 0.01
    fig.suptitle(title or _("Disc durability map — RS03 roots {roots}").format(roots=k["roots"]),
                 fontsize=12, x=0.02, ha="left")
    if path is not None:
        fig.savefig(path)
        plt.close(fig)
        return True
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()
