"""Upload validation and image derivatives.

* `validate_upload`: magic bytes (never the extension), size cap, pixel cap, bomb guard.
  The validated bytes are stored untouched as `source.<ext>`.
* `make_working_copy`: what the backend receives. EXIF orientation applied, all metadata
  dropped, downscaled to the megapixel budget. Built in memory per attempt, never cached.
* `make_thumb`: small WebP for grids.
"""

from __future__ import annotations

import io
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

from image_gen.errors import InvalidInput

_FORMATS: dict[str, tuple[str, str]] = {  # sniffed name -> (extension, mime)
    "png": ("png", "image/png"),
    "jpeg": ("jpg", "image/jpeg"),
    "webp": ("webp", "image/webp"),
}
_PIL_NAMES = {"PNG": "png", "JPEG": "jpeg", "WEBP": "webp"}


@dataclass(frozen=True)
class ValidatedImage:
    data: bytes
    ext: str
    mime: str
    width: int
    height: int


def sniff_format(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def validate_upload(data: bytes, *, max_bytes: int, max_pixels: int) -> ValidatedImage:
    if len(data) > max_bytes:
        raise InvalidInput(
            f"The file is larger than {max_bytes // (1024 * 1024)} MB.", status_code=413
        )
    fmt = sniff_format(data)
    if fmt is None:
        raise InvalidInput("Unsupported file type. Use PNG, JPEG or WebP.", status_code=415)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as img:
                if _PIL_NAMES.get(img.format or "") != fmt:
                    raise InvalidInput(
                        "The file content does not match a supported image type.",
                        status_code=415,
                    )
                width, height = img.size
                if width * height > max_pixels:
                    raise InvalidInput(
                        f"The image is too large ({width}x{height} pixels).", status_code=400
                    )
                img.load()  # decode fully: catches truncated or corrupt files
    except InvalidInput:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise InvalidInput("The image has too many pixels.", status_code=400) from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise InvalidInput("The image could not be read (corrupt or truncated).") from exc
    ext, mime = _FORMATS[fmt]
    return ValidatedImage(data=data, ext=ext, mime=mime, width=width, height=height)


def _flatten(img: Image.Image) -> Image.Image:
    """RGB copy with no metadata; transparency is composited onto white."""
    if img.mode in {"RGBA", "LA"} or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    clean = Image.new("RGB", img.size)
    clean.paste(img.convert("RGB"))
    return clean


def make_working_copy(src: bytes, megapixels: float) -> bytes:
    """EXIF-transposed, metadata-free, downscaled (never upscaled) PNG."""
    with Image.open(io.BytesIO(src)) as opened:
        upright = ImageOps.exif_transpose(opened)
        img = _flatten(upright)
    budget = megapixels * 1_000_000
    pixels = img.width * img.height
    if pixels > budget:
        scale = (budget / pixels) ** 0.5
        size = (max(1, int(img.width * scale)), max(1, int(img.height * scale)))
        img = img.resize(size, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def make_thumb(img_bytes: bytes, max_edge: int = 384) -> bytes:
    with Image.open(io.BytesIO(img_bytes)) as opened:
        img = _flatten(ImageOps.exif_transpose(opened))
    img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="WEBP", quality=80)
    return out.getvalue()
