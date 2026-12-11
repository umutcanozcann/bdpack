"""Builds the installable bdpack application folder: packaging\\dist\\bdpack\\

    python packaging\\build.py            (then: ISCC packaging\\bdpack.iss → the setup exe)

1. Stages the external tools under packaging\\stage\\tools\\
     7zip\\        7z.exe + 7z.dll
     msys\\usr\\bin\\ xorriso.exe + the MSYS runtime DLLs it links (ldd), msys\\etc\\fstab
                  (cygdrive prefix "/" so /d/... paths work without an MSYS2 install)
     dvdisaster\\  the portable CLI build
2. PyInstaller (one folder, windowed) from packaging\\bdpack_app.py
3. Copies tools\\ next to bdpack.exe and checks every tool runs from there.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                                   # tools\bdpack
STAGE = HERE / "stage" / "tools"
# edition: "full" (bdpack) or "rescue" (bdpack Rescue: the same program, only the
# Restore and Read menus shown) —  python packaging\build.py [--edition rescue]
EDITION = "rescue" if "--edition" in sys.argv and sys.argv[-1] == "rescue" else "full"
APP = "bdpack-rescue" if EDITION == "rescue" else "bdpack"
DIST = HERE / "dist" / APP

SEVENZIP = [Path(r"C:\Program Files\7-Zip"), Path(r"C:\Program Files\NVIDIA Corporation\NVIDIA App")]
MSYS_BIN = Path(r"C:\msys64\usr\bin")
# dvdisaster with the multi-threaded RS03 repair (see dvdisaster-mt/README-bdpack.txt)
DVDISASTER = HERE / "dvdisaster-mt"


def stage_tools() -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    # 7-Zip
    src = next((d for d in SEVENZIP if (d / "7z.exe").exists() and (d / "7z.dll").exists()), None)
    if src is None:
        sys.exit("7z.exe + 7z.dll not found")
    (STAGE / "7zip").mkdir(parents=True)
    for f in ("7z.exe", "7z.dll"):
        shutil.copy2(src / f, STAGE / "7zip" / f)
    shutil.copy2(HERE / "licenses" / "7-Zip-License.txt", STAGE / "7zip" / "License.txt")
    # xorriso + MSYS runtime
    ub = STAGE / "msys" / "usr" / "bin"
    ub.mkdir(parents=True)
    shutil.copy2(MSYS_BIN / "xorriso.exe", ub / "xorriso.exe")
    out = subprocess.run([str(MSYS_BIN / "ldd.exe"), str(MSYS_BIN / "xorriso.exe")],
                         capture_output=True, text=True).stdout
    dlls = sorted(set(re.findall(r"(msys-[\w.+-]+\.dll)", out)))
    for d in dlls:
        shutil.copy2(MSYS_BIN / d, ub / d)
    shutil.copy2(HERE / "licenses" / "GPL-3.0.txt", STAGE / "msys" / "COPYING-GPL-3.0.txt")
    (STAGE / "msys" / "etc").mkdir()
    (STAGE / "msys" / "etc" / "fstab").write_text(
        "none / cygdrive binary,posix=0,noacl,user 0 0\n", encoding="ascii")
    # dvdisaster
    shutil.copytree(DVDISASTER, STAGE / "dvdisaster")
    print("staged:", ", ".join(["7z.exe", "7z.dll", "xorriso.exe", *dlls, "dvdisaster"]))


def pyinstaller() -> None:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
           "--name", APP, "--icon", str(ROOT / "assets" / "bdpack.ico"),
           "--add-data", f"{ROOT / 'assets'};assets",
           "--paths", str(ROOT),
           "--collect-submodules", "bdpack",
           "--exclude-module", "tkinter", "--exclude-module", "pytest",
           "--distpath", str(HERE / "dist"), "--workpath", str(HERE / "build" / APP),
           "--specpath", str(HERE / "build" / APP),
           str(HERE / "bdpack_app.py")]
    print(" ".join(cmd))
    subprocess.run(cmd, check=True, cwd=ROOT)


def install_tools() -> None:
    dst = DIST / "tools"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(STAGE, dst)
    shutil.copy2(HERE / "THIRD_PARTY.txt", DIST / "THIRD_PARTY.txt")
    shutil.copy2(ROOT / "LICENSE", DIST / "LICENSE.txt")
    (DIST / "edition.txt").write_text(EDITION + "\n", encoding="utf-8")   # read by bdpack.edition


def collect_licenses() -> None:
    r"""licenses\ next to the exe: bdpack (Apache-2.0), GPL-3.0, LGPL-3.0, 7-Zip, and the
    licence files of every Python distribution PyInstaller put into _internal\ (taken
    from the installed distributions' metadata), plus CPython's own LICENSE."""
    import importlib.metadata as md
    dst = DIST / "licenses"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(HERE / "licenses", dst)
    internal = DIST / "_internal"
    tops = {p.name.lower() for p in internal.iterdir() if p.is_dir()}
    tops |= {p.name.split(".")[0].lower() for p in internal.glob("*.pyd")}
    for dist in md.distributions():
        try:
            names = {x.strip().lower() for x in (dist.read_text("top_level.txt") or "").split()}
        except Exception:  # noqa: BLE001
            names = set()
        if not names and dist.files:
            names = {str(f).split("/")[0].lower() for f in dist.files if "/" in str(f)}
        if not names & tops:
            continue
        out = dst / "python" / f"{dist.metadata['Name']}-{dist.version}"
        for f in dist.files or []:
            n = str(f).lower()
            if "dist-info" in n and any(k in n.rsplit("/", 1)[-1] for k in
                                        ("licen", "copying", "notice", "authors")):
                src = Path(dist.locate_file(f))
                if src.is_file():
                    out.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, out / src.name)
    py = Path(sys.base_prefix) / "LICENSE.txt"
    if py.exists():
        (dst / "python" / f"CPython-{sys.version.split()[0]}").mkdir(parents=True, exist_ok=True)
        shutil.copy2(py, dst / "python" / f"CPython-{sys.version.split()[0]}" / "LICENSE.txt")
    n = sum(1 for _ in dst.rglob("*") if _.is_file())
    print(f"licenses: {n} files in {dst}")


def check() -> None:
    env = dict(os.environ, PATH=r"C:\Windows\System32;C:\Windows")   # no MSYS2 on PATH
    t = DIST / "tools"
    for exe, args in ((t / "7zip" / "7z.exe", []),
                      (t / "msys" / "usr" / "bin" / "xorriso.exe", ["-version"]),
                      (t / "dvdisaster" / "dvdisaster.exe", ["--version"])):
        r = subprocess.run([str(exe), *args], capture_output=True, text=True, env=env,
                           errors="replace")
        first = next((ln for ln in (r.stdout + r.stderr).splitlines() if ln.strip()), "")
        print(f"check {exe.name}: rc {r.returncode} · {first[:80]}")
    size = sum(f.stat().st_size for f in DIST.rglob("*") if f.is_file())
    print(f"dist: {DIST} · {size / 2**20:.0f} MiB")


if __name__ == "__main__":
    stage_tools()
    pyinstaller()
    install_tools()
    collect_licenses()
    check()
