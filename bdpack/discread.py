"""bdpack — adaptive disc reader for RS03-protected BD / DVD discs.

Reads a disc (or a simulated one) into an image file, sector by sector, and keeps
a live map of every sector's state. The strategy is built for RS03:

Pass 1 — fast sweep: large reads at full speed and never slower. On a read error
  the sector is marked, the read size drops to one drive ECC block and the
  reader jumps ahead with a growing skip (1, 2, 4 … drive blocks, at most 4 MB)
  that halves again with every successful read — a scratch hits every turn of
  the spiral; each hit then costs one short jump, not hundreds of MB. The first
  read after a jump gets a seek allowance. The reader comes back later. When pass 1 ends and every RS03
  ECC block is within `roots`, dvdisaster can already repair the disc: done.
Pass 2 — fill: only if needed. The skipped areas are read with adaptive speed:
  slower after a read error, faster again after a healthy stretch.
Pass 3 — scrape: only sectors in RS03 ECC blocks that still have more missing
  sectors than `roots` are retried, slowest speed, one drive block at a time,
  at most `max_retries` times. As soon as every ECC block is within `roots`
  the disc is repairable and (by default) reading stops — further retries would
  only wear the disc.

Unreadable sectors are written with dvdisaster's dead sector marker
(ds-marker.c, write_missing_sector), so dvdisaster treats them as erasures.
"""
from __future__ import annotations

import math
import os
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from .i18n import N_, _, num

SECTOR = 2048
GF = 255

# sector states (map values)
UNREAD, GOOD, CRC, MISSING, REPAIRED, SKIPPED = 0, 1, 2, 3, 4, 5
STATE_NAMES = {UNREAD: "unread", GOOD: "good", CRC: "CRC error", MISSING: "missing",
               REPAIRED: "repaired", SKIPPED: "skipped"}

#: 1x read speed in KB/s per medium kind (MMC: BD 36 Mbit/s, DVD 1.385 MB/s, CD 150 KiB/s)
ONE_X = {"BD": 4495, "DVD": 1385, "CD": 176}
#: drive's own ECC block in sectors (BD 64 KB, DVD 32 KB, CD 1)
DRIVE_BLOCK = {"BD": 32, "DVD": 16, "CD": 1}
#: speed ladder (multiples of 1x); None = drive maximum
SPEEDS = {"BD": [None, 6, 4, 2, 1], "DVD": [None, 8, 4, 2, 1], "CD": [None, 16, 8, 4, 1]}


# ---------------------------------------------------------------- dead sector marker
_DSM_HEAD = (b"dvdisaster dead sector marker\n"
             b"This sector could not be read from the image.\n"
             b"Its contents have been substituted by the dvdisaster read routine.\n")
_DSM_END = b"dvdisaster dead sector end marker\n"


def dead_sector(lba: int) -> bytes:
    """dvdisaster dead sector marker (ds-marker.c, DSM version 1.00, no fingerprint)."""
    b = bytearray(SECTOR)
    b[:len(_DSM_HEAD)] = _DSM_HEAD
    b[2046 - len(_DSM_END):2046] = _DSM_END

    def put(off, s):
        s = s.encode("ascii") + b"\0"
        b[off:off + len(s)] = s
    put(0x100, "Dead sector marker version")
    put(0x120, "1.00")
    put(0x140, "Dead sector number")
    put(0x160, str(lba))
    put(0x180, "Medium fingerprint")
    b[0x1b0:0x1b4] = b"none"
    put(0x1c0, "Medium fingerprint sector")
    put(0x1e0, "16")
    put(0x200, "Volume label (if any)")
    put(0x220, "none")
    return bytes(b)


def is_dead_sector(buf: bytes) -> bool:
    return buf[:len(_DSM_HEAD)] == _DSM_HEAD and buf[2046 - len(_DSM_END):2046] == _DSM_END


# ---------------------------------------------------------------- sources
class ReadError(Exception):
    """`kind`: "medium" — the drive reported the sectors as unreadable (sense key 03);
    "transient" — timeout, not ready, unit attention, busy or no sense: says
    nothing about the disc, the read is repeated once the drive is ready again."""

    def __init__(self, lba: int, n: int, detail: str = "", kind: str = "medium"):
        super().__init__(f"read error at {lba:,}+{n}: {detail}")
        self.lba, self.n, self.detail, self.kind = lba, n, detail, kind


#: ReadError.kind as shown in the log
_KIND_TEXT = {"medium": N_("medium"), "transient": N_("transient")}


def _classify(detail: str) -> str:
    import re
    m = re.search(r"sense ([0-9a-f]{2})/([0-9a-f]{2})/([0-9a-f]{2})", detail.lower())
    key = int(m.group(1), 16) if m else 0
    if key in (0x03,):                       # MEDIUM ERROR (incl. 11/xx unrecovered read)
        return "medium"
    if key == 0x05:                          # ILLEGAL REQUEST (e.g. LBA out of range)
        return "medium"
    return "transient"                       # 00 (timeout/no sense), 02, 04, 06, 0B …


def open_drive(device: str):
    r"""`usb:<WinUSB device path>` → direct USB (bdpack.winusb.UsbBotDrive);
    anything else (\\.\CdRomN, CdRomN, K:) → Windows SPTI (bdpack.mmc.Drive)."""
    if device.startswith("usb:"):
        from .winusb import UsbBotDrive
        return UsbBotDrive(device[4:])
    from .mmc import Drive
    return Drive(device)


class DriveSource:
    r"""An optical drive read with READ(12): through Windows (SPTI, \\.\CdRomN) or
    directly over USB (WinUSB Bulk-Only, "usb:<path>") — the same commands either way.
    """

    def __init__(self, device: str, timeout_s: int = 20, mount_assist: bool = True):
        self.drive = open_drive(device)
        self.letter = self.drive.letter
        self.timeout_s = timeout_s
        self.fast = False
        #: per-command limit in fast mode. Never short: a command the host aborts makes
        #: Windows reset the USB device, and some USB bridges (e.g. Initio 13FD:0840 with
        #: a Pioneer BDR-TD05) do not come back from that until they lose power. Bad
        #: sectors are skipped by the drive itself (retry count 0 → sense 03 in ~2 s).
        self.fast_timeout_s = 60
        #: Streaming bit in fast mode — off: plain READ(12), as dvdisaster reads BD
        self.allow_streaming = False
        self._orig_page: bytes | None = None
        raw = self.drive.inquiry()
        self.model = " ".join(" ".join((raw[:8], raw[8:24])).split())
        ready, why = self.drive.test_unit_ready()
        if not ready and mount_assist:
            ready, why = self._mount_assist(why)
        if not ready:
            self.drive.close()
            raise ReadError(0, 0, f"{self.letter}: {why}")
        code, self.profile = self.drive.profile()
        self.kind = ("BD" if self.profile.startswith("BD") else
                     "DVD" if self.profile.startswith("DVD") else "CD")
        self.capacity = self.drive.read_capacity()[0]
        self.name = f"{self.letter} · {self.model} · {self.profile}"
        #: True while Windows is locked out of the drive (exclusive access)
        self.locked = self.drive.exclusive(True)
        mt = self.drive.max_transfer_bytes()
        #: most sectors one READ may transfer through this adapter (USB: often 32)
        self.max_sectors = max(1, min(256, (mt or 65536) // 2048))

    def _mount_assist(self, why: str) -> tuple[bool, str]:
        """Best effort for a disc the drive will not mount (scratched lead-in): the most
        internal re-reads (255), the lowest read speed, START UNIT, then up to 60 s of
        TEST UNIT READY. The drive's own settings come back in set_fast()/close().
        It cannot help a drive that fails to focus on the disc at all (04/09/xx)."""
        self.mount_log = [_("not ready: {why}").format(why=why)]
        try:
            if self._orig_page is None:
                self._orig_page = self.drive.read_retry_page()
            self.mount_log.append(_("retries 255: {ok}").format(
                ok=self.drive.set_read_retries(255)))
            self.mount_log.append(_("lowest speed: {ok}").format(ok=self.drive.set_read_speed(1)))
            try:
                self.drive.send(bytes([0x1B, 0, 0, 0, 0x01, 0]), 0, timeout=60)
                self.mount_log.append(_("START UNIT: ok"))
            except Exception as exc:  # noqa: BLE001
                self.mount_log.append(_("START UNIT: {error}").format(error=str(exc)[:80]))
            t0 = time.time()
            while time.time() - t0 < 60:
                ok, why = self.drive.test_unit_ready()
                if ok:
                    self.mount_log.append(_("ready after {s:.0f} s").format(s=time.time() - t0))
                    return True, "ready"
                if "focus" in why or why == "no disc":
                    break
                time.sleep(1.0)
            self.mount_log.append(_("still not ready: {why}").format(why=why))
        except Exception as exc:  # noqa: BLE001
            self.mount_log.append(_("mount assist failed: {error}").format(error=exc))
        return False, why

    def set_fast(self, fast: bool) -> str:
        """Fast mode for pass 1: drive retry count 0 (the drive reports a bad sector at
        once), Streaming reads if allowed, `fast_timeout_s` per command.
        Off: the drive's own retry setting is restored, 60 s per command."""
        self.fast = fast
        if fast:
            self.timeout_s = self.fast_timeout_s
            if self._orig_page is None:
                self._orig_page = self.drive.read_retry_page()
            ok = self.drive.set_read_retries(0)
            how = _("streaming reads") if self.allow_streaming else _("plain reads")
            return (_("drive retries set to 0, {how}, {s} s per command").format(
                        how=how, s=self.fast_timeout_s) if ok
                    else _("drive refused the retry setting — {how}, {s} s per command").format(
                        how=how, s=self.fast_timeout_s))
        self.timeout_s = 60
        if self._orig_page is not None:
            self.drive.set_read_retries(None, self._orig_page)
        return _("drive retry setting restored")

    def read(self, lba: int, n: int) -> bytes:
        from .mmc import MmcError
        if n > self.max_sectors:                       # never exceed the adapter limit
            out = b""
            for a in range(lba, lba + n, self.max_sectors):
                out += self.read(a, min(self.max_sectors, lba + n - a))
            return out
        try:
            return self.drive.read12(lba, n, timeout=self.timeout_s,
                                     streaming=self.fast and self.allow_streaming)
        except MmcError as exc:
            t = str(exc)
            if "win32=87" in t and n > 1:              # request too large for the adapter
                self.max_sectors = max(1, n // 2)
                return self.read(lba, n)
            raise ReadError(lba, n, t, _classify(t)) from None

    def wait_ready(self, limit_s: float = 60.0) -> float:
        """After a timed-out or refused command the drive is often still busy with its
        own recovery; wait until TEST UNIT READY succeeds. Returns the seconds waited."""
        t0 = time.time()
        while time.time() - t0 < limit_s:
            ok, _why = self.drive.test_unit_ready()
            if ok:
                return time.time() - t0
            time.sleep(0.3)
        return time.time() - t0

    def set_speed(self, kbps: int | None) -> bool:
        return self.drive.set_read_speed(kbps)

    def close(self) -> None:
        try:
            if self._orig_page is not None:
                self.drive.set_read_retries(None, self._orig_page)
        finally:
            try:
                if self.locked:
                    self.drive.exclusive(False)
            finally:
                self.drive.close()


class SimulatedSource:
    """An image file that behaves like a damaged disc (tests, demonstrations).

    `bad`: (first, last) sector ranges that fail; `flaky`: sector → number of
    failed attempts before it reads; `slow`: ranges that read correctly but only after
    `slow_delay_s` (a drive's hidden internal re-reads); `refuse`: every command fails
    at once with sense 04/09/02 (a drive that cannot focus on the disc); read time
    follows the requested speed.
    """

    def __init__(self, image: str | Path, bad: list[tuple[int, int]] = (),
                 flaky: dict[int, int] | None = None, kind: str = "CD",
                 max_kbps: float = 50_000, bad_delay_s: float = 0.002,
                 speed_scale: float = 4.0, slow: list[tuple[int, int]] = (),
                 slow_delay_s: float = 0.05, refuse: bool = False):
        self.path = Path(image)
        self.f = open(self.path, "rb")
        self.capacity = self.path.stat().st_size // SECTOR
        self.kind = kind
        self.profile = f"simulated {kind}"
        self.name = _("simulated disc · {name}").format(name=self.path.name)
        self.bad = np.zeros(self.capacity, bool)
        for a, b in bad:
            self.bad[a:b + 1] = True
        self.flaky = dict(flaky or {})
        self.slow = np.zeros(self.capacity, bool)
        for a, b in slow:
            self.slow[a:b + 1] = True
        self.slow_delay_s = slow_delay_s
        self.refuse = refuse
        self.max_kbps = max_kbps
        self.kbps = max_kbps
        self.bad_delay_s = bad_delay_s
        self.speed_scale = speed_scale
        self.reads = 0
        self.speed_log: list[int | None] = []

    def read(self, lba: int, n: int) -> bytes:
        self.reads += 1
        if self.refuse:
            raise ReadError(lba, n, "command a8 failed: status=2 sense 04/09/02", "transient")
        n = max(0, min(n, self.capacity - lba))
        bad = self.bad[lba:lba + n].any()
        for s in range(lba, lba + n):
            if s in self.flaky:
                if self.flaky[s] > 0:
                    self.flaky[s] -= 1
                    bad = True
        if bad:
            time.sleep(self.bad_delay_s)
            raise ReadError(lba, n, "simulated unrecovered read error")
        time.sleep(n * 2.0 / self.kbps)
        if self.slow[lba:lba + n].any():
            time.sleep(self.slow_delay_s)
        self.f.seek(lba * SECTOR)
        return self.f.read(n * SECTOR)

    def set_speed(self, kbps: int | None) -> bool:
        self.speed_log.append(kbps)
        self.kbps = self.max_kbps if kbps is None else min(self.max_kbps, kbps * self.speed_scale)
        return True

    def close(self) -> None:
        self.f.close()


# ---------------------------------------------------------------- layout
@dataclass
class Layout:
    image_sectors: int
    iso_sectors: int | None
    roots: int | None
    layer: int | None
    label: str = ""
    note: str = ""


def _read_retry(src, lba: int, n: int, tries: int = 3) -> bytes | None:
    for _attempt in range(tries):
        try:
            return src.read(lba, n)
        except ReadError:
            continue
    return None


def quick_layout(src, media: dict[str, int] | None = None) -> Layout:
    """Image size from the drive capacity only — no read on the disc before pass 1.

    bdpack images fill an RS03 medium preset: 255 · ⌊M/255⌋ sectors. The largest
    preset image that fits into the reported capacity is taken. roots and the ISO
    size are learned later from the sectors already read (Reader._learn_layout),
    so a scratched lead-in never blocks the start.
    """
    if media is None:
        from .capacity import MEDIA as media
    cands = sorted({GF * (m // GF) for m in media.values()})
    fit = [c for c in cands if c <= src.capacity]
    if fit and src.capacity - fit[-1] < 0.02 * src.capacity:
        image = fit[-1]
        note = _("image size {image:,} sectors from the drive capacity ({capacity:,}); "
                 "RS03 parameters are taken from the sectors read").format(
            image=image, capacity=src.capacity)
    else:
        image = src.capacity
        note = _("capacity {capacity:,} sectors matches no RS03 medium preset — "
                 "the whole disc is read").format(capacity=src.capacity)
    layer = image // GF if image % GF == 0 else None
    return Layout(image, None, None, layer, "", note)


def plain_layout(src) -> Layout:
    """Any data disc (BD / DVD / CD, 2048-byte sectors) without dvdisaster data: the
    image is exactly the drive's READ CAPACITY; no RS03 verdicts."""
    return Layout(image_sectors=int(src.capacity), iso_sectors=None, roots=None, layer=None,
                  note=_("plain read: {n:,} sectors (READ CAPACITY), "
                         "no dvdisaster data expected").format(n=int(src.capacity)))


def unreadable_ranges(m: np.ndarray) -> list[tuple[int, int]]:
    """(first, last) runs of sectors that were not read (not GOOD / REPAIRED)."""
    bad = np.flatnonzero((m != GOOD) & (m != REPAIRED))
    if bad.size == 0:
        return []
    brk = np.flatnonzero(np.diff(bad) != 1)
    return list(zip(np.r_[bad[0], bad[brk + 1]].tolist(), np.r_[bad[brk], bad[-1]].tolist()))


def detect_layout(src, media: dict[str, int] | None = None) -> Layout:
    """Image size, RS03 roots and layer size from the ISO PVD and the ECC header.

    If either is unreadable, the image size is taken from the drive capacity and
    the nearest RS03 medium preset (255 · ⌊M/255⌋ ≤ capacity).
    """
    if media is None:
        from .capacity import MEDIA as media
    notes = []
    iso = label = None
    pvd = _read_retry(src, 16, 1)
    if pvd and pvd[1:6] == b"CD001":
        iso = struct.unpack("<I", pvd[80:84])[0]
        label = pvd[40:72].decode("ascii", "replace").strip()
    else:
        notes.append(_("ISO volume descriptor unreadable"))
    roots = layer = None
    if iso:
        hdr = _read_retry(src, iso, 2)
        if hdr and hdr[:12] == b"*dvdisaster*" and hdr[12:16] == b"RS03":
            roots = struct.unpack("<i", hdr[80:84])[0]
            layer = struct.unpack("<q", hdr[120:128])[0]
        else:
            notes.append(_("RS03 header unreadable or absent"))
    if layer:
        image = GF * layer
    else:
        cands = sorted({GF * (m // GF) for m in media.values()})
        fit = [c for c in cands if c <= src.capacity]
        image = fit[-1] if fit and src.capacity - fit[-1] < 0.02 * src.capacity else src.capacity
        layer = image // GF if image % GF == 0 else None
        notes.append(_("image size taken from the drive capacity ({capacity:,} sectors)").format(
            capacity=src.capacity))
    if roots is None and layer:
        r = _roots_from_crc_layer(src, layer)
        if r:
            roots, iso = r[0], iso or r[1]
            notes.append(_("roots {roots} recovered from the RS03 CRC layer").format(roots=roots))
    return Layout(image, iso, roots, layer, label or "", "; ".join(notes))


def _roots_from_crc_layer(src, layer: int) -> tuple[int, int] | None:
    """rs03.tex §"Using the CRC layer": every CRC sector repeats the ECC header values.

    The CRC layer of an image with r roots is layer 254 − r; its sectors carry
    "*dvdisaster*RS03" at byte 1024, dataSectors at 1088, eccBytes (= roots) at 1104
    and sectorsPerLayer at 1112 (dvdisaster.h struct CrcBlock).
    """
    for r in range(8, 171):
        base = (254 - r) * layer
        for off in (0, layer // 3, 2 * layer // 3):
            try:
                b = src.read(base + off, 1)
            except ReadError:
                continue
            if b[1024:1040] == b"*dvdisaster*RS03"                     and struct.unpack("<i", b[1104:1108])[0] == r                     and struct.unpack("<q", b[1112:1120])[0] == layer:
                return r, struct.unpack("<q", b[1088:1096])[0]
            break                       # readable but not a CRC sector → not this r
    return None


# ---------------------------------------------------------------- reader
@dataclass
class Stats:
    phase: str = "starting"         # shown to the user (may be translated)
    stage: str = "start"            # the same, language-independent: start | pass1 |
                                    # refine | layers | pass2 | pass3 | done | stopped |
                                    # refused — code compares this, never `phase`
    pos: int = 0
    total: int = 0
    counts: dict = field(default_factory=dict)
    mbps: float = 0.0
    speed_label: str = "max"
    block: int = 0
    errors: int = 0
    worst_block: int | None = None
    roots: int | None = None
    repairable: bool | None = None
    eta_s: float | None = None
    events: list = field(default_factory=list)
    #: sectors that still have to be read before dvdisaster can repair every ECC block
    #: (sum over blocks of how far each is above roots; unread counts as lost) and the
    #: same sum before anything was read — None while the RS03 parameters are unknown
    need_sectors: int | None = None
    need_total: int | None = None


class Reader:
    """Adaptive reader; `run()` blocks, `cb(stats)` is called about 5× per second."""

    def __init__(self, src, out: str | Path, layout: Layout, *,
                 cb: Callable[[Stats], None] | None = None,
                 stop: threading.Event | None = None,
                 stop_when_repairable: bool = True, max_retries: int = 3,
                 max_block: int = 256, max_skip: int = 16384,
                 seek_allowance_s: float = 10.0,
                 layer_order: list[int] | None = None, save_every_s: float = 20.0,
                 strategy: str = "classic", slow_s: float = 0.7, leap0: int = 4096,
                 leap_max: int = 131072, clean_needed: int = 32, refuse_limit: int = 5,
                 fill: str = "marker", block: int | None = None,
                 trim_to_data: bool = True):
        self.src, self.out, self.lay = src, Path(out), layout
        self.cb, self.stop = cb, stop or threading.Event()
        self.stop_when_repairable = stop_when_repairable
        self.max_retries = max_retries
        self.kind = getattr(src, "kind", "BD")
        self.dblock = DRIVE_BLOCK.get(self.kind, 32)
        cap = getattr(src, "max_sectors", None)
        self.max_block = max(self.dblock, max_block) if not cap else max(1, min(max_block, cap))
        if block:                                       # caller's read unit (CD: 16)
            self.dblock = block
        self.dblock = min(self.dblock, self.max_block)
        #: unreadable sectors in the image: "marker" (dvdisaster dead sector marker, needed
        #: for RS03 repair) or "zero" (zero-filled, the usual forensic image convention)
        self.fill = fill
        #: no dvdisaster data on this disc (plain read): no RS03 verdicts at all
        self.plain = layout.layer is None
        #: plain read: stop at the file system's end and trim the image to it
        self.trim_to_data = trim_to_data
        self._fs_probed = False
        self.fs_info: dict | None = None
        self.max_skip = max_skip
        self._probed = False
        self.seek_allowance_s = seek_allowance_s
        self._fail_times: list[float] = []
        self.speeds = SPEEDS.get(self.kind, SPEEDS["BD"])
        self.level = 0
        self.N = layout.image_sectors
        self.map_path = self.out.with_name(self.out.name + ".map.npy")
        self.map = np.zeros(self.N, np.uint8)
        #: sectors whose read really failed (kept across a resume; SKIPPED is not)
        self.failed = np.zeros(self.N, bool)
        self.failed_path = self.out.with_name(self.out.name + ".failed.npy")
        #: layer mode: read whole RS03 layers in this order, stop once repairable
        self.layer_order = layer_order
        self.save_every_s = save_every_s
        #: "leap": latency-triggered exponential leap first, then the skipped areas are
        #: filled layer by layer (cheapest first) until dvdisaster can repair every block
        self.strategy = strategy
        self.slow_s, self.leap0, self.leap_max = slow_s, leap0, leap_max
        self._leap0_first = leap0
        self.clean_needed, self.refuse_limit = clean_needed, refuse_limit
        #: per read of the leap pass: (lba, seconds, outcome) — outcome good/slow/seek/bad
        self.latencies: list[tuple[int, float, str]] = []
        #: set when the drive refuses every command (cannot focus, not ready …)
        self.drive_refused: str | None = None
        self._t_saved = time.time()
        self.fh = None
        L = layout.layer
        #: non-GOOD sectors per RS03 ECC block (offset s % L), kept up to date
        self.cnt = np.full(L, GF, np.int32) if L and GF * L == self.N else None
        self.st = Stats(total=self.N, roots=layout.roots)
        self._t_last = 0.0
        self._read_started: float | None = None
        self._errors_logged = 0
        self.last_error = ""
        self._rate: list[tuple[float, int]] = []
        self._done_bytes = 0
        self._log: list[str] = []

    # ------------------------------------------------------------- helpers
    def event(self, text: str) -> None:
        line = time.strftime("%H:%M:%S ") + text
        self._log.append(line)
        self.st.events = self._log[-200:]

    def _speed(self, level: int, force: bool = False) -> None:
        level = max(0, min(len(self.speeds) - 1, level))
        if level == self.level and not force:
            return
        self.level = level
        x = self.speeds[level]
        kbps = None if x is None else x * ONE_X.get(self.kind, 4495)
        ok = self.src.set_speed(kbps)
        self.st.speed_label = _("max") if x is None else f"{x}x"
        if not ok:
            self.event(_("drive did not accept speed {speed}").format(speed=self.st.speed_label))

    def _write(self, lba: int, data: bytes) -> None:
        self.fh.seek(lba * SECTOR)
        self.fh.write(data)

    def worst(self) -> int | None:
        return None if self.cnt is None else int(self.cnt.max())

    def _recount(self) -> None:
        if self.cnt is not None:
            bad = np.flatnonzero((self.map != GOOD) & (self.map != CRC))
            self.cnt[:] = np.bincount(bad % self.lay.layer, minlength=self.lay.layer)

    def _tick(self, force: bool = False) -> None:
        now = time.time()
        if now - self._t_saved > self.save_every_s and getattr(self, "fh", None) is not None:
            self._save_map()
        if not force and now - self._t_last < 0.2:
            return
        self._t_last = now
        self._rate.append((now, self._done_bytes))
        self._rate = [x for x in self._rate if now - x[0] <= 5.0]
        if len(self._rate) > 1:
            (t0, b0), (t1, b1) = self._rate[0], self._rate[-1]
            self.st.mbps = (b1 - b0) / max(1e-6, t1 - t0) / 1e6
        c = np.bincount(self.map[:self.N], minlength=6)
        self.st.counts = {STATE_NAMES[i]: int(c[i]) for i in range(6)}
        if self.cnt is not None:
            # shown to the user: only sectors known to be lost (not those still unread)
            lost = np.flatnonzero((self.map == MISSING) | (self.map == SKIPPED))
            L = self.lay.layer
            w = int(np.bincount(lost % L, minlength=L).max()) if lost.size else 0
            self.st.worst_block = w
            if self.lay.roots is not None:
                # a verdict counts every sector not read yet as lost (cnt = not GOOD)
                self.st.repairable = int(self.cnt.max()) <= self.lay.roots
                r = self.lay.roots
                self.st.need_sectors = int(np.clip(self.cnt - r, 0, None).sum())
                self.st.need_total = int(self.lay.layer * (GF - r))
        if self.st.stage == "pass1" and self.st.mbps > 0:
            left = int(c[UNREAD]) * SECTOR
            self.st.eta_s = left / (self.st.mbps * 1e6)
        else:
            self.st.eta_s = None
        if self.cb:
            self.cb(self.st)

    def _save_map(self) -> None:
        """Image data first (flush + fsync), then the map: a map never claims a sector
        GOOD whose bytes are not on disk yet. Called every `save_every_s` while reading,
        so a drive that hangs a read for good costs at most that much work."""
        fh = getattr(self, "fh", None)
        if fh is not None and not fh.closed:
            fh.flush()
            os.fsync(fh.fileno())
        np.save(self.map_path, self.map)
        np.save(self.failed_path, self.failed)
        self._t_saved = time.time()

    # ------------------------------------------------------------- layout
    def _sector_from_image(self, s: int) -> bytes | None:
        if not (0 <= s < self.N) or self.map[s] != GOOD:
            return None
        self.fh.seek(s * SECTOR)
        return self.fh.read(SECTOR)

    def _probe_fs(self) -> None:
        """Plain read: where the file system's data ends — ISO 9660 (volume space size
        in the PVD, sector 16) and UDF (anchor at 256 → main volume descriptor sequence →
        partition descriptor: start + length). Reading stops there and the image is
        trimmed to it, so the image has exactly the size the file system expects and
        opens like the disc (Windows mount, 7-Zip). If neither is found, the drive's
        READ CAPACITY stays the end."""
        self._fs_probed = True
        d = self.dblock

        def get(sec: int) -> bytes | None:
            if not (0 <= sec < self.N):
                return None
            if self.map[sec] != GOOD:
                a = sec - sec % d
                self._try(a, min(d, self.N - a))
                if self.map[sec] != GOOD:
                    return None
            return self._sector_from_image(sec)

        ends = []
        pvd = get(16)
        if pvd and pvd[1:6] == b"CD001":
            vss = struct.unpack("<I", pvd[80:84])[0]
            if vss > 17:
                ends.append(("ISO 9660", vss))
        avdp = get(256)
        if avdp and struct.unpack("<H", avdp[0:2])[0] == 2:
            vds_len, vds_loc = struct.unpack("<II", avdp[16:24])
            for i in range(min(64, max(1, vds_len // SECTOR))):
                b = get(vds_loc + i)
                if not b:
                    continue
                tag = struct.unpack("<H", b[0:2])[0]
                if tag == 5:                          # partition descriptor
                    start, length = struct.unpack("<II", b[188:196])
                    if length:
                        ends.append(("UDF", start + length))
                if tag == 8:                          # terminating descriptor
                    break
        if not ends:
            self.event(_("no ISO 9660 / UDF volume found — reading to the drive's capacity"))
            return
        name, end = max(ends, key=lambda x: x[1])
        found = " + ".join(f"{k} {num(v, ',')}" for k, v in ends)
        self.fs_info = {"end": end, "found": found, "capacity": self.N}
        if end >= self.N:
            self.event(_("file system ({found} sectors) fills the disc to its capacity").format(
                found=found))
            return
        self.event(_("data area ends at sector {end:,} ({found}); the drive reports "
                     "{capacity:,} — reading stops at the data end, the image is trimmed to "
                     "{nbytes:,} bytes").format(end=end, found=found, capacity=self.N,
                                               nbytes=end * SECTOR))
        self.N = end
        self.st.total = end

    def _probe_layout(self) -> None:
        """Reads the two places that hold the RS03 parameters as soon as the ISO size is
        known (PVD): the ECC header right after the ISO, else the first CRC-layer block
        for the roots dvdisaster's rule gives for this ISO size. Without roots neither the
        pass-1 verdict nor the early stop of pass 2 is possible."""
        self._probed = True
        self._learn_layout()
        if self.lay.roots is not None or not self.lay.iso_sectors or not self.lay.layer:
            return
        iso, L, d = self.lay.iso_sectors, self.lay.layer, self.dblock
        ndata = max(-(-(iso + 2) // L), 84) + 1
        r_rule = GF - ndata
        for where, lba in ((N_("ECC header"), iso), (N_("CRC layer"), (254 - r_rule) * L)):
            a = lba - lba % d
            if 0 <= a < self.N and self.map[a] == UNREAD:
                n = min(d, self.N - a)
                if not self._try(a, n):
                    self.map[a:a + n] = MISSING
                    self.event(_("{where} at {lba:,} unreadable").format(where=_(where), lba=lba))
            self._learn_layout()
            if self.lay.roots is not None:
                return
        self.lay.roots = r_rule
        self.st.roots = r_rule
        self.event(_("roots {roots} computed from the ISO size ({iso:,} sectors) with "
                     "dvdisaster's rule — header and CRC layer not readable yet").format(
            roots=r_rule, iso=iso))

    def _learn_layout(self) -> None:
        """roots / ISO size from sectors already read (no extra disc access)."""
        if self.lay.roots is not None or self.plain:
            return
        pvd = self._sector_from_image(16)
        if pvd and pvd[1:6] == b"CD001":
            self.lay.iso_sectors = struct.unpack("<I", pvd[80:84])[0]
            self.lay.label = pvd[40:72].decode("ascii", "replace").strip()
        iso = self.lay.iso_sectors
        hdr = self._sector_from_image(iso) if iso else None
        if hdr and hdr[:12] == b"*dvdisaster*" and hdr[12:16] == b"RS03":
            r = struct.unpack("<i", hdr[80:84])[0]
            L = struct.unpack("<q", hdr[120:128])[0]
            if L == self.lay.layer:
                self.lay.roots = r
                self.event(_("RS03 header read: roots {roots}, layer {layer:,}, ISO {iso:,} sectors")
                           .format(roots=r, layer=L, iso=iso))
        L = self.lay.layer
        if self.lay.roots is None and L:
            for r in range(8, 171):                 # CRC layer = layer 254 − r
                base = (254 - r) * L
                good = np.flatnonzero(self.map[base:base + min(L, 4096)] == GOOD)
                if good.size == 0:
                    continue
                b = self._sector_from_image(base + int(good[0]))
                if b[1024:1040] == b"*dvdisaster*RS03"                         and struct.unpack("<i", b[1104:1108])[0] == r                         and struct.unpack("<q", b[1112:1120])[0] == L:
                    self.lay.roots = r
                    self.lay.iso_sectors = self.lay.iso_sectors or                         struct.unpack("<q", b[1088:1096])[0]
                    self.event(_("RS03 parameters from the CRC layer: roots {roots}, "
                                 "layer {layer:,}").format(roots=r, layer=L))
                    break
        if self.lay.roots is None:
            self.event(_("RS03 parameters not found in the sectors read — every missing "
                         "sector will be retried"))
        self.st.roots = self.lay.roots

    # ------------------------------------------------------------- passes
    def _try(self, lba: int, n: int) -> bool:
        """One read; a transient refusal (timeout, busy, not ready) is not a bad sector:
        wait until the drive is ready again and repeat the read once."""
        self.st.pos, self.st.block = lba, n
        for attempt in (1, 2):
            self._read_started = time.time()
            try:
                data = self.src.read(lba, n)
                break
            except ReadError as e:
                self.last_error = e.detail
                if e.kind != "transient" or attempt == 2:
                    if self._errors_logged < 25:
                        self._errors_logged += 1
                        self.event(_("  drive: {detail} ({kind})").format(
                            detail=e.detail[:110], kind=_(_KIND_TEXT.get(e.kind, e.kind))))
                    self.failed[lba:lba + n] = True
                    return False
                if "sense 04/" in e.detail:       # HARDWARE ERROR: give the drive a rest
                    self._hw_errors = getattr(self, "_hw_errors", 0) + 1
                    time.sleep(min(10.0, 2.0 * self._hw_errors))
                wr = getattr(self.src, "wait_ready", None)
                waited = wr() if wr else 0.0
                self.event(_("  drive busy at {lba:,} ({detail}) — waited {waited:.1f} s "
                             "until ready, reading again").format(
                    lba=lba, detail=e.detail[:70], waited=waited))
            finally:
                self._read_started = None
        if len(data) < n * SECTOR:
            self.failed[lba:lba + n] = True
            return False
        self._store(lba, n, data)
        return True

    def _store(self, lba: int, n: int, data: bytes) -> None:
        self._write(lba, data)
        self.failed[lba:lba + n] = False
        if self.cnt is not None:
            was = self.map[lba:lba + n] != GOOD
            if was.any():
                L = self.lay.layer
                offs = (np.arange(lba, lba + n)[was]) % L
                np.subtract.at(self.cnt, offs, 1)
        self.map[lba:lba + n] = GOOD
        self._done_bytes += n * SECTOR

    def _read_once(self, lba: int, n: int) -> tuple[str, str]:
        """One READ, no repeat. Returns ("ok"|"bad"|"refused", detail).

        "bad": the drive tried and reported the sectors unreadable — sense key 03/05,
        or a HARDWARE ERROR that took real drive time (e.g. 04/44/1E after ~2 s).
        "refused": the command was turned away without a read — not ready, unit
        attention, a servo/focus failure (04/09/xx) or a timed-out command. That says
        nothing about these sectors, so they stay unread."""
        self.st.pos, self.st.block = lba, n
        t0 = self._read_started = time.time()
        try:
            data = self.src.read(lba, n)
        except ReadError as e:
            dt = time.time() - t0
            self.last_error = e.detail
            if self._errors_logged < 25:
                self._errors_logged += 1
                self.event(_("  drive: {detail} ({kind}, {dt:.1f} s)").format(
                    detail=e.detail[:110], kind=_(_KIND_TEXT.get(e.kind, e.kind)), dt=dt))
            low = e.detail.lower()
            if e.kind == "medium" or ("sense 04/" in low and "sense 04/09/" not in low
                                      and dt >= 0.2):
                self.failed[lba:lba + n] = True
                return "bad", e.detail
            return "refused", e.detail
        finally:
            self._read_started = None
        if len(data) < n * SECTOR:
            self.failed[lba:lba + n] = True
            return "bad", "short read"
        self._store(lba, n, data)
        return "ok", ""

    def pass1(self) -> None:
        """Fast sweep that maps the whole disc first. On an error: mark the block, jump
        ahead by `skip` and come back later (pass 2). `skip` doubles on every error and
        shrinks by 15 % on every good read, so it only grows where more than ≈19 % of
        the reads fail (0.85^(1−p) · 2^p > 1). There the sweep crosses the damage in
        jumps of up to `max_skip` instead of paying ≈2 s of drive time per bad block;
        in lightly scratched areas it stays at one drive block and loses little.
        Skipped sectors are not lost: pass 2 reads them, and stops as soon as every
        ECC block is within roots."""
        self.st.phase, self.st.stage = _("pass 1 · sweep"), "pass1"
        self.event(_("pass 1: sweep at full speed, skipping damaged zones"))
        self._speed(0, force=True)
        pos, block, skip, good_run = 0, self.dblock * 2, self.dblock, 0
        while pos < self.N and not self.stop.is_set():
            if self.map[pos] != UNREAD:
                rest = np.flatnonzero(self.map[pos:] == UNREAD)
                if rest.size == 0:
                    break
                pos += int(rest[0])
            n = min(block, self.N - pos)
            stop_at = np.nonzero(self.map[pos:pos + n] != UNREAD)[0]
            if stop_at.size:
                n = int(stop_at[0])
            self.st.pos, self.st.block = pos, n
            t_read = time.time()
            ok = self._try(pos, n)          # the command limit is long; no seek allowance
            if ok and pos + n > 16 and not self._probed:
                self._probe_layout()        # roots early: the sweep may jump over them
            if ok:
                pos += n
                good_run += n
                block = min(self.max_block, block * 2)
                skip = max(self.dblock, int(skip * 0.85))
                if self.level > 0 and good_run >= 8192:      # 16 MB healthy → faster
                    self._speed(self.level - 1)
                    self.event(_("healthy area — speed up to {speed}").format(
                        speed=self.st.speed_label))
                    good_run = 0
            else:
                # fast pass: never slow down here — mark, jump ahead, come back later
                self._fail_times.append(time.time() - t_read)
                self.st.errors += 1
                self.map[pos:pos + n] = MISSING
                good_run = 0
                s_end = min(self.N, pos + n + skip)
                self.map[pos + n:s_end][self.map[pos + n:s_end] == UNREAD] = SKIPPED
                self.event(_("read error at {pos:,} ({secs:.1f} s) — skip {n:,} sectors, "
                             "come back later").format(pos=pos, secs=self._fail_times[-1],
                                                       n=s_end - pos - n))
                pos = s_end
                block = self.dblock
                skip = min(self.max_skip, skip * 2)
            self._tick()
        self._report_after_pass1()

    def _report_after_pass1(self) -> None:
        """Tells early whether the disc is repairable now and what the rest may cost."""
        c = np.bincount(self.map[:self.N], minlength=6)
        lost = int(self.N - c[GOOD] - c[CRC])
        ft = self._fail_times
        avg = sum(ft) / len(ft) if ft else 0.0
        self.event(_("pass 1 finished: good {good:,} · missing {missing:,} · skipped {skipped:,} "
                     "· read errors {errors:,} (avg {avg:.1f} s each)").format(
            good=int(c[GOOD]), missing=int(c[MISSING]), skipped=int(c[SKIPPED]),
            errors=len(ft), avg=avg))
        self._learn_layout()
        L, r = self.lay.layer, self.lay.roots
        if self.plain:
            self.event(_("plain read (no dvdisaster data): {lost:,} sectors not read yet "
                         "or unreadable ({pct:.3f}%)").format(lost=lost,
                                                             pct=100 * lost / max(1, self.N)))
            return
        if not L or r is None:
            self.event(_("repairability unknown — RS03 parameters not found yet"))
            return
        unread = int(c[UNREAD])
        if unread:
            self.event(_("pass 1 stopped early: {unread:,} sectors never read count as lost")
                       .format(unread=unread))
        # every sector that is not GOOD/CRC is an erasure for dvdisaster
        lost_idx = np.flatnonzero((self.map != GOOD) & (self.map != CRC))
        per = np.bincount(lost_idx % L, minlength=L) if lost_idx.size else np.zeros(L, int)
        over = int((per > r).sum())
        excess = int(np.clip(per - r, 0, None).sum())
        if over == 0:
            self.event(_("repairable NOW: worst ECC block {worst}/{roots} — "
                         "dvdisaster can rebuild every lost sector").format(
                worst=int(per.max()), roots=r))
            return
        blocks_needed = max(1, excess // max(1, self.dblock) + 1)
        est = blocks_needed * max(avg, 3.0)
        self.event(_("NOT repairable yet: {over:,} of {total:,} ECC blocks over the limit "
                     "(worst {worst}/{roots}); at least {excess:,} lost sectors must be "
                     "read back ≈ {blocks:,} drive blocks — if they fail like pass 1, "
                     "≈ {mins:.0f} min more; lost {lost:,} sectors in all").format(
            over=over, total=L, worst=int(per.max()), roots=r, excess=excess,
            blocks=blocks_needed, mins=est / 60, lost=lost))

    def _need(self) -> np.ndarray | None:
        """ECC block offsets that still exceed `roots` (None: roots unknown)."""
        if self.cnt is None or self.lay.roots is None:
            return None
        return np.flatnonzero(self.cnt > self.lay.roots)

    def _done_enough(self) -> bool:
        need = self._need()
        return self.stop_when_repairable and need is not None and need.size == 0

    def pass_leap(self) -> None:
        """Latency-triggered exponential leap (one sweep over the whole disc).

        Reads one drive block (BD 32 sectors = one ECC cluster) at a time, aligned.
        * good and fast (< `slow_s`): kept; after `clean_needed` fast blocks in a row the
          leap length falls back to `leap0`.
        * good but slow (≥ `slow_s`): kept — the drive re-read it internally, so this is
          the edge of a scratch: leap ahead by the current length, then double it.
        * unreadable: marked, leap ahead, double — never repeated here.
        The first read after a leap carries the seek and is never judged as slow.
        Leapt-over sectors are SKIPPED (not tried): the fill pass reads them later.
        A drive that turns away `refuse_limit` commands in a row without reading
        (cannot focus, not ready) stops the pass; nothing is marked bad for that."""
        first = self.leap0 == self._leap0_first
        self.st.phase = _("pass 1 · leap") if first else _("refine · leap")
        self.st.stage = "pass1" if first else "refine"
        d = self.dblock
        self.event(_("pass 1: leap sweep · block {block} · slow ≥ {slow_ms:.0f} ms · "
                     "leap {leap0:,} → {leap_max:,} sectors").format(
            block=d, slow_ms=self.slow_s * 1000, leap0=self.leap0, leap_max=self.leap_max))
        self._speed(0, force=True)
        pos, jump, streak, refused = 0, self.leap0, 0, 0
        after_leap = True                       # the very first read includes the spin-up
        n_good = n_slow = n_bad = n_leaps = 0

        def leap(at: int) -> int:
            nonlocal jump, streak, after_leap, n_leaps
            end = min(self.N, at + jump)
            end -= end % d if end < self.N else 0
            seg = self.map[at:end]
            seg[seg == UNREAD] = SKIPPED
            n_leaps += 1
            jump, streak, after_leap = min(self.leap_max, jump * 2), 0, True
            return max(end, at)

        while pos < self.N and not self.stop.is_set():
            if self.map[pos] != UNREAD:
                rest = np.flatnonzero(self.map[pos:self.N] == UNREAD)
                if rest.size == 0:
                    break
                pos += int(rest[0])
            n = min(d - pos % d, self.N - pos)
            stop_at = np.flatnonzero(self.map[pos:pos + n] != UNREAD)
            if stop_at.size:
                n = int(stop_at[0])
            t0 = time.time()
            res, detail = self._read_once(pos, n)
            dt = time.time() - t0
            if res == "refused":
                refused += 1
                if refused >= self.refuse_limit:
                    self.drive_refused = detail
                    self.event(_("the drive turned away {n} reads in a row without reading "
                                 "({detail}) — stopped; nothing marked bad").format(
                        n=refused, detail=detail[:80]))
                    self.stop.set()
                    break
                wr = getattr(self.src, "wait_ready", None)
                if wr:
                    wr(30.0)
                continue                            # same block again
            refused = 0
            if res == "ok":
                if not self._probed and pos + n > 16:
                    self._probe_layout()            # roots early: leaps may pass them
                if self.plain and self.trim_to_data and not self._fs_probed and pos + n > 16:
                    self._probe_fs()                # data area end: stop and trim there
                kind = "seek" if after_leap else ("slow" if dt >= self.slow_s else "good")
                self.latencies.append((pos, dt, kind))
                pos += n
                after_leap = False
                if kind == "slow":
                    n_slow += 1
                    pos = leap(pos)
                elif kind == "good":
                    n_good += 1
                    streak += 1
                    if streak >= self.clean_needed:
                        jump = self.leap0
                else:
                    n_good += 1
            else:
                self.latencies.append((pos, dt, "bad"))
                self._fail_times.append(dt)
                self.st.errors += 1
                n_bad += 1
                self.map[pos:pos + n] = MISSING
                pos = leap(pos + n)
            self._tick()
            if (n_good + n_slow) % 64 == 0 and self._done_enough():
                self.event(_("repairable at sector {pos:,} — every ECC block is within roots "
                             "{roots} even counting the unread rest as lost; "
                             "the sweep stops here").format(pos=pos, roots=self.lay.roots))
                break
        lat = np.array([x[1] for x in self.latencies]) if self.latencies else np.zeros(1)
        self.event(_("leap sweep: {good:,} good blocks, {slow:,} slow (internal re-reads), "
                     "{bad:,} unreadable, {leaps:,} leaps · read time median {median:.0f} ms, "
                     "95 % {p95:.0f} ms, max {top:.0f} ms").format(
            good=n_good, slow=n_slow, bad=n_bad, leaps=n_leaps, median=np.median(lat) * 1000,
            p95=np.percentile(lat, 95) * 1000, top=lat.max() * 1000))
        if self.drive_refused is None:
            self._report_after_pass1()

    def fill_order(self) -> list[int]:
        """Layers for the fill pass: the CRC layer first (with the ECC header unreadable
        dvdisaster needs it to recognize RS03 at all), then by the leap sweep's verdict
        per layer — clean, untested, slow, unreadable."""
        L = self.lay.layer
        score = np.full(GF, 1.0)                 # untested layers sit in the middle
        seen = np.zeros(GF)
        bad = np.zeros(GF)
        for lba, _dt, kind in self.latencies:
            li = lba // L
            if li < GF:
                seen[li] += 1
                bad[li] += {"bad": 3.0, "slow": 1.0}.get(kind, 0.0)
        m = seen > 0
        score[m] = bad[m] / seen[m] * 2.0        # 0 = clean … 6 = all unreadable
        order = [int(i) for i in np.argsort(score, kind="stable")]
        if self.lay.roots is not None:
            crc = 254 - self.lay.roots
            order = [crc] + [i for i in order if i != crc]
        return order

    #: leap lengths of the refine sweeps over leapt-over areas (full-disc reading)
    REFINE_LEAPS = (512, 64, 32)

    def pass_fill(self) -> None:
        """stop_when_repairable: reads the leapt-over sectors layer by layer in
        fill_order() until every ECC block is within roots.
        Otherwise (read everything the drive can give): refine sweeps over the leapt-over
        areas with ever shorter leaps (REFINE_LEAPS) — each sweep reads the clean parts
        between the damage and leaps again where the drive slows down or fails."""
        if not self.stop_when_repairable:
            for k, l0 in enumerate(self.REFINE_LEAPS, 1):
                if self.stop.is_set():
                    return
                left = self.map == SKIPPED
                cd_last = (k == len(self.REFINE_LEAPS) and self.kind == "CD"
                           and (self.map == MISSING).any())
                if not left.any() and not cd_last:
                    continue
                self.map[left] = UNREAD
                self.event(_("refine sweep {k}/{n}: {sectors:,} leapt-over sectors · "
                             "leap {leap:,} sectors").format(
                    k=k, n=len(self.REFINE_LEAPS), sectors=int(left.sum()), leap=l0))
                self.leap0, self.leap_max = l0, max(l0, min(self.leap_max, l0 * 32))
                if k == len(self.REFINE_LEAPS) and self.kind == "CD" and self.dblock > 1:
                    # CD has no cluster: the last sweep goes sector by sector, failed
                    # multi-sector blocks included, so one bad sector costs one sector
                    self.dblock = 1
                    self.leap0 = self.leap_max = 0      # every sector is tried once, no leaps
                    again = self.map == MISSING
                    self.map[again] = UNREAD
                    self.event(_("last refine sweep reads CD sectors one by one "
                                 "({n:,} sectors of failed blocks again)").format(
                        n=int(again.sum())))
                self.pass_leap()
                self._save_map()
            return
        if self.plain:
            return
        if self.cnt is None or self.lay.roots is None:
            self.event(_("fill: RS03 parameters unknown — reading the skipped areas in order"))
            self.pass2()
            return
        self.layer_order = self.fill_order()
        self.pass_layers()

    def pass_layers(self) -> None:
        """Whole RS03 layers in the given order (cheapest first, from a survey). Every
        ECC block has exactly one sector in each layer, so each fully read layer lowers
        every block's erasure count by one. Reads are one drive block each (USB adapters
        cap a READ at 64 KB anyway); a failed block is marked and the next one follows —
        no jumps, the losses stay where they are. Stops as soon as dvdisaster can repair
        every block."""
        L, d = self.lay.layer, self.dblock
        self.st.phase, self.st.stage = _("layers · cheapest first"), "layers"
        self.event(_("layer mode: {n} layers in survey order, stop when every ECC block is "
                     "within roots {roots}").format(n=len(self.layer_order), roots=self.lay.roots))
        self._speed(0, force=True)
        for k, li in enumerate(self.layer_order):
            if self.stop.is_set():
                return
            if self._done_enough():
                self.event(_("repairable after {k} layers — no further reading needed").format(k=k))
                return
            a, b = li * L, (li + 1) * L
            t_l, e0, g0 = time.time(), self.st.errors, int((self.map[a:b] == GOOD).sum())
            pos = a
            while pos < b and not self.stop.is_set():
                if self.map[pos] not in (UNREAD, SKIPPED):
                    rest = np.flatnonzero((self.map[pos:b] == UNREAD) | (self.map[pos:b] == SKIPPED))
                    if rest.size == 0:
                        break
                    pos += int(rest[0])
                n = min(d - pos % d, b - pos)            # end on a drive-block boundary
                seg = self.map[pos:pos + n]
                stop_at = np.flatnonzero((seg != UNREAD) & (seg != SKIPPED))
                if stop_at.size:
                    n = int(stop_at[0])
                self.st.pos, self.st.block = pos, n
                t_read = time.time()
                if not self._try(pos, n):
                    self._fail_times.append(time.time() - t_read)
                    self.st.errors += 1
                    self.map[pos:pos + n] = MISSING
                pos += n
                self._tick()
                self._reads_in_fill = getattr(self, "_reads_in_fill", 0) + 1
                if self._reads_in_fill % 64 == 0 and self._done_enough():
                    self.event(_("repairable at sector {pos:,} — every ECC block is within "
                                 "roots {roots}; reading stops, the repair starts").format(
                        pos=pos, roots=self.lay.roots))
                    return
            got = int((self.map[a:b] == GOOD).sum()) - g0
            self.event(_("layer {layer} ({k}/{n}): +{got:,} good, {errors} errors, "
                         "{mins:.1f} min · worst ECC block now {worst}/{roots}").format(
                layer=li, k=k + 1, n=len(self.layer_order), got=got, errors=self.st.errors - e0,
                mins=(time.time() - t_l) / 60,
                worst=int(self.cnt.max()) if self.cnt is not None else "?", roots=self.lay.roots))
            self._save_map()
            self._tick(force=True)
        if self._done_enough():
            self.event(_("repairable — every ECC block is within roots"))
        else:
            self.event(_("all listed layers read — still NOT repairable"))

    def pass2(self) -> None:
        self.st.phase, self.st.stage = _("pass 2 · fill skipped areas"), "pass2"
        idx = np.nonzero(self.map == SKIPPED)[0]
        if idx.size == 0:
            return
        self.event(_("pass 2: {n:,} skipped sectors, moderate speed").format(n=idx.size))
        self._speed(min(2, len(self.speeds) - 1), force=True)
        brk = np.flatnonzero(np.diff(idx) != 1)
        runs = list(zip(np.r_[idx[0], idx[brk + 1]].tolist(), np.r_[idx[brk], idx[-1]].tolist()))
        chunks = [(a, min(self.dblock * 4, e + 1 - a)) for s0, e in runs
                  for a in range(s0, e + 1, self.dblock * 4)]
        good_run = 0
        for a, n in chunks:
            if self.stop.is_set():
                return
            self.st.pos, self.st.block = a, n
            ok = self._try(a, n)
            if ok:
                good_run += n
                if self.level > 1 and good_run >= 2048:     # 4 MB healthy → faster
                    self._speed(self.level - 1)
                    self.event(_("healthy stretch — speed up to {speed}").format(
                        speed=self.st.speed_label))
                    good_run = 0
            else:
                good_run = 0
                if self.level < len(self.speeds) - 1:
                    self._speed(self.level + 1)
                    self.event(_("read error at {lba:,} — slow down to {speed}").format(
                        lba=a, speed=self.st.speed_label))
            if not ok:
                if n > self.dblock:                          # narrow down to drive blocks
                    for b in range(a, a + n, self.dblock):
                        m = min(self.dblock, a + n - b)
                        if not self._try(b, m):
                            self.map[b:b + m] = MISSING
                else:
                    self.map[a:a + n] = MISSING
                self.st.errors += 1
            self._tick()
            if self._done_enough():
                self.event(_("every ECC block is within roots — skipped areas not needed"))
                self.map[self.map == SKIPPED] = MISSING
                return

    def pass3(self) -> None:
        self.st.phase, self.st.stage = _("pass 3 · scrape"), "pass3"
        for attempt in range(1, self.max_retries + 1):
            if self.stop.is_set() or self._done_enough():
                return
            need = self._need()
            miss = np.nonzero(self.map == MISSING)[0]
            if need is not None:
                sel = np.isin(miss % self.lay.layer, need)
                miss = miss[sel]
            if miss.size == 0:
                return
            self._speed(len(self.speeds) - 1, force=True)
            self.event(_("pass 3, attempt {attempt}/{tries}: {n:,} sectors in ECC blocks over "
                         "the limit, slowest speed").format(attempt=attempt, tries=self.max_retries,
                                                           n=miss.size))
            blocks = np.unique(miss // self.dblock)
            for blk in blocks:
                if self.stop.is_set():
                    return
                a = int(blk) * self.dblock
                n = min(self.dblock, self.N - a)
                self.st.pos, self.st.block = a, n
                if not self._try(a, n):
                    for s in range(a, a + n):                # single sectors
                        if self.map[s] == MISSING:
                            self._try(s, 1)
                self._tick()
                if self._done_enough():
                    self.event(_("every ECC block is within roots — reading stopped"))
                    return

    # ------------------------------------------------------------- main
    def waiting(self) -> tuple[int, float] | None:
        """(sector, seconds) when the current drive read has been running for a while."""
        t = self._read_started
        return (self.st.pos, time.time() - t) if t else None

    def _fast(self, on: bool) -> None:
        f = getattr(self.src, "set_fast", None)
        if f:
            try:
                self.event(f(on))
            except Exception as exc:  # noqa: BLE001
                self.event(_("drive mode change failed: {error}").format(error=exc))

    def run(self) -> Stats:
        self._fast(True)                             # pass 1: no drive retries, skip at once
        resume = self.out.exists() and self.out.stat().st_size == self.N * SECTOR \
            and self.map_path.exists()
        if resume:
            m = np.load(self.map_path)
            if m.size == self.N:
                self.map[:] = m
                self.map[(self.map == MISSING) | (self.map == SKIPPED)] = UNREAD
                if self.failed_path.exists():
                    f = np.load(self.failed_path)
                    if f.size == self.N:
                        self.failed[:] = f
                        self.map[f & (self.map == UNREAD)] = MISSING   # tried, failed
                self._recount()
                self.event(_("resuming: {n:,} sectors already read").format(
                    n=int((self.map == GOOD).sum())))
        mode = "r+b" if resume else "w+b"
        with open(self.out, mode) as self.fh:
            if not resume:
                t0 = time.time()
                self.event(_("preparing the image file ({gb:.1f} GB) — Windows may take up to "
                             "a minute before reading starts").format(gb=self.N * SECTOR / 1e9))
                self._tick(force=True)
                self.fh.truncate(self.N * SECTOR)
                self.event(_("image file ready in {s:.0f} s").format(s=time.time() - t0))
            try:
                # index, not `p is not self.pass1`: every attribute access builds a new
                # bound method, so that test was always true and pass 1 ran in slow mode
                if self.layer_order is not None:
                    passes = (self.pass_layers,)
                elif self.strategy == "leap":
                    passes = (self.pass_leap, self.pass_fill)
                else:
                    passes = (self.pass1, self.pass2, self.pass3)
                for i, p in enumerate(passes):
                    if self.stop.is_set():
                        break
                    if i > 0:
                        self._learn_layout()
                        if getattr(self.src, "fast", False) and self.strategy != "leap":
                            self._fast(False)            # later passes: let the drive try
                    if i > 0 and self._done_enough():
                        self.event(_("dvdisaster can already repair every ECC block — "
                                     "no further reading needed"))
                        break
                    p()
                    self._save_map()
                    self._tick(force=True)
            finally:
                if getattr(self.src, "fast", False):
                    self._fast(False)
                self._learn_layout()
                if self.drive_refused is None:          # a refusing drive read nothing:
                    self._mark_missing()                # leave its sectors unread
                if self.N * SECTOR < self.fh.seek(0, 2):
                    self.fh.truncate(self.N * SECTOR)   # plain read: trimmed to the data end
                self._save_map()
        self.st.stage = ("refused" if self.drive_refused else
                         "stopped" if self.stop.is_set() else "done")
        self.st.phase = (_("drive not reading") if self.drive_refused else
                         _("stopped") if self.stop.is_set() else _("read finished"))
        self._tick(force=True)
        return self.st

    def _mark_missing(self) -> None:
        """Every sector that is not GOOD gets dvdisaster's dead sector marker — or,
        with fill="zero", stays zero-filled (the image file is created all zeros)."""
        m = self.map[:self.N]
        m[(m == UNREAD) | (m == SKIPPED)] = MISSING
        bad = np.nonzero(m == MISSING)[0]
        if bad.size and self.fill == "zero":
            self.event(_("{n:,} unreadable sectors left zero-filled").format(n=bad.size))
            return
        if bad.size:
            self.event(_("writing dead sector markers for {n:,} sectors").format(n=bad.size))
        if bad.size == 0:
            return
        brk = np.flatnonzero(np.diff(bad) != 1)
        for a, e in zip(np.r_[bad[0], bad[brk + 1]].tolist(), np.r_[bad[brk], bad[-1]].tolist()):
            for c in range(a, e + 1, 4096):                 # ≤ 8 MB per write
                self._write(c, b"".join(dead_sector(x) for x in range(c, min(e + 1, c + 4096))))


# ---------------------------------------------------------------- dvdisaster steps
def dvd_test(image: str | Path, cb: Callable[[str], None] | None = None) -> dict:
    """dvdisaster -t; returns CRC-error sectors, missing count and the verdict."""
    out = _run_dvdisaster(["-i", str(image), "-t"], cb)
    import re
    crc, miss = [], []
    for l in out:
        m = re.search(r"CRC error, sector:\s*(\d+)", l)
        if m:
            crc.append(int(m.group(1)))
        m = re.search(r"missing sectors?\s*:\s*(\d+)(?:\s*-\s*(\d+))?", l)
        if m:
            a = int(m.group(1))
            miss.append((a, int(m.group(2) or a)))
    good = any("Good image" in l or "good image" in l for l in out)
    return {"crc_sectors": crc, "missing_ranges": miss, "good": good, "lines": out}


def cpu_threads() -> int:
    """Logical processors of this PC (what the repair can use at most)."""
    return max(1, os.cpu_count() or 1)


def dvd_fix(image: str | Path, cb: Callable[[str], None] | None = None,
            threads: int | None = None) -> dict:
    """dvdisaster -f; also returns the CRC-error sectors it reports (rs03-fix.c).

    `threads`: -x for the bdpack build of dvdisaster, which repairs RS03 on that many
    threads (default: every logical processor; dvdisaster accepts up to 1024). An
    unmodified dvdisaster ignores -x for repairs."""
    import re
    threads = max(1, min(1024, threads or cpu_threads()))
    out = _run_dvdisaster(["-i", str(image), "-f", "-x", str(threads)], cb)
    rep = next((l for l in out if l.startswith("Repaired sectors:")), "")
    # an image with nothing to repair is also a success ("All sectors are already present")
    ok = any("All sectors are repaired" in l or "All sectors are already present" in l
             for l in out)
    crc = [int(m.group(1)) for l in out for m in [re.search(r"CRC error in sector\s*(\d+)", l)] if m]
    return {"ok": ok, "repaired_line": rep, "crc_sectors": crc, "lines": out}


def _run_dvdisaster(args: list[str], cb) -> list[str]:
    import subprocess

    from .tools import resolve
    p = subprocess.Popen([resolve("dvdisaster")] + args, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                         errors="replace", creationflags=getattr(subprocess,
                                                                 "CREATE_NO_WINDOW", 0))
    lines, buf, last = [], "", 0.0
    while True:
        ch = p.stdout.read(1)
        if not ch:
            break
        if ch in "\r\n":
            s = buf.strip()
            buf = ""
            if s:
                for part in s.split("*"):
                    part = part.strip(" -")
                    if part:
                        lines.append(part)
                if cb and time.time() - last > 0.3:
                    cb(s)
                    last = time.time()
        else:
            buf += ch
    p.wait()
    return lines


def apply_test_result(rd_map: np.ndarray, crc_sectors: list[int]) -> None:
    for s in crc_sectors:
        if 0 <= s < rd_map.size:
            rd_map[s] = CRC


def mark_repaired(rd_map: np.ndarray) -> None:
    """Missing sectors were regenerated; CRC-error sectors stay yellow (also corrected)."""
    rd_map[rd_map == MISSING] = REPAIRED


@dataclass
class Device:
    path: str                 # \\.\CdRomN or usb:<WinUSB path> — used for every command
    name: str                 # "CdRom0" / "USB VID_13FD&PID_0840"
    letter: str | None        # "K:" when Windows assigned one (information only)
    model: str = ""
    ready: bool = False
    state: str = ""           # "ready" / "no disc" / "not ready" / error text
    profile: str = ""
    capacity: int = 0
    transport: str = "Windows"          # "Windows" (SPTI) | "direct USB" (WinUSB)
    usb_instance: str = ""              # USB\VID_…&PID_…\… when the drive is on USB

    def describe(self) -> str:
        from .mmc import reason_text
        if self.transport == "direct USB":
            where = _("{name} · direct USB").format(name=self.name)
        else:
            where = self.name + (f" ({self.letter})" if self.letter else _(" (no drive letter)"))
        disc = (_("{profile} · {n:,} sectors").format(profile=self.profile, n=self.capacity)
                if self.ready else reason_text(self.state))
        return f"{where} · {self.model} · {disc}"


def _letters_by_device() -> dict[str, str]:
    r"""\Device\CdRomN → drive letter, for the drives that have one."""
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = ctypes.create_unicode_buffer(1024)
    out = {}
    mask = k32.GetLogicalDrives()
    for i in range(26):
        if mask & (1 << i):
            letter = f"{chr(65 + i)}:"
            if k32.QueryDosDeviceW(letter, buf, 1024):
                out[buf.value.split("\\")[-1].lower()] = letter
    return out


def probe_device(path: str, letter: str | None = None, name: str = "",
                 transport: str = "Windows") -> Device:
    """Queries one optical device with SCSI commands only — no file system, no mount."""
    from .mmc import MmcError
    name = name or path.split("\\")[-1]
    dev = Device(path, name, letter, transport=transport)
    try:
        d = open_drive(path)
    except MmcError as exc:
        dev.state = str(exc)
        return dev
    try:
        raw = d.inquiry()
        dev.model = " ".join(" ".join((raw[:8], raw[8:24])).split())
        dev.ready, dev.state = d.test_unit_ready()
        if dev.ready:
            try:
                dev.profile = d.profile()[1]
            except MmcError:
                dev.profile = _("unknown medium")
            try:
                dev.capacity = d.read_capacity()[0]
            except MmcError as exc:
                dev.state = _("capacity unreadable ({error})").format(error=exc)
    except MmcError as exc:
        dev.state = str(exc)
    finally:
        d.close()
    return dev


def optical_devices(max_index: int = 32) -> list[Device]:
    r"""Every optical drive as \\.\CdRomN — also drives without a letter and drives
    whose disc Windows could not mount (raw SCSI access only)."""
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    letters = _letters_by_device()
    out = []
    for n in range(max_index):
        path = rf"\\.\CdRom{n}"
        k32.CreateFileW.restype = ctypes.c_void_p
        h = k32.CreateFileW(path, 0, 3, None, 3, 0, None)   # no access: existence only
        if not h or h == ctypes.c_void_p(-1).value:
            continue
        k32.CloseHandle(ctypes.c_void_p(h))
        dev = probe_device(path, letters.get(f"cdrom{n}"))
        try:
            from .winusb import usb_parent_of_cdrom
            up = usb_parent_of_cdrom(n)
            if up:
                dev.usb_instance = up["instance"]
        except Exception:  # noqa: BLE001
            pass
        out.append(dev)
    # USB optical drives handed to WinUSB (direct access): Windows no longer lists them
    try:
        from .mmc import MmcError
        from .winusb import UsbBotDrive, winusb_devices
        for u in winusb_devices():
            try:
                d = UsbBotDrive(u["path"], u["instance"])
                kind = d.send(bytes([0x12, 0, 0, 0, 36, 0]), 36)[0] & 0x1F
                d.close()
            except MmcError:
                continue
            if kind != 0x05:                         # not a CD/DVD/BD drive
                continue
            parts = u["instance"].split("\\")
            vp = parts[1] if len(parts) > 1 else ""
            dev = probe_device("usb:" + u["path"], None, f"USB {vp}", "direct USB")
            dev.usb_instance = u["instance"]
            out.append(dev)
    except Exception:  # noqa: BLE001
        pass
    return out


def fmt_eta(s: float | None) -> str:
    if s is None or not math.isfinite(s):
        return _("measuring")
    s = int(s)
    return (_("{h}h {m:02d}min").format(h=s // 3600, m=s % 3600 // 60) if s >= 3600
            else _("{m}min {s:02d}s").format(m=s // 60, s=s % 60))
