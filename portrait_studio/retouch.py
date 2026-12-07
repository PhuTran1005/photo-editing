"""Instant touch-ups without AI: smoother skin, fewer blemishes, a more even skin tone, a brighter face,
brighter eyes and teeth, and a new hair color.

Everything is driven by the portrait-analysis labels, so only skin (or hair) pixels change: the eyes, brows
and lips keep their detail and the face keeps its shape. Pixels outside the frame, and inside the frame but
outside every touched area, stay bit-identical.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

import cv2
import numpy as np

from .imaging import (BACKGROUND, EARS, EYES, FACE_CATEGORIES, HAIR, MOUTH, NECK, NOSE, SKIN,
                       guided_filter)

HAIR_COLORS = {
    # key: (name, sRGB of a typical mid-tone strand)
    "black": ("Natural black", (30, 26, 24)),
    "dark_brown": ("Dark brown", (66, 44, 32)),
    "chestnut": ("Chestnut", (112, 66, 40)),
    "auburn": ("Auburn", (132, 56, 34)),
    "honey": ("Honey blonde", (178, 134, 82)),
    "ash": ("Ash grey", (148, 146, 142)),
    "burgundy": ("Burgundy", (98, 30, 48)),
}


@dataclass
class TouchUp:
    """Strengths in [0, 1]; ``hair_color`` is a HAIR_COLORS key ("" keeps the hair color)."""
    smooth: float = 0.0
    blemish: float = 0.0
    even: float = 0.0
    brighten: float = 0.0
    eyes_teeth: float = 0.0
    hair_color: str = ""
    hair_amount: float = 0.7

    def active(self) -> bool:
        return (any(v > 0 for v in (self.smooth, self.blemish, self.even, self.brighten, self.eyes_teeth))
                or (self.hair_color in HAIR_COLORS and self.hair_amount > 0))

    def describe(self) -> str:
        parts = [f"{name} {round(v * 100)}%" for name, v in
                 (("smooth skin", self.smooth), ("blemishes", self.blemish), ("even tone", self.even),
                  ("brighten", self.brighten), ("eyes & teeth", self.eyes_teeth)) if v > 0]
        if self.hair_color in HAIR_COLORS and self.hair_amount > 0:
            parts.append(f"{HAIR_COLORS[self.hair_color][0].lower()} hair {round(self.hair_amount * 100)}%")
        return "Touch-up: " + ", ".join(parts) if parts else "Touch-up"

    def title(self) -> str:
        """Short name for the versions strip, e.g. "Skin + chestnut hair"."""
        skin = any(v > 0 for v in (self.smooth, self.blemish, self.even, self.brighten, self.eyes_teeth))
        hair = HAIR_COLORS[self.hair_color][0] if self.hair_color in HAIR_COLORS and self.hair_amount > 0 else ""
        if skin and hair:
            return f"Skin + {hair.lower()} hair"
        return f"{hair} hair" if hair else "Skin touch-up"

    def to_params(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_params(cls, params: dict) -> TouchUp:
        return cls(**{f.name: params[f.name] for f in fields(cls) if f.name in params})


def _disk(r: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def _self_guided(img: np.ndarray, radius: int, eps: float) -> np.ndarray:
    """Edge-preserving smoothing of each channel guided by itself ("surface blur"); ``img`` in [0, 1]."""
    k = (2 * radius + 1, 2 * radius + 1)
    mean = cv2.boxFilter(img, -1, k)
    var = cv2.boxFilter(img * img, -1, k) - mean * mean
    a = var / (var + eps)
    b = mean - a * mean
    return cv2.boxFilter(a, -1, k) * img + cv2.boxFilter(b, -1, k)


def _to_lab(rgb_f: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(np.clip(rgb_f / 255.0, 0, 1).astype(np.float32), cv2.COLOR_RGB2Lab)


def _to_rgb(lab: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(lab.astype(np.float32), cv2.COLOR_Lab2RGB) * 255.0


class TouchUpEngine:
    """Precomputes the layers for one image + frame + labels. ``render`` then mostly blends them, so slider
    changes can be previewed live."""

    def __init__(self, image: np.ndarray, frame, labels: np.ndarray):
        x, y, s = (int(v) for v in frame)
        if labels.shape != (s, s):
            raise ValueError("labels must cover the frame")
        self.image = image
        self.frame = (x, y, s)
        self.s = s
        self.labels = labels
        self.crop = np.ascontiguousarray(image[y:y + s, x:x + s])
        self.f = self.crop.astype(np.float32)
        self.lab = _to_lab(self.f)
        self._smooth_cache: dict = {}
        self._blemish_cache: dict = {}

        skin_hard = np.isin(labels, (SKIN, NOSE, NECK, EARS))
        e = max(1, s // 250)
        # Stay off the eyes, brows, lips and hairline: smoothing there would blur the person's features.
        skin_core = cv2.erode(skin_hard.astype(np.uint8), _disk(e)) > 0
        self.skin = cv2.GaussianBlur(skin_core.astype(np.float32), (0, 0), max(1.0, s / 400))
        self.has_face = bool(np.isin(labels, FACE_CATEGORIES).any())
        self.has_hair = bool((labels == HAIR).any())

        # Blemish candidates: small spots darker or redder than the skin around them (cheek, forehead, chin,
        # neck; not the nose, whose nostrils are dark by nature).
        spot_area = cv2.erode(np.isin(labels, (SKIN, NECK)).astype(np.uint8), _disk(max(2, s // 120))) > 0
        lab8 = cv2.cvtColor(self.crop, cv2.COLOR_RGB2LAB)
        ksz = max(9, (s // 16) | 1)                    # well above the largest spot, so the median is skin
        dark = cv2.medianBlur(lab8[..., 0], ksz).astype(np.float32) - lab8[..., 0]
        red = lab8[..., 1].astype(np.float32) - cv2.medianBlur(lab8[..., 1], ksz)
        self.spot_score = np.where(spot_area, dark + 0.7 * np.maximum(red, 0.0), 0.0).astype(np.float32)
        self.spot_max = max(4.0, (s / 45.0) ** 2)

        # Even tone: the skin's own low-frequency color, measured on skin pixels only.
        w = skin_hard.astype(np.float32)
        sigma = max(4.0, s / 30)
        den = cv2.GaussianBlur(w, (0, 0), sigma)[..., None]
        lp = cv2.GaussianBlur(self.lab * w[..., None], (0, 0), sigma) / np.maximum(den, 1e-3)
        self.tone_delta = np.where(den > 0.05, lp - self.lab, 0.0).astype(np.float32)
        self.tone_delta[..., 0] *= 0.25            # mostly color blotches; keep the face's shading

        # Brighten: the whole face and neck with an edge-aware falloff (no glow into hair or background).
        face = np.isin(labels, FACE_CATEGORIES + (NECK,)).astype(np.float32)
        soft = cv2.GaussianBlur(face, (0, 0), max(1.5, s / 200))
        self.face = np.clip(guided_filter(self.crop, soft, max(4, s // 80), 1e-3), 0, 1) * (
            cv2.dilate(face, _disk(max(2, s // 60))) > 0)

        self.eyes = cv2.GaussianBlur((labels == EYES).astype(np.float32), (0, 0), max(0.8, s / 600))
        self.mouth = cv2.GaussianBlur((labels == MOUTH).astype(np.float32), (0, 0), max(0.8, s / 600))

        self._setup_hair(labels)

    def _setup_hair(self, labels: np.ndarray) -> None:
        """Hair coverage per pixel. Inside the hair, coverage is 1. At its edges the parser's boundary is rough and
        thin strands lie over skin or the backdrop, so there the coverage comes from color:
        pixel = a * local hair color + (1 - a) * local skin (or backdrop) color."""
        s = self.s
        self.hair_stats = None
        self.hair_floor = None
        hair = labels == HAIR
        if not hair.any():
            self.hair_alpha = np.zeros(labels.shape, np.float32)
            return
        alpha = guided_filter(self.crop, hair.astype(np.float32), max(2, s // 200), 1e-4)
        alpha *= cv2.dilate(hair.astype(np.uint8), _disk(max(2, s // 100))) > 0
        skin = np.isin(labels, (SKIN, EARS, NECK))
        d = max(3, s // 25)
        to_skin = cv2.distanceTransform((~skin).astype(np.uint8), cv2.DIST_L2, 3)
        to_hair = cv2.distanceTransform((~hair).astype(np.uint8), cv2.DIST_L2, 3)
        core = hair & (to_skin >= d / 2)
        if core.sum() < 50:
            core = hair
        self.hair_stats = np.median(self.lab[core], axis=0)
        # Only pixels that look like this person's hair: the label also covers skin seen through a fringe.
        spread = np.maximum(1.4826 * np.median(np.abs(self.lab[core] - self.hair_stats), axis=0), [6.0, 3.0, 3.0])
        z = np.abs(self.lab - self.hair_stats) / spread
        pure = core & (np.max(z, axis=2) < 2.5)
        if pure.sum() >= 50:
            core = pure
        self.hair_spread_L = float(1.4826 * np.median(np.abs(self.lab[core][:, 0] - self.hair_stats[0])))
        sigma = max(3.0, s / 40)
        w = core.astype(np.float32)
        den = cv2.GaussianBlur(w, (0, 0), sigma)[..., None]
        fg = cv2.GaussianBlur(self.lab * w[..., None], (0, 0), sigma) / np.maximum(den, 1e-3)
        self.hair_F = np.where(den > 0.02, fg, self.hair_stats).astype(np.float32)
        alpha = self._backdrop_edge(labels, hair, to_hair, alpha)
        clean_skin = skin & (to_hair >= d)
        # The hairline: skin next to the hair, and the part of the hair label that may be a thin fringe.
        zone = (hair & (to_skin < 2 * d)) | (skin & (to_hair < d))
        # Only for hair that is clearly darker than the skin and one even color (typically black or dark brown):
        # then a thin fringe can be told apart from skin by color. Otherwise the label is the better guide.
        contrast = (float(np.median(self.lab[clean_skin][:, 0])) - float(self.hair_stats[0])
                    if clean_skin.sum() >= 50 else 0.0)
        dark = self.hair_spread_L < 10.0 and contrast > 30
        if dark and zone.any():
            w = clean_skin.astype(np.float32)
            den = cv2.GaussianBlur(w, (0, 0), 2 * sigma)
            bg = cv2.GaussianBlur(self.lab * w[..., None], (0, 0), 2 * sigma) / np.maximum(den, 1e-3)[..., None]
            bg = np.where((den > 0.003)[..., None], bg, np.median(self.lab[clean_skin], axis=0))   # far: face's skin
            diff_ab = self.hair_F[..., 1:] - bg[..., 1:]
            c_ab = np.sum(diff_ab * diff_ab, axis=2)
            a_ab = np.sum((self.lab[..., 1:] - bg[..., 1:]) * diff_ab, axis=2) / np.maximum(c_ab, 1e-3)
            diff = self.hair_F - bg
            c_all = np.sum(diff * diff, axis=2)
            a_all = np.sum((self.lab - bg) * diff, axis=2) / np.maximum(c_all, 1e-3)
            dl = self.hair_F[..., 0] - bg[..., 0]
            a_l = (self.lab[..., 0] - bg[..., 0]) / np.where(np.abs(dl) > 1e-3, dl, 1e-3)
            # Hair shifts the color toward the hair's AND darkens. Skin in the hair's shadow is darker but keeps its
            # warm color; shiny skin has less color but is brighter: neither is hair. Thin blurred strands keep
            # the skin's color but are much darker, which the strict brightness test catches.
            a_col = np.where(c_ab > 10.0 ** 2,
                             np.maximum(np.minimum(np.clip((a_ab - 0.1) / 0.7, 0, 1), np.clip((a_l - 0.1) / 0.6, 0, 1)),
                                        np.clip((a_l - 0.45) / 0.45, 0, 1)),
                             np.clip((a_all - 0.3) / 0.6, 0, 1))
            use = zone & (c_all > 12.0 ** 2)
            # Inside the hair label, color alone cannot tell warm highlights on dark hair from skin in the hair's
            # shadow. The surroundings can: highlights sit among dark strands (dense, textured), while skin seen
            # through a sparse hairline is mostly smooth. Among strands, the tone decides.
            L = self.lab[..., 0]
            k = max(2.0, s / 80)
            texture = cv2.GaussianBlur(np.abs(L - cv2.GaussianBlur(L, (0, 0), k)), (0, 0), k) / contrast
            dense = cv2.GaussianBlur((a_l > 0.75).astype(np.float32), (0, 0), max(1.5, s / 100))
            strands = np.maximum(np.clip((texture - 0.08) / 0.08, 0, 1), np.clip((dense - 0.2) / 0.25, 0, 1))
            # Next to the skin, the hair/skin edge itself looks like texture, and thin tips there let the skin
            # show through (lighter and warmer, like a highlight): those keep the color estimate.
            strands *= np.clip((to_skin - d / 2) / (d / 2), 0, 1)
            on_hair = a_col + strands * np.maximum(np.clip((a_l - 0.2) / 0.25, 0, 1) - a_col, 0)
            # The brightest glints among strands: small holes, filled from the hair around them.
            filled = cv2.morphologyEx(on_hair.astype(np.float32), cv2.MORPH_CLOSE, _disk(max(1, s // 150)))
            on_hair = np.maximum(on_hair, strands * filled)
            # Strands over the skin are found near the hair; deeper into the face, dark is shading.
            ramp = np.clip((d - to_hair) / (2.0 * d / 3.0), 0, 1)
            alpha = np.where(use & hair, on_hair, alpha)
            alpha = np.where(use & skin, a_col * ramp, alpha)
            alpha = np.where(zone & ~use & skin, 0.0, alpha)
        self.hair_alpha = alpha.astype(np.float32)

    def _backdrop_edge(self, labels: np.ndarray, hair: np.ndarray, to_hair: np.ndarray,
                       alpha: np.ndarray) -> np.ndarray:
        """Coverage at the hair's outline against a plain backdrop, from color. It reaches the outermost strands
        and the dark rim a sharpened photo has there; a recolor would otherwise leave them as a dark outline."""
        s = self.s
        back = labels == BACKGROUND
        e = max(2, s // 100)
        clean = back & (to_hair >= 2 * e)
        to_back = cv2.distanceTransform((~back).astype(np.uint8), cv2.DIST_L2, 3)
        edge = (hair & (to_back < e)) | (back & (to_hair < 2 * e))
        if clean.sum() < 50 or not edge.any():
            return alpha
        sigma = max(3.0, s / 60)
        w = clean.astype(np.float32)
        den = np.maximum(cv2.GaussianBlur(w, (0, 0), sigma), 1e-3)
        mean = cv2.GaussianBlur(self.lab * w[..., None], (0, 0), sigma) / den[..., None]
        sq = cv2.GaussianBlur(self.lab[..., 0] ** 2 * w, (0, 0), sigma) / den
        std_l = np.sqrt(np.maximum(sq - mean[..., 0] ** 2, 0))
        diff = self.hair_F - mean
        c = np.sum(diff * diff, axis=2)
        a = np.clip((np.sum((self.lab - mean) * diff, axis=2) / np.maximum(c, 1e-3) - 0.05) / 0.9, 0, 1)
        # Only where the backdrop is plain and clearly differs from the hair; a busy scene keeps the label's edge.
        ok = edge & (den > 0.05) & (c > 25.0 ** 2) & (std_l < 6.0)
        # Pixels darker than the hair itself there (the rim) are recolored as plain hair, not as darker strands.
        rim = ok & (a > 0.5)
        if rim.any():
            self.hair_floor = np.where(rim, a * self.hair_F[..., 0] + (1.0 - a) * mean[..., 0], 0.0).astype(np.float32)
        alpha = np.where(ok & hair, np.maximum(alpha, a), alpha)    # highlights at the outline stay hair
        return np.where(ok & back, a, alpha)

    # ------------------------------------------------------------------ layers
    def _blemish(self, amount: float):
        """(crop with spots removed, soft spot mask) for a slider value."""
        thr = round(22.0 - 14.0 * amount, 1)          # 22: only obvious spots ... 8: faint marks too
        if thr in self._blemish_cache:
            return self._blemish_cache[thr]
        cand = (self.spot_score > thr).astype(np.uint8)
        n, cc, stats, _ = cv2.connectedComponentsWithStats(cand, connectivity=8)
        side = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT])
        ok = (stats[:, cv2.CC_STAT_AREA] <= self.spot_max) & (side <= 2.0 * np.sqrt(self.spot_max))
        ok[0] = False
        spots = ok[cc].astype(np.uint8)
        if not spots.any():
            result = (self.crop, np.zeros(spots.shape, np.float32))
        else:
            spots = cv2.dilate(spots, _disk(max(1, self.s // 300)))
            fixed = cv2.inpaint(self.crop, spots * 255, max(3, self.s // 150), cv2.INPAINT_TELEA)
            soft = np.clip(cv2.GaussianBlur(spots.astype(np.float32), (0, 0), max(0.8, self.s / 700)) * 1.5, 0, 1)
            result = (fixed, soft)
        self._blemish_cache = {thr: result}           # sliders move one at a time: keep only the latest
        return result

    def _smooth_layer(self, base: np.ndarray, key) -> np.ndarray:
        if key in self._smooth_cache:
            return self._smooth_cache[key]
        f = base.astype(np.float32)
        sm = _self_guided(f / 255.0, max(2, round(self.s / 90)), 0.0035) * 255.0
        fine = f - cv2.GaussianBlur(f, (0, 0), max(0.8, self.s / 1000))
        layer = sm + 0.35 * fine                      # keep some of the finest grain: skin, not plastic
        self._smooth_cache = {key: layer}
        return layer

    # ------------------------------------------------------------------ render
    def render(self, t: TouchUp) -> np.ndarray:
        """The full image with the touch-up applied inside the frame."""
        out = self.image.copy()
        if not t.active():
            return out
        cur = self.f.copy()
        touched = np.zeros((self.s, self.s), np.float32)
        spots = None
        if t.blemish > 0:
            fixed, spots = self._blemish(t.blemish)
            cur = cur + spots[..., None] * (fixed.astype(np.float32) - cur)
            touched = np.maximum(touched, spots)
        if t.smooth > 0:
            key = round(t.blemish, 2) if t.blemish > 0 else None
            layer = self._smooth_layer(np.clip(cur + 0.5, 0, 255).astype(np.uint8) if spots is not None
                                       else self.crop, key)
            w = (0.9 * t.smooth) * self.skin
            cur = cur + w[..., None] * (layer - cur)
            touched = np.maximum(touched, self.skin)
        lab_ops = t.even > 0 or t.brighten > 0 or t.eyes_teeth > 0
        if lab_ops:
            lab = _to_lab(cur)
            if t.even > 0:
                lab += (0.85 * t.even) * self.skin[..., None] * self.tone_delta
                touched = np.maximum(touched, self.skin)
            if t.brighten > 0:
                L = lab[..., 0]
                lift = (12.0 * t.brighten) * np.power(np.clip(1.0 - L / 100.0, 0, 1), 0.7)
                lab[..., 0] = L + self.face * lift
                touched = np.maximum(touched, self.face)
            if t.eyes_teeth > 0:
                self._eyes_teeth(lab, t.eyes_teeth)
                touched = np.maximum(touched, np.maximum(self.eyes, self.mouth))
            cur = _to_rgb(lab)
        if t.hair_color in HAIR_COLORS and t.hair_amount > 0 and self.hair_stats is not None:
            cur = self._recolor_hair(cur, t.hair_color, t.hair_amount)
            touched = np.maximum(touched, self.hair_alpha)
        new = np.clip(cur + 0.5, 0, 255).astype(np.uint8)
        x, y, s = self.frame
        out[y:y + s, x:x + s] = np.where((touched > 1e-3)[..., None], new, self.crop)
        return out

    def _eyes_teeth(self, lab: np.ndarray, amount: float) -> None:
        L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
        if self.eyes.any():
            ref = float(np.median(L[self.eyes > 0.5])) if (self.eyes > 0.5).any() else 50.0
            white = np.clip((L - ref) / 15.0, 0, 1) * self.eyes          # the whites of the eyes, not the iris
            lab[..., 0] = L + amount * 8.0 * white
            lab[..., 1] = a * (1.0 - 0.5 * amount * white)
        if self.mouth.any():
            teeth = np.clip((L - 45.0) / 15.0, 0, 1) * self.mouth          # bright pixels inside the mouth
            lab[..., 0] = lab[..., 0] + amount * 6.0 * teeth
            lab[..., 2] = b - amount * 0.6 * np.maximum(b, 0) * teeth       # less yellow

    def _recolor_hair(self, rgb: np.ndarray, key: str, amount: float) -> np.ndarray:
        """Move the hair's share of each pixel to the target color; the skin's (or backdrop's) share stays."""
        target = _to_lab(np.array(HAIR_COLORS[key][1], np.float32).reshape(1, 1, 3))[0, 0]
        Lh, ah, bh = (float(v) for v in self.hair_stats)
        Lt, at, bt = (float(v) for v in target)
        F = self.hair_F
        gain = float(np.clip((Lt + 8.0) / (Lh + 8.0), 1.0, 1.8))        # lighter colors keep visible strands
        room = float(np.clip(95.0 - Lt, 8.0, 30.0))

        def tone(x):
            """The new hair's tone around its mid-tone: stronger strands, highlights rolling off below white."""
            y = gain * x
            return np.where(y > 0, room * np.tanh(y / room), y)

        a = self.hair_alpha
        lab = _to_lab(rgb)
        L = lab[..., 0]
        # The local hair color and its new color (keeping 60% of how the hair's color varies across the head).
        F_new = np.stack([Lt + tone(F[..., 0] - Lh), at + (F[..., 1] - ah) * 0.6, bt + (F[..., 2] - bh) * 0.6], axis=-1)
        # Mixed pixels (edges, thin strands) are a * hair + (1 - a) * skin or backdrop, and that mix is linear in RGB:
        # swap the hair's share there. The same move in LAB adds the new color's warmth on top of the skin's warmth,
        # which kept in the mix, and turns hairlines orange.
        mixed = rgb + a[..., None] * (_to_rgb(F_new) - _to_rgb(F))
        # Pure hair maps each pixel's own tone, within the hair's own range, so strands and highlights stay visible,
        # and keeps only a little of its own color (a warm sheen takes the new color too).
        Lf = L if self.hair_floor is None else np.maximum(L, self.hair_floor)
        r = 3.0 * self.hair_spread_L
        dev = Lf - F[..., 0]
        own = np.empty_like(lab)
        own[..., 0] = np.clip(Lt + tone(F[..., 0] - Lh + np.clip(dev, -r, r)) + (dev - np.clip(dev, -r, r)), 0, 100)
        shine = 1.0 - np.clip((L - 80.0) / 15.0, 0, 1)                   # highlights stay neutral
        for i in (1, 2):
            own[..., i] = lab[..., i] + (F_new[..., i] + (lab[..., i] - F[..., i]) * 0.3 - lab[..., i]) * shine
        t = np.clip((a - 0.85) / 0.15, 0, 1)[..., None]
        new = (1.0 - t) * mixed + t * _to_rgb(own)
        return rgb + amount * (new - rgb)
