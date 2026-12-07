"""Inference worker process.

Runs in its own OS process (multiprocessing "spawn"), so model loading and
denoising never block the UI, a crash or out-of-memory kill cannot take the
editor down, and cancellation is a real signal checked at every step.
Commands arrive on ``cmd_q``; structured events go back on ``evt_q``. No
network, no localhost server: only in-memory pipes between the two processes.
"""

from __future__ import annotations

import gc
import os
import sys
import time
import traceback

import numpy as np


class Canceled(Exception):
    pass


# Linear latent -> RGB approximations for cheap live previews (community-derived factors).
SAFETY_RETRIES = 2             # extra seeds tried when the checkpoint's safety filter flags a result

LATENT_RGB = {
    "sd15": ([[0.3512, 0.2297, 0.3227], [0.3250, 0.4974, 0.2350],
              [-0.2829, 0.1762, 0.2721], [-0.2120, -0.2616, -0.7177]], [0.0, 0.0, 0.0]),
    "sdxl": ([[0.3651, 0.4232, 0.4341], [-0.2533, -0.0042, 0.1068],
              [0.1076, 0.1111, -0.0362], [-0.3165, -0.2492, -0.2188]], [0.1084, -0.0175, -0.0011]),
}
LATENT_RGB["sd2"] = LATENT_RGB["sd15"]


def classify_error(exc: BaseException) -> tuple[str, str, str]:
    """Map an exception to (category, title, recovery hint) for the UI."""
    msg = str(exc).lower()
    name = exc.__class__.__name__
    if name == "NetworkBlockedError":
        return ("network_blocked", "A library tried to use the network",
                "The request was blocked. This usually means a model file is missing, so a library tried to fetch "
                "it. Re-check the model folder in Settings.")
    if isinstance(exc, MemoryError) or "out of memory" in msg or "oom" in msg.split():
        return ("out_of_memory", "Not enough memory",
                "Close other apps, turn on Memory saver in Settings, or generate one result per run.")
    if isinstance(exc, ImportError):
        return ("dependency", "AI libraries are not installed",
                "Run setup_mac.sh once while online, then restart the app.")
    if isinstance(exc, FloatingPointError):
        return ("numerical", "The model produced an invalid image",
                "Set Precision to “Full (float32)” in Settings and try again.")
    if isinstance(exc, (OSError, EnvironmentError)) or "no file named" in msg or "does not appear to have" in msg:
        return ("model_files", "Model files can't be loaded",
                "Re-check the model folder in Settings, or reinstall the model with install_model.sh.")
    if "mps" in msg and "not available" in msg:
        return ("device", "Apple GPU is not available",
                "Set Compute device to “Automatic” or “CPU” in Settings.")
    return ("engine", "Generation failed", "Try again. If it keeps failing, run the offline self-check in Settings.")


class DiffusionEngine:
    kind = "diffusion"

    def __init__(self, cfg: dict, emit):
        t0 = time.time()
        emit({"type": "phase", "phase": "importing"})
        import torch
        from diffusers import AutoPipelineForInpainting
        import diffusers

        self.torch = torch
        device = cfg.get("device", "auto")
        has_mps = bool(getattr(torch.backends, "mps", None)) and torch.backends.mps.is_available()
        if device == "auto":
            device = "mps" if has_mps else ("cuda" if torch.cuda.is_available() else "cpu")
        elif device == "mps" and not has_mps:
            raise RuntimeError("Apple GPU (MPS) is not available on this computer")
        elif device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA is not available on this computer")
        precision = cfg.get("precision", "auto")
        half = precision == "half" or (precision == "auto" and device in ("mps", "cuda"))
        dtype = torch.float16 if half else torch.float32

        from diffusers.pipelines import pipeline_utils

        # Newer diffusers take `dtype` (and deprecate `torch_dtype`); older releases only know `torch_dtype`.
        dtype_kw = "dtype" if hasattr(pipeline_utils, "_resolve_dtype") else "torch_dtype"
        kwargs = {dtype_kw: dtype, "local_files_only": True}
        if cfg.get("variant"):
            kwargs["variant"] = cfg["variant"]
        if cfg.get("has_safety_checker") and not cfg.get("safety_filter", True):
            kwargs.update(safety_checker=None, requires_safety_checker=False)
        emit({"type": "phase", "phase": "loading"})
        pipe = AutoPipelineForInpainting.from_pretrained(cfg["model_path"], **kwargs)
        pipe = pipe.to(device)
        try:   # DPM++ 2M (Karras sigmas): sharper detail at fewer steps than the checkpoint's default sampler
            from diffusers import DPMSolverMultistepScheduler

            pipe.scheduler = DPMSolverMultistepScheduler.from_config(pipe.scheduler.config, use_karras_sigmas=True,
                                                                     algorithm_type="dpmsolver++")
            self.scheduler = "DPM++ 2M Karras"
        except Exception:
            self.scheduler = type(pipe.scheduler).__name__
        if cfg.get("memory_saver", True):
            pipe.enable_attention_slicing()
        pipe.set_progress_bar_config(disable=True)
        self.pipe = pipe
        self.device = device
        self.family = cfg.get("family", "sd15")
        self.native_res = int(cfg.get("native_res", 512))
        factors, bias = LATENT_RGB.get(self.family, LATENT_RGB["sd15"])
        self._lat_f = torch.tensor(factors, dtype=torch.float32)
        self._lat_b = torch.tensor(bias, dtype=torch.float32)
        self.info = {
            "engine": "diffusion", "device": device, "dtype": "float16" if half else "float32",
            "pipeline": type(pipe).__name__, "load_s": round(time.time() - t0, 1),
            "torch": torch.__version__, "diffusers": diffusers.__version__,
            "safety_checker": getattr(pipe, "safety_checker", None) is not None,
            "scheduler": self.scheduler,
        }

    def _preview(self, latents) -> np.ndarray:
        lat = latents[0].detach().to("cpu", self.torch.float32)
        if lat.shape[0] != 4:
            lat = lat[:4]
        rgb = self.torch.einsum("chw,cr->hwr", lat, self._lat_f) + self._lat_b
        return ((rgb + 1.0) * 127.5).clamp(0, 255).to(self.torch.uint8).numpy()

    def run(self, job: dict, emit, cancel) -> None:
        torch = self.torch
        from PIL import Image

        image = Image.fromarray(job["image"])
        mask = Image.fromarray(job["mask"]).convert("L")
        res = int(job["res"])
        width = int(job.get("width") or res)
        height = int(job.get("height") or res)
        seeds = job["seeds"]
        steps = int(job["steps"])
        strength = float(job["strength"])
        total_hint = max(1, int(steps * strength))
        every = 1 if total_hint <= 30 else 2
        for index, seed in enumerate(seeds):
            if cancel.is_set():
                raise Canceled()
            t0 = time.time()
            emit({"type": "progress", "job_id": job["job_id"], "index": index, "count": len(seeds),
                  "step": 0, "total": total_hint, "phase": "generating"})

            def on_step(pipe, step, timestep, kw, index=index):
                if cancel.is_set():
                    raise Canceled()
                total = getattr(pipe, "_num_timesteps", None) or total_hint
                ev = {"type": "progress", "job_id": job["job_id"], "index": index, "count": len(seeds),
                      "step": step + 1, "total": total,
                      "phase": "finishing" if step + 1 >= total else "generating"}
                if job.get("preview", True) and (step % every == 0 or step + 1 >= total):
                    latents = kw.get("latents")
                    if latents is not None:
                        try:
                            ev["preview"] = self._preview(latents)
                        except Exception:
                            pass
                emit(ev)
                return kw

            # The checkpoint's safety filter misfires on ordinary portraits (a new collar under a bare neck), so a
            # flagged result is regenerated with another seed a couple of times. Every result shown still passed it.
            retries = int(job.get("safety_retries", SAFETY_RETRIES))
            for attempt in range(retries + 1):
                used = (int(seed) + attempt * 1_000_003) % (2 ** 32)
                generator = torch.Generator(device="cpu").manual_seed(used)
                with torch.inference_mode():
                    out = self.pipe(
                        prompt=job["prompt"], negative_prompt=job.get("negative_prompt") or None,
                        image=image, mask_image=mask, height=height, width=width, num_inference_steps=steps,
                        guidance_scale=float(job["guidance"]), strength=strength, generator=generator,
                        callback_on_step_end=on_step, callback_on_step_end_tensor_inputs=["latents"],
                        output_type="np",
                    )
                arr = np.asarray(out.images[0])
                nsfw = getattr(out, "nsfw_content_detected", None)
                flagged = bool(nsfw and nsfw[0])
                if not flagged or attempt == retries:
                    break
                emit({"type": "warning", "job_id": job["job_id"], "category": "safety_retry",
                      "title": "Trying another seed",
                      "message": "The model’s safety filter flagged this result (it sometimes misfires on "
                                 "portraits), so it was discarded and is being generated again."})
                emit({"type": "progress", "job_id": job["job_id"], "index": index, "count": len(seeds),
                      "step": 0, "total": total_hint, "phase": "generating"})
            if flagged:
                emit({"type": "warning", "job_id": job["job_id"], "category": "safety_filter",
                      "title": "Result withheld by the model’s safety filter",
                      "message": f"The checkpoint’s built-in filter flagged this result {retries + 1} times, so "
                                 "it was discarded. Try a different prompt, or a slightly different selection."})
                continue
            seed = used
            if not np.isfinite(arr).all():
                raise FloatingPointError("The model produced NaN values (often caused by half precision).")
            rgb = (np.clip(arr, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8)
            if int(rgb.max()) < 4:
                raise FloatingPointError("The model produced a black image.")
            emit({"type": "result", "job_id": job["job_id"], "index": index, "count": len(seeds),
                  "image": rgb, "seed": int(seed), "runtime_s": time.time() - t0})

    def after_job(self) -> None:
        gc.collect()
        try:
            if self.device == "mps":
                self.torch.mps.empty_cache()
            elif self.device == "cuda":
                self.torch.cuda.empty_cache()
        except Exception:
            pass

    def close(self) -> None:
        self.pipe = None
        self.after_job()


_TINTS = [
    ("navy", (34, 46, 78)), ("charcoal", (58, 60, 66)), ("black", (28, 28, 32)), ("white", (232, 232, 228)),
    ("grey", (128, 131, 136)), ("gray", (128, 131, 136)), ("beige", (198, 180, 150)), ("brown", (112, 82, 62)),
    ("burgundy", (110, 32, 46)), ("red", (156, 44, 48)), ("blue", (56, 92, 160)), ("teal", (34, 118, 124)),
    ("green", (72, 122, 82)), ("cream", (230, 222, 200)), ("pink", (220, 160, 170)),
]


class DemoEngine:
    """Non-AI stand-in for UI testing without model files. Clearly labeled in the UI."""

    kind = "demo"

    def __init__(self, cfg: dict, emit):
        emit({"type": "phase", "phase": "loading"})
        time.sleep(float(cfg.get("demo_load_delay", 0.2)))
        self.native_res = 512
        self.step_delay = float(cfg.get("demo_step_delay", 0.05))
        self.info = {"engine": "demo", "device": "cpu", "dtype": "n/a",
                     "pipeline": "Built-in demo engine (non-AI)", "load_s": 0.2}

    def run(self, job: dict, emit, cancel) -> None:
        import cv2

        img = job["image"]
        mask = job["mask"]
        binary = (mask > 127).astype(np.uint8) * 255
        fill = cv2.inpaint(img, binary, 7, cv2.INPAINT_TELEA).astype(np.float32)
        prompt = (job.get("prompt") or "").lower()
        tint = next((np.array(c, np.float32) for word, c in _TINTS if word in prompt), None)
        if tint is not None:
            lum = cv2.cvtColor(fill.astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)[..., None] / 255.0
            fill = tint * (0.55 + 0.7 * lum)
        alpha = cv2.GaussianBlur(mask.astype(np.float32) / 255.0, (0, 0), 3)[..., None]
        total = max(1, int(int(job["steps"]) * float(job["strength"])))
        for index, seed in enumerate(job["seeds"]):
            rng = np.random.default_rng(int(seed))
            t0 = time.time()
            noise = rng.normal(0, 7, img.shape).astype(np.float32)
            target = np.clip(fill + noise, 0, 255)
            result = np.clip(img * (1 - alpha) + target * alpha, 0, 255).astype(np.uint8)
            ph, pw = max(8, result.shape[0] // 8), max(8, result.shape[1] // 8)
            start = rng.normal(127, 60, (ph, pw, 3)).clip(0, 255).astype(np.float32)
            small = cv2.resize(result, (pw, ph), interpolation=cv2.INTER_AREA).astype(np.float32)
            for step in range(total):
                if cancel.is_set():
                    raise Canceled()
                time.sleep(self.step_delay)
                t = (step + 1) / total
                emit({"type": "progress", "job_id": job["job_id"], "index": index, "count": len(job["seeds"]),
                      "step": step + 1, "total": total, "phase": "finishing" if step + 1 >= total else "generating",
                      "preview": (start * (1 - t) + small * t).astype(np.uint8)})
            emit({"type": "result", "job_id": job["job_id"], "index": index, "count": len(job["seeds"]),
                  "image": result, "seed": int(seed), "runtime_s": time.time() - t0})

    def after_job(self) -> None:
        pass

    def close(self) -> None:
        pass


def _probe() -> dict:
    info = {"python": sys.version.split()[0]}
    try:
        import torch

        info["torch"] = torch.__version__
        info["mps"] = bool(getattr(torch.backends, "mps", None)) and torch.backends.mps.is_available()
        info["cuda"] = torch.cuda.is_available()
    except Exception as exc:
        info["torch_error"] = f"{exc.__class__.__name__}: {exc}"
    try:
        import diffusers

        info["diffusers"] = diffusers.__version__
    except Exception as exc:
        info["diffusers_error"] = f"{exc.__class__.__name__}: {exc}"
    return info


def _exit_with_parent() -> None:
    """Stop computing as soon as the editor process is gone (crash, force quit), instead of lingering."""
    import multiprocessing
    import threading

    parent = multiprocessing.parent_process()
    start_ppid = os.getppid()

    def watch():
        while True:
            time.sleep(1.0)
            if (parent is not None and not parent.is_alive()) or os.getppid() != start_ppid:
                os._exit(0)

    threading.Thread(target=watch, name="lps-parent-watch", daemon=True).start()


def worker_main(cmd_q, evt_q, cancel_evt) -> None:
    from portrait_studio import netguard

    netguard.install("engine")
    from portrait_studio.logs import ensure_std_streams

    ensure_std_streams("engine")
    _exit_with_parent()
    os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")

    def emit(event: dict) -> None:
        try:
            evt_q.put(event)
        except Exception:
            pass

    netguard.add_listener(lambda ev: emit({"type": "net", "event": ev}))
    emit({"type": "hello", "pid": os.getpid(), "python": sys.version.split()[0], "guard": netguard.is_installed()})

    engine = None
    engine_key = None
    parser = None
    parser_path = None
    while True:
        try:
            cmd = cmd_q.get()
        except (EOFError, OSError, KeyboardInterrupt):
            break
        kind = cmd.get("type")
        if kind == "shutdown":
            break
        try:
            if kind == "load":
                key = cmd["key"]
                if engine is not None and engine_key == key:
                    emit({"type": "loaded", "key": key, "info": engine.info, "native_res": engine.native_res})
                    continue
                if engine is not None:
                    engine.close()
                    engine, engine_key = None, None
                cls = DemoEngine if cmd.get("engine") == "demo" else DiffusionEngine
                engine = cls(cmd, emit)
                engine_key = key
                emit({"type": "loaded", "key": key, "info": engine.info, "native_res": engine.native_res})
            elif kind == "unload":
                if engine is not None:
                    engine.close()
                engine, engine_key = None, None
                emit({"type": "unloaded"})
            elif kind == "parse":
                if parser is None or parser_path != cmd["parser_path"]:
                    from portrait_studio.parsing import PortraitParser

                    parser = PortraitParser(cmd["parser_path"], cmd.get("device", "auto"))
                    parser_path = cmd["parser_path"]
                labels = parser.parse(cmd["image"])
                emit({"type": "parsed", "request_id": cmd.get("request_id"), "labels": labels,
                      "tag": cmd.get("tag")})
            elif kind == "probe":
                emit({"type": "probe", "info": _probe(), "loaded": engine.info if engine else None})
            elif kind == "generate":
                if engine is None:
                    raise RuntimeError("The model is not loaded.")
                try:
                    engine.run(cmd, emit, cancel_evt)
                    emit({"type": "done", "job_id": cmd["job_id"], "canceled": False})
                except Canceled:
                    emit({"type": "done", "job_id": cmd["job_id"], "canceled": True})
                finally:
                    engine.after_job()
        except BaseException as exc:  # report everything; the loop must survive
            category, title, hint = classify_error(exc)
            emit({"type": "error", "cmd": kind, "job_id": cmd.get("job_id"), "category": category,
                  "title": title, "message": f"{exc.__class__.__name__}: {exc}"[:800], "hint": hint,
                  "trace": traceback.format_exc()[-4000:]})
            if kind == "load":
                engine, engine_key = None, None
            if isinstance(exc, KeyboardInterrupt):
                break
    if engine is not None:
        engine.close()
