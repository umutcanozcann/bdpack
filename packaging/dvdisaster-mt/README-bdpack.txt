dvdisaster — modified build shipped with bdpack
================================================

This is a MODIFIED version of dvdisaster (GNU GPL v3, see COPYING.txt).

Modified by : Umut Can ÖZCAN, for bdpack
Date        : 2026-12-11 (change), 2026-12-22 (rebuilt, see below)
Base        : https://github.com/speed47/dvdisaster commit e65bd1e
              (dvdisaster 0.79.10 unofficial patchlevel 6)
Version     : "build NOGUI-speed47.build1+bdpack-mt2, Mingw" (dvdisaster --version)
Change      : src/rs03-fix.c — RS03 repair (-f) decodes the 2048 byte columns of each
              ECC block on -x N threads. ECC blocks are still processed in order; the
              output and the repaired image are identical to the unmodified program.
              The complete change is 0001-rs03-fix-multithreaded.patch in this folder.
              Submitted upstream: https://github.com/speed47/dvdisaster/pull/224
Build tag   : scripts/time-stamper.bash appends "+bdpack-mt2" to the build string.
Rebuild     : "+bdpack-mt2" (bdpack 1.1.0) is the same source as "+bdpack-mt1" (bdpack
              0.3.2 - 0.4.0); only the compiled-in source folder name was made neutral.

How it was built (MSYS2, MINGW64 shell):
    tar xf dvdisaster-0.79.10-pl6-e65bd1e-rs03-fix-multithreaded.tar.gz
    cd dvdisaster-e65bd1e-rs03-mt            (patch already applied)
    sed -i 's/build$build\\"/build$build+bdpack-mt2\\"/' scripts/time-stamper.bash
    ./configure --with-gui=no
    sed -i 's|-DSRCDIR="\\"$(SRCDIR)\\""|-DSRCDIR="\\"/dvdisaster\\""|' GNUmakefile
    make

Compiler and libraries (MSYS2 mingw-w64-x86_64 packages, unmodified):
    gcc 15.2.0-13, glib2 2.90.1-1 (libglib-2.0-0.dll), gettext-runtime 1.0-1
    (libintl-8.dll), libiconv 1.19-1 (libiconv-2.dll), pcre2 10.49-2 (libpcre2-8-0.dll)
    Sources: https://packages.msys2.org/

Corresponding source: the base commit above plus the patch in this folder; the complete
patched source is in third-party-sources.zip of every bdpack release.
