from __future__ import annotations
import io
import struct
import zlib
import pytest
from PIL import Image
from app.application.archive_vision import _download_content_as_jpeg, _ImageProcessingError


def png(image):
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def test_jpeg_passthrough_and_transparent_png_white_background():
    original = b"\xff\xd8existing-jpeg"
    assert _download_content_as_jpeg(original) is original
    image = Image.new("RGBA", (16, 8), (0, 0, 0, 0))
    image.paste((255, 0, 0, 255), (8, 0, 16, 8))
    result = _download_content_as_jpeg(png(image))
    assert result.startswith(b"\xff\xd8")
    with Image.open(io.BytesIO(result)) as decoded:
        assert decoded.format == "JPEG" and decoded.mode == "RGB" and decoded.size == (16, 8)
        assert all(v > 240 for v in decoded.getpixel((2, 4)))
        red = decoded.getpixel((13, 4))
        assert red[0] > 220 and red[1] < 30 and red[2] < 30


def test_png_output_bounded_and_deterministic():
    content = png(Image.new("RGB", (3000, 1000), "white"))
    first = _download_content_as_jpeg(content)
    assert first == _download_content_as_jpeg(content)
    with Image.open(io.BytesIO(first)) as image:
        assert image.width == 2048
        assert abs(image.height / image.width - 1 / 3) < .001
    assert len(first) < 5 * 1024 * 1024


@pytest.mark.parametrize("content", [b"<html>not an image", b"GIF89a-invalid", b"\x89PNG\r\n\x1a\ntruncated"])
def test_invalid_or_unconfigured_formats_rejected(content):
    with pytest.raises(_ImageProcessingError, match="download_not_jpeg"):
        _download_content_as_jpeg(content)


def test_large_pixel_header_rejected_before_decoding():
    signature = b"\x89PNG\r\n\x1a\n"
    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))
    content = signature + chunk(b"IHDR", struct.pack(">IIBBBBB", 6000, 6000, 8, 2, 0, 0, 0)) + chunk(b"IEND", b"")
    with pytest.raises(_ImageProcessingError, match="download_too_many_pixels"):
        _download_content_as_jpeg(content)


def test_animated_png_is_not_silently_reduced_to_one_frame():
    stream = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(stream, format="PNG", save_all=True,
        append_images=[Image.new("RGB", (8, 8), "blue")], duration=100, loop=0)
    with pytest.raises(_ImageProcessingError, match="download_not_jpeg"):
        _download_content_as_jpeg(stream.getvalue())
