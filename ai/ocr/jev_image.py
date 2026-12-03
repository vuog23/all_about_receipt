"""Prepare one receipt photo as the image state for a Jev request."""

from base64 import b64encode
from io import BytesIO
from typing import TypedDict

from PIL import Image, ImageOps

from ai.ocr.content_filter.jev_client import JevError
from ai.ocr.image_preprocessing import decode_image

_PHOTO_REF = "receipt-photo-654fa786"


class ReceiptPhotoContext(TypedDict):
    state: dict[str, str]
    assets: dict[str, dict[str, str]]


def receipt_photo_context(image_bytes: bytes) -> ReceiptPhotoContext:
    try:
        pixels = decode_image(image_bytes)
        photo = Image.fromarray(pixels[:, :, ::-1])
        photo.thumbnail((1568, 1568), Image.Resampling.LANCZOS)
        padding = (0, 0, max(0, 280 - photo.width), max(0, 280 - photo.height))
        photo = ImageOps.expand(photo, border=padding, fill="white")
        with BytesIO() as buffer:
            photo.save(buffer, format="JPEG", quality=90)
            data_base64 = b64encode(buffer.getvalue()).decode("ascii")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise JevError("Could not prepare a readable receipt image for Jev.") from exc

    return {
        "state": {"photo": _PHOTO_REF},
        "assets": {
            _PHOTO_REF: {"type": "image", "format": "jpeg", "data_base64": data_base64}
        },
    }
