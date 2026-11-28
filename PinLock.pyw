"""Windowless entry point (pythonw / PyInstaller)."""

import sys
import traceback

if sys.argv[1:2] == ["--watchdog"]:
    # A watchdog: start fast, without loading the user interface.
    from pinlock.watchdog import watchdog_main

    sys.exit(watchdog_main(sys.argv[2:]))

try:
    from pinlock.main import main
except BaseException:
    if sys.argv[1:2] == ["--self-test"]:
        # A broken build: report it instead of the bootloader's error box.
        if len(sys.argv) > 2:
            with open(sys.argv[2], "w", encoding="utf-8") as fh:
                traceback.print_exc(file=fh)
        sys.exit(3)
    raise

sys.exit(main())
