"""Core guarantees from the acceptance checklist (items 03, 05, 07, 08, 09, 10, 11)."""

import hashlib
import os
import socket

import numpy as np
import pytest
from PIL import Image

from portrait_studio import imaging, netguard
from portrait_studio.engine import models
from portrait_studio.session import Session, SessionError, delete_session_folder, scan_sessions


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def test_load_source_is_read_only_and_validates(portrait_file, tmp_path):
    before = (sha(portrait_file), os.stat(portrait_file).st_mtime_ns)
    src = imaging.load_source(portrait_file)
    assert src.working.shape == (1200, 900, 3)
    assert src.sha256 == before[0]
    assert (sha(portrait_file), os.stat(portrait_file).st_mtime_ns) == before

    bad = tmp_path / "broken.jpg"
    bad.write_bytes(b"not an image at all")
    with pytest.raises(imaging.ImageLoadError):
        imaging.load_source(bad)
    with pytest.raises(imaging.ImageLoadError):
        imaging.load_source(tmp_path / "missing.png")
    unsupported = tmp_path / "doc.gif"
    Image.new("RGB", (400, 400)).save(unsupported)
    with pytest.raises(imaging.ImageLoadError):
        imaging.load_source(unsupported)
    tiny = tmp_path / "tiny.png"
    Image.new("RGB", (100, 100)).save(tiny)
    with pytest.raises(imaging.ImageLoadError):
        imaging.load_source(tiny)


def test_exif_orientation_and_downscale(tmp_path):
    arr = np.zeros((3000, 4000, 3), np.uint8)
    arr[:, :2000] = 255
    im = Image.fromarray(arr)
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 CW when displayed
    path = tmp_path / "rotated.jpg"
    im.save(path, exif=exif.tobytes())
    src = imaging.load_source(path)
    assert (src.width, src.height) == (3000, 4000)
    assert max(src.working.shape[:2]) == imaging.WORKING_MAX_EDGE
    assert src.working.shape[0] > src.working.shape[1]  # portrait after orientation


def test_composite_keeps_unmasked_pixels_identical():
    rng = np.random.default_rng(1)
    base = rng.integers(0, 256, (800, 600, 3), dtype=np.uint8)
    mask = np.zeros((800, 600), np.uint8)
    mask[500:760, 100:500] = 255
    frame = (0, 100, 600)
    inputs = imaging.prepare_generation(base, mask, frame, 512, face=None, protect_face=False)
    generated = np.full((inputs.height, inputs.width, 3), 7, np.uint8)
    out = imaging.composite(base, generated, inputs, color_match=False, grain=False)
    x, y, s = frame
    untouched = np.ones(base.shape[:2], bool)
    untouched[y:y + s, x:x + s] = inputs.blend <= 0
    assert np.array_equal(out[untouched], base[untouched])
    assert (out[600:700, 200:400] == 7).all()
    assert base is not out


def test_face_protection_removes_face_from_mask():
    base = np.full((1000, 1000, 3), 128, np.uint8)
    mask = np.full((1000, 1000), 255, np.uint8)
    face = (400, 300, 200, 240)
    inputs = imaging.prepare_generation(base, mask, (0, 0, 1000), 512, face=face, protect_face=True)
    assert inputs.protected_face
    assert inputs.blend[300 + 120, 500] == 0.0           # face centre is never blended
    assert inputs.mask[int((300 + 120) * 0.512), 256] == 0  # and the model may not repaint it
    assert inputs.coverage < 1.0


def test_paint_stroke_and_coverage():
    mask = np.zeros((400, 400), np.uint8)
    box = imaging.paint_stroke(mask, (100, 100), (300, 100), 40)
    assert mask[100, 200] == 255 and mask[300, 200] == 0
    assert box[0] <= 80 and box[2] >= 320
    cov = imaging.mask_coverage(mask, (0, 0, 400))
    assert 0.03 < cov < 0.08
    imaging.paint_stroke(mask, (100, 100), (300, 100), 60, erase=True)
    assert imaging.mask_coverage(mask, (0, 0, 400)) == 0.0


def test_auto_frame_is_square_and_inside():
    for w, h, face in [(900, 1200, (300, 300, 300, 360)), (4000, 3000, None), (600, 600, None)]:
        x, y, s = imaging.auto_frame(w, h, face)
        assert 0 <= x and 0 <= y and x + s <= w and y + s <= h


def test_smart_masks_run():
    img = np.asarray(Image.fromarray(__import__("conftest").make_portrait()))
    frame = (0, 150, 900)
    bg = imaging.background_mask(img, frame, None)
    assert bg.shape == (900, 900) and 0 < (bg > 0).mean() < 1


def test_export_atomic_and_strips_metadata(tmp_path, portrait_file):
    src = imaging.load_source(portrait_file)
    im = imaging.render_export(src.working, (0, 0, 900), 512)
    out = tmp_path / "out" / "profile.png"
    out.parent.mkdir()
    n = imaging.save_export(im, out, "png", strip_metadata=True)
    assert out.stat().st_size == n
    with Image.open(out) as reread:
        assert reread.size == (512, 512)
        assert len(reread.getexif()) == 0
    assert not list(out.parent.glob(".*partial"))
    jpg = tmp_path / "out" / "profile.jpg"
    imaging.save_export(im, jpg, "jpeg", ai_note=True)
    with Image.open(jpg) as reread:
        assert "AI-edited" in reread.getexif().get(0x010E, "")
    with pytest.raises(imaging.ExportError):
        imaging.save_export(im, tmp_path / "nope" / "x.png", "png")


def test_session_lifecycle_and_cleanup_never_touch_original_or_export(tmp_path, portrait_file):
    root = tmp_path / "Sessions"
    root.mkdir()
    original_hash = sha(portrait_file)
    src = imaging.load_source(portrait_file)
    s = Session.create(src, root, "Test", persist=True, store_prompts=False)
    s.mask[700:1000, 200:700] = 255
    s.save_mask()
    img = src.working.copy()
    img[800:900, 300:600] = 0
    v = s.add_version(img, base="v0", prompt="Navy blazer", negative_prompt="", params={"steps": 30}, seed=1,
                      runtime_s=1.0, model="m", device="cpu", frame=s.frame, coverage=0.2)
    s.flush()
    assert (s.dir / v.file).exists() and (s.dir / v.thumb).exists()
    meta = (s.dir / "session.json").read_text()
    assert "Navy blazer" not in meta  # prompts not stored when disabled

    export = s.dir.parent.parent / "export.png"
    export.write_bytes(b"x")
    from portrait_studio.session import ExportRecord
    s.record_export(ExportRecord(str(export), 0, v.id, 512, "png", 1, True))
    stray = s.dir / "notes.txt"
    stray.write_text("user file")

    summaries = scan_sessions(root)
    assert summaries and summaries[0].versions == 1

    resumed = Session.resume(s.dir, root)
    assert resumed.active_id == v.id and resumed.mask.max() == 255
    assert np.array_equal(resumed.image(v.id), img)
    resumed.close()

    results = s.clear_working_files()
    assert all(ok for rel, ok, _ in results if rel != "notes.txt")
    assert stray.exists()                      # unknown files are left alone
    assert export.exists()                     # exports are never deleted
    assert sha(portrait_file) == original_hash  # original untouched
    assert not (s.dir / "variants").exists()


def test_cleanup_refuses_outside_workspace(tmp_path):
    root = tmp_path / "Sessions"
    root.mkdir()
    outside = tmp_path / "Elsewhere"
    outside.mkdir()
    (outside / "session.json").write_text("{}")
    res = delete_session_folder(outside, root)
    assert res and not res[0][1]
    assert (outside / "session.json").exists()


def test_memory_only_session_writes_nothing(tmp_path, portrait_file):
    root = tmp_path / "Sessions"
    root.mkdir()
    src = imaging.load_source(portrait_file)
    s = Session.create(src, root, "Private", persist=False, store_prompts=True)
    s.add_version(src.working.copy(), base="v0", prompt="x", negative_prompt="", params={}, seed=1, runtime_s=1,
                  model="m", device="cpu", frame=s.frame, coverage=0.1)
    s.save_mask()
    s.close()
    assert list(root.iterdir()) == []


def test_resume_detects_missing_source(tmp_path, portrait_file):
    root = tmp_path / "Sessions"
    root.mkdir()
    src = imaging.load_source(portrait_file)
    s = Session.create(src, root, "Gone", persist=True, store_prompts=True)
    s.close()
    portrait_file.rename(portrait_file.with_name("moved.jpg"))
    with pytest.raises(SessionError) as err:
        Session.resume(s.dir, root)
    assert err.value.kind == "missing_source"


def test_netguard_blocks_outbound():
    netguard.install("test")
    before = netguard.blocked_count()
    with pytest.raises(netguard.NetworkBlockedError):
        socket.create_connection(("example.com", 443), timeout=1)
    with pytest.raises(netguard.NetworkBlockedError):
        socket.socket(socket.AF_INET, socket.SOCK_STREAM).connect(("1.1.1.1", 443))
    assert netguard.blocked_count() == before + 2
    result = netguard.self_test()
    assert result["ok"], result
    assert netguard.blocked_count() == before + 2  # self-tests are not counted as app requests
    a, b = socket.socketpair()  # local IPC still works
    a.sendall(b"ok")
    assert b.recv(2) == b"ok"
    assert os.environ["HF_HUB_OFFLINE"] == "1"


def test_model_check_rejects_non_inpainting(tmp_path):
    folder = tmp_path / "base-model"
    for comp in ("unet", "vae", "text_encoder"):
        (folder / comp).mkdir(parents=True)
        (folder / comp / "config.json").write_text("{}")
        (folder / comp / "diffusion_pytorch_model.safetensors").write_bytes(b"0")
    (folder / "unet" / "config.json").write_text('{"in_channels": 4, "sample_size": 64}')
    (folder / "vae" / "config.json").write_text('{"block_out_channels": [1,2,3,4]}')
    (folder / "model_index.json").write_text(
        '{"_class_name": "StableDiffusionPipeline", "unet": ["diffusers", "UNet2DConditionModel"],'
        ' "vae": ["diffusers", "AutoencoderKL"], "text_encoder": ["transformers", "CLIPTextModel"]}')
    check = models.check_model(folder)
    assert not check.ok and any("inpainting" in p for p in check.problems)
    (folder / "unet" / "config.json").write_text('{"in_channels": 9, "sample_size": 64}')
    check = models.check_model(folder)
    assert check.ok and check.native_res == 512
    assert models.check_model(tmp_path / "nothing").problems
