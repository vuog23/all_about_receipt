import json
import tempfile
import unittest
from email.message import Message
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from ai.ocr.content_filter.candidates import ReceiptCandidates
from ai.ocr.content_filter.extraction import (
    extract_receipt_ids,
    selected_receipt_rows,
)
from ai.ocr.content_filter.jev_client import JevError, load_jev_key
from ai.ocr.receipt_scanner import TextRow


class ReceiptJevTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows: list[TextRow] = [
            {"id": "r1", "text": "SHAKE SHACK"},
            {"id": "r2", "text": "07/14/2017 12:56 PM"},
            {"id": "r3", "text": "ShackBurger 5.39"},
            {"id": "r4", "text": "French fries 2.99"},
            {"id": "r5", "text": "To Stay Total 15.20"},
            {"id": "r6", "text": "Take the survey for a chance to win $50"},
            {"id": "r7", "text": "Unrelated receipt text"},
        ]
        self.candidates: ReceiptCandidates = {
            "merchant_candidates": ["r1"],
            "date_candidates": ["r2"],
            "time_candidates": ["r2"],
            "subtotal_candidates": [],
            "tax_candidates": [],
            "item_candidates": ["r6", "r4", "r3", "r5", "r3"],
            "total_candidates": ["r5", "r6"],
        }
        self.answers: dict[str, dict[str, object]] = {
            "merchant": {"type": "choice", "choice": "r1", "probabilities": {"r1": 0.98}},
            "date": {"type": "choice", "choice": "r2", "probabilities": {"r2": 0.97}},
            "time": {"type": "choice", "choice": "r2", "probabilities": {"r2": 0.96}},
            "total_amount": {"type": "choice", "choice": "r5", "probabilities": {"r5": 0.95}},
            "item_r3": {"type": "noul", "noul": 0.99},
            "item_r4": {"type": "noul", "noul": 0.70},
            "item_r5": {"type": "noul", "noul": 0.02},
            "item_r6": {"type": "noul", "noul": 0.60},
        }

    def test_builds_type_safe_request_and_filters_downstream_context(self) -> None:
        response = MagicMock()
        response.__enter__.return_value = BytesIO(
            json.dumps({"answers": self.answers}).encode()
        )
        with patch("ai.ocr.content_filter.jev_client.urlopen", return_value=response) as send:
            decisions = extract_receipt_ids(
                self.rows, self.candidates, api_key="test-only"
            )
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.typesafe.ai/v1/systemone")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-only")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "jev-latest")
        self.assertEqual(payload["state"], self.rows[:6])
        self.assertEqual(payload["questions"]["merchant"]["type"], "choice")
        self.assertEqual(payload["questions"]["merchant"]["criteria"]["r1"], "SHAKE SHACK")
        self.assertEqual(
            set(payload["questions"]["total_amount"]["criteria"]),
            {"r5", "r6", "no_matching_row"},
        )
        self.assertEqual(payload["questions"]["item_r3"]["type"], "noul")
        self.assertEqual(len(payload["questions"]), 8)
        self.assertEqual(
            decisions,
            {
                "merchant": "r1",
                "date": "r2",
                "time": "r2",
                "subtotal_amount": None,
                "tax_amount": None,
                "total_amount": "r5",
                "items": ["r3", "r4"],
            },
        )
        self.assertEqual(selected_receipt_rows(self.rows, decisions), self.rows[:5])

    def test_label_only_rows_are_context_and_a_weak_choice_is_omitted(self) -> None:
        self.rows.insert(4, {"id": "r8", "text": "Amount due:"})
        self.candidates["total_candidates"].append("r8")
        self.answers["total_amount"]["probabilities"] = {
            "r5": 0.51, "r6": 0.48, "no_matching_row": 0.01,
        }
        with patch("ai.ocr.content_filter.extraction.call_jev", return_value=self.answers) as call:
            decisions = extract_receipt_ids(self.rows, self.candidates, api_key="test-only")
        payload = call.call_args.args[0]
        self.assertIn(self.rows[4], payload["state"])
        self.assertNotIn("r8", payload["questions"]["total_amount"]["criteria"])
        self.assertIsNone(decisions["total_amount"])
        self.assertEqual(decisions["merchant"], "r1")

    def test_abstention_and_empty_field_return_null(self) -> None:
        self.candidates["date_candidates"] = []
        self.answers["time"]["choice"] = "no_matching_row"
        with patch("ai.ocr.content_filter.extraction.call_jev", return_value=self.answers) as call:
            decisions = extract_receipt_ids(
                self.rows, self.candidates, api_key="test-only"
            )
        self.assertIsNone(decisions["date"])
        self.assertIsNone(decisions["time"])
        self.assertNotIn("date", call.call_args.args[0]["questions"])

    def test_subtotal_and_vat_are_choices_and_rate_only_context_is_not(self) -> None:
        self.rows += [
            {"id": "r8", "text": "Tạm tính 5.00"},
            {"id": "r9", "text": "VAT (10%)"},
            {"id": "r10", "text": "0.50"},
        ]
        self.candidates["subtotal_candidates"] = ["r8"]
        self.candidates["tax_candidates"] = ["r9", "r10"]
        self.answers["subtotal_amount"] = {
            "type": "choice", "choice": "r8", "probabilities": {"r8": 0.95},
        }
        self.answers["tax_amount"] = {
            "type": "choice", "choice": "r10", "probabilities": {"r10": 0.95},
        }
        with patch("ai.ocr.content_filter.extraction.call_jev", return_value=self.answers) as call:
            decisions = extract_receipt_ids(self.rows, self.candidates, api_key="test-only")
        payload = call.call_args.args[0]
        self.assertNotIn("r9", payload["questions"]["tax_amount"]["criteria"])
        self.assertIn(self.rows[-2], payload["state"])
        self.assertEqual(decisions["subtotal_amount"], "r8")
        self.assertEqual(decisions["tax_amount"], "r10")
        self.assertEqual(selected_receipt_rows(self.rows, decisions)[-2:], [self.rows[-3], self.rows[-1]])

    def test_rejects_choices_from_other_fields_and_invalid_noul_scores(self) -> None:
        self.answers["total_amount"]["choice"] = "r3"
        with patch("ai.ocr.content_filter.extraction.call_jev", return_value=self.answers):
            with self.assertRaisesRegex(JevError, "unknown candidate"):
                extract_receipt_ids(self.rows, self.candidates, api_key="test-only")
            self.answers["total_amount"]["choice"] = "r5"
            self.answers["item_r3"]["noul"] = False
            with self.assertRaisesRegex(JevError, "Invalid Jev Noul"):
                extract_receipt_ids(self.rows, self.candidates, api_key="test-only")

    def test_no_candidates_returns_empty_decisions_without_request(self) -> None:
        candidates: ReceiptCandidates = {
            "merchant_candidates": [],
            "date_candidates": [],
            "time_candidates": [],
            "subtotal_candidates": [],
            "tax_candidates": [],
            "item_candidates": [],
            "total_candidates": [],
        }
        with patch("ai.ocr.content_filter.extraction.call_jev") as call:
            decisions = extract_receipt_ids(self.rows, candidates, api_key="")
        call.assert_not_called()
        self.assertEqual(selected_receipt_rows(self.rows, decisions), [])

    def test_missing_key_and_api_failure_are_distinct_from_abstention(self) -> None:
        with self.assertRaisesRegex(JevError, "TYPESAFE_API_KEY"):
            extract_receipt_ids(self.rows, self.candidates, api_key="")
        response = HTTPError(
            "https://api.typesafe.ai/v1/systemone", 401, "Unauthorized", Message(), None
        )
        with (
            patch("ai.ocr.content_filter.jev_client.urlopen", side_effect=response),
            self.assertRaisesRegex(JevError, "HTTP 401"),
        ):
            extract_receipt_ids(self.rows, self.candidates, api_key="test-only")

    def test_reads_only_the_typesafe_setting_from_the_dotenv_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text(
                '\ufeffOTHER_KEY=unrelated\nexport TYPESAFE_API_KEY="fixture-only" # comment\n',
                encoding="utf-8",
            )
            with patch.dict("os.environ", {"TYPESAFE_API_KEY": ""}):
                self.assertEqual(load_jev_key(path), "fixture-only")
                self.assertIsNone(load_jev_key(path.with_name("missing.env")))
            with patch.dict("os.environ", {"TYPESAFE_API_KEY": "environment-value"}):
                self.assertEqual(load_jev_key(path), "environment-value")


if __name__ == "__main__":
    unittest.main()
