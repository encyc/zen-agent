"""Read image attachments for vision-capable models.

MIME is decided by magic bytes, not by the file extension, and everything is
validated locally before a request is built: sending a 20MB "png" that is
actually a text file wastes a round trip and a confusing provider error.
"""

from __future__ import annotations

import base64
import binascii
from pathlib import Path

from zenagent.types import ImageContent

__all__ = [
    "MAX_IMAGE_BYTES",
    "images_to_wire",
    "read_image_argument",
    "read_image_data_url",
    "sniff_image_mime",
]

#: Largest attachment accepted (per image).
MAX_IMAGE_BYTES = 5 * 1024 * 1024

#: Magic-byte prefixes → MIME type.
_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"RIFF", "image/webp"),  # RIFF....WEBP, checked below
)


def sniff_image_mime(data: bytes) -> str | None:
    """The MIME type of an image payload, by magic bytes; ``None`` if not one."""
    for prefix, mime in _MAGIC:
        if data.startswith(prefix):
            if prefix == b"RIFF" and data[8:12] != b"WEBP":
                return None
            return mime
    return None


def read_image_argument(path: Path, max_bytes: int = MAX_IMAGE_BYTES) -> ImageContent:
    """Load one image file as an :class:`ImageContent` block.

    Raises ``ValueError`` for missing files, oversized files, or content that is
    not a supported image format.
    """
    target = Path(path)
    try:
        stat = target.stat()
    except OSError as exc:
        raise ValueError(f"cannot read image {target}: {exc}") from exc
    if not target.is_file():
        raise ValueError(f"not a file: {target}")
    if stat.st_size > max_bytes:
        raise ValueError(
            f"image {target} is {stat.st_size} bytes; the limit is {max_bytes}"
        )

    data = target.read_bytes()
    mime = sniff_image_mime(data)
    if mime is None:
        raise ValueError(f"{target} does not look like a png/jpeg/gif/webp image")
    return ImageContent(data=base64.b64encode(data).decode("ascii"), mime_type=mime)


def read_image_data_url(
    data_url: str, max_bytes: int = MAX_IMAGE_BYTES
) -> ImageContent:
    """Decode a ``data:image/...;base64,...`` URL (e.g. clipboard paste) as an
    :class:`ImageContent` block with the same size and magic-byte checks."""
    if not data_url.startswith("data:") or ";base64," not in data_url:
        raise ValueError("image data URL must be a base64 data: URL")
    _header, encoded = data_url.split(";base64,", 1)
    # Fast pre-check before allocating the decoded buffer.
    if len(encoded) > ((max_bytes + 2) // 3) * 4 + 4:
        raise ValueError(f"pasted image exceeds the {max_bytes}-byte limit")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"invalid base64 image data: {exc}") from exc
    if len(data) > max_bytes:
        raise ValueError(
            f"pasted image is {len(data)} bytes; the limit is {max_bytes}"
        )
    mime = sniff_image_mime(data)
    if mime is None:
        raise ValueError("pasted image does not look like a png/jpeg/gif/webp image")
    return ImageContent(data=base64.b64encode(data).decode("ascii"), mime_type=mime)


def images_to_wire(content) -> list:
    """Wire-ready image blocks: one ``{mime_type, data_url}`` per image.

    ``ImageContent.data`` is already base64 text (``read_image_argument``
    encoded it, and providers forward it verbatim), so the data URL is one
    prefix away. The transcript views and the RPC event codec both ship tool
    images through this so an embedding UI can render them straight into an
    ``<img>``.
    """
    images = []
    for block in content or []:
        if isinstance(block, ImageContent):
            images.append(
                {
                    "mime_type": block.mime_type,
                    "data_url": f"data:{block.mime_type};base64,{block.data}",
                }
            )
    return images
