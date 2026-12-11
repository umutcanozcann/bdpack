"""Durability metrics: exact RS03 rule + cross-checks of the physical model."""
import math

import pytest

from bdpack import durability as D
from bdpack.capacity import MEDIA, layer_size


def test_exact_limits_match_dvdisaster_experiment():
    # 08.12.2026 experiment: CD medium, roots 41, L 1409 → 57,769 contiguous were repaired,
    # 57,770 could not be repaired; 41 sectors in the same row were repaired, 42 were not.
    L = layer_size(MEDIA["CD"])
    assert L == 1409
    d = D.summary(41, L, radial=False)
    k = d["exact"]
    assert k["contiguous_sectors"] == 57_769
    assert k["any_pattern_guarantee_sectors"] == 41 and k["worst_case_fatal_sectors"] == 42
    assert D.contiguous_ok(57_769, 41, L) == (True, 41)
    assert D.contiguous_ok(57_770, 41, L) == (False, 42)
    assert k["block_tolerance_pct"] == round(100 * 41 / 255, 2)


def test_block_tolerance_is_not_redundancy():
    k = D.summary(77, 46_377, radial=False)["exact"]
    assert k["block_tolerance_pct"] == pytest.approx(30.20, abs=0.01)  # 77/255, not 77/178


def test_random_loss_curve_is_monotonic_and_below_block_limit():
    L = 46_377
    assert D.p_recover_random(77, L, 0.0) == 1.0
    ys = [D.p_recover_random(77, L, x / 100) for x in range(0, 40)]
    assert all(a >= b for a, b in zip(ys, ys[1:]))
    t = D.random_loss_for(77, L, 0.999)
    assert 0 < t < 77 / 255
    assert D.p_recover_random(77, L, t) >= 0.999 > D.p_recover_random(77, L, t + 0.005)


def test_physical_model_cross_check_with_capacity():
    # Sector track length from the white paper values; 25 GB (12,219,392 sectors) starting
    # at 24.0 mm must end at the 58.0 mm outer radius given in the patent publications.
    assert D.SECTOR_MM == pytest.approx(2.241, abs=0.001)
    assert D.radius_mm(D.BD25_SECTORS) == pytest.approx(58.0, abs=0.1)
    assert D.sectors_inside(D.radius_mm(1_000_000)) == pytest.approx(1_000_000, rel=1e-9)


def test_center_1mm_checks_and_warning():
    L = layer_size(MEDIA["BD"])
    d = D.summary(8, L)                       # even the lowest allowed roots recovers
    assert d["model"]["center_ring_1mm"]["per_block"] == 5
    assert d["model"]["center_ring_1mm"]["repairable"]
    assert d["model"]["center_radial_1mm"]["repairable"]
    assert d["warnings"] == []
    w = D.summary(4, L)["warnings"]           # insufficient roots → the software warns
    assert any("1 mm" in u and "NOT RECOVERABLE" in u for u in w)


def test_radial_scratch_length_grows_with_roots():
    L = layer_size(MEDIA["BD"])
    a = D.radial_max_length(8, L, angles=8)
    b = D.radial_max_length(24, L, angles=8)
    assert 0 < a < b


def test_text_and_chart(tmp_path):
    d = D.summary(24, layer_size(MEDIA["BD"]))
    txt = "\n".join(D.report_lines(d))
    assert "EXACT" in txt and "MODEL" in txt and "white paper" in txt.lower()
    assert "Assumptions" in txt
    png = tmp_path / "k.png"
    assert D.chart_png(d, png) and png.stat().st_size > 1000


def test_disc_map_png(tmp_path):
    d = D.summary(24, layer_size(MEDIA["BD"]), payload_sectors=8_000_000)
    assert D.R0_MM < d["model"]["data_end_r_mm"] < d["model"]["image_end_r_mm"] < 58.1
    png = tmp_path / "h.png"
    assert D.disc_map(d, png) and png.stat().st_size > 5000
    b = D.disc_map(d)                 # without a path it returns bytes (GUI)
    assert isinstance(b, bytes) and b[1:4] == b"PNG"


# ---------------------------------------------------------------- DVD
def test_dvd_profile_comes_from_ecma349_and_is_self_consistent():
    # ECMA-349: 0.74 µm (§14.3), 133.3 nm channel bit (§30.1), 26 × 1,488 bits (§13.6)
    assert D.DVD.track_pitch_mm == pytest.approx(0.74e-3)
    assert D.DVD.sector_mm == pytest.approx(26 * 1488 * 133.3e-6)
    assert D.DVD.cluster_sectors == 16                          # 32 KB ECC block (§13.3)
    # p. 67: data zone 24.000 mm, 2,295,104 sectors, lead-out at 58.000 mm at full capacity
    assert D.DVD.radius_mm(2_295_104) == pytest.approx(58.0, abs=0.01)


def test_profile_for_media():
    assert D.profile_for(MEDIA["BD"]) is D.BD and D.profile_for(MEDIA["BD_NODM"]) is D.BD
    assert D.profile_for(MEDIA["DVD"]) is D.DVD
    assert D.profile_for(MEDIA["DVD9"]) is None and D.profile_for(MEDIA["CD"]) is None
    assert "ECMA-382" in D.no_model_reason(MEDIA["DVD9"])


def test_dvd_summary_map_and_text(tmp_path):
    L = layer_size(MEDIA["DVD"])
    assert L == 9000
    d = D.summary(24, L, payload_sectors=1_500_000, **D.medium_kwargs(MEDIA["DVD"]))
    m = d["model"]
    assert m["available"] and m["profile"] == "DVD" and m["cluster_label"] == "32 KB"
    assert m["center_ring_1mm"]["repairable"] and m["center_radial_1mm"]["repairable"]
    assert D.R0_MM < m["data_end_r_mm"] < m["image_end_r_mm"] <= 58.01
    text = "\n".join(D.report_lines(d))
    assert "DVD±R 4.7 GB" in text and "K6" in text and "32 KB drive block" in text
    assert D.disc_map(d, tmp_path / "dvd.png") and (tmp_path / "dvd.png").stat().st_size > 5000
    assert 0 < D.radial_max_length(24, L, angles=8, prof=D.DVD) <= m["image_end_r_mm"] - 24.0


def test_dual_layer_dvd_has_exact_metrics_only():
    d = D.summary(40, layer_size(MEDIA["DVD9"]), **D.medium_kwargs(MEDIA["DVD9"]))
    assert d["exact"]["roots"] == 40 and d["model"]["available"] is False
    assert "MODEL: not computed — dual-layer DVD" in "\n".join(D.report_lines(d))
    assert D.disc_map(d) is None
