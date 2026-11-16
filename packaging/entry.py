"""Entry point of the packaged app (PyInstaller).

freeze_support() must run first: the inference engine and the setup helper are started as separate
processes with the "spawn" method, which re-launches this executable.
"""

import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from portrait_studio.__main__ import main

    sys.exit(main())
