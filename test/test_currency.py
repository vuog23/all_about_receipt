import json
import unittest
from base64 import b64decode
from io import BytesIO
from unittest.mock import patch
from urllib.error import URLError

from PIL import Image

from ai.ocr.content_filter.jev_client import JevError
from ai.ocr.currency_identification.jev import identify_receipt_currency
from backend.exchange_rates import ExchangeRateError, convert_total_to_vnd


class ReceiptCurrencyTests(unittest.TestCase):
    def test_photo_is_sent_to_jev_as_a_prepared_image_asset(self) -> None:
        image = BytesIO()
        Image.new("RGB", (240, 1700), "white").save(image, format="WEBP")
        answer = {"answers": {"currency": {"type": "choice", "choice": "USD", "probabilities": {"USD": 0.95}}}}
        with patch("ai.ocr.content_filter.jev_client.urlopen", return_value=BytesIO(json.dumps(answer).encode())) as send:
            self.assertEqual(
                identify_receipt_currency(image.getvalue(), api_key="test-only", payable_row="Total $12.50"), "USD"
            )
        request = send.call_args.args[0]
        self.assertEqual(request.get_header("Typesafe-danger-zone-images"), "true")
        payload = json.loads(request.data)
        asset = payload["assets"][payload["state"]["photo"]]
        self.assertEqual(payload["state"]["ocr_payable_row"], "Total $12.50")
        with Image.open(BytesIO(b64decode(asset["data_base64"]))) as photo:
            self.assertEqual(photo.format, "JPEG")
            self.assertEqual(photo.size, (280, 1568))
        self.assertIn("unknown", payload["questions"]["currency"]["criteria"])

    @patch("ai.ocr.currency_identification.jev.call_jev")
    def test_unambiguous_printed_currency_skips_the_photo(self, call) -> None:
        for row, expected in (("Total CAD 12.50", "CAD"), ("Tổng cộng 35.000 ₫", "VND")):
            with self.subTest(row=row):
                self.assertEqual(identify_receipt_currency(b"", api_key="", payable_row=row), expected)
        call.assert_not_called()

    @patch("ai.ocr.currency_identification.jev.call_jev")
    def test_jev_can_abstain_and_cannot_return_an_unlisted_code(self, call) -> None:
        image = BytesIO()
        Image.new("RGB", (320, 500), "white").save(image, format="PNG")
        call.return_value = {"currency": {"type": "choice", "choice": "unknown"}}
        self.assertIsNone(identify_receipt_currency(image.getvalue(), api_key="test-only"))
        call.return_value["currency"] = {
            "type": "choice", "choice": "USD", "probabilities": {"USD": 0.60, "CAD": 0.40},
        }
        self.assertIsNone(identify_receipt_currency(image.getvalue(), api_key="test-only"))
        call.return_value["currency"]["choice"] = "ZZZ"
        with self.assertRaises(JevError):
            identify_receipt_currency(image.getvalue(), api_key="test-only")

    @patch("backend.exchange_rates.urlopen")
    def test_vnd_conversion_rounds_and_keeps_the_provider_rate_date(self, request) -> None:
        request.return_value = BytesIO(b'{"base":"USD","quote":"VND","date":"2026-12-02","rate":25123.5}')
        self.assertEqual(convert_total_to_vnd(12.5, "USD"), (314044, "2026-12-02"))
        request.assert_called_once_with("https://api.frankfurter.dev/v2/rate/usd/vnd", timeout=5)
        self.assertEqual(convert_total_to_vnd(45000, "VND"), (45000, None))
        self.assertEqual(request.call_count, 1)

    @patch("backend.exchange_rates.urlopen")
    def test_rejects_an_invalid_quote_or_unavailable_provider(self, request) -> None:
        request.return_value = BytesIO(b'{"base":"USD","quote":"VND","date":"2026-12-02","rate":-5}')
        with self.assertRaises(ExchangeRateError):
            convert_total_to_vnd(10, "USD")
        request.side_effect = URLError("unavailable")
        with self.assertRaises(ExchangeRateError):
            convert_total_to_vnd(10, "USD")
