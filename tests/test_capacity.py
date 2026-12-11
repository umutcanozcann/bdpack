"""Capacity math — tests verified against real dvdisaster output."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bdpack.capacity import (  # noqa: E402
    ecc_file_bytes, layer_size, payload_max, redundancy_pct,
    roots_for_payload, roots_for_pct,
)


def test_roots_rounding_matches_c():
    assert roots_for_pct(10) == 23      # 255*10/110 = 23.18
    assert roots_for_pct(20) == 43      # 42.5 -> C round() rounds half up
    assert roots_for_pct(5) == 12


def test_layer_size_presets():
    assert layer_size(11_826_176) == 46_377
    assert layer_size(12_219_392) == 47_919


def test_payload_max_bd_preset():
    # 246 layers x 46,377 - 2 = 11,408,740 ; the T5 test had rejected 11,500,000
    assert payload_max(11_826_176, 8) == 11_408_740


def test_ecc_file_bytes_matches_real_files():
    assert ecc_file_bytes(10_240, 10) == 2_215_936        # test/r3.ecc
    assert ecc_file_bytes(12_000_000, 10) == 2_553_401_344  # test/bd25.ecc


def test_roots_for_payload_roundtrip():
    m = 11_826_176
    for pct in (5, 8, 10, 20):
        r = roots_for_pct(pct)
        pm = payload_max(m, r)
        assert roots_for_payload(pm, m) >= 8
        assert redundancy_pct(r) >= pct - 0.5
