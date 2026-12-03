"""Scan a single receipt photo and return the versioned OCR response."""

import argparse
import json
import sys
from collections.abc import Mapping
from io import TextIOWrapper
from math import isfinite
from pathlib import Path
from threading import Lock
from typing import Any, Literal, NotRequired, TypedDict

import numpy as np
from PIL import Image, UnidentifiedImageError

from .image_preprocessing import (
    MAX_IMAGE_BYTES,
    Pixels,
    RetakeReason,
    assess_photo,
    decode_image,
    deskew,
    enhance_receipt,
    rectify_perspective,
)

OCR_MODEL = "PP-OCRv6_medium"


class Segment(TypedDict):
    text: str
    confidence: float | None
    bbox: list[int]
    polygon: NotRequired[list[list[float]]]
    edge_cut: NotRequired[bool]


class Row(TypedDict):
    segments: list[Segment]


class TextRow(TypedDict):
    id: str
    text: str


class ImageSize(TypedDict):
    width_px: int
    height_px: int


class SuccessfulScan(TypedDict):
    schema_version: Literal[1]
    status: Literal["ok"]
    ocr_model: str
    ocr_image: ImageSize
    rows: list[Row]
    evidence_rows: NotRequired[list[Row]]
    cropped_rows_ignored: NotRequired[Literal[True]]


class FailedScan(TypedDict):
    schema_version: Literal[1]
    status: Literal["retake_required", "invalid_input"]
    reason_code: RetakeReason | Literal["invalid_image"]
    message: str


class OCRRuntimeError(RuntimeError):
    """The OCR engine failed to initialize or return a usable response."""


_RETAKE_MESSAGES: dict[RetakeReason, str] = {
    "low_resolution": "Move closer and make sure the items and total are readable.",
    "severe_blur": "Hold the camera steady, tap to focus on the receipt, and retake the photo.",
    "severe_glare": "Move away from direct light so the printed lines are readable.",
    "cropped_receipt": "Retake the photo with the item names, prices, and final total visible.",
    "unreadable_text": "Retake the photo in even light with the text in focus.",
}

_engine_lock = Lock()
_engine: Any = None


def _predict(image: Pixels) -> Mapping[str, Any]:
    global _engine
    try:
        with _engine_lock:
            if _engine is None:
                from paddleocr import PaddleOCR

                _engine = PaddleOCR(
                    device="cpu",
                    text_detection_model_name=f"{OCR_MODEL}_det",
                    text_recognition_model_name=f"{OCR_MODEL}_rec",
                    use_doc_orientation_classify=True,
                    use_doc_unwarping=False,
                    use_textline_orientation=False,
                    text_rec_score_thresh=0.0,
                    enable_mkldnn=False,
                )
            result: Mapping[str, Any] = next(iter(_engine.predict(image)))
            return result
    except Exception as exc:
        raise OCRRuntimeError("PP-OCRv6 could not process the receipt.") from exc


def warm_ocr() -> None:
    """Load the CPU models before the hosted worker starts accepting receipts."""
    _predict(np.full((480, 320, 3), 255, dtype=np.uint8))


def _segments(
    result: Mapping[str, Any], width: int, height: int, *, include_evidence: bool,
) -> list[Segment]:
    segments: list[Segment] = []
    texts = result["rec_texts"]
    scores = result.get("rec_scores")
    polygons = result.get("rec_polys") if include_evidence else None
    for index, (text, score, box) in enumerate(zip(
        texts, scores if scores is not None else [None] * len(texts), result["rec_boxes"], strict=True,
    )):
        confidence = float(score) if score is not None else None
        if confidence is not None and (not isfinite(confidence) or not 0 <= confidence <= 1):
            raise ValueError("Unexpected OCR recognition score.")
        if not text.strip():
            continue
        left, top, right, bottom = (float(value) for value in box)
        if not all(isfinite(value) for value in (left, top, right, bottom)):
            raise ValueError("Invalid OCR coordinates.")
        if include_evidence and not (-1 <= left < right <= width + 1 and -1 <= top < bottom <= height + 1):
            raise ValueError("OCR coordinates do not match the image.")
        left, top, right, bottom = round(left), round(top), round(right), round(bottom)
        bbox = [max(0, left), max(0, top), min(width, right), min(height, bottom)]
        if bbox[0] < bbox[2] and bbox[1] < bbox[3]:
            segment: Segment = {"text": text, "confidence": confidence, "bbox": bbox}
            if polygons is not None and len(polygons) == len(texts):
                polygon = [[float(x), float(y)] for x, y in polygons[index]]
                if all(isfinite(value) for point in polygon for value in point):
                    segment["polygon"] = polygon
            segments.append(segment)
    return segments


def _rows(segments: list[Segment]) -> list[Row]:
    ordered = sorted(
        segments,
        key=lambda s: (
            s["bbox"][1] + s["bbox"][3],
            s["bbox"],
        ),
    )
    rows: list[Row] = []
    for segment in ordered:
        _, top, _, bottom = segment["bbox"]
        if rows:
            _, row_top, _, row_bottom = rows[-1]["segments"][0]["bbox"]
            overlap = min(bottom, row_bottom) - max(top, row_top)
            if overlap >= 0.5 * min(bottom - top, row_bottom - row_top):
                rows[-1]["segments"].append(segment)
                continue
        rows.append({"segments": [segment]})
    for row in rows:
        row["segments"].sort(key=lambda s: s["bbox"])
    return rows


def _usable_text(segments: list[Segment], detected_regions: int) -> bool:
    usable = 0
    usable_regions = 0
    total = 0
    # shortcut: tune character coverage and score cutoffs on labeled receipt captures.
    for segment in segments:
        characters = sum(char.isalnum() for char in segment["text"])
        total += characters
        if characters and segment["confidence"] is not None and segment["confidence"] >= 0.65:
            usable += characters
            usable_regions += 1
    return (
        usable >= 4
        and usable >= 0.55 * total
        and (detected_regions < 5 or usable_regions >= 0.35 * detected_regions)
    )


def _text_touches_frame(image: Pixels, segments: list[Segment]) -> bool:
    height, width = image.shape[:2]
    for segment in segments:
        left, top, right, bottom = segment["bbox"]
        if left > 1 and top > 1 and right < width - 1 and bottom < height - 1:
            continue
        region = image[top:bottom, left:right, 0]
        ink_level = float(np.percentile(region, 80)) - 50
        # A detector box can touch the edge while the ink has a clear margin.
        if (
            (left <= 1 and np.mean(region[:, 0] < ink_level) > 0.08)
            or (right >= width - 1 and np.mean(region[:, -1] < ink_level) > 0.08)
            or (top <= 1 and np.mean(region[0] < ink_level) > 0.08)
            or (bottom >= height - 1 and np.mean(region[-1] < ink_level) > 0.08)
        ):
            return True
    return False


def _retake(reason: RetakeReason) -> FailedScan:
    return {
        "schema_version": 1,
        "status": "retake_required",
        "reason_code": reason,
        "message": _RETAKE_MESSAGES[reason],
    }


def scan_receipt(image_bytes: bytes) -> SuccessfulScan | FailedScan:
    """Return ordered OCR for one uploaded JPEG, PNG, WebP, or AVIF image."""
    result, _ = scan_receipt_with_image(image_bytes)
    return result


def scan_receipt_with_image(
    image_bytes: bytes, *, include_evidence: bool = False,
) -> tuple[SuccessfulScan | FailedScan, Pixels | None]:
    """Return the OCR response and its BGR coordinate image for a successful scan."""
    image = prepare_receipt_image(image_bytes)
    if isinstance(image, dict):
        return image, None
    return scan_prepared_receipt(image, include_evidence=include_evidence)


def prepare_receipt_image(image_bytes: bytes) -> Pixels | FailedScan:
    """Decode, check, and enhance the image before text recognition."""
    try:
        image = decode_image(image_bytes)
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        return {
            "schema_version": 1,
            "status": "invalid_input",
            "reason_code": "invalid_image",
            "message": "Choose a readable JPEG, PNG, WebP, or AVIF image of the receipt.",
        }
    except ValueError as exc:
        return {
            "schema_version": 1,
            "status": "invalid_input",
            "reason_code": "invalid_image",
            "message": str(exc),
        }

    if min(image.shape[:2]) < 240 or max(image.shape[:2]) < 400:
        return _retake("low_resolution")
    image = rectify_perspective(image)
    if min(image.shape[:2]) < 160:
        return _retake("low_resolution")
    quality = assess_photo(image)
    if (reason := quality.retake_reason) is not None:
        return _retake(reason)
    return enhance_receipt(deskew(image), quality)


def scan_prepared_receipt(
    image: Pixels, *, include_evidence: bool = False,
) -> tuple[SuccessfulScan | FailedScan, Pixels | None]:
    """Recognize text and return rows in the orientation-corrected image frame."""
    result = _predict(image)
    try:
        # Paddle may rotate the image before detection. Its boxes use that rotated frame.
        ocr_image = result["doc_preprocessor_res"]["output_img"]
        height, width = ocr_image.shape[:2]
        detected_regions = len(result["dt_polys"])
        segments = _segments(result, width, height, include_evidence=include_evidence)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise OCRRuntimeError("PP-OCRv6 returned an invalid receipt result.") from exc

    rows = _rows(segments)
    readable_rows = [row for row in rows if not _text_touches_frame(ocr_image, row["segments"])]
    readable_segments = [segment for row in readable_rows for segment in row["segments"]]
    dropped = len(segments) - len(readable_segments)
    if not _usable_text(readable_segments, detected_regions - dropped):
        return _retake("cropped_receipt" if dropped else "unreadable_text"), None
    scan: SuccessfulScan = {
        "schema_version": 1,
        "status": "ok",
        "ocr_model": OCR_MODEL,
        "ocr_image": {"width_px": width, "height_px": height},
        "rows": readable_rows,
    }
    if dropped:
        scan["cropped_rows_ignored"] = True
    if include_evidence:
        scan["evidence_rows"] = [
            {"segments": [
                {**segment, "edge_cut": _text_touches_frame(ocr_image, [segment])}
                for segment in row["segments"]
            ]}
            for row in rows
        ]
    return scan, ocr_image


def receipt_text_rows(scan: SuccessfulScan) -> list[TextRow]:
    """Return one ID and one text string per visual receipt row."""
    return [
        {
            "id": f"r{number}",
            "text": " ".join(segment["text"] for segment in row["segments"]),
        }
        for number, row in enumerate(scan["rows"], start=1)
    ]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan a receipt image and print its OCR JSON."
    )
    parser.add_argument("image", type=Path)
    parser.add_argument(
        "--rows-only", action="store_true", help="Print one ID and text string per row."
    )
    args = parser.parse_args()
    try:
        with args.image.open("rb") as file:
            result = scan_receipt(file.read(MAX_IMAGE_BYTES + 1))
    except (OSError, OCRRuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if isinstance(sys.stdout, TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    output = (
        receipt_text_rows(result)
        if args.rows_only and result["status"] == "ok"
        else result
    )
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
