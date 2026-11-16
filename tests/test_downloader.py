"""The one-time model downloader: plan, resume, checksum verification, offline errors (helper process)."""

import json

import pytest
from conftest import FakeHub, REPO

from portrait_studio import downloader
from portrait_studio.engine.models import check_model


@pytest.fixture(autouse=True)
def unguarded(monkeypatch):
    """Other tests install the network guard in this process; the downloader runs in a helper process
    without it, so emulate that by restoring the real socket functions for these tests."""
    import socket

    import _socket

    monkeypatch.setattr(socket.socket, "connect", _socket.socket.connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _socket.socket.connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", _socket.getaddrinfo)


def test_plan_selects_half_precision_weights_and_configs(hub):
    p = downloader.plan(REPO, base=hub)
    names = {f["path"] for f in p["files"]}
    assert "unet/diffusion_pytorch_model.fp16.safetensors" in names
    assert "unet/diffusion_pytorch_model.safetensors" not in names and "README.md" not in names
    assert p["revision"] == "abc123" and p["license"] == "test"


def test_download_verifies_and_installs(hub, tmp_path):
    progress = []
    path = downloader.download(None, tmp_path, progress.append, base=hub, repo=REPO)
    assert path == tmp_path / "tiny-inpainting"
    assert not (tmp_path / ".downloading-tiny-inpainting").exists()
    check = check_model(path)
    assert check.ok, check.problems
    manifest = json.loads((path / "lps_manifest.json").read_text())
    assert manifest["revision"] == "abc123" and manifest["installed_by"] == "Setup Assistant"
    assert all(f["sha256"] for f in manifest["files"])
    assert progress[-1]["done"] == progress[-1]["total"]


def test_download_resumes_after_interruption(hub, tmp_path):
    name = "unet/diffusion_pytorch_model.fp16.safetensors"
    FakeHub.drop_after[name] = 400_000
    with pytest.raises(downloader.DownloadError):
        downloader.download(None, tmp_path, base=hub, repo=REPO)
    part = tmp_path / ".downloading-tiny-inpainting" / (name + ".part")
    assert part.exists() and 0 < part.stat().st_size < len(FakeHub.files[name])
    path = downloader.download(None, tmp_path, base=hub, repo=REPO)   # resumes with a Range request
    assert (path / name).read_bytes() == FakeHub.files[name]


def test_corrupted_file_is_rejected(hub, tmp_path):
    FakeHub.corrupt.add("vae/diffusion_pytorch_model.fp16.safetensors")
    with pytest.raises(downloader.DownloadError) as err:
        downloader.download(None, tmp_path, base=hub, repo=REPO)
    assert "checksum" in err.value.message
    assert not (tmp_path / "tiny-inpainting").exists()     # nothing half-verified becomes visible


def test_offline_gives_friendly_error(tmp_path):
    with pytest.raises(downloader.DownloadError) as err:
        downloader.download(None, tmp_path, base="http://127.0.0.1:9", repo=REPO)
    assert err.value.title == "No internet connection"


def test_copy_from_folder(hub, tmp_path):
    src = downloader.download(None, tmp_path / "usb", base=hub, repo=REPO)
    dest = downloader.copy_model(src, tmp_path / "Models")
    assert check_model(dest).ok and dest.parent == tmp_path / "Models"
