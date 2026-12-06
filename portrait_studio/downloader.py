"""One-time model download: the only time anything in this project uses the network.

It never runs inside the editor or the inference engine (both keep their network guard). The Setup
Assistant starts it as a separate helper process, and the command line (`install_model.sh`) and the
installer build script call it directly. It contacts only huggingface.co, which redirects file
downloads to its CDN. Files are resumable (HTTP Range) and verified against the SHA-256 published
by Hugging Face before the model becomes visible to the app.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__
from .engine.models import DEFAULT_MODEL, HELPER_MODELS, KNOWN_MODELS, MANIFEST, PARSER_FOLDER, PARSER_KEY

DEFAULT_BASE = "https://huggingface.co"
ALLOW = ("model_index.json", "*/*.json", "*/*.txt", "*/*.fp16.safetensors")
ALLOW_PARSER = ("config.json", "preprocessor_config.json", "model.safetensors")
CHUNK = 1 << 20


class DownloadError(Exception):
    def __init__(self, title: str, message: str):
        super().__init__(f"{title}: {message}")
        self.title = title
        self.message = message


class Canceled(Exception):
    pass


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi  # bundled CA list: frozen apps can't rely on the build machine's OpenSSL paths

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _open(url: str, headers: dict | None = None, timeout: float = 30):
    req = urllib.request.Request(url, headers={"User-Agent": f"LocalPortraitStudio/{__version__}", **(headers or {})})
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())
    except urllib.error.HTTPError as exc:
        if exc.code == 416:
            raise
        if exc.code in (401, 403):
            raise DownloadError("Model not available", "This model requires a sign-in on Hugging Face, which this "
                                                        "app does not support. Choose another model.")
        if exc.code == 404:
            raise DownloadError("Model not found", "The model or one of its files no longer exists on Hugging Face.")
        raise DownloadError("Download failed", f"The server answered with an error ({exc.code}). Try again later.")
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ssl.SSLError):
            raise DownloadError("Secure connection failed", f"{reason}. Check the Mac's date and time, then try "
                                                            "again.")
        raise DownloadError("No internet connection", "Connect to the internet for this one-time download, or set "
                                                      "up the model from a folder or USB drive.")
    except (socket.timeout, TimeoutError):
        raise DownloadError("The connection timed out", "The network is slow or unavailable. Try again.")


def model_info(key: str) -> dict:
    if key in HELPER_MODELS:
        repo, name, size, note = HELPER_MODELS[key]
        return {"key": key, "repo": repo, "name": name, "size_text": size, "note": note, "folder": PARSER_FOLDER,
                "allow": ALLOW_PARSER, "pipeline": False}
    repo, name, size, note = KNOWN_MODELS[key]
    return {"key": key, "repo": repo, "name": name, "size_text": size, "note": note, "folder": repo.split("/")[-1],
            "allow": ALLOW, "pipeline": True}


def plan(repo: str, revision: str = "main", base: str = DEFAULT_BASE, skip_safety: bool = False,
         allow=ALLOW, pipeline: bool = True) -> dict:
    """Ask Hugging Face which files to fetch (half-precision weights + configs), with sizes and hashes."""
    with _open(f"{base}/api/models/{repo}/revision/{revision}?blobs=true") as resp:
        data = json.load(resp)
    files = []
    for s in data.get("siblings", []):
        name = s["rfilename"]
        if not any(fnmatch.fnmatch(name, pat) for pat in allow):
            continue
        if skip_safety and name.startswith(("safety_checker/", "feature_extractor/")):
            continue
        lfs = s.get("lfs") or {}
        files.append({"path": name, "size": int(s.get("size") or lfs.get("size") or 0),
                      "sha256": lfs.get("sha256")})
    if pipeline and not any(f["path"] == "model_index.json" for f in files):
        raise DownloadError("Not a usable model", f"{repo} is not a diffusers-format model.")
    if not files:
        raise DownloadError("Not a usable model", f"{repo} has none of the expected files.")
    card = data.get("cardData") or {}
    return {"repo": repo, "revision": data.get("sha") or revision, "license": card.get("license"), "files": files,
            "total": sum(f["size"] for f in files)}


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_name(rel: str) -> str:
    parts = Path(rel).parts
    if not parts or Path(rel).is_absolute() or ".." in parts:
        raise DownloadError("Unexpected file name", f"Refusing to write “{rel}”.")
    return rel


def _install(staging: Path, final: Path) -> None:
    """Swap the verified staging folder into place."""
    old = None
    if final.exists():
        old = final.with_name(f".replaced-{final.name}-{int(time.time())}")
        os.replace(final, old)
    os.replace(staging, final)
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)


def download(key: str | None, dest_root, progress=None, should_cancel=None, base: str = DEFAULT_BASE,
             repo: str | None = None, skip_safety: bool = False, installed_by: str = "Setup Assistant",
             plan_data: dict | None = None, offset: int = 0, grand_total: int | None = None) -> Path:
    """Download a model into ``dest_root/<folder>``. Resumes a previous partial download.

    ``offset``/``grand_total`` let several downloads report one combined progress bar."""
    info = model_info(key) if key else {"repo": repo, "name": repo.split("/")[-1], "folder": repo.split("/")[-1],
                                        "note": "", "allow": ALLOW, "pipeline": True}
    dest_root = Path(dest_root).expanduser()
    dest_root.mkdir(parents=True, exist_ok=True)
    final = dest_root / info["folder"]
    staging = dest_root / f".downloading-{info['folder']}"
    staging.mkdir(exist_ok=True)
    p = plan_data or plan(info["repo"], base=base, skip_safety=skip_safety, allow=info["allow"],
                          pipeline=info["pipeline"])

    def existing(f):
        target = staging / f["path"]
        part = target.with_name(target.name + ".part")
        if target.exists() and target.stat().st_size == f["size"]:
            return f["size"]
        return part.stat().st_size if part.exists() else 0

    have = sum(min(existing(f), f["size"]) for f in p["files"])
    free = shutil.disk_usage(dest_root).free
    need = p["total"] - have
    if free < need + 300_000_000:
        raise DownloadError("Not enough disk space", f"The model needs {need / 1e9:.1f} GB more space but only "
                                                     f"{free / 1e9:.1f} GB is free.")
    done = have
    last = 0.0
    started = time.time()
    hashes = {}

    def report(path, force=False):
        nonlocal last
        now = time.time()
        if progress and (force or now - last > 0.2):
            last = now
            progress({"done": offset + done, "total": grand_total or p["total"], "file": path,
                      "elapsed": now - started, "session_bytes": done - have})

    for f in p["files"]:
        rel = _safe_name(f["path"])
        target = staging / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.stat().st_size == f["size"]:
            hashes[rel] = _hash_file(target)
            continue
        part = target.with_name(target.name + ".part")
        start = part.stat().st_size if part.exists() else 0
        if start > f["size"]:
            part.unlink()
            start = 0
        digest = hashlib.sha256()
        if start:
            with open(part, "rb") as fh:
                for block in iter(lambda: fh.read(CHUNK), b""):
                    digest.update(block)
        url = f"{base}/{p['repo']}/resolve/{p['revision']}/{rel}"
        if start < f["size"] or f["size"] == 0:
            try:
                resp = _open(url, {"Range": f"bytes={start}-"} if start else None)
            except urllib.error.HTTPError:  # 416: range not satisfiable -> start over
                part.unlink(missing_ok=True)
                start, digest = 0, hashlib.sha256()
                resp = _open(url)
            with resp:
                if start and resp.status != 206:   # server ignored the range: start this file over
                    done -= start
                    start, digest = 0, hashlib.sha256()
                with open(part, "ab" if start else "wb") as fh:
                    while True:
                        if should_cancel and should_cancel():
                            raise Canceled()
                        try:
                            block = resp.read(CHUNK)
                        except (socket.timeout, TimeoutError, ConnectionError, OSError):
                            raise DownloadError("The connection was interrupted", "Try again; the download resumes "
                                                                                  "where it stopped.")
                        if not block:
                            break
                        fh.write(block)
                        digest.update(block)
                        done += len(block)
                        report(rel)
        size = part.stat().st_size
        if f["size"] and size != f["size"]:
            raise DownloadError("The download was incomplete", "Try again; it resumes where it stopped.")
        actual = digest.hexdigest()
        if f["sha256"] and actual != f["sha256"]:
            part.unlink(missing_ok=True)
            raise DownloadError("A file was damaged in transit", f"{rel} did not match its published checksum and "
                                                                 "was discarded. Try again.")
        os.replace(part, target)
        hashes[rel] = actual
        report(rel, force=True)

    manifest = {
        "app": "Local Portrait Studio", "display_name": info["name"], "repo_id": p["repo"], "revision": p["revision"],
        "license": p["license"], "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"), "installed_by": installed_by,
        "source": base.replace("https://", ""), "note": info.get("note", ""),
        "files": [{"path": f["path"], "size": f["size"], "sha256": hashes.get(f["path"])} for f in p["files"]],
    }
    if skip_safety:
        index_path = staging / "model_index.json"
        index = json.loads(index_path.read_text())
        for comp in ("safety_checker", "feature_extractor"):
            if comp in index:
                index[comp] = [None, None]
        index["requires_safety_checker"] = False
        index_path.write_text(json.dumps(index, indent=2))
        for item in manifest["files"]:
            if item["path"] == "model_index.json":
                item["size"] = index_path.stat().st_size
                item["sha256"] = _hash_file(index_path)
    (staging / MANIFEST).write_text(json.dumps(manifest, indent=2))
    _install(staging, final)
    report("", force=True)
    return final


def download_many(keys: list[str], dest_root, progress=None, should_cancel=None, base: str = DEFAULT_BASE,
                  installed_by: str = "Setup Assistant") -> list[Path]:
    """Download several models (e.g. the editing model + the portrait-analysis helper) with one progress bar."""
    plans = []
    for key in keys:
        info = model_info(key)
        plans.append(plan(info["repo"], base=base, allow=info["allow"], pipeline=info["pipeline"]))
    grand = sum(p["total"] for p in plans)
    paths, offset = [], 0
    for key, p in zip(keys, plans):
        paths.append(download(key, dest_root, progress, should_cancel, base=base, installed_by=installed_by,
                              plan_data=p, offset=offset, grand_total=grand))
        offset += p["total"]
    return paths


def copy_model(source, dest_root, progress=None, should_cancel=None) -> Path:
    """Copy a model folder (e.g. from a USB drive) into the app's model folder, then verify it."""
    from .engine.models import check_model

    source = Path(source)
    check = check_model(source)
    if not check.ok:
        raise DownloadError("This folder is not a usable model", check.problems[0] if check.problems else "")
    dest_root = Path(dest_root)
    dest_root.mkdir(parents=True, exist_ok=True)
    final = dest_root / source.name
    if final.resolve() == source.resolve():
        return final
    staging = dest_root / f".copying-{source.name}"
    shutil.rmtree(staging, ignore_errors=True)
    files = [f for f in source.rglob("*") if f.is_file() and ".cache" not in f.parts]
    total = sum(f.stat().st_size for f in files)
    if shutil.disk_usage(dest_root).free < total + 300_000_000:
        raise DownloadError("Not enough disk space", f"The model needs {total / 1e9:.1f} GB.")
    done = 0
    started = time.time()
    for f in files:
        rel = f.relative_to(source)
        out = staging / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "rb") as src, open(out, "wb") as dst:
            while True:
                if should_cancel and should_cancel():
                    shutil.rmtree(staging, ignore_errors=True)
                    raise Canceled()
                block = src.read(CHUNK * 4)
                if not block:
                    break
                dst.write(block)
                done += len(block)
                if progress:
                    progress({"done": done, "total": total, "file": rel.as_posix(), "elapsed": time.time() - started,
                              "session_bytes": done})
    after = check_model(staging)
    if not after.ok:
        shutil.rmtree(staging, ignore_errors=True)
        raise DownloadError("The copied model failed verification", after.problems[0] if after.problems else "")
    _install(staging, final)
    return final


def installer_main(job: dict, evt_q, cancel_evt) -> None:
    """Entry point of the helper process started by the Setup Assistant. Deliberately no network guard."""
    from .logs import ensure_std_streams

    ensure_std_streams("setup")

    def emit(ev):
        try:
            evt_q.put(ev)
        except Exception:
            pass

    try:
        if job.get("copy_from"):
            path = copy_model(job["copy_from"], job["dest"], lambda p: emit({"type": "progress", **p}),
                              cancel_evt.is_set)
        else:
            keys = job.get("keys") or [job.get("key")]
            paths = download_many(keys, job["dest"], lambda p: emit({"type": "progress", **p}), cancel_evt.is_set,
                                  base=job.get("base", DEFAULT_BASE))
            path = paths[0]
        emit({"type": "done", "path": str(path)})
    except Canceled:
        emit({"type": "canceled"})
    except DownloadError as exc:
        emit({"type": "error", "title": exc.title, "message": exc.message})
    except Exception as exc:  # pragma: no cover - unexpected
        emit({"type": "error", "title": "Setup failed", "message": f"{exc.__class__.__name__}: {exc}"})


def main(argv: list[str] | None = None) -> int:
    """Command line: python -m portrait_studio.downloader [--model sd15|dreamshaper8|sdxl] [--dest DIR]."""
    from .config import app_root

    parser = argparse.ArgumentParser(description="One-time, online download of an inpainting model.")
    parser.add_argument("--model", default=DEFAULT_MODEL, choices=sorted(KNOWN_MODELS) + [PARSER_KEY])
    parser.add_argument("--no-parser", action="store_true",
                        help="Skip the portrait-analysis helper model (precise face protection and smart select)")
    parser.add_argument("--dest", default=None, help="Model folder (default ~/LocalPortraitStudio/Models)")
    parser.add_argument("--list", action="store_true", help="List available models")
    parser.add_argument("--no-safety-checker", action="store_true", help="Skip the safety-checker weights")
    parser.add_argument("--installed-by", default="install_model.sh", help=argparse.SUPPRESS)
    parser.add_argument("--base", default=DEFAULT_BASE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.list:
        for key, (repo, name, size, note) in KNOWN_MODELS.items():
            mark = " (default)" if key == DEFAULT_MODEL else ""
            print(f"  {key:13s} {name}{mark}\n  {'':13s} {repo} · ~{size} · {note}\n")
        return 0
    dest = Path(args.dest).expanduser() if args.dest else app_root() / "Models"
    info = model_info(args.model)
    print(f"Installing {info['name']} ({info['repo']}, ~{info['size_text']}) into {dest}")

    def show(p):
        total = max(1, p["total"])
        rate = p["session_bytes"] / max(0.5, p["elapsed"]) / 1e6
        sys.stdout.write(f"\r  {100 * p['done'] / total:5.1f}%  {p['done'] / 1e9:.2f} / {total / 1e9:.2f} GB  "
                         f"{rate:6.1f} MB/s   ")
        sys.stdout.flush()

    try:
        path = download(args.model, dest, show, base=args.base, skip_safety=args.no_safety_checker,
                        installed_by=args.installed_by)
        if args.model != PARSER_KEY and not args.no_parser:
            helper = model_info(PARSER_KEY)
            print(f"\nInstalling {helper['name']} ({helper['repo']}, ~{helper['size_text']}). {helper['note']}")
            download(PARSER_KEY, dest, show, base=args.base, installed_by=args.installed_by)
    except DownloadError as exc:
        print(f"\n{exc.title}: {exc.message}")
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to resume.")
        return 130
    print(f"\nDone: {path}\nAll files verified against their published SHA-256 checksums. You can now work offline.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
