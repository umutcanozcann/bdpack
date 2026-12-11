"""Bulk-Only Transport framing of bdpack.winusb.UsbBotDrive, against a fake USB device.

The fake speaks USB MSC BOT 1.0 like any USB CD/DVD/BD drive: CBW on bulk OUT,
data phase, CSW on bulk IN; a failed command is followed by REQUEST SENSE.
"""
import struct

import pytest

pytest.importorskip("ctypes.wintypes")
from bdpack import winusb as W  # noqa: E402
from bdpack.discread import ReadError, _classify  # noqa: E402
from bdpack.mmc import MmcError  # noqa: E402


class FakeDrive(W.UsbBotDrive):
    """UsbBotDrive with the USB pipes replaced by a scripted device."""

    def __init__(self, behaviour):                    # noqa: D107 — no WinUSB handle
        self.ep_in, self.ep_out, self.iface = 0x81, 0x02, 0
        self.tag, self.resets, self.max_bytes = 1, 0, 1 << 20
        import threading
        self.lock = threading.Lock()
        self.behaviour = behaviour                    # opcode → ("ok", data) | ("check", sense) | "hang"
        self.cbws = []
        self.pending = []
        self.last_sense = b""

    def _timeout(self, seconds):
        pass

    def reset_recovery(self):
        self.resets += 1
        self.pending.clear()

    def _reset_pipe(self, ep):
        pass

    def _io(self, ep, buf, n, write):
        if write and n == 31:
            sig, tag, length, flags, lun, cblen, cb = struct.unpack("<IIIBBB16s", bytes(buf)[:31])
            assert sig == 0x43425355 and cblen in (6, 10, 12)
            self.cbws.append((tag, length, flags, cb[:cblen]))
            op = cb[0]
            what = self.behaviour.get(op, ("ok", b""))
            if op == 0x03:
                what = ("ok", self.last_sense)
            if what == "hang":
                self.pending = ["hang"]
                return True, 31, 0
            kind, payload = what
            status = 0 if kind == "ok" else 1
            if kind == "check":
                self.last_sense = payload
                payload = b""
            self.pending = [payload[:length], struct.pack("<IIIB", 0x53425355, tag,
                                                          length - len(payload[:length]), status)]
            return True, 31, 0
        if write:
            return True, n, 0
        item = self.pending.pop(0) if self.pending else b""
        if item == "hang":
            return False, 0, W.ERROR_SEM_TIMEOUT
        ctypes_buf = buf
        ctypes_buf[:len(item)] = item
        return True, len(item), 0


def _sense(key, asc, ascq):
    b = bytearray(18)
    b[0], b[2], b[12], b[13] = 0x70, key, asc, ascq
    return bytes(b)


def test_read_returns_data_and_frames_cbw():
    d = FakeDrive({0xA8: ("ok", b"\x11" * 4096)})
    out = d.read12(100, 2)
    assert out == b"\x11" * 4096
    tag, length, flags, cb = d.cbws[-1]
    assert length == 4096 and flags == 0x80 and cb[0] == 0xA8
    assert struct.unpack(">I", cb[2:6])[0] == 100 and struct.unpack(">I", cb[6:10])[0] == 2


def test_medium_error_brings_sense_and_is_classified_medium():
    d = FakeDrive({0xA8: ("check", _sense(0x03, 0x11, 0x05))})
    with pytest.raises(MmcError) as e:
        d.read12(5, 1)
    assert "sense 03/11/05" in str(e.value)
    assert _classify(str(e.value)) == "medium"
    assert d.cbws[-1][3][0] == 0x03                 # REQUEST SENSE followed the failure


def test_hang_triggers_usb_reset_not_a_wait():
    d = FakeDrive({0xA8: "hang"})
    with pytest.raises(MmcError) as e:
        d.read12(7, 1, timeout=1)
    assert d.resets == 1 and "USB reset" in str(e.value)
    assert _classify(str(e.value)) == "transient"   # not counted as a bad sector


def test_inquiry_and_streaming_bit():
    inq = b"\x05\x80\x05\x02\x1f\x00\x00\x00" + b"VENDOR  " + b"PRODUCT NAME    " + b"1.00"
    d = FakeDrive({0x12: ("ok", inq), 0xA8: ("ok", b"\0" * 2048)})
    assert d.inquiry().startswith("VENDOR")
    d.read12(0, 1, streaming=True)
    assert d.cbws[-1][3][10] == 0x80
