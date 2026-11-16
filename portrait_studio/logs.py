"""Standard streams for the packaged app.

A windowed macOS app has no console: ``sys.stdout``/``sys.stderr`` are ``None`` and libraries that
print (e.g. model-loading progress bars) would crash. In the packaged app each process writes to a
small local log instead (no photos or prompts are logged); when run from a terminal nothing changes.
"""

from __future__ import annotations

import os
import sys
import time

MAX_LOG_BYTES = 1_000_000


def ensure_std_streams(name: str) -> None:
    frozen = bool(getattr(sys, "frozen", False))
    if not frozen and sys.stdout is not None and sys.stderr is not None:
        return
    stream = None
    if frozen:
        try:
            from .config import app_root

            folder = app_root() / "Logs"
            folder.mkdir(parents=True, exist_ok=True)
            os.chmod(folder, 0o700)
            path = folder / f"{name}.log"
            mode = "w" if (path.exists() and path.stat().st_size > MAX_LOG_BYTES) else "a"
            stream = open(path, mode, buffering=1, encoding="utf-8", errors="replace")
            stream.write(f"\n=== {name} started {time.strftime('%Y-%m-%d %H:%M:%S')} (pid {os.getpid()}) ===\n")
            for fd in (1, 2):          # native libraries write to the file descriptors directly
                try:
                    os.dup2(stream.fileno(), fd)
                except OSError:
                    pass
        except OSError:
            stream = None
    if stream is None:
        stream = open(os.devnull, "w")
    if sys.stdout is None or frozen:
        sys.stdout = stream
    if sys.stderr is None or frozen:
        sys.stderr = stream
