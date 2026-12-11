"""Burn module — tests that need no disc (dry run / command construction)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bdpack.burn import medium_info, write_command, write_image  # noqa: E402


def test_write_command_shape():
    cmd = write_command("K:", "D:/job/disc01-aug.iso")
    assert cmd[1:3] == ["-as", "cdrecord"]
    assert "dev=K:" in cmd
    assert cmd[-1].endswith("disc01-aug.iso")


def test_dry_run_does_not_touch_device():
    cmd = write_image("K:", "D:/job/disc01-aug.iso", dry_run=True)
    assert any(a.startswith("dev=K:") for a in cmd)


def test_medium_info_without_medium():
    info = medium_info("K:")
    # if a disc is in the drive this test is meaningless; then only the type is checked
    if info.present:
        assert info.medium_type in (None, "BD-R", "BD-RE", "BD-ROM", "DVD+RW", "DVD-R")
    else:
        assert info.is_blank_bdr is False
