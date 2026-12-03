import unittest
from io import BytesIO
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image, features

from ai.ocr.image_preprocessing import (
    Pixels,
    assess_photo,
    decode_image,
    deskew,
    enhance_receipt,
    rectify_perspective,
)
from ai.ocr.receipt_scanner import (
    OCRRuntimeError,
    receipt_text_rows,
    scan_receipt,
    scan_receipt_with_image,
)


def _png(image: Pixels) -> bytes:
    output = BytesIO()
    Image.fromarray(image).save(output, format="PNG")
    return output.getvalue()


class ReceiptScannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.photo = np.full((640, 480, 3), 232, dtype=np.uint8)
        for y in (180, 240, 300, 360):
            cv2.putText(
                self.photo,
                "RECEIPT 35.000",
                (60, y),
                cv2.FONT_HERSHEY_SIMPLEX,
                1,
                (20, 20, 20),
                2,
            )

    def test_invalid_image_skips_ocr(self) -> None:
        with patch("ai.ocr.receipt_scanner._predict") as predict:
            self.assertEqual(scan_receipt(b"broken")["status"], "invalid_input")
            result, coordinate_image = scan_receipt_with_image(b"broken")
            self.assertEqual(result["status"], "invalid_input")
            self.assertIsNone(coordinate_image)
            predict.assert_not_called()

    def test_low_resolution_skips_ocr(self) -> None:
        with patch("ai.ocr.receipt_scanner._predict") as predict:
            result = scan_receipt(_png(self.photo[:100, :150]))
            self.assertEqual(result.get("reason_code"), "low_resolution")
            predict.assert_not_called()

    def test_camera_orientation_metadata_is_applied(self) -> None:
        source = Image.fromarray(self.photo)
        exif = source.getexif()
        exif[274] = 6
        output = BytesIO()
        source.save(output, format="JPEG", exif=exif)
        self.assertEqual(decode_image(output.getvalue()).shape[:2], (480, 640))

    @unittest.skipUnless(features.check("avif"), "Pillow has no AVIF support")
    def test_decodes_avif_receipt_without_resizing(self) -> None:
        output = BytesIO()
        Image.fromarray(self.photo).save(output, format="AVIF")
        self.assertEqual(decode_image(output.getvalue()).shape, self.photo.shape)

    def test_severe_glare_skips_ocr(self) -> None:
        photo = np.full_like(self.photo, 155)
        cv2.circle(photo, (240, 320), 150, (255, 255, 255), -1)
        with patch("ai.ocr.receipt_scanner._predict") as predict:
            result = scan_receipt(_png(photo))
            self.assertEqual(result.get("reason_code"), "severe_glare")
            predict.assert_not_called()

    def test_severe_blur_skips_ocr(self) -> None:
        photo = np.full_like(self.photo, 230)
        photo[:, :240] = 130
        blurred = cv2.GaussianBlur(photo, (0, 0), 22)
        with patch("ai.ocr.receipt_scanner._predict") as predict:
            result = scan_receipt(_png(blurred))
            self.assertEqual(result.get("reason_code"), "severe_blur")
            predict.assert_not_called()

    def test_rows_keep_exact_text_and_use_rotated_frame_dimensions(self) -> None:
        rotated = cv2.rotate(self.photo, cv2.ROTATE_90_CLOCKWISE)
        boxes = [
            [480, 110, 585, 135],
            [22, 53, 194, 78],
            [20, 109, 175, 139],
            [482, 59, 577, 83],
        ]
        with patch(
            "ai.ocr.receipt_scanner._predict",
            return_value={
                "doc_preprocessor_res": {"output_img": rotated},
                "dt_polys": boxes,
                "rec_boxes": boxes,
                "rec_scores": [0.97, 0.98, 0.93, 0.94],
                "rec_texts": ["35.000 ₫", "CÀ PHÊ SỮA", "TỔNG CỘNG", "35.000"],
            },
        ):
            result, coordinate_image = scan_receipt_with_image(_png(self.photo))
        if result["status"] != "ok":
            self.fail(f"Expected an OCR result, got {result!r}.")
        self.assertIs(coordinate_image, rotated)
        self.assertEqual(result["ocr_image"], {"width_px": 640, "height_px": 480})
        self.assertEqual(
            [[seg["text"] for seg in row["segments"]] for row in result["rows"]],
            [["CÀ PHÊ SỮA", "35.000"], ["TỔNG CỘNG", "35.000 ₫"]],
        )
        self.assertEqual(
            receipt_text_rows(result),
            [
                {"id": "r1", "text": "CÀ PHÊ SỮA 35.000"},
                {"id": "r2", "text": "TỔNG CỘNG 35.000 ₫"},
            ],
        )

    def test_low_recognition_coverage_requests_retake(self) -> None:
        box = [22, 53, 194, 78]
        with patch(
            "ai.ocr.receipt_scanner._predict",
            return_value={
                "doc_preprocessor_res": {"output_img": self.photo},
                "dt_polys": [box] * 10,
                "rec_boxes": [box],
                "rec_scores": [0.99],
                "rec_texts": ["RECEIPT"],
            },
        ):
            result = scan_receipt(_png(self.photo))
        self.assertEqual(result.get("reason_code"), "unreadable_text")

    def test_empty_prediction_requests_retake(self) -> None:
        with patch(
            "ai.ocr.receipt_scanner._predict",
            return_value={
                "doc_preprocessor_res": {"output_img": self.photo},
                "dt_polys": [],
                "rec_boxes": [],
                "rec_scores": [],
                "rec_texts": [],
            },
        ):
            result = scan_receipt(_png(self.photo))
        self.assertEqual(result.get("reason_code"), "unreadable_text")

    def test_text_cut_by_frame_requests_retake(self) -> None:
        self.photo[109:121, :5] = 15
        box = [0, 105, 85, 135]
        with patch(
            "ai.ocr.receipt_scanner._predict",
            return_value={
                "doc_preprocessor_res": {"output_img": self.photo},
                "dt_polys": [box],
                "rec_boxes": [box],
                "rec_scores": [0.99],
                "rec_texts": ["TOTAL"],
            },
        ):
            result = scan_receipt(_png(self.photo))
        self.assertEqual(result.get("reason_code"), "cropped_receipt")

    def test_clipped_footer_does_not_reject_readable_item_and_total(self) -> None:
        self.photo[-6:, 80:120] = 15
        boxes = [[35, 180, 375, 208], [35, 230, 375, 258], [65, 610, 375, 640]]
        with patch(
            "ai.ocr.receipt_scanner._predict",
            return_value={
                "doc_preprocessor_res": {"output_img": self.photo},
                "dt_polys": boxes,
                "rec_boxes": boxes,
                "rec_scores": [0.96, 0.98, 0.91],
                "rec_texts": ["Phin Sua Da L 45.000", "Tong tien: 45.000", "Customer survey"],
            },
        ):
            result = scan_receipt(_png(self.photo))
        if result["status"] != "ok":
            self.fail(f"Expected a usable crop, got {result!r}.")
        self.assertTrue(result["cropped_rows_ignored"])
        self.assertEqual(
            [row["text"] for row in receipt_text_rows(result)],
            ["Phin Sua Da L 45.000", "Tong tien: 45.000"],
        )

    def test_malformed_ocr_result_is_a_system_error(self) -> None:
        with (
            patch("ai.ocr.receipt_scanner._predict", return_value={}),
            self.assertRaises(OCRRuntimeError),
        ):
            scan_receipt(_png(self.photo))

    def test_rectifies_a_visible_receipt_outline(self) -> None:
        photo = np.full_like(self.photo, 45)
        corners = np.array([[95, 25], [410, 81], [425, 600], [55, 571]], dtype=np.int32)
        cv2.fillConvexPoly(photo, corners, (245, 245, 245))
        straight = rectify_perspective(photo)
        self.assertLess(straight.shape[1], photo.shape[1])
        self.assertGreater(float(np.median(straight)), 230)

    def test_deskew_preserves_frame_contents(self) -> None:
        image = np.full_like(self.photo, 235)
        for y in (120, 180, 240, 300):
            cv2.line(image, (60, y), (420, y + 50), (30, 30, 30), 2)
        straight = deskew(image)
        self.assertGreater(straight.shape[1], image.shape[1])
        self.assertGreater(straight.shape[0], image.shape[0])
        ys, xs = np.where(straight[:, :, 0] < 100)
        self.assertGreater(xs.size, 1200)
        self.assertLess(np.std(ys[ys < ys.min() + 20]), 4)

    def test_reduces_uneven_lighting_without_removing_ink(self) -> None:
        photo = np.full_like(self.photo, 230)
        photo[:, :240] = 145
        cv2.rectangle(photo, (110, 310), (180, 320), (35, 35, 35), -1)
        corrected = enhance_receipt(photo, assess_photo(photo))
        self.assertLess(
            abs(int(corrected[200, 150, 0]) - int(corrected[200, 330, 0])), 20
        )
        self.assertLess(int(corrected[315, 140, 0]), 90)


if __name__ == "__main__":
    unittest.main()
