"""Editing sessions: versions, mask, frame, exports and the session folder lifecycle.

A session is either *persistent* (working files under ``Sessions/<id>/``) or
*memory-only* (nothing is written until the user exports). The imported
original is referenced by path and never copied, moved or modified.
"""

from __future__ import annotations

import os
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from . import imaging
from .fsutil import atomic_write_bytes, atomic_write_json, is_inside, make_private_dir, read_json, same_file, tree_size

SCHEMA = 1
SESSION_FILE = "session.json"
MASK_FILE = "mask.png"


class SessionError(Exception):
    def __init__(self, title: str, message: str, kind: str = "error", data: dict | None = None):
        super().__init__(f"{title}: {message}")
        self.title, self.message, self.kind, self.data = title, message, kind, data or {}


@dataclass
class Version:
    id: str
    label: str
    title: str
    kind: str                       # "original" | "edit"
    created_at: float
    base: str | None = None
    file: str | None = None         # relative to the session folder
    thumb: str | None = None
    prompt: str | None = None
    negative_prompt: str | None = None
    params: dict = field(default_factory=dict)
    seed: int | None = None
    runtime_s: float | None = None
    model: str | None = None
    device: str | None = None
    frame: list | None = None
    coverage: float | None = None
    rating: str | None = None
    image: np.ndarray | None = field(default=None, repr=False, compare=False)

    def to_json(self, store_prompts: bool) -> dict:
        d = asdict(self)
        d.pop("image", None)
        if not store_prompts and self.kind == "edit":
            d["prompt"] = None
            d["negative_prompt"] = None
            d["title"] = self.label  # the title is derived from the prompt, so it stays in memory too
        return d


@dataclass
class ExportRecord:
    path: str
    time: float
    version: str
    size: int
    format: str
    bytes: int
    metadata_stripped: bool


@dataclass
class FileEntry:
    path: Path
    rel: str
    kind: str
    description: str
    size: int
    modified: float


def short_title(prompt: str, limit: int = 28) -> str:
    text = re.sub(r"\s+", " ", prompt or "").strip().rstrip(".")
    text = re.sub(r"^(please\s+)?(replace|change|make|give me|add|turn|swap)\s+", "", text, flags=re.I)
    if not text:
        return "Edit"
    text = text[0].upper() + text[1:]
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def classify_file(rel: str) -> tuple[str, str]:
    rel = rel.replace("\\", "/")
    if rel == SESSION_FILE:
        return "record", "Session record: frame, version list, settings, prompts (if enabled)"
    if rel == MASK_FILE:
        return "mask", "Edit mask you painted"
    if re.fullmatch(r"variants/v\d+\.png", rel):
        return "version", "Generated version (full working resolution)"
    if re.fullmatch(r"thumbnails/(v\d+|original)\.jpg", rel):
        return "thumbnail", "Small preview image"
    if re.fullmatch(r"\.?[^/]*\.partial-\d+", rel.split("/")[-1]):
        return "partial", "Incomplete write (left by an interrupted save)"
    return "unknown", "Not created by this app — left untouched"


OWNED_KINDS = {"record", "mask", "version", "thumbnail", "partial"}


def list_session_files(folder: Path) -> list[FileEntry]:
    folder = Path(folder)
    entries = []
    if not folder.is_dir():
        return entries
    for root, _dirs, files in os.walk(folder):
        for name in sorted(files):
            p = Path(root) / name
            rel = p.relative_to(folder).as_posix()
            kind, desc = classify_file(rel)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            entries.append(FileEntry(p, rel, kind, desc, st.st_size, st.st_mtime))
    order = {"record": 0, "mask": 1, "version": 2, "thumbnail": 3, "partial": 4, "unknown": 5}
    entries.sort(key=lambda e: (order.get(e.kind, 9), e.rel))
    return entries


def delete_session_folder(folder: Path, sessions_root: Path, protect: list[str] = ()) -> list[tuple[str, bool, str]]:
    """Delete app-owned files in ``folder``. Never touches anything outside ``sessions_root``,
    symlinks, unrecognized files, or any path in ``protect`` (original, exports)."""
    folder = Path(folder)
    results: list[tuple[str, bool, str]] = []
    if not folder.exists():
        return results
    if not is_inside(folder, sessions_root) or same_file(folder, sessions_root):
        return [(str(folder), False, "Refused: folder is not inside the app's session workspace")]
    for entry in list_session_files(folder):
        if any(same_file(entry.path, p) for p in protect if p):
            results.append((entry.rel, False, "Kept: this is your original or exported file"))
            continue
        if entry.kind not in OWNED_KINDS:
            results.append((entry.rel, False, "Kept: not created by this app"))
            continue
        if os.path.islink(entry.path):
            results.append((entry.rel, False, "Kept: symbolic link"))
            continue
        try:
            os.remove(entry.path)
            results.append((entry.rel, True, f"Deleted ({entry.size} bytes)"))
        except OSError as exc:
            results.append((entry.rel, False, f"Could not delete: {exc.strerror or exc}"))
    for sub in ("variants", "thumbnails", ""):
        d = folder / sub if sub else folder
        try:
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass
    return results


@dataclass
class SessionSummary:
    folder: Path
    id: str
    name: str
    created_at: float
    updated_at: float
    versions: int
    exports: int
    size_bytes: int
    thumb: Path | None
    source_path: str
    source_exists: bool
    error: str | None = None


def scan_sessions(sessions_root: Path) -> list[SessionSummary]:
    root = Path(sessions_root)
    out: list[SessionSummary] = []
    if not root.is_dir():
        return out
    for folder in root.iterdir():
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        meta_path = folder / SESSION_FILE
        size = tree_size(folder)
        if not meta_path.exists():
            if any(folder.iterdir()):
                out.append(SessionSummary(folder, folder.name, folder.name, 0, folder.stat().st_mtime, 0, 0, size,
                                          None, "", False, "No session record"))
            continue
        try:
            meta = read_json(meta_path)
            versions = meta.get("versions", [])
            active = next((v for v in versions if v.get("id") == meta.get("active_version")), None)
            thumb = folder / active["thumb"] if active and active.get("thumb") else folder / "thumbnails/original.jpg"
            src = meta.get("source", {}).get("path", "")
            out.append(SessionSummary(
                folder, meta.get("id", folder.name), meta.get("name", folder.name), meta.get("created_at", 0),
                meta.get("updated_at", 0), sum(1 for v in versions if v.get("kind") == "edit"),
                len(meta.get("exports", [])), size, thumb if thumb.exists() else None, src,
                bool(src) and os.path.exists(src)))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            out.append(SessionSummary(folder, folder.name, folder.name, 0, folder.stat().st_mtime, 0, 0, size, None,
                                      "", False, f"Unreadable session record ({exc.__class__.__name__})"))
    out.sort(key=lambda s: s.updated_at, reverse=True)
    return out


def new_session_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


class Session:
    """In-memory session plus (optionally) its folder on disk."""

    def __init__(self, sid: str, name: str, source: imaging.SourceImage, sessions_root: Path,
                 persist: bool, store_prompts: bool):
        self.id = sid
        self.name = name
        self.source = source
        self.sessions_root = Path(sessions_root)
        self.persist = persist
        self.store_prompts = store_prompts
        self.dir: Path | None = self.sessions_root / sid if persist else None
        self.created_at = time.time()
        self.updated_at = self.created_at
        h, w = source.working.shape[:2]
        self.mask = np.zeros((h, w), np.uint8)
        self.face = imaging.detect_face(source.working)
        self.frame = imaging.auto_frame(w, h, self.face)
        self.auto_framed = self.face is not None
        original = Version("v0", "Original", source.name, "original", self.created_at, image=source.working,
                           thumb="thumbnails/original.jpg" if persist else None)
        self.versions: list[Version] = [original]
        self.active_id = "v0"
        self.next_index = 1
        self.exports: list[ExportRecord] = []
        self.prompt_draft = ""
        self.cleared = False
        self._io = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lps-session-io")
        self._lock = threading.Lock()
        self._pending = 0
        self.io_errors: list[str] = []

    # -- construction ------------------------------------------------------------
    @classmethod
    def create(cls, source: imaging.SourceImage, sessions_root: Path, name: str, persist: bool,
               store_prompts: bool) -> "Session":
        session = cls(new_session_id(), name, source, sessions_root, persist, store_prompts)
        if persist:
            make_private_dir(session.dir)
            (session.dir / "variants").mkdir(exist_ok=True)
            (session.dir / "thumbnails").mkdir(exist_ok=True)
            atomic_write_bytes(session.dir / "thumbnails/original.jpg",
                               imaging.encode_thumbnail(source.working, session.frame))
            session.save_meta()
        return session

    @classmethod
    def resume(cls, folder: Path, sessions_root: Path, source_path: str | None = None,
               store_prompts: bool | None = None) -> "Session":
        folder = Path(folder)
        try:
            meta = read_json(folder / SESSION_FILE)
        except (OSError, ValueError) as exc:
            raise SessionError("Session can't be opened", f"The session record is missing or damaged ({exc}).")
        src_meta = meta.get("source", {})
        path = source_path or src_meta.get("path", "")
        if not path or not os.path.exists(path):
            raise SessionError("Original photo not found",
                               f"The session refers to “{path or 'an unknown file'}”, which is no longer there. "
                               "Locate the file to continue, or delete the session.", kind="missing_source",
                               data={"path": path, "name": src_meta.get("name", "")})
        source = imaging.load_source(path)
        if src_meta.get("sha256") and source.sha256 != src_meta["sha256"]:
            raise SessionError("This is a different photo",
                               f"“{source.name}” does not match the photo this session was created from "
                               "(its contents changed). Choose the original file.", kind="changed_source",
                               data={"path": path, "name": src_meta.get("name", "")})
        if [source.working.shape[1], source.working.shape[0]] != [src_meta.get("working_width"),
                                                                  src_meta.get("working_height")]:
            raise SessionError("Session can't be opened", "The working image size no longer matches this session.")
        if store_prompts is None:
            store_prompts = meta.get("store_prompts", True)
        session = cls(meta["id"], meta.get("name", meta["id"]), source, sessions_root, True, store_prompts)
        session.dir = folder
        session.created_at = meta.get("created_at", session.created_at)
        session.updated_at = meta.get("updated_at", session.created_at)
        session.frame = tuple(meta.get("frame", session.frame))
        session.auto_framed = meta.get("auto_framed", False)
        session.prompt_draft = (meta.get("prompt_draft") or "") if store_prompts else ""
        session.next_index = meta.get("next_index", 1)
        session.versions = [session.versions[0]]
        for v in meta.get("versions", []):
            if v.get("kind") != "edit":
                continue
            v = {k: v.get(k) for k in Version.__dataclass_fields__ if k != "image" and k in v}
            ver = Version(**v)
            if ver.file and (folder / ver.file).exists():
                session.versions.append(ver)
        active = meta.get("active_version", "v0")
        session.active_id = active if session.get(active) else "v0"
        session.exports = [ExportRecord(**e) for e in meta.get("exports", [])]
        if not store_prompts:
            for v in session.versions[1:]:
                v.prompt = v.negative_prompt = None
                v.title = v.label
        mask_path = folder / MASK_FILE
        if mask_path.exists():
            try:
                session.mask = imaging.load_png_mask(mask_path, session.mask.shape)
            except OSError:
                pass
        return session

    # -- versions ----------------------------------------------------------------
    def get(self, vid: str) -> Version | None:
        return next((v for v in self.versions if v.id == vid), None)

    @property
    def active(self) -> Version:
        return self.get(self.active_id) or self.versions[0]

    @property
    def original(self) -> Version:
        return self.versions[0]

    @property
    def edits(self) -> list[Version]:
        return [v for v in self.versions if v.kind == "edit"]

    def image(self, vid: str) -> np.ndarray:
        v = self.get(vid)
        if v is None:
            raise KeyError(vid)
        if v.image is None:
            if not (self.dir and v.file):
                raise SessionError("Version unavailable", f"{v.label} has no image data.")
            self.flush()
            try:
                arr = imaging.load_png_rgb(self.dir / v.file)
            except OSError as exc:
                raise SessionError("Version file missing", f"{v.label} could not be read ({exc}).")
            if arr.shape != self.source.working.shape:
                raise SessionError("Version file damaged", f"{v.label} has unexpected dimensions.")
            v.image = arr
        return v.image

    def set_active(self, vid: str) -> None:
        if self.get(vid) is None:
            raise KeyError(vid)
        self.active_id = vid
        self.touch()

    def add_version(self, image: np.ndarray, *, base: str, prompt: str, negative_prompt: str, params: dict,
                    seed: int, runtime_s: float, model: str, device: str, frame, coverage: float,
                    title: str | None = None) -> Version:
        n = self.next_index
        self.next_index += 1
        vid = f"v{n}"
        version = Version(vid, f"Edit {n:02d}", title or short_title(prompt), "edit", time.time(), base=base,
                          prompt=prompt, negative_prompt=negative_prompt, params=dict(params), seed=int(seed),
                          runtime_s=round(float(runtime_s), 1), model=model, device=device, frame=list(frame),
                          coverage=round(float(coverage), 4), image=image)
        if self.persist and self.dir:
            version.file = f"variants/{vid}.png"
            version.thumb = f"thumbnails/{vid}.jpg"
            folder = self.dir
            self._submit(lambda: atomic_write_bytes(folder / version.file, imaging.encode_png(image)))
            self._submit(lambda: atomic_write_bytes(folder / version.thumb,
                                                    imaging.encode_thumbnail(image, frame)))
        self.versions.append(version)
        self.active_id = vid
        self.touch()
        return version

    def delete_version(self, vid: str) -> list[tuple[str, bool, str]]:
        v = self.get(vid)
        if v is None or v.kind == "original":
            raise SessionError("Can't delete", "The original photo cannot be deleted from inside the app.")
        self.flush()
        results = []
        if self.dir:
            for rel in (v.file, v.thumb):
                if not rel:
                    continue
                p = self.dir / rel
                if p.exists() and is_inside(p, self.dir) and not os.path.islink(p):
                    try:
                        os.remove(p)
                        results.append((rel, True, "Deleted"))
                    except OSError as exc:
                        results.append((rel, False, str(exc)))
        self.versions.remove(v)
        if self.active_id == vid:
            fallback = self.get(v.base) if v.base else None
            self.active_id = fallback.id if fallback else "v0"
        self.touch()
        return results

    def rate(self, vid: str, rating: str) -> None:
        v = self.get(vid)
        if v:
            v.rating = rating
            self.touch()

    # -- exports -----------------------------------------------------------------
    def record_export(self, record: ExportRecord) -> None:
        self.exports.append(record)
        self.touch()

    @property
    def protected_paths(self) -> list[str]:
        return [self.source.path] + [e.path for e in self.exports]

    # -- persistence -------------------------------------------------------------
    def touch(self) -> None:
        self.updated_at = time.time()
        if self.persist and self.dir and not self.cleared:
            self.save_meta()

    def meta(self) -> dict:
        return {
            "app": "Local Portrait Studio", "schema": SCHEMA, "id": self.id, "name": self.name,
            "created_at": self.created_at, "updated_at": self.updated_at,
            "source": self.source.info(), "frame": list(self.frame), "auto_framed": self.auto_framed,
            "store_prompts": self.store_prompts,
            "prompt_draft": self.prompt_draft if self.store_prompts else None,
            "active_version": self.active_id, "next_index": self.next_index,
            "versions": [v.to_json(self.store_prompts) for v in self.versions],
            "exports": [asdict(e) for e in self.exports],
        }

    def save_meta(self) -> None:
        if not (self.persist and self.dir) or self.cleared:
            return
        meta = self.meta()
        folder = self.dir
        self._submit(lambda: atomic_write_json(folder / SESSION_FILE, meta))

    def save_mask(self) -> None:
        if not (self.persist and self.dir) or self.cleared:
            return
        data = imaging.encode_png(self.mask.copy())
        folder = self.dir
        self._submit(lambda: atomic_write_bytes(folder / MASK_FILE, data))

    def _submit(self, fn) -> None:
        with self._lock:
            self._pending += 1

        def run():
            try:
                fn()
            except OSError as exc:
                self.io_errors.append(f"{exc.__class__.__name__}: {exc}")
            finally:
                with self._lock:
                    self._pending -= 1

        self._io.submit(run)

    @property
    def pending_writes(self) -> int:
        with self._lock:
            return self._pending

    def flush(self) -> None:
        """Block until queued writes have finished."""
        self._io.submit(lambda: None).result()

    def close(self) -> None:
        if self.persist and self.dir and not self.cleared:
            self.save_mask()
            self.save_meta()
        self.flush()
        self._io.shutdown(wait=True)

    # -- file lifecycle ----------------------------------------------------------
    def files(self) -> list[FileEntry]:
        return list_session_files(self.dir) if (self.dir and self.dir.exists()) else []

    def disk_usage(self) -> int:
        return sum(f.size for f in self.files())

    def clear_working_files(self) -> list[tuple[str, bool, str]]:
        """Delete this session's working files; the original and exports are never touched."""
        if not self.dir:
            return []
        self.flush()
        self.cleared = True
        return delete_session_folder(self.dir, self.sessions_root, self.protected_paths)
