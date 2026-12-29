# bdpack

Archive forensic evidence on BD-R / DVD with dvdisaster RS03 error correction — and get it
back from scratched discs.

bdpack splits evidence images into verified ZIP parts, plans the discs, builds ISO images,
adds dvdisaster RS03 error-correction data and a restore kit to every disc, and verifies
the result. Its reader reads damaged discs directly with SCSI commands, shows every
sector live, repairs the image with dvdisaster and restores the original files with
their hashes checked.

Windows 10 / 11, x64.

![Restore: a damaged BD-R read, repaired by dvdisaster — lost sectors turn blue](docs/images/restore-repaired.png)

## Two editions

The same program in two builds — only the menu differs:

| | **bdpack** | **bdpack Rescue** |
|---|---|---|
| New job, Compression, Disc plan, Image build, Verification | ✓ | |
| Restore (read a damaged disc, repair, restore files) | ✓ | ✓ |
| Read (image any BD / DVD / data CD) | ✓ | ✓ |

Download both from [Releases](https://github.com/umutcanozcann/bdpack/releases).

![bdpack Rescue — only Restore and Read](docs/images/rescue.png)

## Languages and updates

- **English / Türkçe** — choose the interface language at the bottom of the sidebar
  (the first start follows the Windows display language). In Turkish the screens, the
  log, the production record and the read report are Turkish; everything written onto
  a disc (restore kit, `manifest.json`) and all file names stay English, so a disc
  reads the same in both languages.
- **Update notice** — at start bdpack asks GitHub whether a newer release exists (one
  request to the public releases API, nothing about the user or the job is sent) and
  shows a Windows notification and a bar with *What's new* / *Download* / *Skip this
  version*. Nothing is downloaded or installed by itself. Turn it off with *Check for
  updates at start*; *Updates* checks by hand. Offline workstations are not affected.

![Disc plan in Turkish](docs/images/disc-plan-tr.png)

## What it does

**Packing (bdpack)**
- Parallel ZIP compression; every source is read twice and verified with SHA-1.
- Disc plan from the real compressed size: number of discs and RS03 redundancy per disc.
- ISO 9660 / Joliet images (xorriso), RS03-augmented with dvdisaster, plus a restore kit
  that works without bdpack (PowerShell or plain `copy /b`).
- Optional parity discs (suggested: one per 7 data discs, e.g. 7 + 1, 10 + 2). RS03 repairs
  damage inside a disc; parity replaces whole discs: with *m* parity discs, any *m* discs of
  the set may be lost.
- Free space is checked before the images are built. An interrupted build continues with the
  missing discs; finished images are checked with their SHA-1 and kept unchanged. Parity discs
  can be added to a finished set the same way.
- Production record with hashes and durability metrics.

| New job | Disc plan |
|---|---|
| ![New job](docs/images/new-job.png) | ![Disc plan](docs/images/disc-plan.png) |

![Recoverability: which damage each plan can repair](docs/images/recoverability.png)

![Restore: disc 2 is lost and is rebuilt from the other discs and the parity disc](docs/images/restore-parity.png)

**Restore**
- Reads the drive by device path (`\\.\CdRomN`) — discs Windows cannot mount are read too.
- Aligned reads in error-correction units (BD: 32 sectors), drive retry count 0, strict
  error recovery: an uncorrectable sector is reported, never returned as data.
- Every read is timed. Slow blocks (the drive re-read them internally — the edge of a
  scratch) and unreadable blocks make the reader leap ahead; leaps double up to 256 MB.
  Leapt-over areas are swept again with shorter leaps.
- "Stop as soon as dvdisaster can repair": a bar shows how much is still needed and
  falls to 0 %; reading stops there and the repair starts.
- Multi-threaded dvdisaster repair (see below); the live sector map turns lost sectors
  blue as they are rebuilt.
- A lost disc is rebuilt from the remaining discs and the parity disc(s); the result is only
  accepted when its SHA-1 matches the recorded one. Every parity disc also carries the
  description of the calculation and `rebuild.py`, which does the same without bdpack
  (Python 3 only).
- Files are restored and checked against the manifest (per part and per file).

![Restore while reading: leapt-over areas stay grey, the bar shows how much is still needed](docs/images/restore-reading.png)

**Read**
- Images any BD / DVD / data CD (2048-byte sectors) with the same reader, no dvdisaster.
- Stops at the end of the ISO 9660 / UDF data area, so the image opens like the disc.
- Unreadable sectors zero-filled (or dvdisaster dead-sector markers); MD5 / SHA-1 /
  SHA-256 and a read report listing every unreadable range.

![Read: a DVD imaged to the end of its ISO 9660 data area, one unreadable ECC block](docs/images/read-result.png)

The screenshots use example data (a simulated damaged disc).

## Multi-threaded dvdisaster repair

dvdisaster repairs RS03 images on one core. bdpack ships a build of dvdisaster whose
RS03 repair decodes the byte columns of each ECC block on all cores (`-x N`), with output
and repaired images identical to the original program — on a test image 151.6 s became
16 s on 24 threads. The change is offered upstream:
[speed47/dvdisaster#224](https://github.com/speed47/dvdisaster/pull/224).
Details: `packaging/dvdisaster-mt/README-bdpack.txt`.

## Build from source

Requirements: Python 3.12, PySide6, NumPy, Matplotlib, PyInstaller, Inno Setup 6/7, and
the tools bdpack runs (7-Zip, MSYS2 xorriso; the dvdisaster build is in
`packaging/dvdisaster-mt`).

```
python -m bdpack.gui                                   # run from source
python -m pytest tests                                 # tests
python packaging\build.py                              # bdpack → packaging\dist\bdpack
ISCC packaging\bdpack.iss                              # installer
python packaging\build.py --edition rescue             # bdpack Rescue
ISCC /DEdition=rescue packaging\bdpack.iss
```

`BDPACK_EDITION=rescue` runs the Rescue menu from source.

## Parity discs: published basis

Parity discs use a Reed-Solomon erasure code over GF(2⁸) (polynomial 0x11D) with a Cauchy
matrix. The code was written for bdpack; the exact format is described in
[bdpack/parity.py](bdpack/parity.py) and in the README on every parity disc.

- I. S. Reed, G. Solomon, "Polynomial Codes Over Certain Finite Fields", *J. SIAM* 8(2),
  300–304, 1960. [doi:10.1137/0108018](https://doi.org/10.1137/0108018)
- J. S. Plank, "A Tutorial on Reed-Solomon Coding for Fault-Tolerance in RAID-like Systems",
  *Software: Practice & Experience* 27(9), 995–1012, 1997
  ([page](https://web.eecs.utk.edu/~jplank/plank/papers/SPE-9-97.html)). Its matrix was
  [corrected in 2005](https://web.eecs.utk.edu/~jplank/plank/papers/SPE-04.html); bdpack does
  not use that matrix.
- J. S. Plank, L. Xu, "Optimizing Cauchy Reed-Solomon Codes for Fault-Tolerant Network
  Storage Applications", IEEE NCA 2006, 173–180.
  [doi:10.1109/nca.2006.43](https://doi.org/10.1109/nca.2006.43)
- H. P. Anvin, ["The mathematics of RAID-6"](https://www.kernel.org/pub/linux/kernel/people/hpa/raid6.pdf)
  (same field and polynomial).

The suggested number of parity discs (one per 7 data discs) is a choice made for bdpack, not a
figure from these publications.

## Credits

Error correction is provided by [dvdisaster](https://github.com/speed47/dvdisaster)
(© 2004–2017 Carsten Gnoerlich, © 2019–2021 the dvdisaster development team), licensed under
GPL v3. bdpack runs it as a separate program. The bundled dvdisaster is a modified version:
one source file was changed to add multi-threaded RS03 repair, and the complete modified
source code is published with every release. bdpack is an independent project and is not
affiliated with, or endorsed by, the dvdisaster project.

## Licence

bdpack is licensed under the [Apache License 2.0](LICENSE).
Copyright 2026 Umut Can ÖZCAN.

The installers also contain third-party programs under their own licences (7-Zip — LGPL,
xorriso and the MSYS2 runtime — GPL, the modified dvdisaster — GPL v3, Qt / PySide6 —
LGPL v3, and Python libraries). See [packaging/THIRD_PARTY.txt](packaging/THIRD_PARTY.txt);
the corresponding source code is attached to every release as `third-party-sources.zip`.
