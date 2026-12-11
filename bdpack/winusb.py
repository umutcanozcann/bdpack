"""bdpack — direct USB access to any USB CD/DVD/BD drive (WinUSB + Bulk-Only Transport).

Every USB optical drive is a USB Mass Storage device that carries SCSI/MMC
commands over Bulk-Only Transport (USB MSC BOT 1.0): a 31-byte Command Block
Wrapper on the bulk OUT pipe, the data phase, a 13-byte Command Status Wrapper
on the bulk IN pipe. When the drive's USB function is bound to Windows' own,
Microsoft-signed WinUSB driver (bdpack.usbswitch), Windows' storage stack
(USBSTOR, cdrom.sys, file systems, AutoPlay) is completely out of the way:

  * no 64 KB transfer limit of USBSTOR — reads of hundreds of sectors;
  * our own timeouts; on a hang the pipes are aborted and the BOT reset
    recovery is sent instead of waiting for the drive;
  * no Windows retries, no media-change polling, no mount attempts.

`UsbBotDrive` is a drop-in replacement of `mmc.Drive` (same command methods);
only the transport differs. Nothing here is specific to one drive model.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import struct
import threading
import uuid

from .mmc import Drive, MmcError, Sense

_setup = ctypes.WinDLL("setupapi", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_cfg = ctypes.WinDLL("cfgmgr32", use_last_error=True)
try:
    _wu = ctypes.WinDLL("winusb", use_last_error=True)
except OSError:                       # very old Windows without winusb.dll
    _wu = None

#: GUID_DEVINTERFACE_USB_DEVICE — registered by the hub driver for every USB device
GUID_USB_DEVICE = uuid.UUID("{A5DCBF10-6530-11D2-901F-00C04FB951ED}")
#: GUID_DEVINTERFACE_CDROM — every CD/DVD/BD drive Windows' cdrom.sys drives
GUID_CDROM = uuid.UUID("{53F56308-B6BF-11D0-94F2-00A0C91EFB8B}")

DIGCF_PRESENT, DIGCF_DEVICEINTERFACE = 0x2, 0x10
SPDRP_SERVICE, SPDRP_FRIENDLYNAME, SPDRP_DEVICEDESC, SPDRP_HARDWAREID = 0x4, 0xC, 0x0, 0x1
GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
FILE_SHARE_RW, OPEN_EXISTING = 3, 3
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID = ctypes.c_void_p(-1).value


class GUID(ctypes.Structure):
    _fields_ = [("d1", wt.DWORD), ("d2", wt.WORD), ("d3", wt.WORD), ("d4", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, u: uuid.UUID) -> "GUID":
        g = cls()
        g.d1, g.d2, g.d3 = u.fields[0], u.fields[1], u.fields[2]
        g.d4[:] = list(u.bytes[8:])
        return g


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("ClassGuid", GUID), ("DevInst", wt.DWORD),
                ("Reserved", ctypes.c_void_p)]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("InterfaceClassGuid", GUID), ("Flags", wt.DWORD),
                ("Reserved", ctypes.c_void_p)]


_setup.SetupDiGetClassDevsW.restype = ctypes.c_void_p
_setup.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wt.LPCWSTR, wt.HWND, wt.DWORD]
_setup.SetupDiEnumDeviceInterfaces.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                               ctypes.POINTER(GUID), wt.DWORD,
                                               ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
_setup.SetupDiGetDeviceInterfaceDetailW.argtypes = [
    ctypes.c_void_p, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p, wt.DWORD,
    ctypes.POINTER(wt.DWORD), ctypes.POINTER(SP_DEVINFO_DATA)]
_setup.SetupDiGetDeviceRegistryPropertyW.argtypes = [
    ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wt.DWORD, ctypes.POINTER(wt.DWORD),
    ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
_setup.SetupDiGetDeviceInstanceIdW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
                                               wt.LPWSTR, wt.DWORD, ctypes.POINTER(wt.DWORD)]
_setup.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
_k32.CreateFileW.restype = ctypes.c_void_p
_k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD,
                             wt.DWORD, ctypes.c_void_p]
_k32.CloseHandle.argtypes = [ctypes.c_void_p]
_k32.DeviceIoControl.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD,
                                 ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD),
                                 ctypes.c_void_p]
_cfg.CM_Get_Parent.argtypes = [ctypes.POINTER(wt.DWORD), wt.DWORD, wt.ULONG]
_cfg.CM_Get_Device_IDW.argtypes = [wt.DWORD, wt.LPWSTR, wt.ULONG, wt.ULONG]


def _prop(hdev, info, prop) -> str:
    buf = ctypes.create_unicode_buffer(1024)
    if _setup.SetupDiGetDeviceRegistryPropertyW(hdev, ctypes.byref(info), prop, None, buf,
                                                ctypes.sizeof(buf), None):
        return buf.value
    return ""


def _instance_id(devinst: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    return buf.value if _cfg.CM_Get_Device_IDW(devinst, buf, 512, 0) == 0 else ""


def _interfaces(guid: uuid.UUID):
    """(device path, devinst, instance id, service, friendly name) of present interfaces."""
    g = GUID.of(guid)
    hdev = _setup.SetupDiGetClassDevsW(ctypes.byref(g), None, None,
                                       DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    if not hdev or hdev == INVALID:
        return
    try:
        i = 0
        while True:
            ifd = SP_DEVICE_INTERFACE_DATA()
            ifd.cbSize = ctypes.sizeof(ifd)
            if not _setup.SetupDiEnumDeviceInterfaces(hdev, None, ctypes.byref(g), i,
                                                      ctypes.byref(ifd)):
                break
            i += 1
            need = wt.DWORD(0)
            _setup.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(ifd), None, 0,
                                                    ctypes.byref(need), None)
            buf = ctypes.create_string_buffer(need.value + 8)
            struct.pack_into("<I", buf, 0, 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6)
            info = SP_DEVINFO_DATA()
            info.cbSize = ctypes.sizeof(info)
            if not _setup.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(ifd), buf,
                                                           need, None, ctypes.byref(info)):
                continue
            path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
            name = _prop(hdev, info, SPDRP_FRIENDLYNAME) or _prop(hdev, info, SPDRP_DEVICEDESC)
            yield (path, info.DevInst, _instance_id(info.DevInst),
                   _prop(hdev, info, SPDRP_SERVICE), name)
    finally:
        _setup.SetupDiDestroyDeviceInfoList(hdev)


def parent_instance(devinst: int) -> tuple[int, str]:
    p = wt.DWORD(0)
    if _cfg.CM_Get_Parent(ctypes.byref(p), devinst, 0) != 0:
        return 0, ""
    return p.value, _instance_id(p.value)


def usb_parent_of_cdrom(cdrom_number: int) -> dict | None:
    """USB function behind \\\\.\\CdRom<N>: {"instance", "service", "name"} or None
    (not a USB drive — SATA/IDE/virtual — or not found)."""
    for path, devinst, inst, service, name in _interfaces(GUID_CDROM):
        h = _k32.CreateFileW(path, 0, FILE_SHARE_RW, None, OPEN_EXISTING, 0, None)
        if not h or h == INVALID:
            continue
        out = ctypes.create_string_buffer(12)
        got = wt.DWORD(0)
        ok = _k32.DeviceIoControl(h, 0x2D1080, None, 0, out, 12, ctypes.byref(got), None)
        _k32.CloseHandle(h)                         # IOCTL_STORAGE_GET_DEVICE_NUMBER
        if not ok or struct.unpack("<I", out.raw[4:8])[0] != cdrom_number:
            continue
        pdev, pinst = parent_instance(devinst)      # USBSTOR\CDROM… → USB\VID_…&PID_…
        while pinst and not pinst.upper().startswith("USB\\"):
            pdev, pinst = parent_instance(pdev)
        if not pinst:
            return None
        svc = ""
        for upath, udev, uinst, uservice, uname in _interfaces(GUID_USB_DEVICE):
            if uinst.upper() == pinst.upper():
                svc = uservice
                break
        return {"instance": pinst, "service": svc, "name": name}
    return None


def winusb_devices() -> list[dict]:
    """USB devices currently bound to WinUSB: {"path", "instance", "name"}."""
    return [{"path": p, "instance": inst, "name": name}
            for p, _d, inst, svc, name in _interfaces(GUID_USB_DEVICE)
            if svc.lower() == "winusb"]


# ---------------------------------------------------------------- WinUSB API
class USB_INTERFACE_DESCRIPTOR(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("bLength", ctypes.c_ubyte), ("bDescriptorType", ctypes.c_ubyte),
                ("bInterfaceNumber", ctypes.c_ubyte), ("bAlternateSetting", ctypes.c_ubyte),
                ("bNumEndpoints", ctypes.c_ubyte), ("bInterfaceClass", ctypes.c_ubyte),
                ("bInterfaceSubClass", ctypes.c_ubyte), ("bInterfaceProtocol", ctypes.c_ubyte),
                ("iInterface", ctypes.c_ubyte)]


class WINUSB_PIPE_INFORMATION(ctypes.Structure):
    _fields_ = [("PipeType", ctypes.c_int), ("PipeId", ctypes.c_ubyte),
                ("MaximumPacketSize", ctypes.c_ushort), ("Interval", ctypes.c_ubyte)]


class WINUSB_SETUP_PACKET(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("RequestType", ctypes.c_ubyte), ("Request", ctypes.c_ubyte),
                ("Value", ctypes.c_ushort), ("Index", ctypes.c_ushort),
                ("Length", ctypes.c_ushort)]


if _wu is not None:
    _wu.WinUsb_Initialize.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    _wu.WinUsb_Free.argtypes = [ctypes.c_void_p]
    _wu.WinUsb_QueryInterfaceSettings.argtypes = [ctypes.c_void_p, ctypes.c_ubyte,
                                                  ctypes.POINTER(USB_INTERFACE_DESCRIPTOR)]
    _wu.WinUsb_QueryPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_ubyte,
                                     ctypes.POINTER(WINUSB_PIPE_INFORMATION)]
    _wu.WinUsb_SetPipePolicy.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, wt.ULONG, wt.ULONG,
                                         ctypes.c_void_p]
    _wu.WinUsb_GetPipePolicy.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, wt.ULONG,
                                         ctypes.POINTER(wt.ULONG), ctypes.c_void_p]
    _wu.WinUsb_WritePipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p, wt.ULONG,
                                     ctypes.POINTER(wt.ULONG), ctypes.c_void_p]
    _wu.WinUsb_ReadPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p, wt.ULONG,
                                    ctypes.POINTER(wt.ULONG), ctypes.c_void_p]
    _wu.WinUsb_ResetPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
    _wu.WinUsb_AbortPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
    _wu.WinUsb_ControlTransfer.argtypes = [ctypes.c_void_p, WINUSB_SETUP_PACKET, ctypes.c_void_p,
                                           wt.ULONG, ctypes.POINTER(wt.ULONG), ctypes.c_void_p]

PIPE_TRANSFER_TIMEOUT, MAXIMUM_TRANSFER_SIZE, SHORT_PACKET_TERMINATE = 0x03, 0x08, 0x01
ERROR_SEM_TIMEOUT = 121


class UsbBotDrive(Drive):
    """mmc.Drive over WinUSB Bulk-Only Transport (any USB CD/DVD/BD drive bound to WinUSB)."""

    def __init__(self, path: str, instance: str = ""):          # noqa: D107 — no super()
        if _wu is None:
            raise MmcError("winusb.dll is not available on this Windows")
        self.path, self.instance = path, instance
        self.letter = "USB " + (instance.split("\\")[1] if "\\" in instance else path[-12:])
        self.h = _k32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_RW, None,
                                  OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
        if not self.h or self.h == INVALID:
            raise MmcError(f"could not open {path} (error {ctypes.get_last_error()})")
        self.wu = ctypes.c_void_p()
        if not _wu.WinUsb_Initialize(self.h, ctypes.byref(self.wu)):
            err = ctypes.get_last_error()
            _k32.CloseHandle(self.h)
            raise MmcError(f"WinUsb_Initialize failed (error {err}) — is the drive bound to WinUSB?")
        desc = USB_INTERFACE_DESCRIPTOR()
        _wu.WinUsb_QueryInterfaceSettings(self.wu, 0, ctypes.byref(desc))
        if desc.bInterfaceClass != 0x08 or desc.bInterfaceProtocol != 0x50:
            self.close()
            raise MmcError(f"interface class {desc.bInterfaceClass:02x}/"
                           f"{desc.bInterfaceSubClass:02x}/{desc.bInterfaceProtocol:02x} is not "
                           "USB Mass Storage Bulk-Only (08/xx/50)")
        self.iface = desc.bInterfaceNumber
        self.ep_in = self.ep_out = None
        for i in range(desc.bNumEndpoints):
            p = WINUSB_PIPE_INFORMATION()
            if _wu.WinUsb_QueryPipe(self.wu, 0, i, ctypes.byref(p)) and p.PipeType == 2:
                if p.PipeId & 0x80:
                    self.ep_in = p.PipeId
                else:
                    self.ep_out = p.PipeId
        if self.ep_in is None or self.ep_out is None:
            self.close()
            raise MmcError("no bulk IN/OUT endpoints")
        self.tag = 1
        self.lock = threading.Lock()
        mx = wt.ULONG(0)
        ln = wt.ULONG(4)
        _wu.WinUsb_GetPipePolicy(self.wu, self.ep_in, MAXIMUM_TRANSFER_SIZE, ctypes.byref(ln),
                                 ctypes.byref(mx))
        self.max_bytes = mx.value or 65536
        self.resets = 0

    # ------------------------------------------------------------ transport
    def _timeout(self, seconds: float) -> None:
        ms = wt.ULONG(max(1, int(seconds * 1000)))
        for ep in (self.ep_in, self.ep_out):
            _wu.WinUsb_SetPipePolicy(self.wu, ep, PIPE_TRANSFER_TIMEOUT, 4, ctypes.byref(ms))

    def _io(self, ep: int, buf, n: int, write: bool) -> tuple[bool, int, int]:
        got = wt.ULONG(0)
        fn = _wu.WinUsb_WritePipe if write else _wu.WinUsb_ReadPipe
        ok = fn(self.wu, ep, buf, n, ctypes.byref(got), None)
        return bool(ok), got.value, (0 if ok else ctypes.get_last_error())

    def _reset_pipe(self, ep: int) -> None:
        _wu.WinUsb_ResetPipe(self.wu, ep)               # clears a STALL (halt) on the pipe

    def reset_recovery(self) -> None:
        """USB MSC BOT 5.3.4: Bulk-Only Mass Storage Reset + clear both halts.

        Never more often than every 2 s: a drive needs time after a reset, and resets
        sent back to back can lock up its USB controller. After the reset the drive is
        given up to 15 s to answer TEST UNIT READY again.
        """
        import time
        now = time.time()
        if now - getattr(self, "_last_reset", 0.0) < 2.0:
            time.sleep(2.0 - (now - self._last_reset))
        self.resets += 1
        for ep in (self.ep_in, self.ep_out):
            _wu.WinUsb_AbortPipe(self.wu, ep)
        pkt = WINUSB_SETUP_PACKET(0x21, 0xFF, 0, self.iface, 0)
        got = wt.ULONG(0)
        _wu.WinUsb_ControlTransfer(self.wu, pkt, None, 0, ctypes.byref(got), None)
        for ep in (self.ep_in, self.ep_out):
            _wu.WinUsb_ResetPipe(self.wu, ep)
        self._last_reset = time.time()
        t0 = time.time()
        while time.time() - t0 < 15:
            time.sleep(0.5)
            st, _d, _e = self._bot(bytes(6), 0, True, None, 2)    # TEST UNIT READY
            if st in (0, 1):                     # answered (ready or with sense) — back in sync
                if st == 1:
                    self._bot(bytes([0x03, 0, 0, 0, 18, 0]), 18, True, None, 2)
                return

    def _bot(self, cdb: bytes, data_len: int, data_in: bool, data: bytes | None,
             timeout: float) -> tuple[int, bytes, int]:
        """One BOT command: (CSW status, data, win32 error)."""
        tag = self.tag = (self.tag + 1) & 0xFFFFFFFF
        cbw = struct.pack("<IIIBBB16s", 0x43425355, tag, data_len, 0x80 if data_in else 0,
                          0, len(cdb), bytes(cdb).ljust(16, b"\0"))
        self._timeout(timeout)
        ok, _, err = self._io(self.ep_out, cbw, 31, True)
        if not ok:
            return -1, b"", err
        out = b""
        if data_len:
            if data_in:
                buf = ctypes.create_string_buffer(data_len)
                ok, got, err = self._io(self.ep_in, buf, data_len, False)
                if not ok and err != 0:
                    # a stalled data phase still ends with a CSW after clearing the halt
                    self._reset_pipe(self.ep_in)
                    if err == ERROR_SEM_TIMEOUT:
                        return -1, b"", err
                out = buf.raw[:got]
            else:
                buf = ctypes.create_string_buffer(data or b"", data_len)
                ok, _, err = self._io(self.ep_out, buf, data_len, True)
                if not ok:
                    self._reset_pipe(self.ep_out)
                    if err == ERROR_SEM_TIMEOUT:
                        return -1, b"", err
        csw = ctypes.create_string_buffer(13)
        ok, got, err = self._io(self.ep_in, csw, 13, False)
        if not ok and err == ERROR_SEM_TIMEOUT:
            self._timeout(2.0)                       # the drive may still be finishing
            ok, got, err = self._io(self.ep_in, csw, 13, False)
        if not ok:
            self._reset_pipe(self.ep_in)
            ok, got, err = self._io(self.ep_in, csw, 13, False)     # BOT 6.7.2: retry once
            if not ok:
                return -1, b"", err
        sig, rtag, _residue, status = struct.unpack("<IIIB", csw.raw[:13])
        if sig != 0x53425355 or rtag != tag or status == 2:          # phase error / bad CSW
            return 2, b"", 0
        return status, out, 0

    def send(self, cdb: bytes, data_len: int = 0, data_in: bool = True,
             data: bytes | None = None, timeout: int = 120) -> bytes:
        with self.lock:
            status, out, err = self._bot(cdb, data_len, data_in, data, timeout)
            if status == 0:
                return out if data_len and data_in else b""
            if status == -1 or status == 2:
                self.reset_recovery()               # our own recovery — no waiting
                raise MmcError(f"command {cdb[0]:02x} failed: win32={err or 121} status=0 "
                               f"{Sense()} (USB reset)")
            st2, sd, _e = self._bot(bytes([0x03, 0, 0, 0, 18, 0]), 18, True, None, 5)
            sense = Sense(sd[2] & 0x0F, sd[12], sd[13]) if st2 == 0 and len(sd) >= 14 else Sense()
            raise MmcError(f"command {cdb[0]:02x} failed: win32=0 status=2 {sense}")

    def exclusive(self, on: bool, caller: str = "bdpack") -> bool:
        return True                                  # Windows has no access at all

    def max_transfer_bytes(self) -> int | None:
        return self.max_bytes

    def close(self) -> None:
        if getattr(self, "wu", None):
            _wu.WinUsb_Free(self.wu)
            self.wu = None
        if getattr(self, "h", None) and self.h != INVALID:
            _k32.CloseHandle(self.h)
            self.h = None
