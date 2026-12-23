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

import ast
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


# Python packages of the build machine that optional imports would pull in; bdpack does
# not use them, so they (and their licences) are not shipped.
EXCLUDE = ("tkinter", "pytest", "pythonnet", "clr", "clr_loader", "cffi", "pycparser", "yaml",
           "setuptools", "_distutils_hack", "wheel", "readline", "pyreadline3", "psutil",
           "certifi", "charset_normalizer", "jinja2", "markupsafe", "importlib_metadata",
           "zipp", "olefile", "defusedxml", "threadpoolctl", "typing_extensions",
           "win32con", "win32api", "win32evtlogutil", "win32evtlog", "winerror", "pywintypes",
           "win32", "win32pdh", "win32process", "win32security", "pythoncom", "_win32sysloader")

# Qt files the program does not use. Qt Virtual Keyboard must never be shipped: it is
# GPL-only (or commercial), not LGPL. Qt PDF would add PDFium and its notices.
QT_UNUSED = ("Qt6VirtualKeyboard*", "Qt6Qml*", "Qt6Quick*", "Qt6Pdf*", "Qt6OpenGL*",
             "opengl32sw.dll", "translations", "plugins/platforminputcontexts", "plugins/generic",
             "plugins/networkinformation", "plugins/tls", "plugins/imageformats/qpdf.dll",
             # from qtimageformats and unused: only SVG, ICO, JPEG (and built-in PNG) stay
             *(f"plugins/imageformats/q{x}.dll" for x in
               ("gif", "icns", "tga", "tiff", "wbmp", "webp")))
# https://doc.qt.io/qt-6/licensing.html — modules available under the GPL v3 only
QT_GPL_ONLY = ("canvaspainter", "coap", "graphs", "grpc", "httpserver", "lottie", "mqtt",
               "networkauth", "qmlcompiler", "quick3d", "quicktimeline", "virtualkeyboard",
               "waylandcompositor", "charts", "datavisualization")


def prune_qt() -> None:
    qt = DIST / "_internal" / "PySide6"
    for pattern in QT_UNUSED:
        for p in list(qt.glob(pattern)):
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    for name in ("libcrypto-3-x64.dll", "libssl-3-x64.dll"):      # only the Qt TLS plugin
        (DIST / "_internal" / name).unlink(missing_ok=True)
    bad = [p for p in qt.rglob("*") if p.is_file()
           and any(m in p.name.lower() for m in QT_GPL_ONLY)]
    if bad:
        raise SystemExit(f"GPL-only Qt modules in the build: {bad}")
    # the source archives in third-party-sources.zip (qtbase, qtsvg) cover exactly these
    extra = {p.name for p in qt.glob("Qt6*.dll")} - {
        f"Qt6{m}.dll" for m in ("Core", "Gui", "Widgets", "Network", "Svg")}
    extra |= {p.name for p in (qt / "plugins").rglob("*.dll")} - {
        "qsvgicon.dll", "qsvg.dll", "qico.dll", "qjpeg.dll", "qwindows.dll", "qdirect2d.dll",
        "qminimal.dll", "qoffscreen.dll", "qmodernwindowsstyle.dll"}
    if extra:
        raise SystemExit(f"Qt files without a source archive: {sorted(extra)}")


def pyinstaller() -> None:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
           "--name", APP, "--icon", str(ROOT / "assets" / "bdpack.ico"),
           "--add-data", f"{ROOT / 'assets'};assets",
           "--add-data", f"{ROOT / 'bdpack' / 'locale'};bdpack/locale",
           "--paths", str(ROOT),
           "--collect-submodules", "bdpack",
           *(x for m in EXCLUDE for x in ("--exclude-module", m)),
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
    # everything embedded in the .exe (PYZ) or lying in _internal, by top-level package
    toc = HERE / "build" / APP / APP / "PYZ-00.toc"
    entries = next(x for x in ast.literal_eval(toc.read_text(encoding="utf-8"))
                   if isinstance(x, list))
    tops = {n.split(".")[0] for n, path, _kind in entries if "site-packages" in (path or "")}
    tops |= {p.name.split(".")[0] for p in (DIST / "_internal").iterdir()}
    owners = md.packages_distributions()
    names = {d for t in tops for d in owners.get(t, [])}
    missing = []
    for name in sorted(names):
        if name.lower().startswith(("pyside6", "shiboken6")):
            continue                 # their wheels carry only the commercial licence reference
        dist = md.distribution(name)
        out = dst / "python" / f"{dist.metadata['Name']}-{dist.version}"
        for f in dist.files or []:
            n = str(f).lower()
            if "dist-info" in n and any(k in n.rsplit("/", 1)[-1] for k in
                                        ("licen", "copying", "notice", "authors")):
                src = Path(dist.locate_file(f))
                if src.is_file():
                    out.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, out / src.name)
        if not out.exists():
            missing.append(name)
    print("python packages shipped:", ", ".join(sorted(names)))
    for name in ("PySide6_Essentials", "shiboken6"):
        out = dst / "python" / f"{name}-{md.version(name)}"
        out.mkdir(parents=True)
        (out / "LICENSE.txt").write_text(
            f"{name} {md.version(name)} and the Qt libraries it contains\n"
            "Copyright (C) The Qt Company Ltd. and other contributors.\n\n"
            "Used and distributed with bdpack, unmodified, under the GNU Lesser General Public\n"
            "License version 3: licenses\\LGPL-3.0.txt (which supplements licenses\\GPL-3.0.txt).\n"
            "No commercial Qt licence is used. Source code: see THIRD_PARTY.txt.\n",
            encoding="utf-8")
    addons = {Path(str(f)).name.lower() for f in md.distribution("PySide6_Addons").files or []}
    addons -= {Path(str(f)).name.lower() for f in md.distribution("PySide6_Essentials").files or []}
    missing += [f"{p.name} (PySide6_Addons)" for p in (DIST / "_internal" / "PySide6").rglob("*")
                if p.suffix in (".dll", ".pyd") and p.name.lower() in addons]
    # whatever lies in _internal must belong to one of them, to CPython / the MSVC runtime
    # (PSF licence file, Microsoft redistributables) or to bdpack itself
    known = {t for t, ds in owners.items() if set(ds) & names} | {"assets", "bdpack", "base_library",
                                                                 "numpy", "ucrtbase"}
    for p in (DIST / "_internal").iterdir():
        top = p.name.split(".")[0].split("-")[0]
        stdlib = p.suffix == ".pyd" and (Path(sys.base_prefix) / "DLLs" / p.name).exists()
        runtime = p.suffix == ".dll" and p.name.lower().startswith(
            ("api", "vcruntime", "msvcp", "ucrtbase", "python3", "libcrypto-3", "libssl-3", "libffi"))
        if top not in known and not stdlib and not runtime:
            missing.append(p.name)
    if missing:
        raise SystemExit(f"no licence text found for: {missing}")
    py = Path(sys.base_prefix) / "LICENSE.txt"
    if py.exists():
        (dst / "python" / f"CPython-{sys.version.split()[0]}").mkdir(parents=True, exist_ok=True)
        shutil.copy2(py, dst / "python" / f"CPython-{sys.version.split()[0]}" / "LICENSE.txt")
    n = sum(1 for _ in dst.rglob("*") if _.is_file())
    print(f"licenses: {n} files in {dst}")


def check_private_paths() -> None:
    """Stop if a path of the build machine is in the result — also inside the exe, whose
    Python modules are compressed and invisible to a plain search."""
    from PyInstaller.archive.readers import CArchiveReader
    home = Path.home()
    work = Path(*ROOT.parts[:2])                       # e.g. D:\\<projects folder>
    needles = {v.lower() for p in (home, work) for v in (str(p), p.as_posix())}
    needles.add(home.name.lower())
    hits: set[str] = set()

    def look(text: str, where: str) -> None:
        low = text.lower()
        hits.update(f"{where}: {n}" for n in needles if n in low)

    def walk(code, where: str) -> None:
        look(code.co_filename, where)
        todo = list(code.co_consts)
        while todo:
            k = todo.pop()
            if hasattr(k, "co_code"):
                walk(k, where)
            elif isinstance(k, (tuple, frozenset)):
                todo.extend(k)
            elif isinstance(k, (str, bytes)):
                look(k if isinstance(k, str) else k.decode("latin-1"), where)

    for f in DIST.rglob("*"):
        if f.is_file():
            data = f.read_bytes().lower()
            for n in needles:
                if n.encode() in data or n.encode("utf-16-le") in data:
                    hits.add(f"{f.relative_to(DIST)}: {n}")
    exe = CArchiveReader(str(DIST / f"{APP}.exe"))
    pyz = exe.open_embedded_archive("PYZ.pyz")
    for name in pyz.toc:
        code = pyz.extract(name)
        if hasattr(code, "co_code"):
            walk(code, name)
    if hits:
        raise SystemExit("paths of this PC in the build:\n  " + "\n  ".join(sorted(hits)))
    print(f"private paths: none ({len(pyz.toc)} embedded modules checked)")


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
    prune_qt()
    install_tools()
    collect_licenses()
    check_private_paths()
    check()
