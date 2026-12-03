"""Shared receipt upload limits for the web app and analysis worker."""

import asyncio

from fastapi import Request

from ai.ocr.image_preprocessing import MAX_IMAGE_BYTES

UPLOAD_TYPES = ("image/jpeg", "image/png", "image/webp", "image/avif")
VERCEL_UPLOAD_BYTES = 4_000_000


class UploadTooLarge(Exception):
    pass


def image_mime(request: Request) -> str:
    return request.headers.get("content-type", "").split(";", 1)[0].strip().lower()


async def read_image(request: Request, max_bytes: int = MAX_IMAGE_BYTES) -> bytes:
    size = request.headers.get("content-length", "")
    if size.isascii() and size.isdecimal() and (len(size) > 9 or int(size) > max_bytes):
        raise UploadTooLarge
    image = bytearray()
    async with asyncio.timeout(30):
        async for chunk in request.stream():
            if len(image) + len(chunk) > max_bytes:
                raise UploadTooLarge
            image.extend(chunk)
    return bytes(image)
