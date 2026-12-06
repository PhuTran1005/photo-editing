import hashlib
import http.server
import json
import os
import re
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def make_portrait(width=900, height=1200, seed=0):
    """A synthetic 'portrait': gradient backdrop, skin-tone head, shirt."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:height, 0:width]
    img = np.zeros((height, width, 3), np.float32)
    img[...] = np.stack([180 + 30 * xx / width, 190 + 20 * yy / height, 200 * np.ones_like(xx)], -1)
    cx, cy, r = width / 2, height * 0.38, width * 0.17
    head = ((xx - cx) / r) ** 2 + ((yy - cy) / (r * 1.3)) ** 2 <= 1
    img[head] = (214, 168, 140)
    shirt = (yy > height * 0.62) & (np.abs(xx - cx) < width * 0.38)
    img[shirt] = (120, 135, 160)
    img += rng.normal(0, 3, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


@pytest.fixture
def portrait_file(tmp_path):
    path = tmp_path / "photos" / "portrait_01.jpg"
    path.parent.mkdir()
    Image.fromarray(make_portrait()).save(path, quality=92)
    return path


@pytest.fixture
def lps_home(tmp_path, monkeypatch):
    home = tmp_path / "LPSHome"
    monkeypatch.setenv("LPS_HOME", str(home))
    return home


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from portrait_studio.ui.theme import ThemeManager

    if ThemeManager.get() is None:
        ThemeManager(app).apply("light")
    return app


# ---------------------------------------------------------------------------
# A tiny fake Hugging Face (model API + file downloads with Range support)
# ---------------------------------------------------------------------------
REPO = "team5/tiny-inpainting"


def _files():
    unet_cfg = json.dumps({"in_channels": 9, "sample_size": 64}).encode()
    vae_cfg = json.dumps({"block_out_channels": [1, 2, 3, 4]}).encode()
    te_cfg = json.dumps({"hidden_size": 768}).encode()
    index = json.dumps({"_class_name": "StableDiffusionInpaintPipeline",
                        "unet": ["diffusers", "UNet2DConditionModel"], "vae": ["diffusers", "AutoencoderKL"],
                        "text_encoder": ["transformers", "CLIPTextModel"]}).encode()
    return {
        "model_index.json": index,
        "unet/config.json": unet_cfg,
        "unet/diffusion_pytorch_model.fp16.safetensors": bytes(range(256)) * 4000,   # ~1 MB
        "unet/diffusion_pytorch_model.safetensors": b"fp32 weights are not downloaded",
        "vae/config.json": vae_cfg,
        "vae/diffusion_pytorch_model.fp16.safetensors": b"v" * 300_000,
        "text_encoder/config.json": te_cfg,
        "text_encoder/model.fp16.safetensors": b"t" * 200_000,
        "README.md": b"not downloaded",
    }


def _parser_files():
    cfg = json.dumps({"id2label": {"0": "background", "1": "skin", "2": "nose", "13": "hair", "18": "cloth"}}).encode()
    return {"config.json": cfg, "preprocessor_config.json": b"{}", "model.safetensors": b"p" * 50_000,
            "README.md": b"not downloaded"}


class FakeHub(http.server.BaseHTTPRequestHandler):
    files: dict = {}
    corrupt: set = set()
    drop_after: dict = {}      # path -> bytes to send before cutting the connection (once)

    def log_message(self, *a):
        pass

    def do_GET(self):
        m = re.match(r"^/api/models/([^/]+/[^/]+)/revision/", self.path)
        if m:
            siblings = []
            files = _parser_files() if "face-parsing" in m.group(1) else self.files
            for name, data in files.items():
                entry = {"rfilename": name, "size": len(data)}
                if name.endswith(".safetensors"):
                    entry["lfs"] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
                siblings.append(entry)
            body = json.dumps({"sha": "abc123", "siblings": siblings, "cardData": {"license": "test"}}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        m = re.match(r"^/([^/]+/[^/]+)/resolve/abc123/(.+)$", self.path)
        if not m:
            self.send_error(404)
            return
        name = m.group(2)
        data = (_parser_files() if "face-parsing" in m.group(1) else self.files).get(name)
        if data is None:
            self.send_error(404)
            return
        if name in self.corrupt:
            data = b"X" + data[1:]
        start = 0
        rng = self.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            self.send_response(200)
        payload = data[start:]
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        cut = self.drop_after.pop(name, None)
        if cut is not None:
            self.wfile.write(payload[:cut])
            self.wfile.flush()
            self.connection.close()
            return
        self.wfile.write(payload)


@pytest.fixture
def hub():
    FakeHub.files = _files()
    FakeHub.corrupt = set()
    FakeHub.drop_after = {}
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeHub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


