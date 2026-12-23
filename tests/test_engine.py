"""Budget and job plan tests."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bdpack.budget import disc_budget  # noqa: E402
from bdpack.capacity import MEDIA  # noqa: E402
from bdpack.engine import BuildSim, Source, plan_job  # noqa: E402


def test_budget_reserves_overhead():
    b = disc_budget(11_826_176, 10, iso_overhead_mib=32)
    # root count that guarantees the target: 24 (dvdisaster -n 10% would pick 23)
    assert b.roots == 24
    assert b.payload_sectors == (255 - 24 - 1) * (11_826_176 // 255) - 2
    assert b.data_bytes % 2048 == 0
    assert b.data_bytes == b.payload_sectors * 2048 - 32 * 1024 * 1024
    assert b.actual_pct >= 10.0


def test_plan_splits_into_independent_discs():
    srcs = [Source("e.ffs", 70_000_000_000, ratio=0.60)]
    p = plan_job(srcs)
    assert p.total_zip == 42_000_000_000
    assert len(p.discs) == 2                      # 42 GB / 21.9 GB
    assert all(d.zip_bytes <= p.budget.data_bytes for d in p.discs)
    assert sum(d.zip_bytes for d in p.discs) == p.total_zip


def test_unfilled_space_goes_to_ecc_on_every_disc():
    """Balanced plan: 24 GB is split 12 + 12 over two discs; both get ECC far
    above the budget (the old greedy plan gave 21.8 + 2.2 and left the first
    disc at 24 roots)."""
    srcs = [Source("e.ffs", 40_000_000_000, ratio=0.60)]   # 24 GB -> 2 discs
    p = plan_job(srcs)
    assert len(p.discs) == 2
    assert p.discs[0].roots == p.discs[-1].roots > p.budget.roots


def test_build_sim_reaches_completion():
    p = plan_job([Source("e.ffs", 5_000_000_000, ratio=0.60)])
    sim = BuildSim(p, rates={k: 500 * 1024**2 for k in
                             ("zip", "iso", "ecc", "burn", "verify")})
    for _ in range(10_000):
        snap = sim.tick(1.0)
        if sim.finished:
            break
    assert sim.finished
    assert snap.overall_fraction > 0.99
    assert snap.eta_seconds == pytest.approx(0.0, abs=1.0)
    assert any("verification PASSED" in line for line in snap.log)


def test_eta_shrinks_monotonically():
    p = plan_job([Source("e.ffs", 3_000_000_000, ratio=0.60)])
    sim = BuildSim(p)
    first = sim.snapshot().eta_seconds
    for _ in range(200):
        sim.tick(2.0)
    later = sim.snapshot().eta_seconds
    assert later < first


def test_balance_groups_spreads_data_evenly():
    from bdpack.budget import balance_groups
    g = balance_groups([1] * 10, cap=4)
    assert sorted(len(x) for x in g) == [3, 3, 4]      # greedy would give 4,4,2
    assert [i for grp in g for i in grp] == list(range(10))   # order is kept


def test_balance_groups_uses_minimum_disc_count():
    from bdpack.budget import balance_groups
    sizes = [900] * 31                                    # 27.9 "GB" / 21.8 budget
    g = balance_groups(sizes, cap=21_811)
    assert len(g) == 2
    sums = [sum(sizes[i] for i in grp) for grp in g]
    assert max(sums) - min(sums) <= 900                   # differ by at most one part
    assert all(s <= 21_811 for s in sums)


def test_balance_groups_rejects_oversized_part():
    from bdpack.budget import balance_groups
    with pytest.raises(ValueError):
        balance_groups([5, 50], cap=10)


def test_plan_is_balanced_and_last_disc_not_starved():
    p = plan_job([Source("a.zip", 56_322_990_974, ratio=0.55)], target_pct=20)
    assert len(p.discs) == 2
    z = [d.zip_bytes for d in p.discs]
    assert abs(z[0] - z[1]) <= 1
    assert all(d.roots > p.budget.roots for d in p.discs)  # free space went to ECC


def test_detail_log_and_stall_watchdog(tmp_path, monkeypatch):
    """Full log + watchdog: if progress stops, STALL and a stack dump, then RESUMED."""
    import time
    from bdpack import tools
    monkeypatch.setattr(tools, "STALL_SEC", 1.0)
    tools.set_job_dir(tmp_path)
    try:
        tools.note_progress("hash", 0.1, 100, 1000, "test")
        time.sleep(6.5)                                  # the watchdog looks every 5 s
        tools.note_progress("hash", 0.2, 200, 1000, "test")
    finally:
        tools.set_job_dir(None)
    log = (tmp_path / tools.DETAIL_NAME).read_text(encoding="utf-8")
    assert "progress · hash" in log
    assert "STALL ·" in log and "STACK DUMP" in log and "--- thread " in log
    assert "RESUMED" in log


def test_crash_log_enabled_in_job_dir(tmp_path):
    """Once the job folder is set, the hard-crash dump is directed there."""
    import faulthandler
    from bdpack import tools
    tools.set_job_dir(tmp_path)
    try:
        assert faulthandler.is_enabled()
        assert (tmp_path / "bdpack_crash.log").exists()
    finally:
        tools.set_job_dir(None)


def test_job_starts_when_the_windows_system_query_fails(tmp_path, monkeypatch):
    """platform.platform() raises when WMI answers incompletely (seen at 100 % CPU load)."""
    import platform

    from bdpack import tools

    def broken(*_a, **_k):
        raise KeyError("ServicePackMinorVersion")
    monkeypatch.setattr(platform, "uname", broken)
    monkeypatch.setattr(platform, "platform", broken)
    try:
        tools.set_job_dir(tmp_path)
        assert "Windows" in "".join(p.read_text(encoding="utf-8")
                                    for p in tmp_path.glob("*detail*.log"))
    finally:
        tools.set_job_dir(None)
