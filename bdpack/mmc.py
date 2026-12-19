"""MMC commands via Windows SPTI — our own BD-R burner.

Why: the MSYS2 xorriso/libburn build ships without an MMC transport
(`No MMC transport adapter`), so it cannot access the optical drive.
This module follows the skeleton of dvdisaster's `scsi-win32.c` and uses
`IOCTL_SCSI_PASS_THROUGH_DIRECT` directly.

Commands (MMC-5):
  * GET CONFIGURATION (0x46) — profile/feature
  * READ DISC INFORMATION (0x51)
  * READ TRACK INFORMATION (0x52)
  * READ CAPACITY (0x25)
  * RESERVE TRACK (0x53)
  * WRITE(12) (0xAA) — 2048-byte blocks
  * CLOSE TRACK/SESSION (0x5B)
  * SYNCHRONIZE CACHE (0x35)
  * SET STREAMING (0xB6) — BD write speed
  * START STOP UNIT (0x1B) — eject
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import struct
import time
from dataclasses import dataclass
from pathlib import Path

from .i18n import _

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

# CTL_CODE(0x04, 0x0405, METHOD_BUFFERED, FILE_READ_ACCESS|FILE_WRITE_ACCESS)
# ((4)<<16) | ((3)<<14) | (0x405<<2) | 0  = 0x0004D014
IOCTL_SCSI_PASS_THROUGH_DIRECT = 0x0004D014
SCSI_IOCTL_DATA_OUT = 0
SCSI_IOCTL_DATA_IN = 1
SCSI_IOCTL_DATA_UNSPECIFIED = 2

SECTOR = 2048


class SCSI_PASS_THROUGH_DIRECT(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_ushort),
        ("ScsiStatus", ctypes.c_ubyte),
        ("PathId", ctypes.c_ubyte),
        ("TargetId", ctypes.c_ubyte),
        ("Lun", ctypes.c_ubyte),
        ("CdbLength", ctypes.c_ubyte),
        ("SenseInfoLength", ctypes.c_ubyte),
        ("DataIn", ctypes.c_ubyte),
        ("DataTransferLength", ctypes.c_ulong),
        ("TimeOutValue", ctypes.c_ulong),
        ("DataBuffer", ctypes.c_void_p),
        ("SenseInfoOffset", ctypes.c_ulong),
        ("Cdb", ctypes.c_ubyte * 16),
    ]


class SPT_WITH_BUFFER(ctypes.Structure):
    _fields_ = [
        ("spt", SCSI_PASS_THROUGH_DIRECT),
        ("Filler", ctypes.c_ulong),
        ("SenseBuf", ctypes.c_ubyte * 32),
    ]


@dataclass
class Sense:
    key: int = 0
    asc: int = 0
    ascq: int = 0

    def __str__(self) -> str:
        return f"sense {self.key:02x}/{self.asc:02x}/{self.ascq:02x}"


class MmcError(RuntimeError):
    pass


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.restype = wt.HANDLE
_k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p,
                             wt.DWORD, wt.DWORD, wt.HANDLE]
_k32.CloseHandle.restype = wt.BOOL
_k32.CloseHandle.argtypes = [wt.HANDLE]
_k32.DeviceIoControl.restype = wt.BOOL
_k32.DeviceIoControl.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_void_p, wt.DWORD,
                                 ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD),
                                 ctypes.c_void_p]


class Drive:
    r"""SPTI session on a single optical drive.

    `device`: a device path (\\.\CdRom0 — works without a drive letter and whether
    or not Windows could mount the disc), a device name ("CdRom0") or a drive
    letter ("K:").
    """

    def __init__(self, device: str = "K:"):
        d = device.strip()
        if d.startswith("\\\\.\\"):
            path = d
        elif d.lower().startswith("cdrom"):
            path = "\\\\.\\" + d
        else:
            path = "\\\\.\\" + (d if d.endswith(":") else d + ":")
        self.path = path
        self.letter = path[4:]                     # "CdRom0" / "K:" (for messages)
        self.h = _k32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                                  OPEN_EXISTING, 0, None)
        if not self.h or self.h == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            raise MmcError(_("could not open {path} (error {code}; administrator rights may be "
                             "required)").format(path=path, code=err))

    def close(self) -> None:
        if self.h and self.h != INVALID_HANDLE_VALUE:
            _k32.CloseHandle(self.h)
            self.h = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------ core
    def send(self, cdb: bytes, data_len: int = 0, data_in: bool = True,
             data: bytes | bytes | None = None, timeout: int = 120) -> bytes:
        spt = SPT_WITH_BUFFER()
        spt.spt.Length = ctypes.sizeof(SCSI_PASS_THROUGH_DIRECT)
        spt.spt.CdbLength = len(cdb)
        spt.spt.SenseInfoLength = 24
        spt.spt.TargetId = 1
        spt.spt.TimeOutValue = timeout
        spt.spt.SenseInfoOffset = SPT_WITH_BUFFER.SenseBuf.offset
        spt.spt.DataIn = SCSI_IOCTL_DATA_IN if data_in else SCSI_IOCTL_DATA_OUT
        spt.spt.DataTransferLength = data_len
        buf = None
        if data_len:
            if data_in:
                buf = ctypes.create_string_buffer(data_len)
            else:
                buf = ctypes.create_string_buffer(data or b"", data_len)
            spt.spt.DataBuffer = ctypes.cast(buf, ctypes.c_void_p)
        for i, b in enumerate(cdb):
            spt.spt.Cdb[i] = b

        returned = wt.DWORD(0)
        ok = _k32.DeviceIoControl(
            self.h, IOCTL_SCSI_PASS_THROUGH_DIRECT,
            ctypes.byref(spt), ctypes.sizeof(spt),
            ctypes.byref(spt), ctypes.sizeof(spt),
            ctypes.byref(returned), None)
        sense = Sense(spt.SenseBuf[2] & 0x0F, spt.SenseBuf[12], spt.SenseBuf[13])
        if not ok or spt.spt.ScsiStatus:
            err = ctypes.get_last_error()
            raise MmcError(f"command {cdb[0]:02x} failed: win32={err} "
                           f"status={spt.spt.ScsiStatus} {sense}")
        return buf.raw if buf is not None else b""

    # --------------------------------------------------------------- queries
    def exclusive(self, on: bool, caller: str = "bdpack") -> bool:
        """IOCTL_CDROM_EXCLUSIVE_ACCESS: lock the drive for this handle only.

        While locked, cdrom.sys rejects every other request (Explorer, AutoPlay, file
        system recognition) and stops its own media-change polling, so nothing but
        this program talks to the drive. Unlocked again with on=False.
        """
        ioctl = 0x0002C05C          # CTL_CODE(IOCTL_CDROM_BASE, 0x17, BUFFERED, R|W)
        if on:
            flags = 0x1 | 0x2       # CDROM_LOCK_IGNORE_VOLUME | CDROM_NO_MEDIA_NOTIFICATIONS
            data = struct.pack("<II", 1, flags) + caller.encode("ascii")[:63].ljust(64, b"\0")
        else:
            data = struct.pack("<II", 2, 0)
        got = wt.DWORD(0)
        buf = ctypes.create_string_buffer(data, len(data))
        return bool(_k32.DeviceIoControl(self.h, ioctl, buf, len(data), None, 0,
                                         ctypes.byref(got), None))

    def max_transfer_bytes(self) -> int | None:
        """MaximumTransferLength of the storage adapter (IOCTL_STORAGE_QUERY_PROPERTY,
        StorageAdapterProperty). USB bridges often allow only 64 KB per command;
        larger READs then fail with ERROR_INVALID_PARAMETER (87)."""
        query = struct.pack("<II4s", 1, 0, b"\0" * 4)       # StorageAdapterProperty, standard
        out = ctypes.create_string_buffer(64)
        got = wt.DWORD(0)
        ok = _k32.DeviceIoControl(self.h, 0x002D1400, query, len(query), out, 64,
                                  ctypes.byref(got), None)
        if not ok or got.value < 12:
            return None
        return struct.unpack("<I", out.raw[8:12])[0] or None

    def test_unit_ready(self) -> tuple[bool, str]:
        """TEST UNIT READY: (ready, reason). Sense 02/3A = no disc, 02/04 = becoming ready.

        The reason is a fixed English value that code compares ("no disc", "focus" …);
        show it with reason_text()."""
        try:
            self.send(bytes(6), 0, timeout=10)
            return True, "ready"
        except MmcError as exc:
            t = str(exc).lower()
            if "02/3a" in t:
                return False, "no disc"
            if "02/04" in t:
                return False, "disc is spinning up"
            import re
            m = re.search(r"sense ([0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{2})", t)
            if m and m.group(1).startswith("04/09"):
                return False, f"cannot focus/track the disc (sense {m.group(1)})"
            return False, f"not ready (sense {m.group(1)})" if m else "not ready"

    def inquiry(self) -> str:
        d = self.send(bytes([0x12, 0, 0, 0, 36, 0]), 36)
        return d[8:36].decode("ascii", "replace").strip()

    def read_capacity(self) -> tuple[int, int]:
        d = self.send(bytes([0x25, 0, 0, 0, 0, 0, 0, 0, 0, 0]), 8)
        last_lba, blk = struct.unpack(">IB", d[0:5])
        return last_lba + 1, blk

    def profile(self) -> tuple[int, str]:
        d = self.send(bytes([0x46, 0, 0, 0, 0, 0, 0, 0, 4, 0]), 4)
        length = struct.unpack(">I", d)[0]
        d = self.send(bytes([0x46, 0, 0, 0, 0, 0, 0, 0, length & 0xFF, 0]), length)
        cur = struct.unpack(">H", d[6:8])[0]
        names = {0x40: "BD-ROM", 0x41: "BD-R SRM", 0x42: "BD-R RRM",
                 0x43: "BD-RE", 0x08: "CD-ROM", 0x09: "CD-R", 0x0A: "CD-RW",
                 0x10: "DVD-ROM", 0x11: "DVD-R", 0x12: "DVD-RAM", 0x13: "DVD-RW",
                 0x14: "DVD-RW RO", 0x1A: "DVD+RW", 0x1B: "DVD+R"}
        return cur, names.get(cur, f"0x{cur:02x}")

    def disc_information(self) -> dict:
        d = self.send(bytes([0x51, 0, 0, 0, 0, 0, 0, 0, 34, 0]), 34)
        status = d[2] & 0x03
        return {
            "status": status,           # 0 empty, 1 incomplete, 2 complete, 3 other
            "status_text": {0: "empty", 1: "incomplete", 2: "finalized", 3: "other"}[status],
            "erasable": bool(d[2] & 0x10),
            "sessions": struct.unpack(">H", d[4:6])[0],
            "first_track": struct.unpack(">H", d[6:8])[0],
            "last_track": struct.unpack(">H", d[8:10])[0],
        }

    def track_information(self, track: int = 1) -> dict:
        # byte1=0 → track number addressing (byte6 = track)
        cdb = bytes([0x52, 0, 0, 0, 0, 0, track, 0, 36, 0])
        d = self.send(cdb, 36)
        # MMC-5 READ TRACK INFORMATION (36 bytes)
        # 0-1 length, 2-3 track number, 4-7 track start,
        # 8-11 NWA, 12-15 free blocks, 16-19 fixed packet size,
        # 24-27 free blocks (packet), 28-31 track size
        return {
            "track_number": struct.unpack(">H", d[2:4])[0],
            "start": struct.unpack(">I", d[4:8])[0],
            "nwa": struct.unpack(">I", d[8:12])[0],
            "free_blocks": struct.unpack(">I", d[12:16])[0],
            "track_size": struct.unpack(">I", d[28:32])[0],
        }

    # --------------------------------------------------------------- writing
    def set_streaming(self, kb_per_sec: int, end_lba: int = 0xFFFFFFFE,
                      exact: bool = False) -> None:
        """SET STREAMING (0xB6) — libburn mmc_set_streaming() layout (28 bytes).

        pd[0]=flags, pd[8..11]=end LBA, pd[12..15]=read KB/s,
        pd[16..19]=1000, pd[20..23]=write KB/s, pd[24..27]=1000.
        """
        pd = bytearray(28)
        pd[0] = 2 if exact else 0
        pd[8:12] = end_lba.to_bytes(4, "big")
        pd[12:16] = (0).to_bytes(4, "big")          # read speed: default
        pd[16:20] = (1000).to_bytes(4, "big")
        pd[20:24] = int(kb_per_sec).to_bytes(4, "big")
        pd[24:28] = (1000).to_bytes(4, "big")
        cdb = bytes([0xB6, 0, 0, 0, 0, 0, 0, 0, 0,
                     (len(pd) >> 8) & 0xFF, len(pd) & 0xFF, 0])
        self.send(cdb, len(pd), data_in=False, data=bytes(pd))

    def set_read_speed(self, kb_per_sec: int | None) -> bool:
        """Requests a READ speed in KB/s (None → the drive's maximum).

        SET STREAMING with the read field filled (BD/DVD drives), then SET CD SPEED
        as a fallback. Drives may round or ignore the request; returns False if
        both commands were rejected.
        """
        v = 0xFFFFFFFF if kb_per_sec is None else int(kb_per_sec)
        pd = bytearray(28)
        pd[8:12] = (0xFFFFFFFE).to_bytes(4, "big")      # end LBA
        pd[12:16] = v.to_bytes(4, "big")                # read size (KB per read time)
        pd[16:20] = (1000).to_bytes(4, "big")           # read time (ms)
        pd[20:24] = (0xFFFFFFFF).to_bytes(4, "big")     # write: maximum / unchanged
        pd[24:28] = (1000).to_bytes(4, "big")
        try:
            self.send(bytes([0xB6, 0, 0, 0, 0, 0, 0, 0, 0, 0, len(pd), 0]), len(pd),
                      data_in=False, data=bytes(pd), timeout=10)
            return True
        except MmcError:
            pass
        r = 0xFFFF if kb_per_sec is None else min(0xFFFE, int(kb_per_sec))
        try:
            self.send(bytes([0xBB, 0, (r >> 8) & 0xFF, r & 0xFF, 0xFF, 0xFF, 0, 0, 0, 0, 0, 0]),
                      0, data_in=False, timeout=10)
            return True
        except MmcError:
            return False

    def set_cd_speed(self, kb_per_sec: int) -> None:
        """SET CD SPEED (0xBB) — requests the write speed in KB/s (BD 4x = 18000)."""
        v = int(kb_per_sec)
        cdb = bytes([0xBB, 0, 0, 0, (v >> 8) & 0xFF, v & 0xFF, 0, 0, 0, 0, 0, 0])
        self.send(cdb, 0, data_in=False)

    def reserve_track(self, blocks: int) -> None:
        """RESERVE TRACK (0x53) — like libburn mmc_reserve_track().

        The reservation size is in **CDB bytes 5..8** and there is no data
        transfer. (Previously, putting the size in the parameter list made the
        drive open a bogus 32-block track.)
        """
        b = int(blocks)
        cdb = bytes([0x53, 0, 0, 0, 0, (b >> 24) & 0xFF, (b >> 16) & 0xFF,
                     (b >> 8) & 0xFF, b & 0xFF, 0])
        self.send(cdb, 0, data_in=False)

    def write12(self, lba: int, data: bytes) -> None:
        assert len(data) % SECTOR == 0
        n = len(data) // SECTOR
        # WRITE(12): bytes 2-5 = LBA, bytes 6-9 = transfer length
        cdb = bytes([0xAA, 0,
                     (lba >> 24) & 0xFF, (lba >> 16) & 0xFF,
                     (lba >> 8) & 0xFF, lba & 0xFF,
                     (n >> 24) & 0xFF, (n >> 16) & 0xFF,
                     (n >> 8) & 0xFF, n & 0xFF, 0, 0])
        self.send(cdb, len(data), data_in=False, data=data, timeout=300)

    def read12(self, lba: int, n: int, timeout: int = 120, streaming: bool = False) -> bytes:
        """READ(12) — bytes 2-5 LBA, bytes 6-9 transfer length.

        `streaming` sets the Streaming bit (byte 10, bit 7): the drive reads under a
        time constraint and reports an error instead of spending time on extended
        error recovery. It never returns fabricated data for that.
        """
        cdb = bytes([0xA8, 0,
                     (lba >> 24) & 0xFF, (lba >> 16) & 0xFF,
                     (lba >> 8) & 0xFF, lba & 0xFF,
                     (n >> 24) & 0xFF, (n >> 16) & 0xFF,
                     (n >> 8) & 0xFF, n & 0xFF, 0x80 if streaming else 0, 0])
        return self.send(cdb, n * SECTOR, data_in=True, timeout=timeout)

    def read_retry_page(self) -> bytes | None:
        """MODE SENSE(10) page 01h (Read/Write Error Recovery), current values."""
        try:
            d = self.send(bytes([0x5A, 0x08, 0x01, 0, 0, 0, 0, 0, 0xFC, 0]), 0xFC, timeout=10)
        except MmcError:
            return None
        bdl = struct.unpack(">H", d[6:8])[0]
        page = d[8 + bdl:]
        if not page or page[0] & 0x3F != 0x01:
            return None
        return bytes(page[:2 + page[1]])

    #: page 01h byte 2 bits cleared for strict reading: TB (transfer the block that could
    #: not be corrected), RC (read continuous: deliver without full correction), PER
    #: (post errors), DTE (stop on recovered errors), DCR (disable correction).
    #: With them off, every sector the drive returns is fully corrected (LDC/BIS) and
    #: an uncorrectable one is always reported as an error, never as data.
    STRICT_CLEAR = 0x20 | 0x10 | 0x04 | 0x02 | 0x01

    def set_read_retries(self, count: int | None, original: bytes | None = None,
                         strict: bool = True) -> bool:
        """Sets the drive's READ RETRY COUNT (page 01h byte 3); None restores `original`.

        `strict` also clears STRICT_CLEAR in byte 2 (the other bits, e.g. AWRE/ARRE,
        are kept) and reads the page back to confirm; a drive that refuses those bits
        gets the retry count alone. RC is never set.
        """
        page = original if count is None else self.read_retry_page()
        if not page:
            return False
        p = bytearray(page)
        p[0] &= 0x3F                                   # PS bit must be 0 in MODE SELECT
        tries = [p]
        if count is not None:
            p[2] &= ~0x10 & 0xFF                       # RC off
            p[3] = max(0, min(255, count))
            if strict:
                q = bytearray(p)
                q[2] &= ~self.STRICT_CLEAR & 0xFF
                tries = [q, p]
        for t in tries:
            data = bytes(8) + bytes(t)
            try:
                self.send(bytes([0x55, 0x10, 0, 0, 0, 0, 0, 0, len(data), 0]), len(data),
                          data_in=False, data=data, timeout=10)
            except MmcError:
                continue
            back = self.read_retry_page()
            if count is None or (back and back[3] == t[3] and back[2] & 0x10 == 0):
                self.last_page_set = bytes(back or t)
                return True
        return False

    def sync_cache(self) -> None:
        self.send(bytes([0x35, 0, 0, 0, 0, 0, 0, 0, 0, 0]), 0, data_in=False)

    def close_session(self, session: int = 3, track: int = 0) -> None:
        """CLOSE TRACK/SESSION (0x5B) — libburn mmc_close() encoding.

        For BD-R session=3 (Finalize Disc): byte2 = (3<<1)|0 = 6.
        """
        cdb = bytes([0x5B, 0x01, ((session & 3) << 1) | (1 if track else 0),
                     0, (track >> 8) & 0xFF, track & 0xFF, 0, 0, 0, 0])
        self.send(cdb, 0, data_in=False, timeout=300)

    def eject(self) -> None:
        self.send(bytes([0x1B, 0, 0, 0, 2, 0]), 0, data_in=False)

    # --------------------------------------------------------------- burner
    def reserve_and_verify(self, blocks: int) -> dict:
        """Reserve the track and verify that it really has the requested size.

        If this cannot be verified, burning does not start (BD-R is write-once:
        a half track = a wasted disc).
        """
        self.reserve_track(blocks)
        try:
            ti = self.track_information(1)
        except MmcError as exc:
            raise MmcError(_("could not verify reservation (track information): {error}").format(
                error=exc))
        size = max(ti.get("track_size", 0), ti.get("free_blocks", 0))
        if size < blocks:
            raise MmcError(_(
                "reservation too small: track {track:,} blocks, image {image:,} blocks — "
                "burn not started").format(track=size, image=blocks))
        return ti

    def write_image(self, path: str | Path, kb_per_sec: int | None = 18000,
                    chunk_sectors: int = 64, progress=None) -> int:
        """Write the image sequentially; return the number of sectors written."""
        p = Path(path)
        total = (p.stat().st_size + SECTOR - 1) // SECTOR
        if kb_per_sec:
            try:
                self.set_cd_speed(kb_per_sec)
            except MmcError as exc:
                raise MmcError(_("could not set write speed ({kbps} KB/s): {error}").format(
                    kbps=kb_per_sec, error=exc))
        self.reserve_and_verify(total)
        written = 0
        t0 = time.time()
        with open(p, "rb") as f:
            while True:
                block = f.read(chunk_sectors * SECTOR)
                if not block:
                    break
                if len(block) % SECTOR:
                    block += b"\x00" * (SECTOR - len(block) % SECTOR)
                self.write12(written, block)
                written += len(block) // SECTOR
                if progress:
                    progress(written, total, time.time() - t0)
        self.sync_cache()
        self.close_session()
        return written


def reason_text(why: str) -> str:
    """A test_unit_ready() reason in the interface language (the value itself stays
    English because code compares it)."""
    import re
    m = re.fullmatch(r"cannot focus/track the disc \(sense ([0-9a-f/]+)\)", why or "")
    if m:
        return _("cannot focus/track the disc (sense {sense})").format(sense=m.group(1))
    m = re.fullmatch(r"not ready \(sense ([0-9a-f/]+)\)", why or "")
    if m:
        return _("not ready (sense {sense})").format(sense=m.group(1))
    fixed = {"ready": _("ready"), "no disc": _("no disc"),
             "disc is spinning up": _("disc is spinning up"), "not ready": _("not ready")}
    return fixed.get(why, why)
