"""Resolving and running external tools.

Windows notes
-------------
* 7z.exe is a native Windows program: paths must be given as `D:/...`.
* xorriso is an MSYS2 package: `C:\\msys64\\usr\\bin` must be on PATH for it to run.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .i18n import N_, _

# Run without opening a console window (Windows)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

MSYS_BIN = r"C:\msys64\usr\bin"
MINGW_BIN = r"C:\msys64\mingw64\bin"

# 7-Zip choice — measured on a real 191 MiB UFED slice (LZMA mx5, 8 threads):
#   Unity 26.02 (7za) 11.1 MiB/s · NVIDIA 22.01 10.0 · msys 26.06 9.5 · MOBILedit 19 9.5
# At mx9 the fastest is NVIDIA 22.01 (8.0 MiB/s). The default profile is mx5, so Unity comes first.
DEFAULTS = {
    "7z": [
        r"D:\UnityTools\7zip-extra\x64\7za.exe",
        r"C:\Program Files\NVIDIA Corporation\NVIDIA App\7z.exe",
        rf"{MINGW_BIN}\7z.exe",
        r"C:\Program Files\7-Zip\7z.exe",
    ],
    "xorriso": [rf"{MSYS_BIN}\xorriso.exe"],
    "dvdisaster": [
        # multi-threaded RS03 repair (bdpack build of dvdisaster, see README-bdpack.txt)
        str(Path(__file__).resolve().parents[1] / "packaging" / "dvdisaster-mt" / "dvdisaster.exe"),
        r"D:\CODE\Hermes\BlueRaywDVDisaster\bin"
        r"\dvdisaster-v0.79.10-pl6-win64-portable-cli-only\dvdisaster.exe",
    ],
}

# Installed build (PyInstaller): the tools ship next to bdpack.exe under tools\ and are
# tried first. xorriso keeps the MSYS layout (usr\bin + etc\fstab) so that /d/... paths
# work without an MSYS2 installation.
if getattr(sys, "frozen", False):
    _B = Path(sys.executable).resolve().parent / "tools"
    for _k, _rel in (("7z", r"7zip\7z.exe"), ("xorriso", r"msys\usr\bin\xorriso.exe"),
                     ("dvdisaster", r"dvdisaster\dvdisaster.exe")):
        DEFAULTS[_k].insert(0, str(_B / _rel))

ENV = {"7z": "BDPACK_7Z", "xorriso": "BDPACK_XORRISO", "dvdisaster": "BDPACK_DVDISASTER"}


class ToolMissing(RuntimeError):
    pass


# --- running child processes (terminated when the GUI closes) -----------
_LIVE_PROCS: set = set()
ABORT = __import__("threading").Event()


class Aborted(RuntimeError):
    """The user stopped the job. Code recognises a cancellation by this type (or the
    ABORT flag) — never by the message, which is translated."""


def is_cancel(exc: BaseException) -> bool:
    """Was this failure the user's stop? (type, the process-wide ABORT flag, and — for
    errors re-raised as plain text by worker threads — the message in either language)."""
    if isinstance(exc, Aborted) or ABORT.is_set():
        return True
    from .i18n import _
    text = str(exc).lower()
    return "cancel" in text or _("job cancelled").lower() in text


def track(proc):
    """Register a Popen object; all are killed together when the GUI closes."""
    _LIVE_PROCS.add(proc)
    return proc


def abort() -> int:
    """Cancel the build: raise the flag and kill running processes."""
    ABORT.set()
    return kill_live()


def check_abort() -> None:
    if ABORT.is_set():
        raise Aborted(_("job cancelled"))


def kill_live() -> int:
    """Terminate all registered child processes (with their children)."""
    n = 0
    for proc in list(_LIVE_PROCS):
        try:
            if proc.poll() is None:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, creationflags=NO_WINDOW)
                n += 1
        except Exception:  # noqa: BLE001
            pass
    _LIVE_PROCS.clear()
    return n


def resolve(name: str) -> str:
    env = os.environ.get(ENV.get(name, ""))
    if env and Path(env).exists():
        return env
    for cand in DEFAULTS.get(name, []):
        if Path(cand).exists():
            return cand
    found = shutil.which(name)
    if found:
        return found
    raise ToolMissing(_("{name} not found (env: {env})").format(name=name, env=ENV.get(name)))


def winpath(p: str | Path) -> str:
    """`D:/...` form for native Windows programs.

    resolve() is NOT used: on a network drive (e.g. Z:) it turns the drive
    letter into a UNC path, which MSYS tools (xorriso) cannot write to
    (2026-11-28).
    """
    return Path(os.path.abspath(p)).as_posix()


def msyspath(p: str | Path) -> str:
    """`/d/...` form for MSYS programs (xorriso) (the drive letter is kept)."""
    q = Path(os.path.abspath(p)).as_posix()
    if len(q) > 1 and q[1] == ":":
        return "/" + q[0].lower() + q[2:]
    return q


# --- job folder: everything stays inside the output folder --------------
# After set_job_dir() is called, all child processes (7z, xorriso, dvdisaster)
# run in this folder and write their temporary files under <job>/_tmp, and
# every command is logged with a timestamp to <job>/bdpack_log.txt.
JOB_DIR: Path | None = None
LOG_NAME = "bdpack_log.txt"


DETAIL_NAME = "bdpack_detail.log"
STALL_SEC = 30.0                     # no progress for this long → STALL entry + stack dump
_LOG_LOCK = __import__("threading").Lock()
_WATCH = {"last": 0.0, "stage": "", "bytes": 0, "stalled_at": 0.0, "dumped": False,
          "stop": None, "thread": None, "last_line": 0.0, "last_key": ""}


def set_job_dir(path: str | Path | None) -> None:
    global JOB_DIR
    if path is None and JOB_DIR is not None:
        dlog("job folder released")
        _stop_watchdog()
    JOB_DIR = Path(path) if path else None
    if JOB_DIR is not None:
        (JOB_DIR / "_tmp").mkdir(parents=True, exist_ok=True)
        _crash_to(JOB_DIR / "bdpack_crash.log")
        # not platform.platform(): it asks WMI, which can fail on a very busy PC
        v = sys.getwindowsversion()
        dlog(f"job folder: {JOB_DIR} · Python {sys.version.split()[0]} · "
             f"Windows {v.major}.{v.minor}.{v.build} · PID {os.getpid()}")
        _start_watchdog()


_CRASH_FILE = None


def _crash_to(path: Path) -> None:
    """On a hard crash (0xC0000409 etc.) the stacks of all threads are written to this file."""
    global _CRASH_FILE
    import faulthandler
    try:
        f = open(path, "a", encoding="utf-8")
        f.write(f"--- bdpack process PID {os.getpid()} monitored ---\n")
        f.flush()
        faulthandler.enable(file=f, all_threads=True)
        if _CRASH_FILE is not None and _CRASH_FILE is not f:
            try:
                _CRASH_FILE.close()
            except OSError:
                pass
        _CRASH_FILE = f
    except OSError:
        pass


def dlog(msg: str) -> None:
    """Detailed log (<job>/bdpack_detail.log): ms timestamp + thread."""
    if JOB_DIR is None:
        return
    import threading as _th
    import time as _t
    now = _t.time()
    stamp = _t.strftime("%Y-%m-%d %H:%M:%S", _t.localtime(now)) + f".{int(now % 1 * 1000):03d}"
    line = f"{stamp} [{_th.current_thread().name}] {msg}\n"
    with _LOG_LOCK:
        try:
            with open(JOB_DIR / DETAIL_NAME, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass


def log_exception(where: str) -> None:
    import traceback
    dlog(f"ERROR ({where}):\n" + traceback.format_exc())


def note_progress(stage: str, fraction, bytes_done: int, bytes_total: int,
                  line: str = "", disc: int = 1, disc_total: int = 1, extra: str = "") -> None:
    """Every progress event: feeds the watchdog, writes at most one log line per second."""
    import time as _t
    now = _t.time()
    w = _WATCH
    moved = (stage != w["stage"]) or (bytes_done != w["bytes"])
    if moved:
        if w["stalled_at"]:
            dlog(f"RESUMED · progress after a {now - w['stalled_at']:.0f} s stall "
                 f"({stage} {bytes_done:,} bytes)")
            w["stalled_at"], w["dumped"] = 0.0, False
        w["last"], w["stage"], w["bytes"] = now, stage, bytes_done
    key = f"{stage}{disc}"
    if key != w["last_key"] or now - w["last_line"] >= 1.0 or (fraction or 0) >= 1.0:
        w["last_line"], w["last_key"] = now, key
        pct = "—" if fraction is None else f"{fraction * 100:.2f}%"
        dlog(f"progress · {stage} disc {disc}/{disc_total} · {pct} · "
             f"{bytes_done:,}/{bytes_total:,} bytes · {line[:120]}" + (f" · {extra}" if extra else ""))


def _dump_threads(reason: str) -> None:
    import sys
    import threading as _th
    import traceback
    names = {t.ident: t.name for t in _th.enumerate()}
    parts = [f"STACK DUMP ({reason}):"]
    for tid, frame in sys._current_frames().items():
        parts.append(f"--- thread {names.get(tid, tid)} ---")
        parts.append("".join(traceback.format_stack(frame)).rstrip())
    dlog("\n".join(parts))


def _start_watchdog() -> None:
    import threading as _th
    import time as _t
    _stop_watchdog()
    stop = _th.Event()
    _WATCH.update(last=_t.time(), stalled_at=0.0, dumped=False, stop=stop)

    def loop() -> None:
        while not stop.wait(5.0):
            idle = _t.time() - _WATCH["last"]
            if idle >= STALL_SEC and not _WATCH["dumped"]:
                _WATCH["stalled_at"] = _WATCH["last"]
                _WATCH["dumped"] = True
                dlog(f"STALL · no progress for {idle:.0f} s · last stage {_WATCH['stage']} · "
                     f"{_WATCH['bytes']:,} bytes")
                _dump_threads(f"no progress for {idle:.0f} s")
    t = _th.Thread(target=loop, name="watchdog", daemon=True)
    _WATCH["thread"] = t
    t.start()


def _stop_watchdog() -> None:
    if _WATCH.get("stop") is not None:
        _WATCH["stop"].set()
        _WATCH["stop"] = None


def job_tmp() -> Path | None:
    return (JOB_DIR / "_tmp") if JOB_DIR is not None else None


def job_cwd() -> str | None:
    return str(JOB_DIR) if JOB_DIR is not None else None


def jlog(msg: str) -> None:
    """Write one line to the job log (silently skipped if there is no job folder)."""
    if JOB_DIR is None:
        return
    import time as _t
    try:
        with open(JOB_DIR / LOG_NAME, "a", encoding="utf-8") as f:
            f.write(f"{_t.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
    except OSError:
        pass
    dlog(msg)


def clear_job_tmp() -> None:
    t = job_tmp()
    if t is not None and t.exists():
        shutil.rmtree(t, ignore_errors=True)


def env_with_tools() -> dict[str, str]:
    env = dict(os.environ)
    parts = [MSYS_BIN, MINGW_BIN]
    env["PATH"] = os.pathsep.join(parts + [env.get("PATH", "")])
    t = job_tmp()
    if t is not None:
        t.mkdir(parents=True, exist_ok=True)
        env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(t)
    else:
        env["TMPDIR"] = env.get("TMPDIR") or str(Path(os.environ.get("TEMP", ".")))
    return env


def run(args: list[str], cwd: str | Path | None = None, quiet: bool = True,
        check: bool = True) -> subprocess.CompletedProcess:
    jlog(_("command: {cmd}").format(cmd=" ".join(str(x) for x in args)))
    proc = subprocess.run(
        args,
        cwd=str(cwd) if cwd else job_cwd(),
        env=env_with_tools(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW,
    )
    dlog(f"exit {proc.returncode} · {Path(args[0]).name} · last output: "
         + " | ".join((proc.stdout or "").strip().splitlines()[-3:])[:400])
    if check and proc.returncode != 0:
        raise RuntimeError(_("command failed ({code}): {cmd}\n{output}").format(
            code=proc.returncode, cmd=" ".join(args), output=proc.stdout[-2000:]))
    if not quiet:
        sys.stdout.write(proc.stdout)
    return proc


def slice_file(src: str | Path, dst: str | Path, start: int, length: int,
               chunk: int = 64 * 1024 * 1024, cb=None) -> Path:
    """Copy the byte range [start, start+length) of the source to a new file.

    Forensic rule: the source is only read, never modified.
    """
    src, dst = Path(src), Path(dst)
    total = min(length, max(0, src.stat().st_size - start))
    dst.parent.mkdir(parents=True, exist_ok=True)
    done = 0
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        fi.seek(start)
        while done < total:
            block = fi.read(min(chunk, total - done))
            if not block:
                break
            fo.write(block)
            done += len(block)
            if cb:
                cb(done, total)
    return dst


# All digests use a single algorithm (user decision 2026-11-29: SHA-1).
# Record keys and sidecar files carry the algorithm name: "sha1", "raw_sha1",
# "zip_sha1", "discNN-aug.iso.sha1". "sha256" records of older jobs are checked
# with their own algorithm when read (hash_key / hash_file(alg=...)).
HASH_ALG = "sha1"
HASH_NAME = "SHA-1"
HASH_HEX = 40
_HASH_NAMES = {"sha1": "SHA-1", "sha256": "SHA-256"}


def new_hash(alg: str | None = None):
    import hashlib
    return hashlib.new(alg or HASH_ALG)


def hash_name(alg: str | None = None) -> str:
    return _HASH_NAMES.get(alg or HASH_ALG, (alg or HASH_ALG).upper())


def hash_key(d: dict, prefix: str = "") -> tuple[str | None, str | None]:
    """Return the record's digest as (algorithm, value); the new key first.
    E.g. hash_key(part, "raw_") → ("sha1", "...") or, for an older job, ("sha256", "...")."""
    for alg in (HASH_ALG, "sha256"):
        v = d.get(f"{prefix}{alg}")
        if v:
            return alg, v
    return None, None


def hash_file(path: str | Path, alg: str | None = None, chunk: int = 8 * 1024 * 1024) -> str:
    h = new_hash(alg)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


class UncachedReader:
    """Read the file from start to end bypassing the Windows file cache
    (FILE_FLAG_NO_BUFFERING). Why: when two reads of the source are compared and
    the second one comes from the cache, it repeats the error of the first read
    exactly and no difference shows (G: ADATA USB SSD, 2026-11-28: two reads of
    the same file gave two different digests).

    If the file cannot be opened uncached (e.g. a network drive refuses, or not
    Windows) it falls back to a normal read; the mode used is stored in `mode`
    and goes into the record and the log.
    """

    def __init__(self, path: str | Path, block: int = 8 * 1024 * 1024):
        self.path = str(path)
        self.block = block
        self._h = None
        self._f = None
        self._mm = None
        # stored in the compression record (English); shown translated with _()
        self.mode = N_("cached (normal read)")
        if os.name == "nt":
            try:
                self._open_nt()
                self.mode = N_("uncached (FILE_FLAG_NO_BUFFERING)")
            except OSError as exc:
                self.mode = f"cached (uncached open failed: {exc})"
                self._close_nt()
        if self._h is None:
            self._f = open(self.path, "rb")

    def _open_nt(self) -> None:
        import ctypes
        import mmap
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                    wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                    wintypes.HANDLE]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                                 ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        k32.ReadFile.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._k32 = k32
        h = k32.CreateFileW(os.path.abspath(self.path), 0x80000000, 0x1 | 0x2, None, 3,
                            0x20000000 | 0x08000000, None)   # NO_BUFFERING | SEQUENTIAL_SCAN
        if h is None or h == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        self._h = h
        # Uncached reads need a page-aligned buffer and a request size that is a
        # multiple of the sector size: an anonymous mmap is page-aligned, and
        # 8 MiB is a multiple of every sector size.
        self._mm = mmap.mmap(-1, self.block)
        self._buf = (ctypes.c_char * self.block).from_buffer(self._mm)
        self._n = wintypes.DWORD(0)

    def _close_nt(self) -> None:
        if self._h is not None:
            self._k32.CloseHandle(self._h)
            self._h = None
        if self._mm is not None:
            self._buf = None
            self._mm.close()
            self._mm = None

    def read(self) -> bytes:
        """Return the next block; b"" at end of file."""
        if self._f is not None:
            return self._f.read(self.block)
        import ctypes
        if not self._k32.ReadFile(self._h, self._buf, self.block, ctypes.byref(self._n), None):
            err = ctypes.get_last_error()
            if err == 38:                      # ERROR_HANDLE_EOF
                return b""
            raise ctypes.WinError(err)
        return bytes(self._mm[:self._n.value])

    def close(self) -> None:
        if self._f is not None:
            self._f.close()
            self._f = None
        self._close_nt()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()


_TOOL_INFO: dict = {}
_VERSION_ARGS = {"7z": [], "xorriso": ["-version"], "dvdisaster": ["--version"]}


def tool_info(name: str) -> dict:
    """For the build record: resolved tool path, version line and exe digest (SHA-1).

    The version is read from the tool's own output (not a fixed string); if it
    cannot be read, "unreadable" is recorded.
    """
    if name in _TOOL_INFO:
        return _TOOL_INFO[name]
    info = {"path": "-", "version": "unreadable", HASH_ALG: "-"}
    try:
        exe = resolve(name)
        info["path"] = exe
        info[HASH_ALG] = hash_file(exe)
        out = subprocess.run([exe, *_VERSION_ARGS.get(name, [])], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=20,
                             env=env_with_tools(), creationflags=NO_WINDOW,
                             stdin=subprocess.DEVNULL)
        for line in (out.stdout + "\n" + out.stderr).splitlines():
            if line.strip():
                info["version"] = line.strip()[:160]
                break
    except Exception as exc:  # noqa: BLE001
        info["error"] = str(exc)[:200]
    _TOOL_INFO[name] = info
    return info
