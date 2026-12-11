"""Production pipeline: ZIP → ISO → ECC → (burn) → verification.

Every step emits a `Progress` event; the GUI (`BuildWorker`) and the CLI use
the same function. Progress is parsed from each tool's own output:
  * 7-Zip    : " 42% ..."
  * dvdisaster: "Ecc generation:  42.3%"
  * xorriso  : reports no percentage → step based (fraction=None)
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .budget import Budget
from .compress import METHODS
from .engine import STAGES
from .tools import (ABORT, HASH_NAME, HASH_ALG, NO_WINDOW, env_with_tools, hash_name,
                    hash_file, hash_key, jlog, job_cwd, new_hash, resolve, track, winpath)

PCT = re.compile(r"(\d{1,3})\s*%")
ECC_PCT = re.compile(r"Ecc generation:\s*([\d.]+)%")

Callback = Callable[["Progress"], None]


@dataclass
class Progress:
    disc: int
    disc_total: int
    stage: str              # zip|iso|ecc|burn|verify
    fraction: float | None  # None: stage running but fraction unknown
    line: str = ""
    # --- details (live information during the ZIP stage) ---
    file: str = ""              # name of the file being processed
    files_done: int = 0         # number of completed files
    files_total: int = 0
    bytes_done: int = 0         # bytes processed (estimated/measured)
    bytes_total: int = 0
    speed_bps: float = 0.0
    out_bytes: int = 0          # compressed bytes written to disk during the ZIP stage
    workers: list | None = None # parallel 7z workers: [{part, processed, length, speed}]
    chunks_done: int = 0
    chunks_total: int = 0

    @property
    def stage_index(self) -> int:
        keys = [k for k, _ in STAGES]
        return keys.index(self.stage) if self.stage in keys else 0


def _emit(cb: Callback | None, p: Progress) -> None:
    from .tools import note_progress
    extra = ""
    if p.workers is not None:
        extra = (f"{len(p.workers)} workers · {p.chunks_done}/{p.chunks_total} parts · "
                 f"total {sum(w['speed'] for w in p.workers) / 1e6:.2f} MB/s · "
                 f"read {p.bytes_done:,} → ZIP {p.out_bytes:,} bytes")
    note_progress(p.stage, p.fraction, p.bytes_done, p.bytes_total, p.line,
                  p.disc, p.disc_total, extra)
    if cb:
        cb(p)


def _poll_growth(path: Path, total: int, base: Progress, cb: Callback | None,
                 stop: "threading.Event", step: float = 0.001, every: float = 0.25,
                 label: str = "ISO") -> None:
    """Derives real progress from the size of the file being written (0.1% steps)."""
    last = -1.0
    while not stop.is_set():
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        frac = min(1.0, size / total) if total else 0.0
        if frac - last >= step:
            last = frac
            _emit(cb, Progress(base.disc, base.disc_total, base.stage, frac,
                               f"{label} {frac * 100:.1f}%",
                               file=label, bytes_done=size, bytes_total=total))
        stop.wait(every)


def _popen_zip(args: list[str], base: Progress, cb: Callback | None,
               sizes: dict[str, int], total_bytes: int,
               watch: Path | None = None) -> int:
    """Parses 7-Zip output: file name, file count, bytes processed, speed."""
    proc = track(subprocess.Popen(
        args, env=env_with_tools(), stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        bufsize=1, creationflags=NO_WINDOW, cwd=job_cwd(),
    ))
    assert proc.stdout is not None
    t0 = time.time()
    buf = ""
    last = ""
    last_frac = -1.0
    cur = next(iter(sizes), "")   # 7z adds files in the given order
    done = 0
    state = {"frac": 0.0}
    stopw = threading.Event()

    def _watch_out() -> None:
        while not stopw.is_set():
            try:
                out = sum(f.stat().st_size for f in watch.parent.glob(watch.name + "*")) \
                    if watch else 0
            except OSError:
                out = 0
            _emit(cb, Progress(base.disc, base.disc_total, base.stage,
                               state["frac"] if state["frac"] > 0 else None,
                               f"ZIP written: {out / 2**20:.1f} MiB",
                               file=cur, files_done=done, files_total=len(sizes),
                               bytes_done=int(state["frac"] * total_bytes),
                               bytes_total=total_bytes, out_bytes=out))
            stopw.wait(0.4)

    if watch is not None:
        threading.Thread(target=_watch_out, daemon=True).start()
    while True:
        if ABORT.is_set():
            proc.kill()
            raise RuntimeError("job cancelled")
        chunk = proc.stdout.read(256)
        if not chunk:
            break
        buf += chunk
        pieces = re.split(r"[\r\n\b]+", buf)
        buf = pieces.pop()
        for line in pieces:
            line = line.strip()
            if not line:
                continue
            last = line
            if line.startswith("+"):
                name = line[1:].strip()
                if name and name != cur:
                    if cur:
                        done += 1
                    cur = name
                _emit(cb, Progress(base.disc, base.disc_total, base.stage,
                                   max(last_frac, 0.0), f"file: {name}",
                                   file=name, files_done=done, files_total=len(sizes),
                                   bytes_done=int(max(last_frac, 0) * total_bytes),
                                   bytes_total=total_bytes))
                continue
            m = PCT.search(line)
            if m:
                try:
                    frac = min(1.0, float(m.group(1)) / 100.0)
                except ValueError:
                    continue
                if frac - last_frac < 0.001 and frac < 1.0:
                    continue
                last_frac = frac
                state["frac"] = frac
                elapsed = max(time.time() - t0, 1e-6)
                bdone = int(frac * total_bytes)
                _emit(cb, Progress(
                    base.disc, base.disc_total, base.stage, frac,
                    f"{int(frac * 100)}% · {cur or '-'} · "
                    f"{bdone / 2**20:.1f} / {total_bytes / 2**20:.1f} MiB · "
                    f"{bdone / elapsed / 2**20:.1f} MiB/s",
                    file=cur, files_done=done, files_total=len(sizes),
                    bytes_done=bdone, bytes_total=total_bytes,
                    speed_bps=bdone / elapsed))
    stopw.set()
    code = proc.wait()
    if code != 0:
        raise RuntimeError(f"7z failed ({code}): {last}")
    _emit(cb, Progress(base.disc, base.disc_total, base.stage, 1.0,
                       "ZIP done", file=cur, files_done=len(sizes),
                       files_total=len(sizes), bytes_done=total_bytes,
                       bytes_total=total_bytes,
                       speed_bps=total_bytes / max(time.time() - t0, 1e-6)))
    return code


def _popen(args: list[str], pattern: re.Pattern | None, base: Progress,
           cb: Callback | None, divisor: float = 100.0,
           bytes_total: int = 0, file_name: str = "") -> int:
    jlog("command: " + " ".join(str(x) for x in args))
    proc = track(subprocess.Popen(
        args, env=env_with_tools(), stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        bufsize=1, creationflags=NO_WINDOW, cwd=job_cwd(),
    ))
    assert proc.stdout is not None
    last = ""
    buf = ""
    last_frac = -1.0
    # 7-Zip and dvdisaster update progress with \r; both \r and \n count as separators.
    while True:
        if ABORT.is_set():
            proc.kill()
            raise RuntimeError("job cancelled")
        chunk = proc.stdout.read(512)
        if not chunk:
            break
        buf += chunk
        pieces = re.split(r"[\r\n\b]+", buf)
        buf = pieces.pop()
        for line in pieces:
            line = line.strip()
            if not line:
                continue
            last = line
            if pattern is not None:
                m = pattern.search(line)
                if m:
                    try:
                        frac = min(1.0, float(m.group(1)) / divisor)
                    except ValueError:
                        continue
                    if frac - last_frac < 0.001 and frac < 1.0:
                        continue
                    last_frac = frac
                    _emit(cb, Progress(base.disc, base.disc_total, base.stage, frac, line,
                                       file=file_name,
                                       bytes_done=int(frac * bytes_total) if bytes_total else 0,
                                       bytes_total=bytes_total))
    if buf.strip():
        last = buf.strip()
    code = proc.wait()
    jlog(f"exit {code}: {Path(args[0]).name} · {last[:160]}")
    if code != 0:
        raise RuntimeError(f"{Path(args[0]).name} failed ({code}): {last}")
    _emit(cb, Progress(base.disc, base.disc_total, base.stage, 1.0, last,
                       file=file_name,
                       bytes_done=bytes_total, bytes_total=bytes_total))
    return code


def build_disc(sources: list[str | Path], workdir: str | Path, budget: Budget,
               medium_sectors: int, *, label: str = "BDPACK", method: str = "lzma",
               threads: int = 8, volume_bytes: int | None = None,
               disc: int = 1, disc_total: int = 1,
               parallel: int = 0, min_chunk_mib: int = 512,
               cb: Callback | None = None) -> dict:
    """Produces ZIP → ISO → ECC for a single disc (burning excluded)."""
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    zip_path = work / "disc01.zip"
    for old in [zip_path, *work.glob("disc01.zip.*")]:
        old.unlink(missing_ok=True)
    src_list = [Path(x) for x in sources]
    args = [resolve("7z"), "a", "-tzip", "-y", "-bsp1", "-bb1", f"-mmt={threads}",
            *METHODS[method]]
    if volume_bytes:
        args.append(f"-v{int(volume_bytes)}b")
    sizes = {Path(x).name: Path(x).stat().st_size for x in sources}
    total_bytes = sum(sizes.values())
    if parallel and parallel > 1:
        from concurrent.futures import ThreadPoolExecutor
        from .parallel import parallel_zip

        total_bytes = max(1, sum(sizes.values()))
        # distribute workers by source size (total ≈ parallel)
        weights = [max(1, sizes.get(x.name, 0)) for x in src_list]
        tot_w = sum(weights)
        alloc = [max(1, int(round(parallel * w / tot_w))) for w in weights]
        lock = threading.Lock()
        acc = {"done": 0, "per": {}}

        def run_one(i: int, s_path: Path, n_workers: int) -> list:
            def zip_cb(done: int, size: int) -> None:
                with lock:
                    acc["per"][i] = done
                    overall = min(sum(acc["per"].values()), total_bytes)
                    _emit(cb, Progress(
                        disc, disc_total, "zip",
                        min(1.0, overall / total_bytes),
                        f"{s_path.name}: {done / 2**20:.1f} / {size / 2**20:.1f} MiB "
                        f"({n_workers} workers · {len(src_list)} sources in parallel)",
                        file=s_path.name, files_done=i - 1,
                        files_total=len(src_list), bytes_done=overall,
                        bytes_total=total_bytes))
            return parallel_zip(s_path, work / f"parts{i:02d}", workers=n_workers,
                                method=method, volume_bytes=volume_bytes,
                                min_chunk=min_chunk_mib * 2**20, cb=zip_cb)

        parts: list[Path] = []
        with ThreadPoolExecutor(max_workers=max(1, len(src_list))) as ex:
            futs = [ex.submit(run_one, i, sp, alloc[i - 1])
                    for i, sp in enumerate(src_list, 1)]
            for f in futs:
                for c in f.result():
                    parts.extend(c.parts)
        _emit(cb, Progress(disc, disc_total, "zip", 1.0, "ZIP done",
                           files_done=len(src_list), files_total=len(src_list),
                           bytes_done=total_bytes, bytes_total=total_bytes))
    else:
        seq_args = [*args, winpath(zip_path), *[winpath(x) for x in sources]]
        _popen_zip(seq_args, Progress(disc, disc_total, "zip", None), cb,
                   sizes, total_bytes, watch=zip_path)
        parts = sorted(work.glob("disc01.zip.*")) or [zip_path]
    zip_bytes = sum(p.stat().st_size for p in parts)
    if zip_bytes > budget.data_bytes:
        raise RuntimeError(
            f"ZIP exceeds the budget: {zip_bytes:,} > {budget.data_bytes:,} bytes")

    iso_path = work / "disc01.iso"
    iso_path.unlink(missing_ok=True)
    _emit(cb, Progress(disc, disc_total, "iso", 0.0, "Writing ISO: disc01.iso"))
    from .iso import make_iso
    stop = threading.Event()
    total_in = max(1, sum(p.stat().st_size for p in parts))
    watcher = threading.Thread(
        target=_poll_growth,
        kwargs=dict(path=iso_path, total=total_in,
                    base=Progress(disc, disc_total, "iso", None), cb=cb,
                    stop=stop, every=0.25, label="disc01.iso"),
        daemon=True)
    watcher.start()
    try:
        iso = make_iso(parts, iso_path, label, max_bytes=budget.payload_bytes)
    finally:
        stop.set()
        watcher.join(timeout=2)

    aug_path = work / "disc01-aug.iso"
    aug_path.unlink(missing_ok=True)
    import shutil as _sh
    stop2 = threading.Event()
    watcher2 = threading.Thread(
        target=_poll_growth,
        kwargs=dict(path=aug_path, total=max(1, iso.bytes),
                    base=Progress(disc, disc_total, "ecc", None), cb=cb,
                    stop=stop2, every=0.05, label="disc01-aug.iso"),
        daemon=True)
    watcher2.start()
    try:
        _sh.copyfile(iso.path, aug_path)
    finally:
        stop2.set()
        watcher2.join(timeout=2)
    _emit(cb, Progress(disc, disc_total, "ecc", 0.0,
                       "Computing ECC: disc01-aug.iso"))
    _popen([resolve("dvdisaster"), "-i", str(aug_path), "-mRS03",
            "-n", str(medium_sectors), "-c"],
           ECC_PCT, Progress(disc, disc_total, "ecc", None), cb,
           bytes_total=medium_sectors * 2048, file_name="disc01-aug.iso")
    from .dvdisaster import AugmentError, parse_header
    payload_sectors = (iso.bytes + 2047) // 2048
    hdr = parse_header(aug_path, sector=payload_sectors)
    roots = hdr["eccBytes"]
    if roots < 8:
        raise AugmentError(f"roots < 8 ({roots})")
    class _Aug:  # small carrier
        pass
    aug = _Aug()
    aug.roots = roots
    aug.image_sectors = aug_path.stat().st_size // 2048

    return {
        "disc": disc,
        "zip": {"bytes": zip_bytes, "parts": [p.name for p in parts]},
        "iso": {"bytes": iso.bytes, "sectors": iso.sectors},
        "ecc": {"roots": aug.roots, "image_sectors": aug.image_sectors,
                "bytes": aug_path.stat().st_size},
        "path": str(aug_path),
        "seconds": time.time() - t0,
        HASH_ALG: hash_file(aug_path),
    }



def _hash_file(path: Path, cb: Callback | None, base: Progress, label: str) -> str:
    """Computes the file hash (SHA-1) with progress in 0.1% steps."""
    h = new_hash()
    total = max(1, path.stat().st_size)
    done = 0
    last = -1.0
    t0 = time.time()
    with open(path, "rb") as f:
        while True:
            if ABORT.is_set():
                raise RuntimeError("job cancelled")
            blk = f.read(8 * 2**20)
            if not blk:
                break
            h.update(blk)
            done += len(blk)
            frac = done / total
            if frac - last >= 0.001:
                last = frac
                _emit(cb, Progress(base.disc, base.disc_total, base.stage, frac,
                                   f"{label} · {HASH_NAME} {frac * 100:.1f}%",
                                   file=path.name, bytes_done=done, bytes_total=total,
                                   speed_bps=done / max(time.time() - t0, 1e-6)))
    return h.hexdigest()


def _hash_zips(paths: list[Path], cb: Callback | None) -> dict:
    """Hashes of the part ZIP files (parallel, with progress: if it stays silent
    the watchdog logs a STALL after 30 s and the user thinks it is stuck)."""
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    total = max(1, sum(p.stat().st_size for p in paths))
    done = [0]
    lock = threading.Lock()
    t0 = time.time()

    def one(path: Path) -> str:
        h = new_hash()
        with open(path, "rb") as f:
            while True:
                if ABORT.is_set():
                    raise RuntimeError("job cancelled")
                blk = f.read(8 * 2**20)
                if not blk:
                    break
                h.update(blk)
                with lock:
                    done[0] += len(blk)
        return h.hexdigest()

    out: dict[Path, str] = {}
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(paths)))) as ex:
        futs = {ex.submit(one, p): p for p in paths}
        pending = set(futs)
        while pending:
            fin, pending = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
            for f in fin:
                out[futs[f]] = f.result()
            with lock:
                d = done[0]
            _emit(cb, Progress(1, 1, "check", 0.25 * min(1.0, d / total),   # first quarter of the step
                               f"{HASH_NAME} of ZIP files · {len(out)}/{len(paths)}",
                               bytes_done=d, bytes_total=total,
                               speed_bps=d / max(time.time() - t0, 1e-6)))
    return out


def _verify_roundtrip(src_list: list[Path], chunks_by_src: dict, src_hash: dict,
                      cb: Callback | None, total_bytes: int) -> dict:
    """Opens every ZIP and re-reads the raw bytes in order (what the recipient will do).

    Proves two things: (1) the extracted content of each part matches the raw
    hash computed on the stream during compression (the ZIP was written
    correctly); (2) the parts joined in order reproduce the source hash from
    read 1 exactly. The hashes of the part ZIP files themselves are also
    computed (in parallel).
    """
    import zipfile

    all_zips = [p for i in sorted(chunks_by_src) for c in chunks_by_src[i] for p in c.parts]
    zip_hash = _hash_zips(all_zips, cb)

    done = 0
    last = -1.0
    t0 = time.time()
    for i in sorted(chunks_by_src):
        whole = new_hash()
        for c in chunks_by_src[i]:
            if len(c.parts) != 1:
                raise RuntimeError(f"part {c.index}: unexpected volume count {len(c.parts)}")
            part_h = new_hash()
            n = 0
            with zipfile.ZipFile(c.parts[0]) as zf:
                infos = zf.infolist()
                if len(infos) != 1:
                    raise RuntimeError(f"{c.parts[0].name}: {len(infos)} entries (expected 1)")
                with zf.open(infos[0]) as f:
                    while True:
                        if ABORT.is_set():
                            raise RuntimeError("job cancelled")
                        blk = f.read(8 * 2**20)
                        if not blk:
                            break
                        part_h.update(blk)
                        whole.update(blk)
                        n += len(blk)
                        done += len(blk)
                        frac = done / total_bytes
                        if frac - last >= 0.001:
                            last = frac
                            _emit(cb, Progress(1, 1, "check", 0.25 + 0.75 * frac,
                                               f"round trip: extracting {c.parts[0].name}",
                                               file=c.parts[0].name, bytes_done=done,
                                               bytes_total=total_bytes,
                                               speed_bps=done / max(time.time() - t0, 1e-6)))
            if n != c.length:
                raise RuntimeError(f"{c.parts[0].name}: extracted {n:,} ≠ range {c.length:,} bytes")
            if not c.raw_hash or part_h.hexdigest() != c.raw_hash:
                raise RuntimeError(f"{c.parts[0].name}: extracted content does not match the "
                                   f"compressed data (ZIP written corrupt) — packing stopped")
        if whole.hexdigest() != src_hash[i]:
            raise RuntimeError(
                f"{src_list[i - 1].name}: {HASH_NAME} does not match after joining the parts "
                f"— packing stopped")
    return zip_hash


def _first_read(sp: Path, bounds: list[tuple[int, int]], cb: Callback | None,
                base_done: int, total_bytes: int, i: int, n_src: int) -> tuple:
    """Read 1 of the source: uncached, hash of the whole file and of every part
    range. Read 2 happens during compression over the same ranges."""
    from .tools import UncachedReader

    ends = [a + b for a, b in bounds]
    whole = new_hash()
    ph = new_hash()
    parts: list[str] = []
    pos = 0
    k = 0
    t0 = time.time()
    last = -1.0
    with UncachedReader(sp) as rd:
        mode = rd.mode
        while True:
            while k < len(ends) and pos == ends[k]:       # zero length / exact boundary
                parts.append(ph.hexdigest())
                ph = new_hash()
                k += 1
            if ABORT.is_set():
                raise RuntimeError("job cancelled")
            try:
                blk = rd.read()
            except OSError as exc:
                # With uncached reads the drive does not hide the error (on a normal
                # read Windows retries and may return different data — G: ADATA, 29.11.2026).
                msg = (f"SOURCE UNREADABLE — {sp} · the drive reported a read error in "
                       f"bytes {pos:,}–{pos + rd.block:,} ({exc}). The drive or its "
                       f"connection is not reliable; the job was stopped so that no faulty "
                       f"data gets packed, and no compression record was written.")
                jlog(msg)
                raise RuntimeError(msg) from exc
            if not blk:
                break
            whole.update(blk)
            mv = memoryview(blk)
            off = 0
            while off < len(blk):
                if k >= len(ends):
                    raise RuntimeError(f"{sp.name}: file grew while being read")
                take = min(len(blk) - off, ends[k] - pos)
                ph.update(mv[off:off + take])
                off += take
                pos += take
                if pos == ends[k]:
                    parts.append(ph.hexdigest())
                    ph = new_hash()
                    k += 1
            frac = (base_done + pos) / total_bytes
            if frac - last >= 0.001:
                last = frac
                _emit(cb, Progress(1, 1, "hash", frac,
                                   f"read 1 ({HASH_NAME}): {sp.name} · {pos / 2**20:.0f} MiB",
                                   file=sp.name, files_done=i - 1, files_total=n_src,
                                   bytes_done=base_done + pos, bytes_total=total_bytes,
                                   speed_bps=pos / max(time.time() - t0, 1e-6)))
    if pos != sp.stat().st_size or len(parts) != len(bounds):
        raise RuntimeError(f"{sp.name}: {pos:,} bytes read differs from the file size")
    return whole.hexdigest(), parts, mode


RECORD_NAME = "compression_record.json"
# Per-disc allowance for the ISO file system + restore kit (same as the budget's
# iso_overhead_mib): in the option calculation, payload = data + this allowance.
ISO_PAY = 32 * 2**20
MIN_PCT = 10.0          # no option goes below this redundancy (24 roots)


def compress_sources(sources: list[str | Path], workdir: str | Path, *,
                     label: str = "BDPACK", operator: str = "",
                     method: str = "deflate_fast", parallel: int = 12,
                     min_chunk_mib: int = 256, max_chunk_mib: int = 512,
                     verify: bool = True,
                     cb: Callback | None = None) -> dict:
    """STAGE 1 — verified parallel part ZIP (user decision 29.11.2026:
    "never pack faulty data"; hash algorithm SHA-1).

    verify=True (default, always on in the GUI):
      read 1: the source is read uncached; the SHA-1 of the whole file and of
         every part range is taken;
      read 2: the data streamed to 7z during compression is hashed again, part
         by part;
      the two reads are compared part by part — if even one part differs, the
      drive or its connection is not reliable: the job STOPS and no record is
      written (G: ADATA incident, 28.11.2026);
      round trip: every ZIP is extracted; its content must match read 2 and the
      joined result must match read 1.
    verify=False is only for tests/special use: only byte coverage is checked.

    The disc count and distribution are NOT decided here: the real compressed
    sizes are written to `compression_record.json`, the decision is made from
    that record with `disc_options`, and the discs are produced by `build_discs`.
    """
    import json
    from concurrent.futures import ThreadPoolExecutor
    from . import __version__
    from .parallel import parallel_zip
    from .tools import tool_info

    from .tools import clear_job_tmp, set_job_dir
    src_list = [Path(x) for x in sources]
    # The restore kit writes every source into one folder by its file name:
    # two sources with the same name (case-insensitive) would overwrite each other.
    seen: dict[str, Path] = {}
    for p in src_list:
        other = seen.setdefault(p.name.lower(), p)
        if other is not p:
            raise RuntimeError(f"two sources have the same file name: {other} and {p} — "
                               "the restore kit would write both to the same file; "
                               "rename one of them")
    work = Path(workdir)
    work.mkdir(parents=True, exist_ok=True)
    set_job_dir(work)
    total_bytes = max(1, sum(p.stat().st_size for p in src_list))
    t0 = time.time()
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    jlog(f"COMPRESSION started · {label} · {method} · {parallel} workers · "
         + " | ".join(f"{p} ({p.stat().st_size:,} bytes)" for p in src_list))
    tools_info = {k: tool_info(k) for k in ("7z", "xorriso", "dvdisaster")}
    source_info = [{"path": str(p), "size": p.stat().st_size,
                    "modified": time.strftime("%Y-%m-%dT%H:%M:%S%z",
                                              time.localtime(p.stat().st_mtime))}
                   for p in src_list]

    # ---- 0) source read 1 (uncached, SHA-1) -------------------------------
    from .parallel import plan_chunks
    weights = [max(1, p.stat().st_size) for p in src_list]
    tot_w = sum(weights)
    alloc = [max(1, int(round(max(1, parallel) * w / tot_w))) for w in weights]
    src_hash: dict[int, str] = {}
    src_part_hash: dict[int, list[str]] = {}
    acc_h = 0
    for i, sp in enumerate(src_list if verify else [], 1):
        bounds = plan_chunks(sp.stat().st_size, alloc[i - 1], min_chunk_mib * 2**20,
                             max_chunk_mib * 2**20)
        src_hash[i], src_part_hash[i], mode = _first_read(
            sp, bounds, cb, acc_h, total_bytes, i, len(src_list))
        acc_h += sp.stat().st_size
        source_info[i - 1][HASH_ALG] = src_hash[i]
        source_info[i - 1]["read_mode"] = mode
        jlog(f"read 1 finished · {sp.name} · {HASH_NAME} {src_hash[i]} · {mode} · "
             f"{len(bounds)} part{'' if len(bounds) == 1 else 's'}")

    # ---- 1) parallel part compression (read 2) -----------------------------
    lock = threading.Lock()
    acc: dict[int, int] = {}
    wstate: dict[int, dict] = {}         # source → latest worker state
    tz0 = time.time()

    def run_one(i: int, s_path: Path, n_workers: int) -> list:
        def worker_cb(info: dict) -> None:
            with lock:
                wstate[i] = info

        def zip_cb(done: int, size: int) -> None:
            with lock:
                acc[i] = done
                overall = min(sum(acc.values()), total_bytes)
                ws = [dict(w, source=src_list[k - 1].name)
                      for k in sorted(wstate) for w in wstate[k]["running"]]
                cdone = sum(x["finished"] for x in wstate.values())
                ctot = sum(x["total"] for x in wstate.values())
                written = sum(x.get("written", 0) for x in wstate.values())
                _emit(cb, Progress(1, 1, "zip", min(1.0, overall / total_bytes),
                                   f"{s_path.name}: {done / 2**20:.1f} / "
                                   f"{size / 2**20:.1f} MiB ({n_workers} workers)",
                                   file=s_path.name, files_done=i - 1,
                                   files_total=len(src_list), bytes_done=overall,
                                   bytes_total=total_bytes,
                                   speed_bps=overall / max(time.time() - tz0, 1e-6),
                                   workers=ws, chunks_done=cdone, chunks_total=ctot,
                                   out_bytes=written))
        # No volume splitting; part ≤ 512 MiB (Explorer opens a single file, the
        # kit reads a single file, and balanced distribution across discs is finer).
        return parallel_zip(s_path, work / "parts" / f"k{i:02d}", workers=n_workers,
                            method=method, volume_bytes=None,
                            min_chunk=min_chunk_mib * 2**20, cb=zip_cb,
                            max_chunk=max_chunk_mib * 2**20, worker_cb=worker_cb,
                            hash_raw=verify, expect_hash=src_part_hash.get(i))

    chunks_by_src: dict[int, list] = {}
    from concurrent.futures import as_completed
    from .parallel import ReadMismatch
    mismatch: ReadMismatch | None = None
    with ThreadPoolExecutor(max_workers=max(1, len(src_list))) as ex:
        futs = {ex.submit(run_one, i, sp, alloc[i - 1]): i
                for i, sp in enumerate(src_list, 1)}
        for f in as_completed(futs):
            try:
                chunks_by_src[futs[f]] = f.result()
            except ReadMismatch as exc:          # on the first mismatch, stop the other sources too
                mismatch = exc
                ABORT.set()
            except RuntimeError:
                if mismatch is None:
                    raise
    if mismatch is not None:
        ABORT.clear()
        jlog(f"READ MISMATCH · {mismatch}")
        raise RuntimeError(
            "SOURCE DIFFERED BETWEEN THE TWO READS — the source drive or its connection is "
            "not reliable; the job was stopped at the first differing part so that no faulty "
            f"data gets packed, and no compression record was written.\n{mismatch}")
    _emit(cb, Progress(1, 1, "zip", 1.0, "ZIP done",
                       bytes_done=total_bytes, bytes_total=total_bytes))

    # ---- 1b) comparison of the two reads + round trip (verify=True) ----------
    zip_hash: dict = {}
    for i in sorted(chunks_by_src):               # always: is byte coverage complete
        if sum(c.length for c in chunks_by_src[i]) != src_list[i - 1].stat().st_size:
            raise RuntimeError(f"{src_list[i - 1].name}: parts do not cover the file")
    if verify:
        mismatches = []
        for i in sorted(chunks_by_src):
            ref = src_part_hash[i]
            cs = chunks_by_src[i]
            if len(ref) != len(cs):
                raise RuntimeError(f"{src_list[i - 1].name}: part count differs between the two reads")
            for c, h1 in zip(cs, ref):
                if c.raw_hash != h1:
                    mismatches.append(f"{src_list[i - 1].name} part {c.index} "
                                      f"(bytes {c.start:,}–{c.end:,}): read 1 {h1} · "
                                      f"read 2 {c.raw_hash or 'none'}")
        if mismatches:
            for x in mismatches:
                jlog(f"READ MISMATCH · {x}")
            raise RuntimeError(
                f"SOURCE DIFFERED BETWEEN THE TWO READS ({len(mismatches)} parts) — the source "
                f"drive or its connection is not reliable; the job was stopped so that no "
                f"faulty data gets packed, and no compression record was written.\n"
                + "\n".join(mismatches[:10])
                + ("\n…" if len(mismatches) > 10 else ""))
        _emit(cb, Progress(1, 1, "check", 0.0, "both reads identical · starting round trip",
                           bytes_done=0, bytes_total=total_bytes))
        zip_hash = _verify_roundtrip(src_list, chunks_by_src, src_hash, cb, total_bytes)
        _emit(cb, Progress(1, 1, "check", 1.0, "verification done",
                           bytes_done=total_bytes, bytes_total=total_bytes))

    # Avoid name collisions inside the ISO: unique, sequence-numbered names
    iso_dir = work / "parts_iso"
    iso_dir.mkdir(parents=True, exist_ok=True)
    sources_out = []
    gi = 0
    for i in sorted(chunks_by_src):
        parts_out = []
        for chunk in chunks_by_src[i]:
            gi += 1
            part = chunk.parts[0]
            dst = iso_dir / f"{gi:04d}-{part.name}"
            if not dst.exists():
                try:
                    os.link(part, dst)
                except OSError:
                    import shutil
                    shutil.copyfile(part, dst)
            parts_out.append({"name": dst.name, "size": dst.stat().st_size,
                              "offset": chunk.start, "length": chunk.length,
                              f"raw_{HASH_ALG}": chunk.raw_hash or None,
                              f"zip_{HASH_ALG}": zip_hash.get(part)})
        sources_out.append({"name": src_list[i - 1].name,
                            "size": src_list[i - 1].stat().st_size,
                            HASH_ALG: src_hash.get(i), "parts": parts_out})
    record = {
        "tool": f"bdpack {__version__}", "case": label, "operator": operator,
        "started": started, "compress_seconds": round(time.time() - t0, 1),
        "method": method, "parallel_workers": parallel,
        "hash_algorithm": HASH_NAME,
        "verified": bool(verify),
        "verification": ("source read twice (read 1: "
                         + "; ".join(sorted({k.get("read_mode", "-") for k in source_info}))
                         + f"; read 2 during compression), the {HASH_NAME} hashes of both "
                         f"reads match part by part; every ZIP was extracted and its content "
                         f"compared with the source (round trip)")
                        if verify else
                        "OFF — no hashes computed during compression (byte coverage only)",
        "tools": tools_info, "source_info": source_info, "sources": sources_out,
        "source_total_bytes": sum(s["size"] for s in sources_out),
        "zip_total_bytes": sum(p["size"] for s in sources_out for p in s["parts"]),
    }
    (work / RECORD_NAME).write_text(json.dumps(record, indent=2, ensure_ascii=False),
                                  encoding="utf-8")
    jlog(f"COMPRESSION finished · {record['source_total_bytes']:,} → "
         f"{record['zip_total_bytes']:,} bytes · verification: {record['verification']}"
         + ("".join(f" | {x['name']} {HASH_NAME} {x[HASH_ALG]}" for x in sources_out)
            if verify else ""))
    clear_job_tmp()
    set_job_dir(None)
    return record


def load_record(workdir: str | Path) -> dict:
    """Read the compression record of a work folder.

    Order: `compression_record.json`; else a legacy `sikistirma_kaydi.json`
    (Turkish keys, translated); else rebuilt from the production record
    (`production_record.json` or legacy `uretim_tutanagi.json`). A translated or
    rebuilt record is saved as `compression_record.json`; legacy files are left
    untouched. Part files are checked against their recorded sizes.
    """
    import json

    from .legacy import record_en
    work = Path(workdir)
    p = work / RECORD_NAME
    legacy = work / "sikistirma_kaydi.json"
    if p.exists():
        record = record_en(json.loads(p.read_text(encoding="utf-8")))
    elif legacy.exists():
        record = record_en(json.loads(legacy.read_text(encoding="utf-8")))
        record["imported_from"] = legacy.name
        p.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    else:
        t_path = next((work / n for n in ("production_record.json", "uretim_tutanagi.json")
                       if (work / n).exists()), None)
        if t_path is None:
            raise FileNotFoundError(f"{work}: neither a compression record nor a "
                                    "production record was found")
        t = record_en(json.loads(t_path.read_text(encoding="utf-8")))
        sources = [{**{k: v for k, v in s.items() if k != "parts"},
                    "parts": [{k: v for k, v in pp.items() if k != "disc"}
                              for pp in s["parts"]]}
                   for s in t["parts"]]
        par = t.get("parameters", {})
        record = {
            "tool": t.get("tool"), "case": t.get("case"), "operator": t.get("operator", ""),
            "started": t.get("started"), "compress_seconds": t.get("duration_s"),
            "method": par.get("method"), "parallel_workers": par.get("parallel_workers"),
            "tools": t.get("tools", {}), "source_info": t.get("sources", []),
            "sources": sources,
            "source_total_bytes": sum(s["size"] for s in sources),
            "zip_total_bytes": sum(pp["size"] for s in sources for pp in s["parts"]),
            "imported_from": t_path.name,
        }
        p.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    iso_dir = work / "parts_iso"
    for s in record["sources"]:
        for pp in s["parts"]:
            f = iso_dir / pp["name"]
            if not f.exists() or f.stat().st_size != pp["size"]:
                raise RuntimeError(f"part missing or size differs: {f}")
    return record


def record_verified(record: dict | None) -> bool:
    """Whether the compression was verified. New records carry `verified`; in old
    records (no such key) it counts as verified if every source has a hash (old
    verify=True, SHA-256)."""
    if not record:
        return False
    if "verified" in record:
        return bool(record["verified"])
    return bool(record.get("sources")) and all(hash_key(s)[1] for s in record["sources"])


def record_matches_sources(record: dict, sources: list[str | Path]) -> bool:
    """Whether the record matches the given source files (path, size, modification time)."""
    have = [(Path(k["path"]).resolve(), k["size"], k.get("modified"))
            for k in record.get("source_info", [])]
    want = [(Path(x).resolve(), Path(x).stat().st_size,
             time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(Path(x).stat().st_mtime)))
            for x in sources]
    return have == want


def _part_sizes(record: dict) -> list[int]:
    return [p["size"] for s in record["sources"] for p in s["parts"]]


def disc_options(record: dict, medium_sectors: int, extra: int = 2) -> list[dict]:
    """STAGE 2 (decision) — disc count options based on the REAL compressed sizes.

    The minimum disc count is found from the lowest accepted redundancy
    (10% → 24 roots); then +1 and +2 disc options are added. In every option the
    data is balanced across the discs and the remaining free space becomes ECC.
    `roots` is the value dvdisaster will choose for that payload (based on the
    fullest disc; the others are ≥).
    """
    from .budget import balance_groups, disc_budget, min_discs
    from .capacity import layer_size, redundancy_pct, roots_for_payload
    from .durability import medium_kwargs, summary

    sizes = _part_sizes(record)
    floor = disc_budget(medium_sectors, MIN_PCT)
    n_min = min_discs(sizes, floor.data_bytes)
    out = []
    for n in range(n_min, min(len(sizes), n_min + extra) + 1):
        groups = balance_groups(sizes, floor.data_bytes, n=n)
        if len(groups) != n:
            continue
        data = [sum(sizes[j] for j in g) for g in groups]
        medium_b = medium_sectors * 2048
        disks = []
        for d in data:
            ps = (d + ISO_PAY + 2047) // 2048
            r = roots_for_payload(ps, medium_sectors)
            disks.append({"data_bytes": d, "ecc_bytes": max(0, medium_b - ps * 2048),
                          "payload_sectors": ps,
                          "roots": r, "redundancy_pct": redundancy_pct(r)})
        roots = min(x["roots"] for x in disks)
        dur = summary(roots, layer_size(medium_sectors), radial=False,
                      **medium_kwargs(medium_sectors))
        out.append({"discs": n, "groups": groups, "data_bytes": data,
                    "durability": dur,
                    "disc_details": disks, "medium_bytes": medium_b,
                    "fullest_bytes": max(data), "roots": roots,
                    "redundancy_pct": redundancy_pct(roots), "recommended": n == n_min})
    return out


def build_all_discs(sources: list[str | Path], workdir: str | Path, budget: Budget,
                    medium_sectors: int, *, label: str = "BDPACK",
                    method: str = "deflate_fast", threads: int = 8,
                    volume_bytes: int | None = None, parallel: int = 12,
                    min_chunk_mib: int = 256, max_chunk_mib: int = 512,
                    operator: str = "", verify: bool = True,
                    cb: Callback | None = None) -> list[dict]:
    """In one step: compress → (fewest discs for the budget, balanced) → produce discs.

    Intended for the CLI and tests; the GUI calls the two stages separately (the
    decision is made after compression with the real size). `volume_bytes` and
    `threads` are ignored.
    """
    from .budget import balance_groups

    record = compress_sources(sources, workdir, label=label, operator=operator,
                             method=method, parallel=parallel,
                             min_chunk_mib=min_chunk_mib, max_chunk_mib=max_chunk_mib,
                             verify=verify, cb=cb)
    try:
        groups = balance_groups(_part_sizes(record), budget.data_bytes)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    return build_discs(record, workdir, medium_sectors, groups, label=label,
                       operator=operator, min_roots=budget.roots, cb=cb)


def build_discs(record: dict, workdir: str | Path, medium_sectors: int,
                groups: list[list[int]], *, label: str | None = None,
                operator: str | None = None, min_roots: int = 8,
                cb: Callback | None = None) -> list[dict]:
    """STAGE 3 — per-disc ISO + RS03 ECC + restore kit with the chosen distribution.

    `groups`: part indices (in compression-record order), one list per disc.
    Every image fills the medium (dvdisaster -n medium size): less data means
    more ECC. Writes `production_record.json/.txt` and `discNN-aug.iso.sha1` to
    the work folder.
    """
    from . import __version__
    from .dvdisaster import parse_header
    from .iso import make_iso
    from .restorekit import write_kit

    from .tools import clear_job_tmp, set_job_dir
    work = Path(workdir)
    set_job_dir(work)
    t0 = time.time()
    jlog(f"DISC PRODUCTION started · {len(groups)} disc{'' if len(groups) == 1 else 's'} · medium {medium_sectors:,} sectors")
    label = record.get("case", "BDPACK") if label is None else label
    operator = record.get("operator", "") if operator is None else operator
    iso_dir = work / "parts_iso"
    flat = [p for s in record["sources"] for p in s["parts"]]
    part_disc = {flat[j]["name"]: di for di, g in enumerate(groups, 1) for j in g}
    if sorted(j for g in groups for j in g) != list(range(len(flat))):
        raise RuntimeError("the distribution does not contain every part exactly once")
    n = len(groups)
    global_sources = [{**{k: v for k, v in s.items() if k != "parts"},
                       "parts": [{**p, "disc": part_disc[p["name"]]}
                                    for p in s["parts"]]}
                      for s in record["sources"]]
    payload_cap = None
    results: list[dict] = []
    for i, g in enumerate(groups, 1):
        group = [iso_dir / flat[j]["name"] for j in g]
        manifest = {"format_version": 4, "tool": f"bdpack {__version__}", "case": label,
                    "disc": f"{i}/{n}", "disc_count": n,
                    "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "format": f"zip-{record.get('method', '?')}, byte-range "
                             f"parts, no multi-volume",
                    "sources": global_sources}
        kit = write_kit(work / f"restore{i:02d}", manifest)

        iso_path = work / f"disc{i:02d}.iso"
        iso_path.unlink(missing_ok=True)
        payload = group + kit
        total_payload = max(1, sum(p.stat().st_size for p in payload))
        _emit(cb, Progress(i, n, "iso", 0.0, f"Writing ISO: {iso_path.name}",
                           file=iso_path.name, bytes_total=total_payload))
        stop = threading.Event()
        threading.Thread(
            target=_poll_growth,
            kwargs=dict(path=iso_path, total=total_payload,
                        base=Progress(i, n, "iso", None), cb=cb, stop=stop,
                        every=0.25, label=iso_path.name), daemon=True).start()
        if payload_cap is None:
            from .capacity import payload_max
            payload_cap = payload_max(medium_sectors, min_roots) * 2048
        try:
            iso = make_iso(payload, iso_path, label, max_bytes=payload_cap)
        finally:
            stop.set()
        iso_hash = _hash_file(iso_path, cb, Progress(i, n, "iso", None), iso_path.name)

        # Rename instead of copying: dvdisaster -c grows the image in place; the ISO
        # content stays unchanged as the first sectors of the image (iso hash).
        aug_path = work / f"disc{i:02d}-aug.iso"
        aug_path.unlink(missing_ok=True)
        os.replace(iso_path, aug_path)
        _emit(cb, Progress(i, n, "ecc", 0.0, f"ECC: {aug_path.name}",
                           file=aug_path.name))
        _popen([resolve("dvdisaster"), "-i", str(aug_path), "-mRS03",
                "-n", str(medium_sectors), "-c"],
               ECC_PCT, Progress(i, n, "ecc", None), cb,
               bytes_total=medium_sectors * 2048, file_name=aug_path.name)
        payload_sectors = (iso.bytes + 2047) // 2048
        hdr = parse_header(aug_path, sector=payload_sectors)
        roots = hdr["eccBytes"]
        if roots < min_roots:
            raise RuntimeError(f"disc{i:02d}: roots {roots} < minimum {min_roots}")
        aug_bytes = aug_path.stat().st_size
        if aug_bytes > medium_sectors * 2048:
            raise RuntimeError(f"disc{i:02d}: image larger than the medium ({aug_bytes:,} bytes)")
        aug_hash = _hash_file(aug_path, cb, Progress(i, n, "ecc", None), aug_path.name)
        _emit(cb, Progress(i, n, "ecc", None, "Computing durability metrics",
                           file=aug_path.name))
        dur = _durability(roots, int(hdr["sectorsPerLayer"]), work / f"disc{i:02d}",
                          f"Disc {i}/{n}", payload_sectors=payload_sectors,
                          medium_sectors=medium_sectors)
        for w in dur.get("warnings", []):
            jlog(f"⚠ disc {i}: {w}")
        (work / f"{aug_path.name}.sha256").unlink(missing_ok=True)   # side file of an older version
        (work / f"{aug_path.name}.{HASH_ALG}").write_text(
            f"{aug_hash} *{aug_path.name}\n", encoding="ascii")
        results.append({
            "disc": i, "disc_total": n,
            "zip": {"bytes": sum(p.stat().st_size for p in group),
                    "parts": [p.name for p in group]},
            "iso": {"bytes": iso.bytes, "sectors": iso.sectors, HASH_ALG: iso_hash},
            "ecc": {"roots": roots, "image_sectors": aug_bytes // 2048,
                    "bytes": aug_bytes,
                    "header": {k: (v if isinstance(v, (int, float, str)) else str(v))
                               for k, v in hdr.items()}},
            "durability": dur,
            "path": str(aug_path),
            "seconds": time.time() - t0,
            HASH_ALG: aug_hash,
        })

    _write_production_record(work, {
        "tool": f"bdpack {__version__}",
        "case": label, "operator": operator,
        "started": record.get("started", "-"),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "duration_s": round(record.get("compress_seconds", 0) + time.time() - t0, 1),
        "parameters": {"method": record.get("method"),
                         "parallel_workers": record.get("parallel_workers"),
                         "medium_sectors": medium_sectors, "disc_count": n,
                         "min_roots": min_roots,
                         "distribution": "balanced (by real size after compression); "
                                         "free space ECC"},
        "tools": record.get("tools", {}),
        "sources": record.get("source_info", []),
        "parts": global_sources,
        "discs": results,
        "durability_sources": _durability_sources(),
        "verification": f"Compression: {record.get('verification', '-')}. The "
                        f"{HASH_NAME} hash of every image is in its .{HASH_ALG} file.",
    })
    for r in results:
        jlog(f"disc {r['disc']}/{r['disc_total']} · {Path(r['path']).name} · "
             f"roots {r['ecc']['roots']} · {HASH_NAME} {r[HASH_ALG]}")
    jlog("DISC PRODUCTION finished · record: production_record.txt")
    clear_job_tmp()
    set_job_dir(None)
    return results


def _durability(roots: int, layer: int, stem: Path, title: str,
                payload_sectors: int | None = None,
                medium_sectors: int | None = None) -> dict:
    """Disc durability metrics + recoverability chart + disc map (PNG).

    An error does not stop production; "could not be computed" and the reason
    are written to the record.
    """
    from .durability import chart_png, disc_map, medium_kwargs, summary
    mk = medium_kwargs(medium_sectors)

    try:
        d = summary(roots, layer, full=True, payload_sectors=payload_sectors, **mk)
    except Exception as exc:  # numpy missing, etc.
        jlog(f"durability: full model could not be computed ({exc}); exact metrics only")
        try:
            d = summary(roots, layer, radial=False, payload_sectors=payload_sectors, **mk)
            d["model_error"] = str(exc)
        except Exception as exc2:
            return {"error": str(exc2), "warnings": []}
    for key, suffix, fn, t in (
            ("chart", "-recoverability.png", chart_png,
             f"{title} — recoverability (RS03 roots {roots})"),
            ("disc_map", "-disc-map.png", disc_map,
             f"{title} — durability map (RS03 roots {roots})")):
        png = stem.with_name(stem.name + suffix)
        try:
            if fn(d, png, t):
                d[key] = png.name
        except Exception as exc:
            jlog(f"durability {key} could not be written: {exc}")
    return d


def _durability_sources() -> list[dict]:
    from .durability import SOURCES
    return SOURCES


def _write_production_record(work: Path, t: dict) -> None:
    """Production record to attach to the report: JSON (machine) + TXT (human)."""
    import json

    (work / "production_record.json").write_text(
        json.dumps(t, indent=2, ensure_ascii=False), encoding="utf-8")
    L = [
        "BDPACK PRODUCTION RECORD",
        "=" * 60,
        f"Tool          : {t['tool']}",
        f"Case / label  : {t['case']}",
        f"Operator      : {t['operator'] or '-'}",
        f"Started       : {t['started']}",
        f"Finished      : {t['finished_at']}  ({t['duration_s'] / 60:.1f} min)",
        "",
        "TOOLS USED",
    ]
    for k, v in t["tools"].items():
        L.append(f"  {k:10}: {v.get('version', '-')}")
        a, h = hash_key(v)
        L.append(f"  {'':10}  {v.get('path', '-')}  {hash_name(a)} {h or '-'}")
    L += ["", "SOURCE FILES"]
    for s in t["sources"]:
        L.append(f"  {s['path']}")
        L.append(f"    {s['size']:,} bytes · modified {s['modified']}")
        a, h = hash_key(s)
        L.append(f"    {hash_name(a)} {h or 'not computed (verification off)'}"
                 + (f" · read 1 {s['read_mode']}" if s.get("read_mode") else ""))
    L += ["", "PARTS (name · disc · range · raw and zip hash)"]
    for s in t["parts"]:
        for p in s["parts"]:
            L.append(f"  {p['name']}  disc {p['disc']}  {p['offset']:,}+{p['length']:,}")
            a, h = hash_key(p, "raw_")
            if h:
                L.append(f"    {hash_name(a)} raw {h}  zip {hash_key(p, 'zip_')[1] or '-'}")
    L += ["", "DISCS"]
    for d in t["discs"]:
        L.append(f"  Disc {d['disc']}/{d['disc_total']}: {Path(d['path']).name}  "
                 f"{d['ecc']['bytes']:,} bytes · RS03 roots {d['ecc']['roots']}")
        a, h = hash_key(d)
        ia, ih = hash_key(d["iso"])
        L.append(f"    image {hash_name(a)} {h}")
        L.append(f"    ISO   {hash_name(ia)} {ih} ({d['iso']['sectors']:,} sectors)")
    L += ["", "DURABILITY (per disc; which damage can be repaired)"]
    from .durability import report_lines
    for d in t["discs"]:
        dy = d.get("durability") or {}
        L.append(f"  Disc {d['disc']}/{d['disc_total']}: {Path(d['path']).name}")
        if "exact" in dy:
            L += report_lines(dy)
            if dy.get("model_error"):
                L.append(f"    Model could not be computed: {dy['model_error']}")
            if dy.get("chart"):
                L.append(f"    Recoverability chart: {dy['chart']}")
            if dy.get("disc_map"):
                L.append(f"    Disc map            : {dy['disc_map']}")
        else:
            L.append(f"    could not be computed: {dy.get('error', 'no record')}")
    if any("exact" in (d.get("durability") or {}) for d in t["discs"]):
        from .durability import sources_lines
        L += ["", "SOURCES (durability calculations)"] + sources_lines()
    L += ["", "VERIFICATION", f"  {t['verification']}", ""]
    (work / "production_record.txt").write_text("\r\n".join(L), encoding="utf-8-sig")


def build_and_burn(sources, workdir, budget, medium_sectors, device: str,
                   *, cb: Callback | None = None, allow_rewritable: bool = False,
                   **kw) -> dict:
    """Produces, burns to disc, reads back and verifies."""
    from .burn import verify_disc, write_image

    result = build_disc(sources, workdir, budget, medium_sectors, cb=cb, **kw)
    _emit(cb, Progress(kw.get("disc", 1), kw.get("disc_total", 1), "burn", 0.0,
                       f"burning {device}"))
    write_image(device, result["path"], allow_rewritable=allow_rewritable)
    _emit(cb, Progress(kw.get("disc", 1), kw.get("disc_total", 1), "burn", 1.0,
                       "burn done"))
    ok, msg = verify_disc(device, result["path"], Path(workdir) / "verify")
    _emit(cb, Progress(kw.get("disc", 1), kw.get("disc_total", 1), "verify",
                       1.0 if ok else 0.0, msg))
    result["verify"] = {"ok": ok, "message": msg}
    return result
