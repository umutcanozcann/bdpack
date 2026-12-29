"""GUI background workers (QThread) — long jobs without freezing the UI."""
from __future__ import annotations

import traceback
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from ..compress import probe_methods
from ..i18n import _, pgettext
from ..tools import is_cancel


class ProbeWorker(QThread):
    """Measures the Deflate/LZMA ratio and speed for each source."""

    one = Signal(str, dict)      # (path, {"deflate": {...}, "lzma": {...}})
    failed = Signal(str, str)    # (path, error)
    finished_all = Signal()

    def __init__(self, paths: list[str], sample_mib: int = 32, parent=None):
        super().__init__(parent)
        self.paths = paths
        self.sample_mib = sample_mib

    def run(self) -> None:
        for p in self.paths:
            try:
                self.one.emit(p, probe_methods(p, sample_mib=self.sample_mib))
            except Exception as exc:  # noqa: BLE001
                self.failed.emit(p, f"{exc}")
                traceback.print_exc()
            from ..tools import log_exception
            log_exception(type(self).__name__)
        self.finished_all.emit()


class HashWorker(QThread):
    """Computes the digest (SHA-1) of the source files in the background."""

    one = Signal(str, str)
    finished_all = Signal()

    def __init__(self, paths: list[str], parent=None):
        super().__init__(parent)
        self.paths = paths

    def run(self) -> None:
        from ..tools import hash_file

        for p in self.paths:
            if Path(p).exists():
                self.one.emit(p, hash_file(p))
        self.finished_all.emit()


class BuildWorker(QThread):
    """Real build: ZIP → ISO → ECC (and, if requested, burning + verification)."""

    progress = Signal(object)      # pipeline.Progress
    finished_build = Signal(dict)
    failed = Signal(str)

    def __init__(self, sources, workdir, budget, medium, *, label="BDPACK",
                 method="lzma", threads=8, volume_bytes=None,
                 disc=1, disc_total=1, parallel=0, operator="", parent=None):
        super().__init__(parent)
        self.args = dict(sources=list(sources), workdir=str(workdir), budget=budget,
                         medium_sectors=medium, label=label, method=method,
                         threads=threads, volume_bytes=volume_bytes,
                         disc=disc, disc_total=disc_total, parallel=parallel,
                         operator=operator)

    def run(self) -> None:
        from ..pipeline import build_all_discs

        try:
            args = dict(self.args)
            args.pop("disc", None)
            args.pop("disc_total", None)
            res = build_all_discs(cb=self.progress.emit, **args)
            self.finished_build.emit({"discs": res})
        except Exception as exc:  # noqa: BLE001
            if is_cancel(exc):
                self.finished_build.emit({"cancelled": True})
                return
            traceback.print_exc()
            from ..tools import log_exception
            log_exception(type(self).__name__)
            self.failed.emit(str(exc))


class VerifyWorker(QThread):
    """Re-verifies every built image: digest (against the recorded value; SHA-1, or
    SHA-256 for older jobs) +
    `dvdisaster -t` (ECC self-test; may take long on a large image)."""

    one = Signal(int, dict)        # (disc no, {"sha_ok", "ecc_ok", "detail"})
    done = Signal()

    def __init__(self, discs: list[dict], parent=None):
        super().__init__(parent)
        self.discs = list(discs)

    def run(self) -> None:
        from ..dvdisaster import verify
        from ..tools import hash_name, hash_file, hash_key

        for d in self.discs:
            res = {"sha_ok": None, "ecc_ok": None, "detail": ""}
            try:
                alg, want = hash_key(d)
                self.one.emit(d["disc"], {**res, "detail": _("computing {alg}…").format(
                    alg=hash_name(alg))})
                res["sha_ok"] = bool(want) and hash_file(d["path"], alg) == want
                self.one.emit(d["disc"], {**res, "detail": _("dvdisaster -t running…")})
                ok, tail = verify(Path(d["path"]))
                res["ecc_ok"] = ok
                res["detail"] = tail.splitlines()[-1][:120] if tail else ""
            except Exception as exc:  # noqa: BLE001
                res["detail"] = _("error: {error}").format(error=exc)[:160]
            self.one.emit(d["disc"], res)
        self.done.emit()


class CompressWorker(QThread):
    """Stage 1: verified parallel Deflate ZIP (two reads + round trip, SHA-1)."""

    progress = Signal(object)
    finished_ok = Signal(dict)     # compression record
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, sources, workdir, *, label="BDPACK", operator="", parallel=8,
                 method="deflate_fast", parent=None):
        super().__init__(parent)
        self.args = dict(sources=list(sources), workdir=str(workdir), label=label,
                         operator=operator, parallel=parallel, method=method)

    def run(self) -> None:
        from ..pipeline import compress_sources

        try:
            a = self.args
            record = compress_sources(a["sources"], a["workdir"], label=a["label"],
                                     operator=a["operator"], parallel=a["parallel"],
                                     method=a["method"], verify=True,
                                     cb=self.progress.emit)
            self.finished_ok.emit(record)
        except Exception as exc:  # noqa: BLE001
            if is_cancel(exc):
                self.cancelled.emit()
                return
            traceback.print_exc()
            from ..tools import log_exception
            log_exception(type(self).__name__)
            self.failed.emit(str(exc))


class DiscsWorker(QThread):
    """Stage 3: per-disc ISO + RS03 ECC + kit + record with the chosen distribution."""

    progress = Signal(object)
    finished_ok = Signal(list)     # per-disc results
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, record, workdir, medium, groups, *, min_roots=24, parity=0,
                 resume=False, parent=None):
        super().__init__(parent)
        self.parity, self.resume = parity, resume
        self.record, self.workdir, self.medium = record, str(workdir), medium
        self.groups, self.min_roots = groups, min_roots

    def run(self) -> None:
        from ..pipeline import build_discs

        try:
            res = build_discs(self.record, self.workdir, self.medium, self.groups,
                              min_roots=self.min_roots, parity=self.parity,
                              resume=self.resume,
                              cb=self.progress.emit)
            self.finished_ok.emit(res)
        except Exception as exc:  # noqa: BLE001
            if is_cancel(exc):
                self.cancelled.emit()
                return
            traceback.print_exc()
            from ..tools import log_exception
            log_exception(type(self).__name__)
            self.failed.emit(str(exc))


class DiscReadWorker(QThread):
    """Restore page: adaptive disc read (or an existing image) → dvdisaster -t → -f.

    `source`: ("drive", "K:") | ("image", path) | ("sim", SimulatedSource).
    The live sector map is `self.map` (numpy, shared with the GUI timer).
    """

    stats = Signal(object)          # discread.Stats
    status = Signal(str)            # one-line status (layout, dvdisaster progress …)
    layout_ready = Signal(object)   # discread.Layout + source name
    fix_progress = Signal(dict)     # dvdisaster -f: pct, rebuilt, total, elapsed_s, eta_s, threads
    finished_read = Signal(dict)
    failed = Signal(str)

    def __init__(self, source: tuple, out_dir: str | Path, *, stop_when_repairable: bool = True,
                 max_retries: int = 3, threads: int | None = None, parent=None):
        super().__init__(parent)
        import threading
        self.threads = threads                    # dvdisaster -f -x (None: all processors)
        self.source, self.out_dir = source, Path(out_dir)
        self.stop_when_repairable, self.max_retries = stop_when_repairable, max_retries
        self.stop_event = threading.Event()
        self.map = None
        self.reader = None

    def stop(self) -> None:
        self.stop_event.set()

    def _fix_progress_cb(self):
        """Status lines from dvdisaster -f, plus live map colouring: RS03 repairs the
        ECC blocks in order (rs03-fix.c: percent = 1000·s/sectorsPerLayer), so at p %
        every lost sector whose block index (sector mod layer) lies below p is rebuilt.
        These marks are tentative until dvdisaster reports success."""
        import re
        import time

        import numpy as np

        from .. import discread as R
        m = self.map
        L = (self.reader.lay.layer if self.reader is not None and self.reader.lay.layer
             else (m.size // R.GF if m is not None and m.size % R.GF == 0 else None))
        done = [0]
        total = int(np.count_nonzero(m == R.MISSING)) if m is not None else 0
        rebuilt = [0]
        t0 = time.monotonic()
        threads = self.threads or R.cpu_threads()
        self.fix_progress.emit({"pct": 0.0, "rebuilt": 0, "total": total, "elapsed_s": 0.0,
                                "eta_s": None, "threads": threads})

        def cb(line: str) -> None:
            self.status.emit(line)
            g = re.search(r"Ecc progress:\s*([\d.]+)%", line)
            if not g:
                return
            pct = float(g.group(1))
            if m is not None and L:
                upto = min(L, int(pct / 100.0 * L))
                if upto > done[0]:
                    idx = np.flatnonzero(m == R.MISSING)
                    sel = idx[(idx % L >= done[0]) & (idx % L < upto)]
                    m[sel] = R.REPAIRED
                    rebuilt[0] += sel.size
                    done[0] = upto
            el = time.monotonic() - t0
            # remaining time only from the measured rate (elapsed ÷ done × left)
            eta = el * (100.0 - pct) / pct if pct >= 1.0 else None
            self.fix_progress.emit({"pct": pct, "rebuilt": rebuilt[0], "total": total,
                                    "elapsed_s": el, "eta_s": eta, "threads": threads})
        return cb

    def run(self) -> None:
        import time

        import numpy as np

        from .. import discread as R
        from ..restore import IsoImage, disc_of, read_manifest
        try:
            kind, arg = self.source
            self.out_dir.mkdir(parents=True, exist_ok=True)
            if kind == "image":
                image = Path(arg)
                self.status.emit(_("Testing the image with dvdisaster -t …"))
                t = R.dvd_test(image, self.status.emit)
                n = image.stat().st_size // R.SECTOR
                self.map = np.full(n, R.GOOD, np.uint8)
                for a, b in t["missing_ranges"]:
                    self.map[a:b + 1] = R.MISSING
                R.apply_test_result(self.map, t["crc_sectors"])
                stats = None
            else:
                src = R.DriveSource(arg) if kind == "drive" else arg
                for line in getattr(src, "mount_log", []):
                    self.status.emit(_("mount assist: {line}").format(line=line))
                # no read on the disc before pass 1: size from the capacity, RS03
                # parameters later from the sectors read (scratched lead-in safe)
                lay = R.quick_layout(src) if kind == "drive" else R.detect_layout(src)
                if kind == "drive":
                    self.status.emit(_("Drive locked for exclusive access — Windows cannot "
                                       "touch it while reading")
                                     if getattr(src, "locked", False) else
                                     _("Exclusive drive lock was refused — Windows may still "
                                       "access the drive"))
                self.layout_ready.emit((lay, src.name))
                stamp = time.strftime("%Y%m%d_%H%M%S")
                image = self.out_dir / f"read_{stamp}.iso"
                # a real drive: latency-triggered leap sweep, then layer fill until
                # repairable; a simulated disc keeps the classic three passes
                self.reader = R.Reader(src, image, lay, cb=self.stats.emit, stop=self.stop_event,
                                       stop_when_repairable=self.stop_when_repairable,
                                       max_retries=self.max_retries,
                                       strategy="leap" if kind == "drive" else "classic")
                self.map = self.reader.map
                stats = self.reader.run()
                if kind == "drive":
                    src.close()
                if self.reader.drive_refused:
                    self.finished_read.emit({"image": str(image), "stopped": True,
                                             "refused": self.reader.drive_refused})
                    return
                if self.stop_event.is_set():
                    self.finished_read.emit({"image": str(image), "stopped": True})
                    return
                if not stats.repairable:
                    # dvdisaster -f is only started once every ECC block is within roots
                    self.finished_read.emit({"image": str(image), "stopped": True,
                                             "not_repairable": True, "stats": stats})
                    return
                t = {"crc_sectors": []}          # dvdisaster -f reports CRC errors itself
            self.status.emit(_("Repairing with dvdisaster -f …"))
            t_fix = time.monotonic()
            fix = R.dvd_fix(image, self._fix_progress_cb(), threads=self.threads)
            n_lost = int(np.count_nonzero((self.map == R.MISSING) | (self.map == R.REPAIRED)))
            self.fix_progress.emit({"done": True, "ok": fix["ok"], "pct": 100.0 if fix["ok"] else None,
                                    "rebuilt": n_lost if fix["ok"] else 0, "total": n_lost,
                                    "elapsed_s": time.monotonic() - t_fix, "eta_s": 0,
                                    "threads": self.threads or R.cpu_threads()})
            crc = sorted(set(t["crc_sectors"]) | set(fix["crc_sectors"]))
            R.apply_test_result(self.map, crc)
            if fix["ok"]:
                R.mark_repaired(self.map)
            else:
                self.map[self.map == R.REPAIRED] = R.MISSING   # the live marks were tentative
            info = {"image": str(image), "fix_ok": fix["ok"], "repaired": fix["repaired_line"],
                    "crc": len(crc), "stats": stats}
            try:
                iso = IsoImage(image)
                m = read_manifest(iso)
                iso.close()
                from ..parity import parity_of
                par = parity_of(m)
                info.update(case=m.get("case", ""),
                            sources=[s["name"] for s in m.get("sources", [])])
                if par:
                    k, n_par = par
                    info.update(parity=k, parity_count=n_par, discs=int(m["disc_count"]))
                    stem = f"parity{k:02d}of{n_par:02d}"
                else:
                    i, n = disc_of(m)
                    info.update(disc=i, discs=n, parity_count=int(m.get("parity_count") or 0))
                    stem = f"disc{i:02d}of{n:02d}"
                if kind != "image":
                    final = self.out_dir / f"{stem}_{m.get('case', 'disc')}.iso"
                    if final.exists():
                        final = final.with_name(final.stem + f"_{time.strftime('%H%M%S')}.iso")
                    image.replace(final)
                    mp = image.with_name(image.name + ".map.npy")
                    if mp.exists():
                        mp.replace(final.with_name(final.name + ".map.npy"))
                    info["image"] = str(final)
            except Exception as exc:  # noqa: BLE001
                info["manifest_error"] = str(exc)
            self.finished_read.emit(info)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.failed.emit(str(exc))


class RestoreWorker(QThread):
    """Restores the source files from repaired disc images (bdpack.restore)."""

    progress = Signal(str, float)
    finished_restore = Signal(list)
    failed = Signal(str)

    def __init__(self, images: list[str], target: str, parent=None):
        super().__init__(parent)
        import threading
        self.images, self.target = images, target
        self.stop_event = threading.Event()

    def run(self) -> None:
        from ..restore import restore
        try:
            res = restore(self.images, self.target, cb=self.progress.emit, stop=self.stop_event)
            self.finished_restore.emit(res)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.failed.emit(str(exc))


class RebuildWorker(QThread):
    """Rebuilds the missing data discs of a set from the parity discs (bdpack.parity)."""

    progress = Signal(float, float, object)     # fraction, bytes/s, seconds left (None: unknown)
    finished_ok = Signal(object)                # {disc: path} (Signal(dict) drops int keys)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, data: dict, parity: dict, out_dir: str | Path, parent=None):
        super().__init__(parent)
        import threading
        self.data, self.parity, self.out_dir = dict(data), dict(parity), Path(out_dir)
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    def run(self) -> None:
        import time

        from ..parity import rebuild
        t0 = time.monotonic()

        def cb(done: int, total: int) -> None:
            el = max(time.monotonic() - t0, 1e-6)
            f = done / max(1, total)
            self.progress.emit(f, done / el, el * (1 - f) / f if f >= 0.01 else None)
        try:
            self.finished_ok.emit(rebuild(self.data, self.parity, self.out_dir, cb=cb,
                                          stop=self.stop_event.is_set))
        except Exception as exc:  # noqa: BLE001
            if self.stop_event.is_set():
                self.cancelled.emit()
                return
            traceback.print_exc()
            self.failed.emit(str(exc))


class PlainReadWorker(QThread):
    """Reads any data disc (BD / DVD / CD, 2048-byte sectors) to an image with the
    restore reader's leap strategy — no dvdisaster: the whole disc, then refine sweeps
    over the leapt-over areas. Writes MD5 / SHA-1 / SHA-256 of the image and a read
    report (<image>.read_report.txt) listing every unreadable sector range."""

    stats = Signal(object)
    status = Signal(str)
    hashing = Signal(str)           # image hash progress (phase line, not the log)
    layout_ready = Signal(object)
    finished_read = Signal(dict)
    failed = Signal(str)

    def __init__(self, device: str, image: str | Path, *, fill: str = "zero",
                 source=None, parent=None):
        super().__init__(parent)
        import threading
        self.device, self.image, self.fill = device, Path(image), fill
        self.source = source                      # tests: a SimulatedSource instead
        self.stop_event = threading.Event()
        self.map = None
        self.reader = None

    def stop(self) -> None:
        self.stop_event.set()

    def run(self) -> None:
        import hashlib
        import time

        from .. import __version__
        from .. import discread as R
        try:
            t_start = time.time()
            src = self.source or R.DriveSource(self.device)
            for line in getattr(src, "mount_log", []):
                self.status.emit(_("mount assist: {line}").format(line=line))
            lay = R.plain_layout(src)
            self.layout_ready.emit((lay, src.name))
            self.image.parent.mkdir(parents=True, exist_ok=True)
            block = 16 if getattr(src, "kind", "") == "CD" else None
            self.reader = rd = R.Reader(src, self.image, lay, cb=self.stats.emit,
                                        stop=self.stop_event, stop_when_repairable=False,
                                        strategy="leap", fill=self.fill, block=block)
            self.map = rd.map
            st = rd.run()
            if self.source is None:
                src.close()
            if rd.drive_refused:
                self.finished_read.emit({"image": str(self.image), "refused": rd.drive_refused})
                return
            t_read = time.time()
            self.status.emit(_("computing MD5 / SHA-1 / SHA-256 of the image …"))
            hs = {"MD5": hashlib.md5(), "SHA-1": hashlib.sha1(), "SHA-256": hashlib.sha256()}
            size = self.image.stat().st_size
            done = 0
            with open(self.image, "rb") as f:
                for chunk in iter(lambda: f.read(16 << 20), b""):
                    for h in hs.values():
                        h.update(chunk)
                    done += len(chunk)
                    self.hashing.emit(_("hashing {pct:.0f}%").format(
                        pct=100 * done / max(1, size)))
            digests = {k: h.hexdigest() for k, h in hs.items()}
            ranges = R.unreadable_ranges(rd.map[:rd.N])
            n_bad = sum(b - a + 1 for a, b in ranges)
            good = int((rd.map[:rd.N] == R.GOOD).sum())
            self.status.emit(_("checking that the image opens (7-Zip lists its files) …"))
            opens = _image_opens(self.image)
            fs = rd.fs_info
            lat = [x for x in rd.latencies]
            slow = sum(1 for x in lat if x[2] == "slow")
            report = self.image.with_name(self.image.name + ".read_report.txt")
            fill_txt = (_("zero-filled") if self.fill == "zero"
                        else _("dvdisaster dead sector markers (ds-marker.c)"))
            stamp = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))  # noqa: E731
            rows = [
                (_("bdpack version"), __version__),
                (_("Started"), stamp(t_start)),
                (_("Reading finished"), _("{when} ({min:.1f} min)").format(
                    when=stamp(t_read), min=(t_read - t_start) / 60)),
                (_("Drive"), src.name),
                (_("Device"), self.device or _("(simulated)")),
                (_("Medium"), getattr(src, "profile", "?")),
                (_("Drive capacity"), _("{n:,} sectors (READ CAPACITY)").format(
                    n=(fs or {}).get("capacity", rd.N))),
                (_("Data area"), _("{found} sectors → read and imaged to sector {n:,}").format(
                    found=fs["found"], n=rd.N) if fs else
                    _("no ISO 9660 / UDF volume found — whole capacity")),
                (_("Image sectors"), _("{n:,} x 2048 bytes = {b:,} bytes").format(
                    n=rd.N, b=rd.N * 2048)),
                (_("Read unit"), _("{n} sectors (final unit), aligned").format(n=rd.dblock)),
                (_("Method"), _("READ(12), drive retry count 0, strict error recovery "
                                "(TB/RC/PER/DTE/DCR off),")),
                ("", _("60 s per command, latency-triggered leaps (slow >= {ms:.0f} ms), "
                       "refine sweeps {leaps} sectors").format(
                    ms=rd.slow_s * 1000, leaps=", ".join(str(x) for x in rd.REFINE_LEAPS))),
                (pgettext("report", "Read"), _("{n:,} sectors ({pct:.4f}%)").format(
                    n=good, pct=100 * good / max(1, rd.N))),
                (_("Not readable"), _("{n:,} sectors in {r:,} ranges — {fill}").format(
                    n=n_bad, r=len(ranges), fill=fill_txt)),
                (_("Read errors"), _("{n:,} · slow blocks (drive re-read internally): "
                                     "{slow:,}").format(n=st.errors, slow=slow)),
                (_("Stopped by the user"), _("yes") if self.stop_event.is_set() else _("no")),
                None,
                (_("Image"), str(self.image)),
                (_("Image size"), _("{n:,} bytes").format(n=size)),
                (_("Image opens"), opens["text"]),
            ] + [(k, v) for k, v in digests.items()]
            width = max([19] + [len(r[0]) for r in rows if r])
            lines = [_("bdpack read report"), "=" * len(_("bdpack read report"))]
            for r in rows:
                if r is None:
                    lines.append("")
                elif r[0]:
                    lines.append(f"{r[0]:<{width}}: {r[1]}")
                else:                                    # continuation of the line above
                    lines.append(" " * (width + 2) + r[1])
            lines += ["", _("Unreadable sector ranges (first - last, count):")]
            lines += [f"  {a:>12,} - {b:>12,}  {b - a + 1:>10,}" for a, b in ranges[:5000]]
            if len(ranges) > 5000:
                lines.append(_("  … {n:,} more ranges (see the .map.npy file)").format(
                    n=len(ranges) - 5000))
            if not ranges:
                lines.append(_("  none"))
            report.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.finished_read.emit({"image": str(self.image), "report": str(report),
                                     "digests": digests, "good": good, "bad": n_bad,
                                     "ranges": len(ranges), "total": rd.N,
                                     "opens": opens, "fs": fs,
                                     "stopped": self.stop_event.is_set(), "stats": st})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.failed.emit(str(exc))


def _image_opens(image: Path) -> dict:
    """Does the image open like a disc? 7-Zip lists ISO 9660 / Joliet / UDF images
    (the same thing Windows' mount needs: a readable volume structure)."""
    import subprocess

    from ..tools import resolve
    try:
        r = subprocess.run([resolve("7z"), "l", "-ba", "-slt", str(image)],
                           capture_output=True, text=True, errors="replace", timeout=600,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "entries": 0, "text": _("not checked ({error})").format(error=exc)}
    entries = sum(1 for ln in r.stdout.splitlines() if ln.startswith("Path = "))
    ok = r.returncode == 0 and entries > 0
    err = next((ln.strip() for ln in (r.stdout + r.stderr).splitlines()
                if "ERROR" in ln.upper() or "Can not open" in ln), "")
    return {"ok": ok, "entries": entries,
            "text": (_("yes — 7-Zip lists {n:,} files and folders").format(n=entries) if ok else
                     _("NO — 7-Zip cannot open it ({why})").format(
                         why=err or _("exit code {rc}").format(rc=r.returncode)))}


class UpdateWorker(QThread):
    """Looks for a newer release on GitHub (bdpack.update) without blocking the window.
    result: the release info (dict) when it is newer than this program, else None."""

    result = Signal(object)
    failed = Signal(str)

    def run(self) -> None:
        from .. import __version__, update
        try:
            info = update.latest()
        except Exception as exc:  # noqa: BLE001 (offline, proxy, rate limit …)
            self.failed.emit(str(exc)[:200])
            return
        self.result.emit(info if update.is_newer(info["tag"], __version__) else None)
