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
    gray = cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_RGB2GRAY))
    min_side = max(24, int(min(gray.shape) * 0.08))
    faces = _cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(min_side, min_side))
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
# Generation inputs and compositing
# ---------------------------------------------------------------------------
@dataclass
class GenerationInputs:
    image: np.ndarray      # res x res x 3, what the model sees
    mask: np.ndarray       # res x res, 0/255, what the model may repaint
    frame: tuple           # (x, y, s) in working coordinates
    blend: np.ndarray      # s x s float32 in [0, 1]: composite weight of the generated pixels
    coverage: float        # fraction of the frame that will change
    protected_face: bool
    res: int


def prepare_generation(base: np.ndarray, mask: np.ndarray, frame, res: int, face=None,
                       protect_face: bool = True, softness: float = 0.009) -> GenerationInputs:
    x, y, s = frame
    crop = base[y:y + s, x:x + s]
    painted = (mask[y:y + s, x:x + s] >= 128).astype(np.uint8) * 255
    f = face_in_frame(face, frame) if protect_face else None
    if f:
        _draw_ellipse(painted, face_ellipse(f), 0)
    coverage = float(np.count_nonzero(painted)) / painted.size

    model_image = resize(crop, (res, res))
    model_mask = resize(painted, (res, res), smooth=True)
    model_mask = np.where(model_mask >= 64, 255, 0).astype(np.uint8)
    grow = max(2, res // 64)
    model_mask = cv2.dilate(model_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1)))
    if f:
        k = res / s
        fx, fy, fw, fh = f
        _draw_ellipse(model_mask, face_ellipse((fx * k, fy * k, fw * k, fh * k)), 0)

    feather = max(1.0, softness * s)
    alpha = painted.astype(np.float32) / 255.0
    grow_px = int(round(feather * 0.6))
    if grow_px > 0:
        alpha = cv2.dilate(alpha, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * grow_px + 1, 2 * grow_px + 1)))
    alpha = cv2.GaussianBlur(alpha, (0, 0), feather / 2)
    if f:
        keep = np.zeros((s, s), np.uint8)
        _draw_ellipse(keep, face_ellipse(f), 255)
        keep = cv2.GaussianBlur(keep.astype(np.float32) / 255.0, (0, 0), max(1.0, feather / 3))
        alpha = alpha * (1.0 - keep)
    alpha[alpha < 1.0 / 512] = 0.0
    return GenerationInputs(model_image, model_mask, tuple(frame), np.clip(alpha, 0, 1).astype(np.float32),
                            coverage, bool(f), res)


def composite(base: np.ndarray, generated: np.ndarray, inputs: GenerationInputs) -> np.ndarray:
    """Blend the model output into a copy of ``base``. Pixels with zero weight stay bit-identical."""
    x, y, s = inputs.frame
    up = resize(generated, (s, s))
    out = base.copy()
    region = out[y:y + s, x:x + s]
    a = inputs.blend[..., None]
    mixed = region.astype(np.float32) * (1.0 - a) + up.astype(np.float32) * a
    mixed = np.clip(mixed + 0.5, 0, 255).astype(np.uint8)
    out[y:y + s, x:x + s] = np.where(a > 0, mixed, region)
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
