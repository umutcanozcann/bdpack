"""End-to-end test with the real tools (off by default, ~2 min).

Run with:  BDPACK_E2E=1 pytest tests/test_e2e_real.py -v
"""
import os
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytestmark = pytest.mark.skipif(
    os.environ.get("BDPACK_E2E") != "1",
    reason="skipped unless BDPACK_E2E=1 is set (needs 7z + xorriso + dvdisaster)",
)

from bdpack.budget import disc_budget  # noqa: E402
from bdpack.capacity import MEDIA  # noqa: E402
from bdpack.compress import make_zip  # noqa: E402
from bdpack.dvdisaster import augment, parse_header, verify  # noqa: E402
from bdpack.iso import make_iso  # noqa: E402


def _sample(path: Path, mib: int = 24) -> Path:
    rnd = random.Random(11)
    with open(path, "wb") as f:
        f.write(b"\x00" * (mib * 1024 * 1024 // 2))
        f.write(bytes(rnd.getrandbits(8) for _ in range(mib * 1024 * 1024 // 2)))
    return path


def test_full_chain_cd_scale(tmp_path):
    src = _sample(tmp_path / "source.bin")
    budget = disc_budget(MEDIA["CD"], 10)
    z = make_zip([src], tmp_path / "disc01.zip", method="lzma", threads=4)
    assert z.bytes > 0 and z.ratio < 1.0
    iso = make_iso(z.parts, tmp_path / "disc01.iso", "TEST", max_bytes=budget.data_bytes)
    aug = augment(iso.path, tmp_path / "aug.iso", MEDIA["CD"])
    assert aug.method == "RS03"
    assert aug.roots >= 8
    assert aug.image_sectors == 255 * (MEDIA["CD"] // 255)
    hdr = parse_header(aug.path, sector=aug.payload_sectors)
    assert hdr["sectorsPerLayer"] == MEDIA["CD"] // 255
    ok, tail = verify(aug.path)
    assert ok, tail
