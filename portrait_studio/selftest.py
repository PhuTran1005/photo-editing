"""Headless check of an installed or packaged app: `<app> --self-test [--model DIR] [--out FILE]`.

The installer build script runs this on the freshly built .app before making the disk image, so a
missing library, data file or broken engine start is caught on the build Mac instead of by a user.
Exit code 0 = everything passed.
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback


def main(argv: list[str]) -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    args = [a for a in argv if a != "--self-test"]
    model_arg = args[args.index("--model") + 1] if "--model" in args else None
    out_path = args[args.index("--out") + 1] if "--out" in args else None
    steps = int(args[args.index("--steps") + 1]) if "--steps" in args else 2
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    results: list[dict] = []

    def check(name: str, fn) -> object:
        t0 = time.time()
        try:
            detail = fn()
            results.append({"check": name, "ok": True, "detail": str(detail), "seconds": round(time.time() - t0, 1)})
            return detail
        except Exception as exc:
            results.append({"check": name, "ok": False, "detail": f"{exc.__class__.__name__}: {exc}",
                            "trace": traceback.format_exc()[-2000:], "seconds": round(time.time() - t0, 1)})
            return None
        finally:
            r = results[-1]
            print(f"[{'PASS' if r['ok'] else 'FAIL'}] {name}: {r['detail']}", flush=True)

    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([sys.argv[0]])

    def qt():
        from PySide6 import QtCore
        from PySide6.QtSvg import QSvgRenderer  # noqa: F401

        from .ui.icons import app_icon_pixmap

        assert not app_icon_pixmap(64).isNull()
        from .app import binding_refcount_bug

        assert not binding_refcount_bug(), "PySide6 build has the None-refcount bug"
        return f"PySide6 {QtCore.__version__} (Qt {QtCore.qVersion()})"

    def imaging():
        import cv2
        import numpy as np

        from . import imaging as im

        assert im.heif_available(), "HEIC support (pillow-heif) missing"
        img = np.full((600, 600, 3), 200, np.uint8)
        im.detect_face(img)
        assert im._cascade, "face detector data (Haar cascade) missing"
        im.background_mask(img, (0, 0, 600), None)
        return f"OpenCV {cv2.__version__}, face detector and HEIC available"

    def touchup():
        import numpy as np

        from .imaging import EYES, HAIR, SKIN
        from .retouch import TouchUp, TouchUpEngine

        img = np.full((256, 256, 3), 200, np.uint8)
        labels = np.zeros((256, 256), np.uint8)
        labels[60:200, 70:190] = SKIN
        labels[30:70, 60:200] = HAIR
        labels[110:120, 100:120] = EYES
        img[60:200, 70:190] = (215, 170, 145)
        img[30:70, 60:200] = (30, 26, 24)
        img[130:134, 90:94] = (150, 100, 85)
        out = TouchUpEngine(img, (0, 0, 256), labels).render(
            TouchUp(smooth=0.5, blemish=0.5, even=0.5, brighten=0.5, eyes_teeth=0.5, hair_color="chestnut"))
        assert out.shape == img.shape and not np.array_equal(out, img)
        return "skin, blemish, tone, brightening and hair-color touch-ups"

    def guard():
        from . import netguard

        netguard.install("selftest")
        result = netguard.self_test()
        assert result["ok"], result["detail"]
        return result["detail"]

    def download_tls():
        from .downloader import _ssl_context

        ctx = _ssl_context()
        assert ctx.cert_store_stats().get("x509_ca", 0) > 0, "no CA certificates available"
        return f"{ctx.cert_store_stats().get('x509_ca')} CA certificates for the model download"

    def ai_libs():
        import diffusers
        import torch
        import transformers

        mps = bool(getattr(torch.backends, "mps", None)) and torch.backends.mps.is_available()
        return (f"torch {torch.__version__}, diffusers {diffusers.__version__}, transformers {transformers.__version__}"
                f", Apple GPU: {'yes' if mps else 'no'}")

    def run_engine(cfg: dict, res: int, timeout: float) -> str:
        import numpy as np

        from .engine.client import EngineClient

        client = EngineClient()
        out: dict = {}
        client.resultReady.connect(lambda ev: out.setdefault("result", ev))
        client.jobFinished.connect(lambda ev: out.setdefault("done", ev))
        client.jobFailed.connect(lambda ev: out.setdefault("error", ev))
        img = np.full((res, res, 3), 128, np.uint8)
        mask = np.zeros((res, res), np.uint8)
        mask[res // 2:, :] = 255
        client.generate(cfg, {"image": img, "mask": mask, "res": res, "prompt": "a navy blazer",
                              "negative_prompt": "", "steps": steps, "guidance": 7.0, "strength": 1.0, "seeds": [1],
                              "preview": True})
        end = time.time() + timeout
        while time.time() < end and not ("done" in out or "error" in out):
            app.processEvents()
            time.sleep(0.02)
        info = client.info or {}
        client.shutdown()
        if "error" in out:
            raise RuntimeError(f"{out['error'].get('title')}: {out['error'].get('message')}")
        if "done" not in out:
            raise TimeoutError(f"no result within {timeout:.0f} s")
        if "result" not in out:
            return f"finished without an image (e.g. safety filter at {steps} steps) on {info.get('device')}"
        return f"{info.get('pipeline')} on {info.get('device')} ({info.get('dtype')}), image {out['result']['image'].shape}"

    def setup_helper():
        """The Setup Assistant's helper process (copy mode: no network needed)."""
        import shutil
        import tempfile
        from pathlib import Path

        from .ui.setup_assistant import InstallClient

        tmp = Path(tempfile.mkdtemp(prefix="lps-selftest-"))
        try:
            src = tmp / "src" / "tiny-model"
            files = {
                "model_index.json": json.dumps({"_class_name": "StableDiffusionInpaintPipeline",
                                                "unet": ["diffusers", "UNet2DConditionModel"],
                                                "vae": ["diffusers", "AutoencoderKL"]}),
                "unet/config.json": json.dumps({"in_channels": 9, "sample_size": 64}),
                "unet/diffusion_pytorch_model.safetensors": "x" * 1000,
                "vae/config.json": json.dumps({"block_out_channels": [1, 2, 3, 4]}),
                "vae/diffusion_pytorch_model.safetensors": "y" * 1000,
            }
            for rel, text in files.items():
                (src / rel).parent.mkdir(parents=True, exist_ok=True)
                (src / rel).write_text(text)
            client = InstallClient()
            out: dict = {}
            client.finished.connect(lambda p: out.setdefault("done", p))
            client.failed.connect(lambda t, m: out.setdefault("error", f"{t}: {m}"))
            client.start({"copy_from": str(src), "dest": str(tmp / "Models")})
            end = time.time() + 120
            while time.time() < end and not out:
                app.processEvents()
                time.sleep(0.02)
            client.stop()
            if "error" in out:
                raise RuntimeError(out["error"])
            if "done" not in out:
                raise TimeoutError("no answer from the setup helper")
            return "helper process started, copied and verified a test model"
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    check("Qt user interface", qt)
    check("Setup Assistant helper process", setup_helper)
    check("Imaging (OpenCV, HEIC, face detector)", imaging)
    check("Touch-up (no AI)", touchup)
    check("Network guard", guard)
    check("Model download certificates", download_tls)
    check("AI libraries", ai_libs)
    check("Engine process (demo engine)", lambda: run_engine({"key": "demo", "engine": "demo",
                                                              "demo_step_delay": 0.0}, 512, 120))

    from .engine.models import bundled_models_dir, check_model, find_parser, resolve_model

    parser_dir = None
    if model_arg:
        parser_dir = find_parser(os.path.dirname(os.path.abspath(model_arg)))
    if parser_dir is None and bundled_models_dir() is not None:
        parser_dir = find_parser(bundled_models_dir())
    if parser_dir is not None:
        def portrait_analysis():
            import numpy as np

            from .engine.client import EngineClient

            client = EngineClient()
            got: dict = {}
            client.parsed.connect(lambda ev: got.setdefault("labels", ev["labels"]))
            client.parseFailed.connect(lambda ev: got.setdefault("error", ev.get("message")))
            img = np.full((512, 512, 3), 230, np.uint8)
            client.parse(img, str(parser_dir), "auto")
            end = time.time() + 300
            while time.time() < end and not got:
                app.processEvents()
                time.sleep(0.02)
            client.shutdown()
            if "error" in got:
                raise RuntimeError(got["error"])
            if "labels" not in got:
                raise TimeoutError("no answer from the engine")
            labels = got["labels"]
            assert labels.shape == (512, 512)
            return f"{parser_dir.name}: labels {sorted(set(np.unique(labels).tolist()))}"

        check("Portrait analysis (face parsing)", portrait_analysis)

    model = None
    if model_arg:
        model = check_model(model_arg)
    elif bundled_models_dir() is not None:
        model = resolve_model(bundled_models_dir())
    if model is not None:
        def model_check():
            assert model.ok, "; ".join(model.problems)
            return f"{model.name} · {model.native_res} px · manifest {'yes' if model.manifest else 'no'}"

        if check("Model files", model_check) is not None:
            cfg = {"key": "selftest", "engine": "diffusion", "model_path": model.path, "device": "auto",
                   "precision": "auto", "variant": model.variant, "has_safety_checker": model.has_safety_checker,
                   "safety_filter": False, "family": model.family, "native_res": model.native_res,
                   "memory_saver": True}
            check(f"Engine process (real model, {steps} steps)", lambda: run_engine(cfg, model.native_res, 900))
    else:
        print("[SKIP] Real model: none bundled and no --model given", flush=True)

    ok = all(r["ok"] for r in results)
    print(("SELF-TEST PASSED" if ok else "SELF-TEST FAILED") + f" ({sum(r['ok'] for r in results)}/{len(results)})",
          flush=True)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump({"ok": ok, "results": results, "python": sys.version, "frozen": bool(getattr(sys, "frozen",
                                                                                                    False))}, fh,
                      indent=2)
    return 0 if ok else 1
