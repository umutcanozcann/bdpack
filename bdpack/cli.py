"""bdpack command line — runs the end-to-end pipeline with the real tools.

Examples:
    python -m bdpack.cli probe  --input D:/delil/x.bin
    python -m bdpack.cli build  --input D:/delil/x.bin --out D:/is --medium CD
    python -m bdpack.cli verify --image D:/is/disc01-aug.iso
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .budget import disc_budget
from .capacity import MEDIA, redundancy_pct
from .compress import make_zip, probe_methods
from .tools import HASH_NAME, HASH_ALG
from .dvdisaster import augment, verify
from .parallel import parallel_zip
from .tools import slice_file
from .iso import BudgetExceeded, make_iso


def _fmt(n: float) -> str:
    for u, k in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if abs(n) >= k:
            return f"{n / k:.2f} {u}"
    return f"{int(n)} B"


def cmd_probe(a: argparse.Namespace) -> int:
    for p in a.input:
        print(f"\n== {p}")
        stats = probe_methods(p, sample_mib=a.sample_mib)
        for m, s in stats.items():
            if "error" in s:
                print(f"  {m:8}: ERROR {s['error'][:80]}")
            else:
                print(f"  {m:8}: ratio {s['ratio']:.3f} · {s['mbps']:.1f} MB/s "
                      f"({s['sample_bytes'] / 1e6:.0f} MB sample, {s['seconds']:.1f} s)")
    return 0


def cmd_build(a: argparse.Namespace) -> int:
    """Same engine as the GUI: build_all_discs (kit + record + round-trip verification)."""
    import os

    from .pipeline import build_all_discs, disc_title

    medium = MEDIA[a.medium]
    budget = disc_budget(medium, a.redundancy, iso_overhead_mib=a.iso_overhead)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    print(f"Medium {a.medium}: {medium:,} sectors · target {a.redundancy}% → roots {budget.roots} "
          f"({redundancy_pct(budget.roots):.2f}%) · data budget {_fmt(budget.data_bytes)}")
    state = {"t": 0.0, "stage": None}

    def cb(p) -> None:
        now = time.time()
        if p.stage != state["stage"] or now - state["t"] >= 10 or (p.fraction or 0) >= 1.0:
            state["t"], state["stage"] = now, p.stage
            pct = f"{(p.fraction or 0) * 100:5.1f}%" if p.fraction is not None else "  …  "
            print(f"  [{p.stage:5}] disc {p.disc}/{p.disc_total} {pct} · {p.line[:100]}",
                  flush=True)

    t0 = time.time()
    res = build_all_discs(a.input, out / "work", budget, medium, label=a.label,
                          method=a.method, threads=a.threads,
                          parallel=a.parallel or max(1, (os.cpu_count() or 4) - 2),
                          operator=a.operator, cb=cb,
                          parity=None if a.parity == "auto" else int(a.parity))
    for d in res:
        print(f"{disc_title(d)}: {d['path']} · {_fmt(d['ecc']['bytes'])} · "
              f"roots {d['ecc']['roots']} · {HASH_NAME} {d[HASH_ALG]}")
    if a.verify:
        for d in res:
            ok, tail = verify(Path(d["path"]))
            print(f"dvdisaster verification {disc_title(d)}: {'OK' if ok else 'ERROR'}")
            if not ok:
                print(tail)
                return 4
    print(f"Total {time.time() - t0:.0f} s · record: {out / 'work' / 'production_record.txt'}")
    return 0


def cmd_slice(a: argparse.Namespace) -> int:
    start = int(a.start_gib * 1024**3)
    size = int(a.size_gib * 1024**3)
    last = [0.0]

    def cb(done: int, total: int) -> None:
        pct = 100.0 * done / max(total, 1)
        if pct - last[0] >= 5:
            last[0] = pct
            print(f"  copying: {pct:.0f}% ({done / 1e9:.2f} GB)", flush=True)

    out = slice_file(a.input, a.out, start, size, cb=cb)
    print(f"written: {out} ({out.stat().st_size:,} bytes)")
    return 0


def cmd_chunk(a: argparse.Namespace) -> int:
    """Splits the source into parallel ZIP parts (disc payload preparation)."""
    from pathlib import Path as _P

    out = _P(a.out)
    last = [0.0]

    def cb(done: int, total: int) -> None:
        pct = 100.0 * done / max(total, 1)
        if pct - last[0] >= 2:
            last[0] = pct
            print(f"  compressing: {pct:.0f}% ({done / 1e9:.2f} / {total / 1e9:.2f} GB)",
                  flush=True)

    chunks = parallel_zip(a.input, out, workers=a.workers, method=a.method,
                          volume_bytes=int(a.volume_gib * 1024**3) if a.volume_gib else None,
                          min_chunk=a.chunk_mib * 1024 * 1024, cb=cb,
                          resume=a.resume, retries=a.retries)
    total_zip = sum(c.zip_bytes for c in chunks)
    print(f"{len(chunks)} parts · ZIP total {total_zip / 1e9:.2f} GB · "
          f"source {_P(a.input).stat().st_size / 1e9:.2f} GB")
    for c in chunks:
        print(f"  {c.index:02d}: {c.start / 1e9:7.2f}–{c.end / 1e9:7.2f} GB → "
              f"{c.zip_bytes / 1e9:6.2f} GB ({len(c.parts)} files)")
    return 0


def cmd_assemble(a: argparse.Namespace) -> int:
    """Builds a disc image from existing ZIP parts (does not recompress)."""
    from .tools import hash_file

    medium = MEDIA[a.medium]
    budget = disc_budget(medium, a.redundancy, iso_overhead_mib=a.iso_overhead)
    files = []
    for pattern in a.parts:
        p = Path(pattern)
        if p.is_dir():
            files.extend(sorted(p.glob("chunk*.zip.*")))
        else:
            files.extend(sorted(Path().glob(pattern)))
    files = [f for f in files if f.exists()]
    if not files:
        print("no parts found")
        return 1
    total = sum(f.stat().st_size for f in files)
    print(f"{len(files)} parts · total {_fmt(total)} · budget {_fmt(budget.data_bytes)}")
    if total > budget.data_bytes:
        print("!! parts exceed the budget; select fewer parts")
        return 2

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    iso_path = out / "disc.iso"
    iso = make_iso(files, iso_path, a.label, max_bytes=budget.payload_bytes)
    print(f"[1/3] ISO: {_fmt(iso.bytes)} ({iso.sectors:,} sectors)")

    aug_path = out / "disc-aug.iso"
    aug = augment(iso.path, aug_path, medium)
    print(f"[2/3] ECC: roots {aug.roots} · {aug.redundancy_pct:.2f}% · "
          f"{_fmt(aug_path.stat().st_size)}")

    ok, tail = verify(aug_path, quick=True)
    print(f"[3/3] Header test (-tq): {'OK' if ok else 'ERROR'}")
    digest = hash_file(aug_path)
    (out / "manifest.json").write_text(json.dumps({
        "medium": a.medium, "medium_sectors": medium, "roots": aug.roots,
        "parts": [f.name for f in files], "parts_bytes": total,
        "iso": {"bytes": iso.bytes, "sectors": iso.sectors},
        "augmented": {"bytes": aug_path.stat().st_size, HASH_ALG: digest},
    }, indent=2), encoding="utf-8")
    print(f"Image {HASH_NAME}: {digest}")
    print(f"Output: {aug_path}")
    return 0 if ok else 4


def cmd_rebuild(a: argparse.Namespace) -> int:
    """Rebuilds the lost data discs of a set from the other images."""
    from .parity import parity_of, rebuild
    from .restore import IsoImage, disc_of, read_manifest

    data, par = {}, {}
    for p in a.images:
        img = IsoImage(p)
        m = read_manifest(img)
        img.close()
        k = parity_of(m)
        if k:
            par[k[0]] = p
        else:
            data[disc_of(m)[0]] = p
    made = rebuild(data, par, a.out)
    for i, p in sorted(made.items()):
        print(f"disc {i} rebuilt, {HASH_NAME} OK: {p}")
    if not made:
        print("no data disc is missing")
    return 0


def cmd_verify(a: argparse.Namespace) -> int:
    ok, tail = verify(a.image)
    print(("OK\n" if ok else "ERROR\n") + tail)
    return 0 if ok else 4


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # when output is redirected to a file/pipe, Windows cp1252 crashes on non-ASCII characters
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="bdpack")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", help="measure compression ratio/speed")
    p.add_argument("--input", nargs="+", required=True)
    p.add_argument("--sample-mib", type=int, default=32)
    p.set_defaults(func=cmd_probe)

    b = sub.add_parser("build", help="read 1 SHA-1 → ZIP + read 2 → comparison → ISO → ECC (disc set)")
    b.add_argument("--input", nargs="+", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--medium", default="BD", choices=sorted(MEDIA))
    b.add_argument("--redundancy", type=float, default=20.0,
                   help="target redundancy %% (if the disc is not full, the remaining space becomes ECC)")
    b.add_argument("--iso-overhead", type=int, default=32)
    b.add_argument("--method", default="deflate_fast",
                   choices=["deflate_ultra", "deflate", "deflate_fast", "store"],
                   help="Windows Explorer and the on-disc kit only open Deflate/Store")
    b.add_argument("--threads", type=int, default=8)
    b.add_argument("--parallel", type=int, default=0, help="concurrent 7z processes (0: cores-2)")
    b.add_argument("--label", default="BDPACK")
    b.add_argument("--operator", default="", help="name / registry no. to write into the record")
    b.add_argument("--verify", action="store_true",
                   help="verify every image with dvdisaster -t when done")
    b.add_argument("--parity", default="0",
                   help="parity discs to add: a number, or 'auto' (1 per 7 data discs)")
    b.set_defaults(func=cmd_build)

    r = sub.add_parser("rebuild", help="rebuild lost data discs from the other images + parity")
    r.add_argument("--images", nargs="+", required=True, help="all remaining (repaired) images")
    r.add_argument("--out", required=True)
    r.set_defaults(func=cmd_rebuild)

    ch = sub.add_parser("chunk", help="produce parallel ZIP parts")
    ch.add_argument("--input", required=True)
    ch.add_argument("--out", required=True)
    ch.add_argument("--workers", type=int, default=8)
    ch.add_argument("--chunk-mib", type=int, default=2048)
    ch.add_argument("--method", default="lzma", choices=["lzma", "deflate", "ppmd"])
    ch.add_argument("--volume-gib", type=float, default=3.0)
    ch.add_argument("--resume", action="store_true", help="skip finished parts")
    ch.add_argument("--retries", type=int, default=1)
    ch.set_defaults(func=cmd_chunk)

    sl = sub.add_parser("slice", help="copy a byte range from the source")
    sl.add_argument("--input", required=True)
    sl.add_argument("--out", required=True)
    sl.add_argument("--start-gib", type=float, default=0.0)
    sl.add_argument("--size-gib", type=float, required=True)
    sl.set_defaults(func=cmd_slice)

    asm = sub.add_parser("assemble", help="build a disc image from existing parts")
    asm.add_argument("--parts", nargs="+", required=True)
    asm.add_argument("--out", required=True)
    asm.add_argument("--medium", default="BD", choices=sorted(MEDIA))
    asm.add_argument("--redundancy", type=float, default=10.0)
    asm.add_argument("--iso-overhead", type=int, default=32)
    asm.add_argument("--label", default="BDPACK")
    asm.set_defaults(func=cmd_assemble)

    v = sub.add_parser("verify", help="verify an augmented image")
    v.add_argument("--image", required=True)
    v.set_defaults(func=cmd_verify)

    a = ap.parse_args(argv)
    try:
        return a.func(a)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
