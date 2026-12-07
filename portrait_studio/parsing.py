"""Portrait parsing: pixel labels for face parts, hair, neck, clothes and background.

Runs inside the engine process (it needs PyTorch) with a local SegFormer checkpoint, by default
jonathandinu/face-parsing (CelebAMask-HQ labels). Clothes-parsing checkpoints with ATR labels also work.
Labels are mapped to the small category set in ``imaging`` so the editor never depends on one model.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .imaging import (ACCESSORY, BACKGROUND, CLOTH, EARS, EYES, FEATURES, HAIR, HAT, LIPS, MOUTH, NECK, NOSE, OTHER,
                      SKIN)

NAME_TO_CATEGORY = {
    # CelebAMask-HQ (face-parsing)
    "background": BACKGROUND, "skin": SKIN, "nose": NOSE, "eye_g": FEATURES, "l_eye": EYES,
    "r_eye": EYES, "l_brow": FEATURES, "r_brow": FEATURES, "l_ear": EARS, "r_ear": EARS, "mouth": MOUTH,
    "u_lip": LIPS, "l_lip": LIPS, "hair": HAIR, "hat": HAT, "ear_r": ACCESSORY, "neck_l": ACCESSORY,
    "neck": NECK, "cloth": CLOTH,
    # ATR human parsing (clothes models)
    "face": FEATURES, "sunglasses": FEATURES, "upper-clothes": CLOTH, "skirt": CLOTH, "pants": CLOTH, "dress": CLOTH,
    "belt": CLOTH, "scarf": CLOTH, "bag": ACCESSORY, "left-arm": SKIN, "right-arm": SKIN,
}


class PortraitParser:
    def __init__(self, path, device: str = "auto"):
        import torch
        from transformers import SegformerForSemanticSegmentation

        self.torch = torch
        path = Path(path)
        cfg = json.loads((path / "config.json").read_text())
        id2label = {int(k): v for k, v in cfg.get("id2label", {}).items()}
        self.lut = np.full(max(id2label) + 1 if id2label else 1, OTHER, np.uint8)
        for idx, name in id2label.items():
            self.lut[idx] = NAME_TO_CATEGORY.get(name.lower(), OTHER)
        pre = {}
        if (path / "preprocessor_config.json").exists():
            pre = json.loads((path / "preprocessor_config.json").read_text())
        self.mean = np.array(pre.get("image_mean", [0.485, 0.456, 0.406]), np.float32)
        self.std = np.array(pre.get("image_std", [0.229, 0.224, 0.225]), np.float32)
        size = pre.get("size", 512)
        self.size = int(size.get("height", 512) if isinstance(size, dict) else size)
        if device == "auto":
            has_mps = bool(getattr(torch.backends, "mps", None)) and torch.backends.mps.is_available()
            device = "mps" if has_mps else ("cuda" if torch.cuda.is_available() else "cpu")
        self.device = device
        self.model = SegformerForSemanticSegmentation.from_pretrained(str(path), local_files_only=True)
        self.model = self.model.eval().to(device)
        self.name = path.name

    def parse(self, rgb: np.ndarray) -> np.ndarray:
        """Category map (uint8, same height/width as ``rgb``)."""
        import cv2

        torch = self.torch
        h, w = rgb.shape[:2]
        x = cv2.resize(rgb, (self.size, self.size), interpolation=cv2.INTER_AREA if min(h, w) > self.size
                       else cv2.INTER_CUBIC).astype(np.float32) / 255.0
        x = (x - self.mean) / self.std
        t = torch.from_numpy(np.ascontiguousarray(x.transpose(2, 0, 1)))[None].to(self.device)
        with torch.inference_mode():
            logits = self.model(pixel_values=t).logits
            logits = torch.nn.functional.interpolate(logits, size=(self.size, self.size), mode="bilinear",
                                                     align_corners=False)
            labels = logits.argmax(1)[0].to("cpu", torch.uint8).numpy()
        labels = np.clip(labels, 0, len(self.lut) - 1)
        cats = self.lut[labels]
        return cv2.resize(cats, (w, h), interpolation=cv2.INTER_NEAREST)
