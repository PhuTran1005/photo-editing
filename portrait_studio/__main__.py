"""Entry point: ``python -m portrait_studio``."""

import multiprocessing
import sys


def main() -> int:
    multiprocessing.freeze_support()
    # The network guard must be installed before any other library is imported,
    # so that nothing can capture the original socket functions first.
    from portrait_studio import netguard

    netguard.install("ui")
    if "--self-test" in sys.argv:
        from portrait_studio.selftest import main as self_test

        return self_test(sys.argv[1:])
    from portrait_studio.logs import ensure_std_streams

    ensure_std_streams("app")
    from portrait_studio.app import run

    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
