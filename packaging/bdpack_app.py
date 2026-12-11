"""Entry point of the installed bdpack.exe (PyInstaller).

    bdpack.exe [GUI options]                      the main window
    bdpack.exe --usbswitch <action> <inst> <out>  elevated helper (UAC), see bdpack.usbswitch
"""
import sys

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--usbswitch":
        from bdpack import usbswitch
        sys.exit(usbswitch.main(sys.argv[2:]))
    from bdpack.gui.__main__ import main
    sys.exit(main())
