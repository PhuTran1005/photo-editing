"""Small filesystem helpers: atomic writes, safe paths, Finder integration."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

IS_MAC = sys.platform == "darwin"


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` via a temporary file in the same folder, then rename."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.partial-{os.getpid()}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, obj) -> None:
    atomic_write_bytes(path, json.dumps(obj, indent=2, ensure_ascii=False).encode("utf-8"))


def read_json(path: Path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def make_private_dir(path: Path) -> Path:
    """Create a directory readable only by the current user (mode 700)."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def is_inside(path: Path, root: Path) -> bool:
    try:
        Path(os.path.realpath(path)).relative_to(Path(os.path.realpath(root)))
        return True
    except ValueError:
        return False


def same_file(a, b) -> bool:
    """True when both paths name the same file. Uses inode identity when both exist, which also catches
    case differences on macOS's case-insensitive disks (IMG_1.JPG vs img_1.jpg)."""
    try:
        if os.path.exists(a) and os.path.exists(b):
            return os.path.samefile(a, b)
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except OSError:
        return False


def tree_size(path: Path) -> int:
    total = 0
    path = Path(path)
    if not path.exists():
        return 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def free_space(path: Path) -> int:
    path = Path(path)
    while not path.exists() and path.parent != path:
        path = path.parent
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def human_size(n: float) -> str:
    """Decimal units, as macOS Finder shows them (1 GB = 1,000,000,000 bytes)."""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def display_path(path) -> str:
    """Show paths under the home folder as ``~/...``."""
    if not path:
        return ""
    text = str(path)
    home = str(Path.home())
    if text == home:
        return "~"
    if text.startswith(home + os.sep):
        return "~" + text[len(home):]
    return text


def reveal_in_file_manager(path) -> bool:
    """Select ``path`` in Finder (or open its folder on other systems)."""
    path = Path(path)
    try:
        if IS_MAC:
            args = ["open", "-R", str(path)] if path.exists() and not path.is_dir() else ["open", str(path)]
        elif sys.platform.startswith("win"):
            args = ["explorer", "/select,", str(path)]
        else:
            args = ["xdg-open", str(path if path.is_dir() else path.parent)]
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def time_machine_exclude(path: Path) -> bool | None:
    """Exclude ``path`` from Time Machine backups (macOS). None when unsupported."""
    if not IS_MAC or not shutil.which("tmutil"):
        return None
    try:
        res = subprocess.run(["tmutil", "addexclusion", str(path)], capture_output=True, timeout=10)
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def time_machine_is_excluded(path: Path) -> bool | None:
    if not IS_MAC or not shutil.which("tmutil"):
        return None
    try:
        res = subprocess.run(["tmutil", "isexcluded", str(path)], capture_output=True, text=True, timeout=10)
        return "[Excluded]" in res.stdout
    except (OSError, subprocess.SubprocessError):
        return None
