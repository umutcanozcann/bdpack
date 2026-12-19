"""bdpack — hand a USB optical drive to WinUSB (direct access) and give it back to Windows.

to_winusb(instance): binds the USB function to Windows' inbox, Microsoft-signed
  WinUSB driver (%WINDIR%\\INF\\winusb.inf, model "WinUSB Device") — the same
  thing as Device Manager → Update driver → Browse → Let me pick → Universal
  Serial Bus devices → WinUSB Device. No own kernel driver, no test signing, no
  certificate is added.
to_windows(instance): removes the device node and rescans; Windows installs its
  normal USB storage driver (USBSTOR) again.

Both need administrator rights: the GUI starts `python -m bdpack.usbswitch …`
elevated (the user confirms the UAC prompt). Works for any USB CD/DVD/BD drive.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import uuid

from .i18n import _
from .winusb import GUID, SP_DEVINFO_DATA, INVALID

_setup = ctypes.WinDLL("setupapi", use_last_error=True)
_newdev = ctypes.WinDLL("newdev", use_last_error=True)

GUID_DEVCLASS_USBDEVICE = uuid.UUID("{88BAE032-5A81-49F0-BC3D-A4FF138216D6}")
DI_ENUMSINGLEINF = 0x00010000
DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00000800
SPDIT_CLASSDRIVER = 1
MAX_PATH = 260
LINE_LEN = 256


class SP_DEVINSTALL_PARAMS_W(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("Flags", wt.DWORD), ("FlagsEx", wt.DWORD),
                ("hwndParent", wt.HWND), ("InstallMsgHandler", ctypes.c_void_p),
                ("InstallMsgHandlerContext", ctypes.c_void_p), ("FileQueue", ctypes.c_void_p),
                ("ClassInstallReserved", ctypes.c_size_t), ("Reserved", wt.DWORD),
                ("DriverPath", wt.WCHAR * MAX_PATH)]


class SP_DRVINFO_DATA_V2_W(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("DriverType", wt.DWORD), ("Reserved", ctypes.c_size_t),
                ("Description", wt.WCHAR * LINE_LEN), ("MfgName", wt.WCHAR * LINE_LEN),
                ("ProviderName", wt.WCHAR * LINE_LEN), ("DriverDate", wt.FILETIME),
                ("DriverVersion", ctypes.c_ulonglong)]


_setup.SetupDiCreateDeviceInfoList.restype = ctypes.c_void_p
_setup.SetupDiCreateDeviceInfoList.argtypes = [ctypes.c_void_p, wt.HWND]
_setup.SetupDiOpenDeviceInfoW.argtypes = [ctypes.c_void_p, wt.LPCWSTR, wt.HWND, wt.DWORD,
                                          ctypes.POINTER(SP_DEVINFO_DATA)]
_setup.SetupDiGetDeviceInstallParamsW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
                                                  ctypes.POINTER(SP_DEVINSTALL_PARAMS_W)]
_setup.SetupDiSetDeviceInstallParamsW.argtypes = _setup.SetupDiGetDeviceInstallParamsW.argtypes
_setup.SetupDiBuildDriverInfoList.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
                                              wt.DWORD]
_setup.SetupDiEnumDriverInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
                                          wt.DWORD, wt.DWORD,
                                          ctypes.POINTER(SP_DRVINFO_DATA_V2_W)]
_setup.SetupDiSetSelectedDriverW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
                                             ctypes.POINTER(SP_DRVINFO_DATA_V2_W)]
_setup.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
_newdev.DiInstallDevice.argtypes = [wt.HWND, ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA),
                                    ctypes.POINTER(SP_DRVINFO_DATA_V2_W), wt.DWORD,
                                    ctypes.POINTER(wt.BOOL)]


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


SPDRP_CLASSGUID = 0x8
_setup.SetupDiGetDeviceRegistryPropertyW.argtypes = [
    ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wt.DWORD, ctypes.POINTER(wt.DWORD),
    ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
_setup.SetupDiSetDeviceRegistryPropertyW.argtypes = [
    ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wt.DWORD, ctypes.c_void_p, wt.DWORD]


def _open(instance: str):
    hdev = _setup.SetupDiCreateDeviceInfoList(None, None)
    if not hdev or hdev == INVALID:
        raise RuntimeError(_("{api} failed ({code})").format(
            api="SetupDiCreateDeviceInfoList", code=ctypes.get_last_error()))
    info = SP_DEVINFO_DATA()
    info.cbSize = ctypes.sizeof(info)
    if not _setup.SetupDiOpenDeviceInfoW(hdev, instance, None, 0, ctypes.byref(info)):
        err = ctypes.get_last_error()
        _setup.SetupDiDestroyDeviceInfoList(hdev)
        raise RuntimeError(_("device {device} not found ({code})").format(
            device=instance, code=err))
    return hdev, info


def _class_guid(hdev, info) -> str:
    buf = ctypes.create_unicode_buffer(64)
    _setup.SetupDiGetDeviceRegistryPropertyW(hdev, ctypes.byref(info), SPDRP_CLASSGUID, None,
                                             buf, ctypes.sizeof(buf), None)
    return buf.value


def _set_class(hdev, info, guid: str) -> bool:
    data = ctypes.create_unicode_buffer(guid)
    return bool(_setup.SetupDiSetDeviceRegistryPropertyW(hdev, ctypes.byref(info), SPDRP_CLASSGUID,
                                                         data, ctypes.sizeof(data)))


def to_winusb(instance: str) -> str:
    r"""Binds `instance` (USB\VID_…&PID_…\…) to the inbox WinUSB driver.

    Like Device Manager's "Let me pick → Universal Serial Bus devices": the device's
    setup class is first set to USBDevice (winusb.inf's class — SetupAPI lists class
    drivers of the device's own class only), then the inbox "WinUsb Device" model of
    %WINDIR%\INF\winusb.inf is selected and installed. On any failure the old class
    is written back, so the device is never left half-changed.
    """
    inf = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "INF", "winusb.inf")
    if not os.path.exists(inf):
        raise RuntimeError(_("{inf} not found — this Windows has no inbox WinUSB").format(
            inf=inf))
    hdev, info = _open(instance)
    old_class = _class_guid(hdev, info)
    usbdevice = "{" + str(GUID_DEVCLASS_USBDEVICE).upper() + "}"
    changed = False
    try:
        if old_class.upper() != usbdevice:
            if not _set_class(hdev, info, usbdevice):
                raise RuntimeError(_("could not set the device class ({code}) — "
                                     "administrator rights are required").format(
                    code=ctypes.get_last_error()))
            changed = True
            _setup.SetupDiDestroyDeviceInfoList(hdev)
            hdev, info = _open(instance)              # re-open: the set now carries USBDevice
        params = SP_DEVINSTALL_PARAMS_W()
        params.cbSize = ctypes.sizeof(params)
        _setup.SetupDiGetDeviceInstallParamsW(hdev, ctypes.byref(info), ctypes.byref(params))
        params.Flags |= DI_ENUMSINGLEINF
        params.FlagsEx |= DI_FLAGSEX_ALLOWEXCLUDEDDRVS
        params.DriverPath = inf
        if not _setup.SetupDiSetDeviceInstallParamsW(hdev, ctypes.byref(info),
                                                     ctypes.byref(params)):
            raise RuntimeError(_("{api} failed ({code})").format(
                api="SetupDiSetDeviceInstallParams", code=ctypes.get_last_error()))
        if not _setup.SetupDiBuildDriverInfoList(hdev, ctypes.byref(info), SPDIT_CLASSDRIVER):
            raise RuntimeError(_("{api} failed ({code})").format(
                api="SetupDiBuildDriverInfoList", code=ctypes.get_last_error()))
        drv = SP_DRVINFO_DATA_V2_W()
        drv.cbSize = ctypes.sizeof(drv)
        found = None
        i = 0
        while _setup.SetupDiEnumDriverInfoW(hdev, ctypes.byref(info), SPDIT_CLASSDRIVER, i,
                                            ctypes.byref(drv)):
            if drv.Description.lower().startswith("winusb"):
                found = SP_DRVINFO_DATA_V2_W.from_buffer_copy(drv)
                break
            i += 1
        if found is None:
            raise RuntimeError(_("the WinUsb Device model was not found in winusb.inf"))
        if not _setup.SetupDiSetSelectedDriverW(hdev, ctypes.byref(info), ctypes.byref(found)):
            raise RuntimeError(_("{api} failed ({code})").format(
                api="SetupDiSetSelectedDriver", code=ctypes.get_last_error()))
        reboot = wt.BOOL(0)
        if not _newdev.DiInstallDevice(None, hdev, ctypes.byref(info), ctypes.byref(found), 0,
                                       ctypes.byref(reboot)):
            raise RuntimeError(_("{api} failed ({code})").format(
                api="DiInstallDevice", code=ctypes.get_last_error()))
        changed = False                               # success: keep the new class
        return _("bound to WinUSB") + (_(" (Windows asks for a restart)") if reboot.value else "")
    finally:
        if changed and old_class:
            _set_class(hdev, info, old_class)        # undo on failure
        _setup.SetupDiDestroyDeviceInfoList(hdev)


def to_windows(instance: str) -> str:
    """Removes the device node and rescans: Windows reinstalls its own USB storage driver."""
    r1 = subprocess.run(["pnputil", "/remove-device", instance], capture_output=True, text=True)
    r2 = subprocess.run(["pnputil", "/scan-devices"], capture_output=True, text=True)
    if r1.returncode != 0:
        raise RuntimeError(_("pnputil /remove-device failed: {output}").format(
            output=(r1.stdout + r1.stderr).strip()))
    return _("given back to Windows ({output})").format(
        output=" ".join((r2.stdout or "").split())[:80])


def run_elevated(action: str, instance: str, wait_s: float = 120.0) -> tuple[bool, str]:
    """Starts `python -m bdpack.usbswitch <action> <instance>` with a UAC prompt and waits.

    The user confirms the Windows prompt; the result is read from a small file.
    """
    import tempfile
    import time
    out = os.path.join(tempfile.gettempdir(), f"bdpack_usbswitch_{os.getpid()}.txt")
    if os.path.exists(out):
        os.remove(out)
    pkg = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    params = f'-m bdpack.usbswitch {action} "{instance}" "{out}"'
    exe = sys.executable.replace("pythonw.exe", "python.exe")
    if getattr(sys, "frozen", False):            # installed build: bdpack.exe --usbswitch …
        params = f'--usbswitch {action} "{instance}" "{out}"'
        exe = sys.executable
        pkg = os.path.dirname(sys.executable)
    SEE_MASK_NOCLOSEPROCESS = 0x40

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wt.HWND),
                    ("lpVerb", wt.LPCWSTR), ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR),
                    ("lpDirectory", wt.LPCWSTR), ("nShow", ctypes.c_int),
                    ("hInstApp", wt.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY), ("dwHotKey", wt.DWORD),
                    ("hIcon", wt.HANDLE), ("hProcess", wt.HANDLE)]
    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(sei)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = exe
    sei.lpParameters = params
    sei.lpDirectory = pkg
    sei.nShow = 0
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
        return False, _("the administrator prompt was declined or could not be shown")
    ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, int(wait_s * 1000))
    ctypes.windll.kernel32.CloseHandle(sei.hProcess)
    t0 = time.time()
    while not os.path.exists(out) and time.time() - t0 < 5:
        time.sleep(0.2)
    if not os.path.exists(out):
        return False, _("no result from the elevated helper")
    text = open(out, encoding="utf-8").read().strip()
    os.remove(out)
    return text.startswith("OK"), text[3:] if text.startswith("OK") else text


def main(argv: list[str]) -> int:
    action, instance = argv[0], argv[1]
    out = argv[2] if len(argv) > 2 else None
    try:
        msg = to_winusb(instance) if action == "winusb" else to_windows(instance)
        res, code = "OK " + msg, 0
    except Exception as exc:  # noqa: BLE001
        res, code = f"ERROR {exc}", 1
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(res)
    print(res)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
