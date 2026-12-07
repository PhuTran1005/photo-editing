"""Image I/O and pixel operations. Qt-free so it can be unit-tested and used by the worker.

Coordinate system: every mask, frame and version lives in *working* coordinates,
a uniformly scaled copy of the oriented source (long edge <= WORKING_MAX_EDGE).
The original file is only ever opened for reading.
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageCms, ImageOps
from PIL.PngImagePlugin import PngInfo

try:
    import cv2
except ImportError:  # pragma: no cover - cv2 is a hard requirement, but stay importable
    cv2 = None

SUPPORTED_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp"}
MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_SOURCE_PIXELS = 80_000_000
MIN_SHORT_EDGE = 256
WORKING_MAX_EDGE = 2048
MIN_FRAME = 128

Image.MAX_IMAGE_PIXELS = MAX_SOURCE_PIXELS

_heif_state: bool | None = None


def heif_available() -> bool:
    global _heif_state
    if _heif_state is None:
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
            _heif_state = True
        except Exception:
            _heif_state = False
    return _heif_state


def file_dialog_filter() -> str:
    exts = ["*.jpg", "*.jpeg", "*.png", "*.webp", "*.tif", "*.tiff", "*.bmp"]
    if heif_available():
        exts += ["*.heic", "*.heif"]
    return f"Photos ({' '.join(exts)})"


class ImageLoadError(Exception):
    def __init__(self, title: str, message: str):
        super().__init__(f"{title}: {message}")
        self.title = title
        self.message = message


class ExportError(Exception):
    def __init__(self, title: str, message: str):
        super().__init__(f"{title}: {message}")
        self.title = title
        self.message = message


@dataclass
class SourceImage:
    path: str
    name: str
    file_size: int
    sha256: str
    format: str
    width: int              # oriented source size
    height: int
    working: np.ndarray     # H x W x 3 uint8, sRGB
    scale: float            # working px per source px
    has_exif: bool
    has_gps: bool
    icc_converted: bool
    exif_bytes: bytes | None  # in memory only; used if the user keeps metadata on export

    @property
    def working_size(self) -> tuple[int, int]:
        return self.working.shape[1], self.working.shape[0]

    def info(self) -> dict:
        return {
            "path": self.path, "name": self.name, "file_size": self.file_size, "sha256": self.sha256,
            "format": self.format, "width": self.width, "height": self.height,
            "working_width": self.working.shape[1], "working_height": self.working.shape[0],
            "scale": self.scale, "has_exif": self.has_exif, "has_gps": self.has_gps,
        }


def file_sha256(path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def _flatten_to_rgb(im: Image.Image) -> Image.Image:
    if im.mode == "RGB":
        return im
    if im.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
        arr = np.asarray(im, dtype=np.float32)
        peak = float(arr.max()) or 1.0
        im = Image.fromarray(np.clip(arr * (255.0 / peak), 0, 255).astype(np.uint8), "L")
    if im.mode == "P":
        im = im.convert("RGBA")
    if im.mode in ("RGBA", "LA", "PA"):
        rgba = im.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        canvas.alpha_composite(rgba)
        return canvas.convert("RGB")
    return im.convert("RGB")


def load_source(path) -> SourceImage:
    """Open a local photo read-only, validate it and build the working copy."""
    p = Path(path)
    if not p.exists():
        raise ImageLoadError("File not found", f"“{p}” does not exist (it may have been moved or renamed).")
    if not p.is_file():
        raise ImageLoadError("Not a file", f"“{p.name}” is a folder, not an image.")
    ext = p.suffix.lower()
    if ext in (".heic", ".heif") and not heif_available():
        raise ImageLoadError("HEIC support is not installed",
                             "Run the setup script again (it installs pillow-heif), or export the photo as JPEG.")
    if ext not in SUPPORTED_EXTS:
        raise ImageLoadError("Unsupported file type",
                             f"“{ext or 'no extension'}” is not supported. Use JPEG, PNG, WebP, TIFF or HEIC.")
    size = p.stat().st_size
    if size == 0:
        raise ImageLoadError("Empty file", f"“{p.name}” contains no data.")
    if size > MAX_FILE_BYTES:
        raise ImageLoadError("File too large", f"“{p.name}” is {size / 1e6:.0f} MB; the limit is 200 MB.")
    if not os.access(p, os.R_OK):
        raise ImageLoadError("Permission denied",
                             f"The app cannot read “{p.name}”. On macOS, check Privacy & Security → Files and Folders.")

    sha = file_sha256(p)
    try:
        with Image.open(p) as im:  # opened in binary read-only mode; never written
            fmt = im.format or ext.strip(".").upper()
            w0, h0 = im.size
            if w0 * h0 > MAX_SOURCE_PIXELS:
                raise ImageLoadError("Image too large", f"{w0}×{h0} exceeds the 80-megapixel limit.")
            exif = im.getexif()
            has_exif = len(exif) > 0
            has_gps = False
            if has_exif:
                try:
                    has_gps = bool(exif.get_ifd(0x8825))
                except Exception:
                    has_gps = 0x8825 in exif
            exif_bytes = exif.tobytes() if has_exif else None
            orientation = exif.get(0x0112, 1) if has_exif else 1
            ow, oh = (h0, w0) if orientation in (5, 6, 7, 8) else (w0, h0)
            if min(ow, oh) < MIN_SHORT_EDGE:
                raise ImageLoadError("Image too small",
                                     f"{ow}×{oh} px: at least {MIN_SHORT_EDGE} px on the short side is needed.")
            scale = min(1.0, WORKING_MAX_EDGE / max(ow, oh))
            target = (max(1, round(ow * scale)), max(1, round(oh * scale)))
            if fmt == "JPEG" and scale < 1.0:
                draft_size = (target[1], target[0]) if orientation in (5, 6, 7, 8) else target
                im.draft("RGB", draft_size)  # fast DCT-domain downscale; still >= target
            im.load()
            icc = im.info.get("icc_profile")
            work = ImageOps.exif_transpose(im)
            converted = False
            if icc:
                try:
                    src_profile = ImageCms.ImageCmsProfile(io.BytesIO(icc))
                    srgb = ImageCms.createProfile("sRGB")
                    if work.mode not in ("RGB", "CMYK"):
                        work = _flatten_to_rgb(work)
                    work = ImageCms.profileToProfile(work, src_profile, srgb, outputMode="RGB")
                    converted = True
                except Exception:
                    converted = False
            work = _flatten_to_rgb(work)
    except ImageLoadError:
        raise
    except Image.DecompressionBombError:
        raise ImageLoadError("Image too large", "The image exceeds the 80-megapixel limit.")
    except (OSError, SyntaxError, ValueError) as exc:
        raise ImageLoadError("This image can't be read",
                             f"The file may be corrupt or not a supported image ({exc.__class__.__name__}).")

    if work.size != target:
        work = work.resize(target, Image.LANCZOS)
    arr = np.ascontiguousarray(np.asarray(work, dtype=np.uint8))
    return SourceImage(
        path=str(p.resolve()), name=p.name, file_size=size, sha256=sha, format=fmt,
        width=ow, height=oh, working=arr, scale=scale, has_exif=has_exif, has_gps=has_gps,
        icc_converted=converted, exif_bytes=exif_bytes,
    )


def load_png_rgb(path) -> np.ndarray:
    with Image.open(path) as im:
        return np.ascontiguousarray(np.asarray(_flatten_to_rgb(im), dtype=np.uint8))


def load_png_mask(path, shape) -> np.ndarray:
    with Image.open(path) as im:
        arr = np.asarray(im.convert("L"), dtype=np.uint8)
    if arr.shape != tuple(shape):
        arr = np.asarray(Image.fromarray(arr).resize((shape[1], shape[0]), Image.NEAREST), dtype=np.uint8)
    return np.ascontiguousarray(arr)


def encode_png(arr: np.ndarray, compress_level: int = 1) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, "PNG", compress_level=compress_level)
    return buf.getvalue()


def encode_thumbnail(arr: np.ndarray, frame=None, size: int = 256) -> bytes:
    if frame is not None:
        x, y, s = frame
        arr = arr[y:y + s, x:x + s]
    im = Image.fromarray(arr)
    im.thumbnail((size, size), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def resize(arr: np.ndarray, size: tuple[int, int], smooth: bool = True) -> np.ndarray:
    """Resize to (width, height). Uses area filtering when shrinking, Lanczos when enlarging."""
    w, h = size
    if arr.shape[1] == w and arr.shape[0] == h:
        return arr.copy()
    if cv2 is not None:
        shrinking = w < arr.shape[1]
        interp = cv2.INTER_AREA if shrinking else (cv2.INTER_LANCZOS4 if smooth else cv2.INTER_NEAREST)
        return cv2.resize(arr, (w, h), interpolation=interp)
    mode = Image.LANCZOS if smooth else Image.NEAREST
    return np.asarray(Image.fromarray(arr).resize((w, h), mode))


# ---------------------------------------------------------------------------
# Faces and framing
# ---------------------------------------------------------------------------
_cascade = None


def detect_face(rgb: np.ndarray):
    """Largest frontal face as (x, y, w, h) in the image's coordinates, or None."""
    global _cascade
    if cv2 is None or not hasattr(cv2, "CascadeClassifier"):
        return None
    if _cascade is None:
        try:
            path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
            _cascade = cv2.CascadeClassifier(path)
        except Exception:
            _cascade = False
    if not _cascade or _cascade.empty():
        return None
    h, w = rgb.shape[:2]
    s = min(1.0, 640.0 / max(h, w))
    small = cv2.resize(rgb, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA) if s < 1 else rgb
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    min_side = max(24, int(min(gray.shape) * 0.08))
    faces = ()
    # Equalizing helps dim photos but can hide a face against a bright white backdrop (ID photos): try both.
    for img in (cv2.equalizeHist(gray), gray):
        faces = _cascade.detectMultiScale(img, scaleFactor=1.1, minNeighbors=6, minSize=(min_side, min_side))
        if len(faces):
            break
    if len(faces) == 0:
        return None
    x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
    return (int(x / s), int(y / s), int(fw / s), int(fh / s))


def clamp_frame(frame, width: int, height: int, min_size: int = MIN_FRAME):
    x, y, s = (int(round(v)) for v in frame)
    s = max(min(s, width, height), min(min_size, width, height))
    x = min(max(0, x), width - s)
    y = min(max(0, y), height - s)
    return (x, y, s)


def auto_frame(width: int, height: int, face=None):
    """A square, profile-style frame: head and shoulders when a face is known."""
    if face:
        fx, fy, fw, fh = face
        s = round(fh * 2.7)
        cx, cy = fx + fw / 2, fy + fh / 2
        return clamp_frame((cx - s / 2, cy - 0.42 * s, s), width, height)
    s = min(width, height)
    y = (height - s) // 2 if height <= width else round((height - s) * 0.25)
    return clamp_frame(((width - s) // 2, y, s), width, height)


def full_frame(width: int, height: int):
    s = min(width, height)
    return clamp_frame(((width - s) // 2, (height - s) // 2, s), width, height)


def face_in_frame(face, frame):
    """Face box translated into frame coordinates, or None when it is mostly outside the frame."""
    if not face:
        return None
    fx, fy, fw, fh = face
    x, y, s = frame
    cx, cy = fx + fw / 2 - x, fy + fh / 2 - y
    if not (0 <= cx < s and 0 <= cy < s):
        return None
    return (fx - x, fy - y, fw, fh)


def face_ellipse(face):
    """Protected ellipse (cx, cy, ax, ay) covering forehead to chin."""
    fx, fy, fw, fh = face
    return (fx + fw / 2, fy + fh * 0.47, fw * 0.62, fh * 0.78)


def _draw_ellipse(mask: np.ndarray, ellipse, value: int) -> None:
    cx, cy, ax, ay = ellipse
    cv2.ellipse(mask, (int(round(cx)), int(round(cy))), (max(1, int(round(ax))), max(1, int(round(ay)))),
                0, 0, 360, int(value), thickness=-1, lineType=cv2.LINE_AA)


# ---------------------------------------------------------------------------
# Smart selection (heuristic: Haar face + GrabCut; no model download needed)
# ---------------------------------------------------------------------------
def person_mask(rgb: np.ndarray, frame, face=None) -> np.ndarray:
    """Estimate the person inside ``frame``. Returns an s x s uint8 mask (255 = person)."""
    x, y, s = frame
    crop = rgb[y:y + s, x:x + s]
    work = 320
    k = work / s
    small = cv2.resize(crop, (work, work), interpolation=cv2.INTER_AREA)
    gc = np.full((work, work), cv2.GC_PR_BGD, np.uint8)
    border = max(3, work // 40)
    f = face_in_frame(face, frame)
    if f:
        fx, fy, fw, fh = (v * k for v in f)
        cx = fx + fw / 2

        def box(x0, y0, x1, y1, val):
            gc[max(0, int(y0)):max(0, min(work, int(y1))), max(0, int(x0)):max(0, min(work, int(x1)))] = val

        box(fx - 0.35 * fw, fy - 0.55 * fh, fx + 1.35 * fw, fy + 1.15 * fh, cv2.GC_PR_FGD)   # head + hair
        box(cx - 1.6 * fw, fy + 1.05 * fh, cx + 1.6 * fw, work, cv2.GC_PR_FGD)                # shoulders
        box(fx + 0.2 * fw, fy + 0.2 * fh, fx + 0.8 * fw, fy + 0.95 * fh, cv2.GC_FGD)           # face core
        box(cx - 0.22 * fw, fy + 1.1 * fh, cx + 0.22 * fw, fy + 2.4 * fh, cv2.GC_FGD)         # neck/chest
        shoulder = int(max(0, fy + 1.0 * fh))
        gc[:border, :] = cv2.GC_BGD
        gc[:shoulder, :border] = cv2.GC_BGD
        gc[:shoulder, -border:] = cv2.GC_BGD
    else:
        cv2.ellipse(gc, (work // 2, int(work * 0.62)), (int(work * 0.36), int(work * 0.5)), 0, 0, 360,
                    int(cv2.GC_PR_FGD), -1)
        gc[:border, :] = cv2.GC_BGD
        gc[:, :border] = cv2.GC_BGD
        gc[:, -border:] = cv2.GC_BGD
    try:
        bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
        cv2.grabCut(small, gc, None, bgd, fgd, 5, cv2.GC_INIT_WITH_MASK)
        fg = np.where((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    except cv2.error:
        fg = np.where((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, kernel)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, kernel)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(fg)
    if count > 1:
        keep = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        fg = np.where(labels == keep, 255, 0).astype(np.uint8)
    # Fill interior holes: background reachable from the border stays background.
    flood = fg.copy()
    ff_mask = np.zeros((work + 2, work + 2), np.uint8)
    for seed in ((0, 0), (work - 1, 0)):
        if flood[seed[1], seed[0]] == 0:
            cv2.floodFill(flood, ff_mask, seed, 128)
    fg = np.where(flood == 128, 0, 255).astype(np.uint8)
    up = cv2.resize(fg, (s, s), interpolation=cv2.INTER_LINEAR)
    up = cv2.GaussianBlur(up, (0, 0), max(1.0, s / 300))
    return np.where(up >= 128, 255, 0).astype(np.uint8)


def clothing_mask(rgb: np.ndarray, frame, face) -> np.ndarray | None:
    """Person below the collar line, excluding the neck. None without a face."""
    f = face_in_frame(face, frame)
    if not f:
        return None
    person = person_mask(rgb, frame, face)
    fx, fy, fw, fh = f
    s = frame[2]
    cx = fx + fw / 2
    out = person.copy()
    out[:max(0, int(fy + 1.12 * fh)), :] = 0
    y0, y1 = int(max(0, fy + 0.9 * fh)), int(min(s, fy + 1.5 * fh))
    x0, x1 = int(max(0, cx - 0.3 * fw)), int(min(s, cx + 0.3 * fw))
    out[y0:y1, x0:x1] = 0
    out = cv2.GaussianBlur(out, (0, 0), max(1.0, s / 250))
    return np.where(out >= 128, 255, 0).astype(np.uint8)


def background_mask(rgb: np.ndarray, frame, face=None) -> np.ndarray:
    return (255 - person_mask(rgb, frame, face)).astype(np.uint8)


# ---------------------------------------------------------------------------
# Mask painting and statistics
# ---------------------------------------------------------------------------
def paint_stroke(mask: np.ndarray, p0, p1, diameter: float, erase: bool = False):
    """Paint an anti-aliased round stroke into ``mask`` in place. Returns the dirty box."""
    value = 0 if erase else 255
    shift = 4
    k = 1 << shift
    a = (int(round(p0[0] * k)), int(round(p0[1] * k)))
    b = (int(round(p1[0] * k)), int(round(p1[1] * k)))
    thickness = max(1, int(round(diameter)))
    radius = max(1, int(round(diameter / 2 * k)))
    cv2.circle(mask, a, radius, value, -1, cv2.LINE_AA, shift)
    if a != b:
        cv2.line(mask, a, b, value, thickness, cv2.LINE_AA, shift)
        cv2.circle(mask, b, radius, value, -1, cv2.LINE_AA, shift)
    r = diameter / 2 + 2
    h, w = mask.shape
    x0 = int(max(0, min(p0[0], p1[0]) - r))
    y0 = int(max(0, min(p0[1], p1[1]) - r))
    x1 = int(min(w, max(p0[0], p1[0]) + r + 1))
    y1 = int(min(h, max(p0[1], p1[1]) + r + 1))
    return (x0, y0, x1, y1)


def mask_coverage(mask: np.ndarray, frame) -> float:
    x, y, s = frame
    region = mask[y:y + s, x:x + s]
    if region.size == 0:
        return 0.0
    return float(np.count_nonzero(region >= 128)) / region.size


# ---------------------------------------------------------------------------
# Portrait parsing categories (labels come from parsing.PortraitParser in the engine process)
# ---------------------------------------------------------------------------
BACKGROUND, SKIN, FEATURES, EARS, HAIR, HAT, NECK, CLOTH, ACCESSORY, OTHER, NOSE, LIPS, MOUTH, EYES = range(14)
# FEATURES = brows, glasses and any face part a parsing model does not name separately; MOUTH = inside the mouth.
FACE_CATEGORIES = (SKIN, FEATURES, EARS, NOSE, LIPS, MOUTH, EYES)    # what "protect face" keeps pixel-identical


def guided_filter(guide_rgb: np.ndarray, p: np.ndarray, radius: int, eps: float = 1e-3) -> np.ndarray:
    """Edge-aware smoothing of a mask (He et al.): soft, hair-following boundaries. Returns float32 [0, 1]."""
    I = cv2.cvtColor(guide_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    p = p.astype(np.float32)
    k = (2 * radius + 1, 2 * radius + 1)
    mean_i = cv2.boxFilter(I, -1, k)
    mean_p = cv2.boxFilter(p, -1, k)
    var_i = cv2.boxFilter(I * I, -1, k) - mean_i * mean_i
    cov_ip = cv2.boxFilter(I * p, -1, k) - mean_i * mean_p
    a = cov_ip / (var_i + eps)
    b = mean_p - a * mean_i
    q = cv2.boxFilter(a, -1, k) * I + cv2.boxFilter(b, -1, k)
    return np.clip(q, 0.0, 1.0)


def _clean(mask: np.ndarray, s: int) -> np.ndarray:
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    keep = np.zeros_like(mask)
    for i in range(1, count):
        if stats[i, cv2.CC_STAT_AREA] >= 0.002 * s * s:
            keep[labels == i] = 255
    return keep


def face_mask_from_labels(labels: np.ndarray) -> np.ndarray:
    return np.isin(labels, FACE_CATEGORIES).astype(np.uint8) * 255


def clothing_from_labels(labels: np.ndarray, crop_rgb: np.ndarray | None = None) -> np.ndarray:
    """The area a new outfit may cover: clothes plus bare shoulders, chest and the lower neck (for a new
    collar), never the face or hair. The face-parsing model has no "body skin" class, so the photo's colors
    decide for uncertain pixels next to the body (GrabCut seeded with the labels)."""
    s = labels.shape[0]
    person = labels != BACKGROUND
    region = labels == CLOTH
    if crop_rgb is not None and person.any():
        work = 320
        lab_s = cv2.resize(labels, (work, work), interpolation=cv2.INTER_NEAREST)
        img_s = cv2.resize(crop_rgb, (work, work), interpolation=cv2.INTER_AREA)
        pers_s = lab_s != BACKGROUND
        dist = cv2.distanceTransform((~pers_s).astype(np.uint8), cv2.DIST_L2, 5)
        gc = np.full((work, work), cv2.GC_PR_BGD, np.uint8)
        gc[pers_s] = cv2.GC_FGD
        gc[~pers_s & (dist > 0.1 * work)] = cv2.GC_BGD
        try:
            bgd, fgd = np.zeros((1, 65)), np.zeros((1, 65))
            cv2.grabCut(img_s, gc, None, bgd, fgd, 4, cv2.GC_INIT_WITH_MASK)
            body = ((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD)).astype(np.uint8) * 255
            body = cv2.resize(body, (s, s), interpolation=cv2.INTER_LINEAR) >= 128
        except cv2.error:
            body = person
        neck = labels == NECK
        if neck.any():
            ys = np.nonzero(neck)[0]
            line = int(ys.min() + 0.55 * (ys.max() - ys.min()))
        else:
            ys = np.nonzero(region)[0]
            line = int(ys.min()) if len(ys) else s
        body[:line] = False
        region = region | body
    region &= ~np.isin(labels, FACE_CATEGORIES + (HAIR, HAT))
    # A little of the background and neck next to the clothes too: a narrower new outfit would otherwise leave the
    # old one's outline behind as a thin line (the parser often counts a collar's edge as neck).
    g = max(3, s // 90)
    grown = cv2.dilate(region.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * g + 1, 2 * g + 1)))
    region |= (grown > 0) & np.isin(labels, (BACKGROUND, NECK))
    return _clean(region.astype(np.uint8) * 255, s)


def background_from_labels(labels: np.ndarray, crop_rgb: np.ndarray) -> np.ndarray:
    """Background, grown slightly into the hair/shoulder edge so the model redraws that transition against
    the new background (otherwise the old background shows as a bright rim). The face is never included."""
    s = labels.shape[0]
    hard = _clean(np.where(labels == BACKGROUND, 255, 0).astype(np.uint8), s)
    g = max(3, s // 90)
    grown = cv2.dilate(hard, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * g + 1, 2 * g + 1)))
    soft = guided_filter(crop_rgb, grown.astype(np.float32) / 255.0, max(3, s // 160))
    soft = np.maximum(soft, hard.astype(np.float32) / 255.0)      # never less than the true background
    soft[np.isin(labels, FACE_CATEGORIES)] = 0.0
    return np.clip(soft * 255.0 + 0.5, 0, 255).astype(np.uint8)


def hair_from_labels(labels: np.ndarray) -> np.ndarray:
    """Hair plus a margin of background around it, so a new hairstyle has room to be fuller or longer.
    The face is never included."""
    s = labels.shape[0]
    hair = np.isin(labels, (HAIR, HAT)).astype(np.uint8) * 255
    if not hair.any():
        return hair
    g = max(4, s // 30)
    room = cv2.dilate(hair, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * g + 1, 2 * g + 1)))
    region = _clean((((hair > 0) | ((room > 0) & (labels == BACKGROUND))) * 255).astype(np.uint8), s)
    region[np.isin(labels, FACE_CATEGORIES)] = 0
    return region


def face_from_labels(labels: np.ndarray) -> np.ndarray:
    """Face skin and features (not the ears or hair), slightly grown so the edit blends at the hairline."""
    s = labels.shape[0]
    face = np.isin(labels, (SKIN, FEATURES, NOSE, LIPS, MOUTH, EYES)).astype(np.uint8) * 255
    if not face.any():
        return face
    g = max(2, s // 150)
    face = cv2.dilate(face, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * g + 1, 2 * g + 1)))
    face = _clean(face, s)
    face[np.isin(labels, (BACKGROUND, HAIR, HAT))] = 0
    return face


# ---------------------------------------------------------------------------
# Generation inputs and compositing
# ---------------------------------------------------------------------------
@dataclass
class GenerationInputs:
    image: np.ndarray      # height x width x 3: what the model sees (the focus region, resized)
    mask: np.ndarray       # height x width, 0/255: what the model may repaint
    frame: tuple           # (x, y, s) in working coordinates
    crop: tuple            # (x0, y0, x1, y1) focus region inside the frame
    blend: np.ndarray      # s x s float32 in [0, 1]: composite weight of the generated pixels
    coverage: float        # fraction of the frame that will change
    protected_face: bool
    res: int               # model's native resolution
    precise_face: bool = False
    # Edge decontamination where kept hair/face meets a replaced background: (fringe, fg alpha, old bg, bg mask)
    decon: tuple | None = None

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def height(self) -> int:
        return int(self.image.shape[0])


def focus_crop(selected: np.ndarray, native: int, margin: float = 0.22):
    """Region (x0, y0, x1, y1) around the selection, with context, and the size to generate it at.

    Generating only this region at the model's full resolution keeps far more detail than squeezing
    the whole frame into 512 x 512 and upscaling the result."""
    s = selected.shape[0]
    ys, xs = np.nonzero(selected)
    if len(xs) == 0:
        return (0, 0, s, s, native, native)
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    pad = max(int(margin * max(x1 - x0, y1 - y0)), int(0.06 * s), 16)
    x0, y0, x1, y1 = x0 - pad, y0 - pad, x1 + pad, y1 + pad

    def fit(lo, hi, length):
        length = min(length, s)
        center = (lo + hi) / 2
        lo = int(round(center - length / 2))
        lo = min(max(0, lo), s - length)
        return lo, lo + length

    w, h = x1 - x0, y1 - y0
    if w > 2 * h:
        y0, y1 = fit(y0, y1, w // 2)
    elif h > 2 * w:
        x0, x1 = fit(x0, x1, h // 2)
    x0, x1 = fit(x0, x1, x1 - x0)
    y0, y1 = fit(y0, y1, y1 - y0)
    w, h = x1 - x0, y1 - y0
    if w * h > 0.7 * s * s:
        return (0, 0, s, s, native, native)
    scale = native / float(np.sqrt(w * h))
    hi = int(native * 1.5) // 64 * 64
    gw = int(min(hi, max(384, round(w * scale / 64) * 64)))
    gh = int(min(hi, max(384, round(h * scale / 64) * 64)))
    target = gw / gh                       # match the region's aspect to the generation size
    if w / h < target:
        x0, x1 = fit(x0, x1, int(round(h * target)))
    else:
        y0, y1 = fit(y0, y1, int(round(w / target)))
    return (x0, y0, x1, y1, gw, gh)


def prepare_generation(base: np.ndarray, mask: np.ndarray, frame, res: int, face=None,
                       protect_face: bool = True, softness: float = 0.009, labels: np.ndarray | None = None,
                       focus: bool = True, protect_hair: bool = False) -> GenerationInputs:
    """Model inputs + composite weights. ``labels`` (s x s categories) enables precise face protection."""
    x, y, s = frame
    frame_rgb = base[y:y + s, x:x + s]
    painted = mask[y:y + s, x:x + s].astype(np.float32) / 255.0
    protect = None
    precise = False
    if protect_face:
        if labels is not None and labels.shape == (s, s):
            protect = face_mask_from_labels(labels)
            if protect_hair:
                protect[np.isin(labels, (HAIR, HAT))] = 255
            grow = max(1, s // 250)
            protect = cv2.dilate(protect, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1)))
            protect[labels == BACKGROUND] = 0       # the safety margin never keeps old background pixels
            precise = bool(protect.any())
            if not precise:
                protect = None
        if protect is None:
            f = face_in_frame(face, frame)
            if f:
                protect = np.zeros((s, s), np.uint8)
                _draw_ellipse(protect, face_ellipse(f), 255)
    if protect is not None:
        painted[protect > 0] = 0.0
    selected = painted >= 0.5
    coverage = float(np.count_nonzero(selected)) / selected.size

    decon = None
    if labels is not None and protect is not None and labels.shape == (s, s):
        decon = _fringe_setup(frame_rgb, labels, protect, selected, s)
    x0, y0, x1, y1, gw, gh = focus_crop(selected, res) if focus else (0, 0, s, s, res, res)
    source = frame_rgb
    if decon is not None:
        # The kept hair edge still holds some of the old backdrop. A bright old backdrop there reads to the model
        # as a rim light, which it continues as a glow around the head. Show the model that edge against the
        # neutral grey the pipeline puts in the area to repaint instead.
        fringe, fg, bg_old = decon[:3]
        neutral = frame_rgb.astype(np.float32) + (1.0 - fg)[..., None] * (127.5 - bg_old)
        source = np.where(fringe[..., None], np.clip(neutral + 0.5, 0, 255), frame_rgb).astype(np.uint8)
    region = source[y0:y1, x0:x1]
    model_image = resize(region, (gw, gh))
    model_mask = resize(selected[y0:y1, x0:x1].astype(np.uint8) * 255, (gw, gh))
    model_mask = np.where(model_mask >= 64, 255, 0).astype(np.uint8)
    grow = max(3, round(min(gw, gh) / 48))
    model_mask = cv2.dilate(model_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1)))
    if protect is not None:
        keep = resize(protect[y0:y1, x0:x1], (gw, gh), smooth=False) > 0
        model_mask[keep] = 0

    feather = max(1.0, softness * s)
    alpha = cv2.GaussianBlur(painted, (0, 0), feather / 2)
    if protect is not None:
        keep = cv2.GaussianBlur(protect.astype(np.float32) / 255.0, (0, 0), 0.8)
        alpha = alpha * (1.0 - np.clip(keep * 2.0, 0, 1))
        alpha[protect > 0] = 0.0
    if labels is not None and protect is not None and labels.shape == (s, s):
        # Selected background right up to kept hair/face: replace fully (no fade-out that would leave a rim of
        # the old background); the kept edge pixels themselves are decontaminated in composite().
        sel_bg = (labels == BACKGROUND) & selected
        alpha[sel_bg] = np.maximum(alpha[sel_bg], painted[sel_bg])
    outside = np.ones((s, s), bool)
    outside[y0:y1, x0:x1] = False
    alpha[outside] = 0.0                      # the model only produced the focus region
    alpha[alpha < 1.0 / 512] = 0.0
    return GenerationInputs(model_image, model_mask, tuple(frame), (x0, y0, x1, y1),
                            np.clip(alpha, 0, 1).astype(np.float32), coverage, protect is not None, res, precise,
                            decon)


def _local_mean(rgb: np.ndarray, where: np.ndarray, sigma: float, support: bool = False):
    """Average color of the ``where`` pixels around each pixel (+ how much of them was nearby)."""
    w = where.astype(np.float32)
    num = cv2.GaussianBlur(rgb.astype(np.float32) * w[..., None], (0, 0), sigma)
    den = cv2.GaussianBlur(w, (0, 0), sigma)
    mean = num / np.maximum(den, 1e-3)[..., None]
    return (mean, den) if support else mean


def _fringe_setup(frame_rgb: np.ndarray, labels: np.ndarray, protect: np.ndarray, selected: np.ndarray, s: int):
    """Kept pixels on the hair/face edge still contain some of the old background color (anti-aliasing,
    fine hair). Prepare to swap that share for the new background: I = a*F + (1-a)*B with the local hair/skin
    color F and old backdrop color B, so a = (I-B).(F-B) / |F-B|^2 (falls back to a smoothed label edge where
    F and B are too similar to tell apart)."""
    bg = labels == BACKGROUND
    replaced = selected & bg
    if not replaced.any():
        return None
    d = max(3, s // 110)
    near = cv2.dilate(replaced.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * d + 1, 2 * d + 1)))
    # Skin edges (face, ears) are sharp: only the pixel touching the background is mixed. A lighter rim there (the
    # edge of an ear catching the light) is skin, and treating it as mixed would darken it into a red outline.
    touching = cv2.dilate(replaced.astype(np.uint8), np.ones((3, 3), np.uint8))
    near = np.where(np.isin(labels, (HAIR, HAT)), near, touching)
    fringe = (protect > 0) & (near > 0) & ~bg
    if not fringe.any():
        return None
    sigma = max(3.0, s / 60)
    bg_old = _local_mean(frame_rgb, bg, sigma)
    inner = cv2.erode((protect > 0).astype(np.uint8), np.ones((2 * d + 1, 2 * d + 1), np.uint8)) > 0
    fg_col, support = _local_mean(frame_rgb, inner & ~bg, sigma, support=True)
    known = support > 0.02                     # thin strands far from any solid hair: color unknown
    fg_col[~known] = frame_rgb[~known]
    diff = fg_col - bg_old
    contrast = np.sum(diff * diff, axis=2)
    a_col = np.sum((frame_rgb.astype(np.float32) - bg_old) * diff, axis=2) / np.maximum(contrast, 1.0)
    a_lab = guided_filter(frame_rgb, (~bg).astype(np.float32), max(2, s // 200), eps=1e-4)
    reliable = known & (contrast > 30.0 ** 2)
    fg = np.clip(np.where(reliable, a_col, a_lab), 0.0, 1.0)
    # Sparse hair (flyaways, a messy top) is labeled hair although the backdrop shows through most of it, often
    # deeper than the edge band. Further in, pixels that are clearly mostly backdrop are corrected too; half-covered
    # ones (a sheen on the hair) are left alone.
    w = max(3 * d, round(s / 30))
    wide = cv2.dilate(replaced.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * w + 1, 2 * w + 1)))
    backdrop = np.clip((0.6 - fg) / 0.2, 0.0, 1.0) * reliable
    extra = (protect > 0) & np.isin(labels, (HAIR, HAT)) & (wide > 0) & ~bg & ~fringe & (backdrop > 0)
    fg = np.where(extra, 1.0 - backdrop * (1.0 - fg), fg)
    fringe = fringe | extra
    gap = cv2.distanceTransform((protect == 0).astype(np.uint8), cv2.DIST_L2, 3)   # distance from kept pixels
    return fringe, fg.astype(np.float32), bg_old, bg, gap


def _calm_boundary(gen: np.ndarray, decon, crop, frame_size: int) -> np.ndarray:
    """Inpainting models draw ringing or a light outline in the first few pixels next to kept (unmasked) hair
    and skin. Rebuild that thin band of new background from the generated background just beyond it."""
    _, _, _, bg, gap = decon
    x0, y0, x1, y1 = crop
    band = max(4.0, frame_size / 80)
    g = gap[y0:y1, x0:x1]
    b = bg[y0:y1, x0:x1]
    near = b & (g < 1.5 * band)
    if not near.any():
        return gen
    clean = b & (g >= 1.5 * band)
    ext, support = _local_mean(gen, clean & (g < 4 * band), band, support=True)
    pocket = support < 0.05                     # narrow gaps (e.g. between ear and hair): look further out
    if pocket.any():
        wide, wide_support = _local_mean(gen, clean, 4 * band, support=True)
        ext[pocket] = wide[pocket]
        support[pocket] = wide_support[pocket] * 2.5
    t = np.clip((g - band) / (band * 0.5), 0.0, 1.0)
    t[support < 0.05] = 1.0                     # no clean background anywhere near: keep the model's pixels
    # Across the band, take away the smooth part of the difference (a glow) and any detail stronger than the new
    # background's own texture further out (a sharp outline), and keep that texture: a band of plain average
    # would show as a smooth ring around the head.
    dev = gen - ext
    smooth = _local_mean(dev, near, max(1.0, band / 3))
    resid = dev - smooth
    ring = (clean & (g < 4 * band)).astype(np.float32)
    var = cv2.GaussianBlur((dev * dev).mean(axis=2) * ring, (0, 0), 2 * band) / np.maximum(
        cv2.GaussianBlur(ring, (0, 0), 2 * band), 1e-3)
    limit = (2.5 * np.sqrt(var) + 2.0)[..., None]
    excess = resid - np.clip(resid, -limit, limit)
    calmed = gen - (1.0 - t)[..., None] * (smooth + excess)
    # The first pixel or two next to the kept edge hold the sharpest outline: those take the background from
    # further out.
    u = np.clip(1.0 - (g - 1.0) / max(2.0, band / 2), 0.0, 1.0)
    u[support < 0.05] = 0.0
    u = u[..., None]
    out = gen.copy()
    out[near] = (u * ext + (1.0 - u) * calmed)[near]
    return out


def _decontaminate(region: np.ndarray, blended: np.ndarray, decon, crop) -> tuple[np.ndarray, np.ndarray] | None:
    """New values for fringe pixels: I + (1 - alpha) * (new background - old background). The new background
    is measured on the blended result, so edges next to background the user kept stay as they were."""
    fringe, fg, bg_old, bg = decon[:4]
    x0, y0, x1, y1 = crop
    fr = fringe[y0:y1, x0:x1]
    if not fr.any():
        return None
    bg_new = _local_mean(blended, bg[y0:y1, x0:x1], max(3.0, fringe.shape[0] / 60))
    k = np.clip(1.0 - fg[y0:y1, x0:x1], 0.0, 1.0)[..., None]
    fixed = region.astype(np.float32) + k * (bg_new - bg_old[y0:y1, x0:x1])
    return fr, np.clip(fixed + 0.5, 0, 255).astype(np.uint8)


def _ring(regen: np.ndarray, width: int) -> np.ndarray:
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * width + 1, 2 * width + 1))
    return (cv2.dilate(regen.astype(np.uint8), k) > 0) & ~regen


def match_color(gen: np.ndarray, orig: np.ndarray, regen: np.ndarray) -> np.ndarray:
    """Correct the model's global color/brightness drift using pixels it should have left unchanged."""
    h, w = regen.shape
    ring = _ring(regen, max(6, min(h, w) // 20))
    if np.count_nonzero(ring) < 300:
        return gen
    g = cv2.cvtColor(np.clip(gen, 0, 255).astype(np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
    o = cv2.cvtColor(orig.astype(np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
    out = g.copy()
    for c, max_shift in ((0, 18.0), (1, 10.0), (2, 10.0)):
        mg, sg = float(g[..., c][ring].mean()), float(g[..., c][ring].std()) + 1e-3
        mo, so = float(o[..., c][ring].mean()), float(o[..., c][ring].std()) + 1e-3
        scale = float(np.clip(so / sg, 0.85, 1.18))
        shift = float(np.clip(mo - mg, -max_shift, max_shift))
        out[..., c] = (g[..., c] - mg) * scale + mg + shift
    out = np.clip(out, 0, 255).astype(np.uint8)
    return cv2.cvtColor(out, cv2.COLOR_LAB2RGB).astype(np.float32)


def _noise_sigma(gray: np.ndarray, where: np.ndarray) -> float:
    if np.count_nonzero(where) < 200:
        return 0.0
    hp = gray - cv2.GaussianBlur(gray, (0, 0), 1.2)
    return float(1.4826 * np.median(np.abs(hp[where])))      # robust to edges


def match_grain(gen: np.ndarray, orig: np.ndarray, regen: np.ndarray, seed: int = 0) -> np.ndarray:
    """Add the photo's own grain to generated areas so they don't look airbrushed next to real pixels."""
    h, w = regen.shape
    ring = _ring(regen, max(6, min(h, w) // 20))
    inner = cv2.erode(regen.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    go = cv2.cvtColor(orig.astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
    gg = cv2.cvtColor(np.clip(gen, 0, 255).astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
    so, sg = _noise_sigma(go, ring), _noise_sigma(gg, inner)
    # The ring can be textured (hair around a face): never add more grain than the replaced pixels had either.
    under = _noise_sigma(go, inner)
    if under > 0:
        so = min(so, under)
    if so <= sg + 0.4:
        return gen
    amount = min(8.0, float(np.sqrt(max(0.0, so * so - sg * sg))))
    rng = np.random.default_rng(seed)
    noise = cv2.GaussianBlur(rng.normal(0.0, 1.0, (h, w)).astype(np.float32), (0, 0), 0.5)
    noise *= amount / (float(noise.std()) + 1e-6)
    return gen + noise[..., None]


def composite(base: np.ndarray, generated: np.ndarray, inputs: GenerationInputs, seed: int = 0,
              color_match: bool = True, grain: bool = True) -> np.ndarray:
    """Blend the model output into a copy of ``base``. Pixels with zero weight stay bit-identical."""
    x, y, s = inputs.frame
    x0, y0, x1, y1 = inputs.crop
    cw, ch = x1 - x0, y1 - y0
    gen = resize(generated, (cw, ch)).astype(np.float32)
    if cw > generated.shape[1] * 1.3:                      # enlarged: restore a little crispness
        gen = gen + 0.35 * (gen - cv2.GaussianBlur(gen, (0, 0), 1.0))
    out = base.copy()
    region = out[y + y0:y + y1, x + x0:x + x1]
    regen = resize(inputs.mask, (cw, ch), smooth=False) >= 128
    if color_match:
        gen = match_color(gen, region, regen)
    if inputs.decon is not None:
        gen = _calm_boundary(gen, inputs.decon, inputs.crop, s)
    if grain:
        gen = match_grain(gen, region, regen, seed)
    a = inputs.blend[y0:y1, x0:x1][..., None]
    mixed = region.astype(np.float32) * (1.0 - a) + gen * a
    mixed = np.clip(mixed + 0.5, 0, 255).astype(np.uint8)
    result = np.where(a > 0, mixed, region)
    if inputs.decon is not None:
        fixed = _decontaminate(region, result, inputs.decon, inputs.crop)
        if fixed is not None:
            fr, values = fixed
            result[fr] = values[fr]
    out[y + y0:y + y1, x + x0:x + x1] = result
    return out


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
EXPORT_FORMATS = {"png": ("PNG", ".png"), "jpeg": ("JPEG", ".jpg")}


def render_export(rgb: np.ndarray, frame, out_size: int) -> Image.Image:
    x, y, s = frame
    im = Image.fromarray(np.ascontiguousarray(rgb[y:y + s, x:x + s]))
    if out_size != s:
        im = im.resize((out_size, out_size), Image.LANCZOS)
    return im


def save_export(im: Image.Image, path, fmt: str, quality: int = 92, strip_metadata: bool = True,
                ai_note: bool = False, exif_bytes: bytes | None = None) -> int:
    """Validate the destination and write atomically. Returns bytes written."""
    path = Path(path)
    parent = path.parent
    if not parent.is_dir():
        raise ExportError("Folder not found", f"“{parent}” does not exist.")
    if not os.access(parent, os.W_OK):
        raise ExportError("Folder is read-only", f"The app cannot write to “{parent}”. Choose another folder.")
    pil_format, _ext = EXPORT_FORMATS[fmt]

    exif = None
    if not strip_metadata and exif_bytes:
        exif = Image.Exif()
        exif.load(exif_bytes)
        exif[0x0112] = 1  # pixels are already upright
    if ai_note:
        exif = exif if exif is not None else Image.Exif()
        exif[0x0131] = "Local Portrait Studio"
        exif[0x010E] = "AI-edited with a locally run inpainting model"

    buf = io.BytesIO()
    if pil_format == "PNG":
        info = None
        if ai_note:
            info = PngInfo()
            info.add_text("Software", "Local Portrait Studio")
            info.add_text("Description", "AI-edited with a locally run inpainting model")
        kwargs = {"pnginfo": info} if info else {}
        if exif is not None:
            kwargs["exif"] = exif.tobytes()
        im.save(buf, "PNG", compress_level=6, **kwargs)
    else:
        kwargs = {"exif": exif.tobytes()} if exif is not None else {}
        im.convert("RGB").save(buf, "JPEG", quality=int(quality), subsampling=0, optimize=True, **kwargs)
    data = buf.getvalue()

    try:
        free = shutil.disk_usage(parent).free
    except OSError:
        free = None
    if free is not None and free < len(data) + 1_000_000:
        raise ExportError("Not enough disk space", f"Only {free / 1e6:.1f} MB free in “{parent}”.")

    tmp = parent / f".{path.name}.lps-partial"
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ExportError("Export failed", f"{exc.strerror or exc}. Nothing was changed.")
    return len(data)
