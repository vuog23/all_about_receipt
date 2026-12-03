"""Decode receipt images and correct defects before text recognition."""

from dataclasses import dataclass
from io import BytesIO
from math import atan2, degrees
from statistics import median
from typing import Literal

import cv2
import numpy as np
from cv2.typing import MatLike
from PIL import Image, ImageOps

Pixels = MatLike
RetakeReason = Literal[
    "low_resolution",
    "severe_blur",
    "severe_glare",
    "cropped_receipt",
    "unreadable_text",
]

MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 32_000_000
MAX_OCR_SIDE = 3200


@dataclass(frozen=True)
class PhotoQuality:
    sharpness: float
    contrast: float
    glare_fraction: float

    @property
    def retake_reason(self) -> RetakeReason | None:
        # shortcut: tune heuristic cutoffs on labeled receipt captures before rollout.
        if self.glare_fraction >= 0.12:
            return "severe_glare"
        if self.sharpness < 9 and self.contrast >= 24:
            return "severe_blur"
        return None


def decode_image(data: bytes) -> Pixels:
    """Decode one JPEG, PNG, WebP, or AVIF, honoring camera orientation metadata."""
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Choose an image smaller than 20 MiB.")

    with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP", "AVIF"]) as image:
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise ValueError("Choose an image with 32 megapixels or fewer.")
        if getattr(image, "n_frames", 1) != 1:
            raise ValueError("Choose a single still image of the receipt.")
        photo = ImageOps.exif_transpose(image)
        photo.thumbnail((MAX_OCR_SIDE, MAX_OCR_SIDE), Image.Resampling.LANCZOS)
        if "A" in photo.getbands() or "transparency" in photo.info:
            rgba = photo.convert("RGBA")
            photo = Image.new("RGB", rgba.size, "white")
            photo.paste(rgba, mask=rgba.getchannel("A"))
        return cv2.cvtColor(np.asarray(photo.convert("RGB")), cv2.COLOR_RGB2BGR)


def _gray_preview(image: Pixels, limit: int = 900) -> Pixels:
    scale = min(1.0, limit / max(image.shape[:2]))
    if scale < 1:
        height, width = image.shape[:2]
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def assess_photo(image: Pixels) -> PhotoQuality:
    gray = _gray_preview(image)
    low, high = np.percentile(gray, (2, 98))
    sharpness = float(cv2.Laplacian(gray, cv2.CV_32F).var())
    return PhotoQuality(sharpness, float(high - low), _glare_fraction(gray))


def _glare_fraction(gray: Pixels) -> float:
    # A glare hotspot is clipped, locally brighter than its surround and bounded.
    # shortcut: edge-touching glare is left to the OCR gate until receipt masks exist.
    bright = (gray >= 250).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(bright)
    height, width = gray.shape
    peak = 0.0
    for label, (x, y, w, h, area) in enumerate(stats[1:], start=1):
        fraction = area / gray.size
        if not 0.008 <= fraction <= 0.5 or min(x, y, width - x - w, height - y - h) < 2:
            continue
        margin = max(2, min(w, h) // 6)
        region = np.s_[
            max(0, y - margin) : y + h + margin, max(0, x - margin) : x + w + margin
        ]
        hotspot = (labels[region] == label).astype(np.uint8)
        ring = (
            cv2.dilate(hotspot, np.ones((2 * margin + 1, 2 * margin + 1), np.uint8))
            > hotspot
        )
        if ring.any() and np.median(gray[region][ring]) <= 220:
            peak = max(peak, fraction)
    return peak


def rectify_perspective(image: Pixels) -> Pixels:
    """Rectify a clearly outlined receipt and otherwise keep the full frame."""
    gray = _gray_preview(image)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 45, 135)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in sorted(contours, key=cv2.contourArea, reverse=True):
        area = cv2.contourArea(contour)
        if area < gray.size * 0.28:
            break
        polygon = cv2.approxPolyDP(contour, 0.02 * cv2.arcLength(contour, True), True)
        if len(polygon) != 4 or not cv2.isContourConvex(polygon):
            continue
        x, y, w, h = cv2.boundingRect(polygon)
        if min(x, y, gray.shape[1] - x - w, gray.shape[0] - y - h) < 4:
            continue
        corners = polygon.reshape(4, 2)
        center = corners.mean(axis=0)
        angles = np.arctan2(corners[:, 1] - center[1], corners[:, 0] - center[0])
        corners = corners[np.argsort(angles)]
        corners = np.roll(corners, -int(np.argmin(corners.sum(axis=1))), axis=0)
        scale = np.array(image.shape[:2][::-1]) / np.array(gray.shape[::-1])
        source = np.asarray(corners * scale, dtype=np.float32)
        sides = np.linalg.norm(np.roll(source, -1, axis=0) - source, axis=1)
        width = round(float(max(sides[0], sides[2])))
        height = round(float(max(sides[1], sides[3])))
        if min(width, height) < 128 or max(width, height) / min(width, height) < 1.15:
            continue
        target = np.asarray(
            [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]],
            dtype=np.float32,
        )
        matrix = cv2.getPerspectiveTransform(source, target)
        return cv2.warpPerspective(
            image, matrix, (width, height), borderMode=cv2.BORDER_REPLICATE
        )
    return image


def deskew(image: Pixels) -> Pixels:
    gray = _gray_preview(image)
    edges = cv2.Canny(gray, 45, 135)
    length = max(24, min(gray.shape) // 8)
    lines = cv2.HoughLinesP(
        edges, 1, np.pi / 180, 35, minLineLength=length, maxLineGap=12
    )
    if lines is None:
        return image
    angles = [
        (degrees(atan2(y2 - y1, x2 - x1)) + 45) % 90 - 45
        for x1, y1, x2, y2 in lines.reshape(-1, 4)
    ]
    plausible = [angle for angle in angles if abs(angle) <= 15]
    if len(plausible) < 4:
        return image
    angle = median(plausible)
    if abs(angle) < 1.5 or median(abs(value - angle) for value in plausible) > 3:
        return image

    height, width = image.shape[:2]
    matrix = np.asarray(
        cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1), dtype=np.float64
    )
    cosine, sine = abs(matrix[0, 0]), abs(matrix[0, 1])
    new_width = int(np.ceil(width * cosine + height * sine))
    new_height = int(np.ceil(width * sine + height * cosine))
    matrix[0, 2] += (new_width - width) / 2
    matrix[1, 2] += (new_height - height) / 2
    border = tuple(float(value) for value in np.median(image[0], axis=0))
    return cv2.warpAffine(image, matrix, (new_width, new_height), borderValue=border)


def enhance_receipt(image: Pixels, quality: PhotoQuality) -> Pixels:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    preview = _gray_preview(image)
    # Closing fills dark print when estimating the slowly varying paper illumination.
    width = max(9, (min(preview.shape) // 12) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (width, width))
    background = cv2.morphologyEx(preview, cv2.MORPH_CLOSE, kernel)
    background = cv2.GaussianBlur(background, (0, 0), width / 3)
    low, high = np.percentile(background, (10, 90))
    if high - low >= 24 or quality.glare_fraction > 0:
        background = cv2.resize(
            background, gray.shape[::-1], interpolation=cv2.INTER_LINEAR
        )
        gray = cv2.divide(gray, np.maximum(background, 48), scale=225)
    if quality.sharpness < 90:
        soft = cv2.GaussianBlur(gray, (0, 0), 1)
        gray = cv2.addWeighted(gray, 1.35, soft, -0.35, 0)
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
