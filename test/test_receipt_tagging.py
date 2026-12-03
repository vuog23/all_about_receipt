import unittest
from typing import cast
from unittest.mock import patch

from ai.ocr.content_filter.jev_client import JevError
from ai.ocr.content_filter.normalization import NormalizedTransaction
from ai.ocr.tag_assignment.spending_tags import assign_receipt_tag


class ReceiptTaggingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.transaction: NormalizedTransaction = {
            "merchant_name": "Highlands Coffee",
            "transaction_date": "2026-12-01",
            "transaction_time": "07:35",
            "items": [{"name": "Phin sữa đá", "price": 39000}],
            "subtotal_amount": None,
            "tax_amount": None,
            "total_amount": 39000,
            "currency": "VND",
        }

    def test_sends_one_choice_with_normalized_transaction_and_supplied_tags(
        self,
    ) -> None:
        response = {"receipt_tag": {
            "type": "choice", "choice": "Food & Drinks", "probabilities": {"Food & Drinks": 0.91},
        }}
        with patch("ai.ocr.tag_assignment.spending_tags.call_jev", return_value=response) as call:
            self.assertEqual(
                assign_receipt_tag(self.transaction, api_key="fixture-only"), "Food & Drinks"
            )
        call.assert_called_once()
        payload, key = call.call_args.args
        self.assertEqual(key, "fixture-only")
        self.assertEqual(payload["state"], {
            "merchant_name": "Highlands Coffee", "purchased_items": ["Phin sữa đá"],
        })
        self.assertEqual(list(payload["questions"]), ["receipt_tag"])
        question = payload["questions"]["receipt_tag"]
        self.assertEqual(question["type"], "choice")
        self.assertEqual(
            list(question["criteria"]),
            [
                "Food & Drinks", "Groceries", "Transportation", "Housing", "Utilities",
                "Shopping", "Healthcare", "Education", "Entertainment", "Travel",
                "Personal Care", "Fitness & Sports", "Family & Children", "Pets",
                "Gifts & Donations", "Insurance", "Financial Obligations", "Subscriptions",
                "Work & Business", "Taxes & Fees", "Other",
            ],
        )

    def test_rejects_unknown_tag_or_multiple_tags(self) -> None:
        for choice in ("Coffee", "Uncategorized", "misc", ["Food & Drinks", "Groceries"]):
            with (
                self.subTest(choice=choice),
                patch(
                    "ai.ocr.tag_assignment.spending_tags.call_jev",
                    return_value={
                        "receipt_tag": {"type": "choice", "choice": choice},
                    },
                ),
                self.assertRaisesRegex(JevError, "unknown candidate"),
            ):
                assign_receipt_tag(self.transaction, api_key="fixture-only")

    def test_requires_a_credential_and_a_choice_answer(self) -> None:
        with patch("ai.ocr.tag_assignment.spending_tags.call_jev", return_value={}) as call:
            with self.assertRaisesRegex(JevError, "TYPESAFE_API_KEY"):
                assign_receipt_tag(self.transaction, api_key="")
            call.assert_not_called()
            with self.assertRaisesRegex(JevError, "Missing or invalid"):
                assign_receipt_tag(self.transaction, api_key="fixture-only")

    def test_does_not_send_extra_receipt_or_item_data(self) -> None:
        annotated_transaction = cast(
            NormalizedTransaction,
            {
                **self.transaction,
                "raw_ocr": "unrelated receipt text",
                "items": [{**self.transaction["items"][0], "row_id": "r3"}],
            },
        )
        with patch(
            "ai.ocr.tag_assignment.spending_tags.call_jev",
            return_value={
                "receipt_tag": {"type": "choice", "choice": "Other"},
            },
        ) as call:
            self.assertEqual(
                assign_receipt_tag(annotated_transaction, api_key="fixture-only"), "Other"
            )
        self.assertEqual(call.call_args.args[0]["state"], {
            "merchant_name": "Highlands Coffee", "purchased_items": ["Phin sữa đá"],
        })

    def test_uses_other_for_a_close_choice_or_no_evidence(self) -> None:
        response = {"receipt_tag": {
            "type": "choice", "choice": "Groceries",
            "probabilities": {"Groceries": 0.52, "Food & Drinks": 0.48},
        }}
        with patch("ai.ocr.tag_assignment.spending_tags.call_jev", return_value=response) as call:
            self.assertEqual(assign_receipt_tag(self.transaction, api_key="fixture-only"), "Other")
            self.assertEqual(assign_receipt_tag(
                {**self.transaction, "merchant_name": None, "items": []}, api_key="",
            ), "Other")
        call.assert_called_once()
