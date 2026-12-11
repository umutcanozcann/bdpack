"""Real ZIP creation and compression measurement (7-Zip)."""
from __future__ import annotations

import os
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .tools import new_hash, resolve, run, winpath

MIB = 1024 * 1024

METHODS = {
    "lzma": ["-mm=LZMA", "-mx=9", "-md=64m"],          # highest ratio, slow
    "lzma_fast": ["-mm=LZMA", "-mx=5", "-md=32m"],     # ~1.5x faster, same ratio
    # Deflate (method 8): opened by Windows Explorer, .NET ZipFile and tar.
    # Default is "deflate_fast" (mx5); "deflate" (mx9) is optional. Measurement
    # (2026-11-28, 256 MiB spread over a UFED ZIP): mx9 shrinks only 0.44% more
    # and is ~7x slower:
    #   mx5 ratio 0.5741 · 17.5 s | mx9 0.5716 · 127.5 s | ultra 0.5716 · 1046.8 s
    # Ultra (fb258, 15 passes) was no smaller than mx9 and 8x slower: not used in the GUI.
    "deflate_ultra": ["-mm=Deflate", "-mx=9", "-mfb=258", "-mpass=15"],
    "deflate": ["-mm=Deflate", "-mx=9"],
    "deflate_fast": ["-mm=Deflate", "-mx=5"],
    "store": ["-mx=0"],                                # no compression (for measurement)
    "ppmd": ["-mm=PPMd", "-mx=9"],
}


@dataclass
class ZipResult:
    path: Path                 # first part (single file if volume_bytes is None)
    bytes: int
    digest: str                 # SHA-1 (tools.HASH_ALG)
    method: str
    seconds: float
    parts: list[Path] = field(default_factory=list)
    source_bytes: int = 1

    @property
    def ratio(self) -> float:
        return self.bytes / max(self.source_bytes, 1)


def make_zip(sources: list[str | Path], out: str | Path, method: str = "lzma",
             threads: int = 8, volume_bytes: int | None = None) -> ZipResult:
    """Collect the sources into a ZIP; split into volumes (`.zip.001`, …) if
    `volume_bytes` is given.

    Splitting avoids the 4 GiB file-size limit of ISO9660/Joliet.
    """
    if method not in METHODS:
        raise ValueError(f"unknown method: {method}")
    out = Path(out)
    for old in [out, *out.parent.glob(out.name + ".*")]:
        old.unlink(missing_ok=True)
    exe = resolve("7z")
    args = [exe, "a", "-tzip", "-y", f"-mmt={threads}", *METHODS[method]]
    if volume_bytes:
        args.append(f"-v{int(volume_bytes)}b")
    args.append(winpath(out))
    args += [winpath(s) for s in sources]
    t0 = time.time()
    run(args)
    dt = time.time() - t0
    parts = sorted(out.parent.glob(out.name + ".*")) if volume_bytes else [out]
    total = sum(p.stat().st_size for p in parts)
    h = new_hash()
    for part in parts:
        with open(part, "rb") as f:
            for block in iter(lambda: f.read(8 * 1024 * 1024), b""):
                h.update(block)
    digest = h.hexdigest()
    return ZipResult(path=parts[0], bytes=total, digest=digest, method=method,
                     seconds=dt, parts=parts,
                     source_bytes=sum(Path(s).stat().st_size for s in sources))


PROBE_WINDOWS = 64


def probe(path: str | Path, method: str, sample_mib: int = 64) -> dict:
    """Sample `PROBE_WINDOWS` windows spread evenly over the file and measure
    ratio and speed.

    Why many windows: in UFED/FFS containers compressibility varies a lot from
    region to region (in a real 56.3 GB UFED ZIP, 16 ranges of 3.52 GB
    compressed with LZMA anywhere between 0.06 and 0.98). A few windows such as
    head/middle/tail badly misestimate the ratio. The result is still an
    **estimate**; the exact value is measured during production.
    """
    p = Path(path)
    size = p.stat().st_size
    take = min(sample_mib * MIB, size)
    from .tools import job_tmp
    base_tmp = job_tmp()                       # stay inside the job folder if there is one
    if base_tmp is not None:
        base_tmp.mkdir(parents=True, exist_ok=True)
    tmpdir = Path(tempfile.mkdtemp(prefix="bdpack-probe-",
                                   dir=str(base_tmp) if base_tmp else None))
    sample = tmpdir / "sample.bin"
    n = max(1, min(PROBE_WINDOWS, take // (64 * 1024) or 1))
    per = max(1, take // n)
    with open(p, "rb") as src, open(sample, "wb") as dst:
        for k in range(n):
            off = 0 if n == 1 else (size - per) * k // (n - 1)
            src.seek(max(0, off))
            dst.write(src.read(per))
    out = tmpdir / "probe.zip"
    sample_bytes = sample.stat().st_size
    res = make_zip([sample], out, method=method)
    ratio = res.bytes / max(sample_bytes, 1)
    mbps = (sample_bytes / MIB) / max(res.seconds, 1e-6)
    for f in (sample, out):
        try:
            f.unlink()
        except OSError:
            pass
    try:
        os.rmdir(tmpdir)
    except OSError:
        pass
    return {"ratio": ratio, "mbps": mbps, "seconds": res.seconds,
            "sample_bytes": sample_bytes}


def probe_methods(path: str | Path, sample_mib: int = 64) -> dict[str, dict]:
    """Only the Windows-compatible method (Deflate) is measured; LZMA was removed."""
    out: dict[str, dict] = {}
    for m in ("deflate",):
        try:
            out[m] = probe(path, m, sample_mib)
        except Exception as exc:  # noqa: BLE001 - reported if tool/method is missing
            out[m] = {"error": str(exc)}
    return out
