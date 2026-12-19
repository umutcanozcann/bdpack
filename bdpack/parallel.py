"""Parallel ZIP creation — compresses one large file concurrently.

Why: 7-Zip's ZIP+LZMA encoder is **single-threaded** (~1.7 MB/s measured).
If the source file is split into byte ranges and each range is streamed into
a separate 7z process **via stdin**, N cores work in parallel and no temporary
slice files are needed (saves disk space for 56 GB).

Each range produces its own `.zip` set (`.zip.001/.002` if needed); on restore
the ranges are concatenated in order.
"""
from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .compress import METHODS
from .i18n import _
from .tools import (ABORT, Aborted, NO_WINDOW, dlog, env_with_tools, job_cwd, new_hash, resolve,
                    track, winpath)

MIB = 1024 * 1024


@dataclass
class Chunk:
    index: int
    start: int
    length: int
    parts: list[Path] = field(default_factory=list)
    zip_bytes: int = 0
    seconds: float = 0.0
    raw_hash: str = ""          # digest of the source range (SHA-1, computed while streaming)

    @property
    def end(self) -> int:
        return self.start + self.length


def _feeder(src: Path, start: int, length: int, pipe, counter: dict,
            lock: threading.Lock, key: int = 0, block: int = 8 * MIB,
            report: dict | None = None, hash_raw: bool = True) -> None:
    """Stream the source range into 7z's stdin; compute the raw digest (SHA-1) on the fly.

    A read error or short read is NOT swallowed: the bytes sent, the error and
    the digest are written to `report[key]`; the caller treats the part as
    failed if `sent != length` or there is an error (even if 7z exits with 0
    once the pipe closes).
    """
    sent = 0
    err = ""
    h = new_hash() if hash_raw else None
    try:
        with open(src, "rb") as f:
            f.seek(start)
            while sent < length:
                data = f.read(min(block, length - sent))
                if not data:
                    err = _("short read: {sent:,} / {length:,} bytes").format(
                        sent=sent, length=length)
                    break
                if h is not None:
                    h.update(data)
                pipe.write(data)
                sent += len(data)
                with lock:
                    counter[key] = counter.get(key, 0) + len(data)
    except BrokenPipeError:
        err = _("7z closed the pipe early")
    except OSError as exc:
        err = _("read error: {error}").format(error=exc)
    finally:
        try:
            pipe.close()
        except OSError:
            pass
        if report is not None:
            with lock:
                report[key] = {"sent": sent, "error": err,
                               "hash": h.hexdigest() if h is not None else ""}


def _spawn(src: Path, out_dir: Path, c: Chunk, method: str,
           volume_bytes: int | None, counter: dict, lock: threading.Lock,
           report: dict | None = None, hash_raw: bool = True):
    out = out_dir / f"chunk{c.index:02d}.zip"
    for old in [out, *out_dir.glob(out.name + ".*")]:
        old.unlink(missing_ok=True)
    args = [resolve("7z"), "a", "-tzip", "-y", "-bsp1", "-mmt=1", *METHODS[method]]
    if volume_bytes:
        args.append(f"-v{int(volume_bytes)}b")
    # The entry name inside the ZIP carries the part number: someone opening it
    # in Explorer does not overwrite parts with each other and sees the order.
    args += [f"-si{src.name}.part{c.index:04d}", winpath(out)]
    p = track(subprocess.Popen(args, stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               env=env_with_tools(), creationflags=NO_WINDOW,
                               cwd=job_cwd()))
    t = threading.Thread(target=_feeder, args=(src, c.start, c.length, p.stdin,
                                               counter, lock, c.index),
                         kwargs={"report": report, "hash_raw": hash_raw}, daemon=True)
    t.start()
    return p, t


class ReadMismatch(RuntimeError):
    """A part's (2nd) read during compression differs from the 1st read."""

    def __init__(self, src: Path, chunk: "Chunk", h1: str, h2: str):
        self.src, self.chunk, self.h1, self.h2 = src, chunk, h1, h2
        super().__init__(_("{name} part {part} (bytes {start:,}–{end:,}): 1st read {h1} · "
                           "2nd read {h2}").format(name=src.name, part=chunk.index,
                                                    start=chunk.start, end=chunk.end, h1=h1,
                                                    h2=h2 or _("none")))


def parallel_zip(source: str | Path, out_dir: str | Path, workers: int = 8,
                 method: str = "lzma", volume_bytes: int | None = None,
                 min_chunk: int = 256 * MIB, cb=None, resume: bool = False,
                 retries: int = 1, max_chunk: int | None = 3 * 1024 * MIB,
                 worker_cb=None, hash_raw: bool = True,
                 expect_hash: list[str] | None = None) -> list[Chunk]:
    """Split the source into ranges and build ZIPs with at most `workers` concurrent 7z processes.

    The number of parts is independent of the worker count: no range exceeds
    `max_chunk` (default 3 GiB). This way every ZIP stays below 4 GiB even for
    incompressible data (ISO 9660 file limit, Explorer ZIP compatibility) and
    no volume splitting is needed.

    If `expect_hash` (part digests of the 1st read) is given, each part is
    compared as soon as it finishes; on the first mismatch all workers are
    stopped and `ReadMismatch` is raised (no retry: a read that matched by
    chance would hide the instability).
    """
    src = Path(source)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    size = src.stat().st_size
    workers = max(1, int(workers))
    chunks = [Chunk(i + 1, a, b) for i, (a, b) in
              enumerate(plan_chunks(size, workers, min_chunk, max_chunk))]

    lock = threading.Lock()
    counter: dict[int, int] = {}
    report: dict[int, dict] = {}

    todo = []
    for c in chunks:
        base = out_dir / f"chunk{c.index:02d}.zip"
        existing = sorted(out_dir.glob(base.name + ".*"))
        done = bool(existing) and all(p.suffix != ".tmp" for p in existing)
        if resume and done:
            with lock:
                counter[c.index] = c.length
            continue
        todo.append(c)

    t0 = time.time()
    started_at: dict[int, float] = {}
    for attempt in range(retries + 1):
        pending = list(todo)
        running: list[tuple] = []
        codes: dict[int, int] = {}
        while pending or running:
            if ABORT.is_set():
                for _c, pr, _t in running:
                    pr.kill()
                raise Aborted(_("job cancelled"))
            while pending and len(running) < workers:
                c = pending.pop(0)
                p, t = _spawn(src, out_dir, c, method, volume_bytes, counter, lock,
                              report, hash_raw)
                running.append((c, p, t))
                started_at[c.index] = time.time()
                dlog(f"worker started · {src.name} part {c.index}/{len(chunks)} · "
                     f"range {c.start:,}+{c.length:,} · PID {p.pid}")
            time.sleep(0.3)
            still = []
            for c, p, t in running:
                if p.poll() is not None and not t.is_alive():
                    codes[c.index] = p.wait()
                    r = report.get(c.index, {})
                    dt = time.time() - started_at.get(c.index, time.time())
                    dlog(f"worker finished · {src.name} part {c.index} · exit {codes[c.index]} · "
                         f"{r.get('sent', 0):,} bytes · {dt:.1f} s · "
                         f"{r.get('sent', 0) / max(dt, 1e-6) / 1e6:.2f} MB/s"
                         + (f" · ERROR {r['error']}" if r.get("error") else ""))
                    if (expect_hash and codes[c.index] == 0 and not r.get("error")
                            and r.get("sent") == c.length
                            and r.get("hash") != expect_hash[c.index - 1]):
                        for _c2, p2, _t2 in running:
                            if p2.poll() is None:
                                p2.kill()
                        raise ReadMismatch(src, c, expect_hash[c.index - 1], r.get("hash", ""))
                else:
                    still.append((c, p, t))
            running = still
            if worker_cb:
                now = time.time()
                # ZIP bytes written to disk: current actual size of the workers' files
                out_sizes: dict[int, int] = {}
                for f in out_dir.glob("chunk*.zip*"):
                    try:
                        idx = int(f.name[5:].split(".")[0])
                        out_sizes[idx] = out_sizes.get(idx, 0) + f.stat().st_size
                    except (ValueError, OSError):
                        pass
                with lock:
                    info = [{"part": c.index, "processed": counter.get(c.index, 0),
                             "length": c.length, "output": out_sizes.get(c.index, 0),
                             "speed": counter.get(c.index, 0)
                             / max(now - started_at.get(c.index, now), 1e-6)}
                            for c, _p, _t in running]
                    read_bytes = sum(counter.values())
                worker_cb({"running": info, "finished": len(chunks) - len(pending)
                           - len(running), "total": len(chunks),
                           "read": read_bytes, "written": sum(out_sizes.values())})
            if cb:
                with lock:
                    done = sum(counter.values())
                cb(min(done, size), size)
        def _ok(c: Chunk) -> bool:
            r = report.get(c.index, {})
            return (codes.get(c.index, 1) == 0 and not r.get("error")
                    and r.get("sent") == c.length)
        failed = [c for c in todo if not _ok(c)]
        errors = {c.index: report.get(c.index, {}).get("error") or
                  _("7z exit {code}").format(code=codes.get(c.index)) for c in failed}
        if not failed:
            break
        for c in failed:
            for f in out_dir.glob(f"chunk{c.index:02d}.zip*"):
                f.unlink(missing_ok=True)
            with lock:
                counter.pop(c.index, None)
        if attempt == retries:
            raise RuntimeError(_("could not create parts: {errors}").format(errors=errors))
        todo = failed
    if cb:
        cb(size, size)

    for c in chunks:
        base = out_dir / f"chunk{c.index:02d}.zip"
        c.parts = sorted(out_dir.glob(base.name + ".*")) or [base]
        c.zip_bytes = sum(p.stat().st_size for p in c.parts)
        c.seconds = time.time() - t0
        c.raw_hash = report.get(c.index, {}).get("hash", "")
    return chunks


def plan_chunks(size: int, workers: int, min_chunk: int = 256 * MIB,
                max_chunk: int | None = 3 * 1024 * MIB) -> list[tuple[int, int]]:
    """Part ranges of the source (start, length). parallel_zip and the source
    digest pass use the same boundaries, so the two reads can be compared part by part."""
    workers = max(1, int(workers))
    n = max(1, min(workers, size // max(min_chunk, 1) or 1))
    if max_chunk:
        n = max(n, -(-size // max_chunk))
    step = size // n
    return [(i * step, step if i < n - 1 else size - i * step) for i in range(n)]
