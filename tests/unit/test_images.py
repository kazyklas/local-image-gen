from __future__ import annotations

import io

import pytest
from PIL import Image

from image_gen.errors import InvalidInput
from image_gen.storage.images import (
    make_thumb,
    make_working_copy,
    sniff_format,
    validate_upload,
)

MB = 1024 * 1024


def encode(size: tuple[int, int], fmt: str, **save_kwargs: object) -> bytes:
    img = Image.new("RGB", size, (200, 30, 30))
    out = io.BytesIO()
    img.save(out, format=fmt, **save_kwargs)
    return out.getvalue()


@pytest.mark.parametrize(
    ("fmt", "ext", "mime"),
    [("PNG", "png", "image/png"), ("JPEG", "jpg", "image/jpeg"), ("WEBP", "webp", "image/webp")],
)
def test_accepts_png_jpeg_webp_by_magic_bytes(fmt: str, ext: str, mime: str) -> None:
    data = encode((64, 48), fmt)
    v = validate_upload(data, max_bytes=MB, max_pixels=1_000_000)
    assert (v.ext, v.mime, v.width, v.height) == (ext, mime, 64, 48)
    assert v.data == data  # original bytes are kept untouched


def test_magic_bytes_decide_not_the_filename() -> None:
    # The function never sees a filename: a PNG is a PNG even if it was uploaded as photo.jpg
    assert sniff_format(encode((8, 8), "PNG")) == "png"


@pytest.mark.parametrize(
    "data",
    [
        b"hello this is text, not an image",
        b"",
        b"\x89PNG\r\n\x1a\n" + b"garbage" * 10,
        b"GIF89a.....",
    ],
)
def test_rejects_non_images_with_415_or_400(data: bytes) -> None:
    with pytest.raises(InvalidInput) as exc:
        validate_upload(data, max_bytes=MB, max_pixels=1_000_000)
    assert exc.value.status_code in (400, 415)


def test_text_renamed_png_is_415() -> None:
    with pytest.raises(InvalidInput) as exc:
        validate_upload(b"just text", max_bytes=MB, max_pixels=1_000_000)
    assert exc.value.status_code == 415


def test_oversize_is_413() -> None:
    data = encode((64, 64), "PNG")
    with pytest.raises(InvalidInput) as exc:
        validate_upload(data, max_bytes=len(data) - 1, max_pixels=1_000_000)
    assert exc.value.status_code == 413


def test_pixel_cap_rejected_before_decoding() -> None:
    data = encode((100, 100), "PNG")
    with pytest.raises(InvalidInput) as exc:
        validate_upload(data, max_bytes=MB, max_pixels=9_999)
    assert exc.value.status_code == 400


def test_decompression_bomb_error_is_handled(monkeypatch: pytest.MonkeyPatch) -> None:
    data = encode((100, 100), "PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)  # Pillow raises at 2x this
    with pytest.raises(InvalidInput) as exc:
        validate_upload(data, max_bytes=MB, max_pixels=10**9)
    assert exc.value.status_code == 400


def test_truncated_file_is_rejected() -> None:
    data = encode((200, 200), "PNG")
    with pytest.raises(InvalidInput):
        validate_upload(data[: len(data) // 2], max_bytes=MB, max_pixels=10**7)


def jpeg_with_orientation(orientation: int) -> bytes:
    img = Image.new("RGB", (40, 20), (0, 0, 255))
    img.putpixel((0, 0), (255, 0, 0))
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010F] = "SecretCameraMaker"
    out = io.BytesIO()
    img.save(out, format="JPEG", exif=exif.tobytes())
    return out.getvalue()


def test_working_copy_applies_exif_orientation_and_strips_metadata() -> None:
    src = jpeg_with_orientation(6)  # rotate 90 CW to display upright -> 20x40
    assert Image.open(io.BytesIO(src)).getexif()[0x010F] == "SecretCameraMaker"
    work = make_working_copy(src, megapixels=1.0)
    with Image.open(io.BytesIO(work)) as img:
        assert img.format == "PNG"
        assert img.size == (20, 40)
        assert len(img.getexif()) == 0
        assert b"SecretCameraMaker" not in work
        assert not {k for k in img.info if str(k).lower() in {"exif", "icc_profile", "xmp"}}


def test_working_copy_downscales_to_megapixel_budget() -> None:
    src = encode((3000, 2000), "PNG")  # 6 MP
    with Image.open(io.BytesIO(make_working_copy(src, megapixels=1.0))) as img:
        w, h = img.size
    assert w * h <= 1_000_000 * 1.001
    assert abs(w / h - 1.5) < 0.01


def test_working_copy_never_upscales() -> None:
    with Image.open(io.BytesIO(make_working_copy(encode((100, 100), "PNG"), 1.0))) as img:
        assert img.size == (100, 100)


def test_working_copy_flattens_alpha_and_modes() -> None:
    rgba = Image.new("RGBA", (10, 10), (255, 0, 0, 0))
    out = io.BytesIO()
    rgba.save(out, format="PNG")
    with Image.open(io.BytesIO(make_working_copy(out.getvalue(), 1.0))) as img:
        assert img.mode == "RGB"
        assert img.getpixel((0, 0)) == (255, 255, 255)  # transparent -> white


def test_thumb_is_small_webp() -> None:
    thumb = make_thumb(encode((2000, 1000), "PNG"), max_edge=384)
    with Image.open(io.BytesIO(thumb)) as img:
        assert img.format == "WEBP"
        assert max(img.size) == 384
