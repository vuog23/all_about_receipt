import unittest

from ai.ocr.content_filter.candidates import generate_receipt_candidates
from ai.ocr.receipt_scanner import TextRow


def text_rows(*text: str) -> list[TextRow]:
    return [
        {"id": f"r{number}", "text": line} for number, line in enumerate(text, start=1)
    ]


class ReceiptCandidateTests(unittest.TestCase):
    def test_returns_the_requested_shape_and_allows_overlap(self) -> None:
        rows = text_rows(
            "The Corner Café",
            "Coffee & Bakery",
            "24/09/2018 14:30",
            "Milk £2.50",
            "Bread 3.50",
            "Cream €1,50",
            "Rice 35.000 ₫",
            "Cake $4.99",
            "2x Tea 20000",
        )
        amounts = ["r4", "r5", "r6", "r7", "r8", "r9"]
        self.assertEqual(
            generate_receipt_candidates(rows),
            {
                "merchant_candidates": ["r1", "r2"],
                "item_candidates": amounts,
                "date_candidates": ["r3"],
                "time_candidates": ["r3"],
                "subtotal_candidates": [],
                "tax_candidates": [],
                "total_candidates": amounts,
            },
        )

    def test_keeps_summary_amounts_out_of_items(self) -> None:
        rows = text_rows(
            "HÓA ĐƠN",
            "Cửa hàng Hòa Bình",
            "Ngày 1 tháng 12 năm 2026 8:15 AM",
            "Qty Item Description Price",
            "Cà phê 35000đ",
            "Mì E4.00",
            "2x Items Sold",
            "Tạm tính 39.000",
            "Giảm giá −2.000",
            "Tổng cộng",
            "37.000 ₫",
            "Tiền mặt 50.000",
        )
        self.assertEqual(
            generate_receipt_candidates(rows),
            {
                "merchant_candidates": ["r2"],
                "item_candidates": ["r5", "r6"],
                "date_candidates": ["r3"],
                "time_candidates": ["r3"],
                "subtotal_candidates": ["r8"],
                "tax_candidates": [],
                "total_candidates": ["r10", "r11"],
            },
        )

    def test_numbers_on_dates_and_non_amounts_do_not_create_prices(self) -> None:
        rows = text_rows(
            "2026-12-01T14:30:20",
            "Dec 1, 2026",
            "1.12.2026",
            "Discount 5.00 %",
            "Reference 123456",
            "Malformed OCR price 4.1.30",
            "Time 25:71",
            "22285 24/09/2018 14:30 Admin",
        )
        result = generate_receipt_candidates(rows)
        self.assertEqual(result["date_candidates"], ["r1", "r2", "r3", "r8"])
        self.assertEqual(result["time_candidates"], ["r1", "r8"])
        self.assertEqual(result["item_candidates"], [])
        self.assertEqual(result["total_candidates"], [])
        self.assertNotIn("r6", result["merchant_candidates"])

    def test_empty_input_returns_all_seven_lists(self) -> None:
        self.assertEqual(
            generate_receipt_candidates([]),
            {
                "merchant_candidates": [],
                "item_candidates": [],
                "date_candidates": [],
                "time_candidates": [],
                "subtotal_candidates": [],
                "tax_candidates": [],
                "total_candidates": [],
            },
        )

    def test_uses_existing_ids_in_reading_order(self) -> None:
        rows: list[TextRow] = [
            {"id": "r9", "text": "Coffee 3.50"},
            {"id": "r2", "text": "Cake 5.00"},
        ]
        self.assertEqual(
            generate_receipt_candidates(rows)["item_candidates"], ["r9", "r2"]
        )

    def test_payable_amount_takes_priority_in_either_reading_order(self) -> None:
        rows = text_rows(
            "120 Total",
            "CHF 1’234.50 Coffee Beans",
            "www.example.com",
            "Receipt No. 39044",
            "Mì 35000",
            "2026.12.01",
            "14h30",
            "Studio 54",
            "Company Name: Hòa Bình",
            "3.45 PM",
            "Phở 35 000",
        )
        expected = {
            "merchant_candidates": ["r8", "r9"],
            "item_candidates": ["r2", "r5", "r11"],
            "date_candidates": ["r6"],
            "time_candidates": ["r7", "r10"],
            "subtotal_candidates": [],
            "tax_candidates": [],
            "total_candidates": ["r1"],
        }
        self.assertEqual(generate_receipt_candidates(rows), expected)
        self.assertEqual(
            generate_receipt_candidates(list(reversed(rows))),
            {key: list(reversed(ids)) for key, ids in expected.items()},
        )

    def test_split_labels_and_values_work_in_either_direction(self) -> None:
        rows = text_rows(
            "Total",
            "75",
            "Date:",
            "1/12/26",
            "Time:",
            "14 : 30",
            "35000",
            "Cà phê sữa",
        )
        expected = {
            "merchant_candidates": ["r8"],
            "item_candidates": ["r7", "r8"],
            "date_candidates": ["r3", "r4"],
            "time_candidates": ["r5", "r6"],
            "subtotal_candidates": [],
            "tax_candidates": [],
            "total_candidates": ["r1", "r2"],
        }
        self.assertEqual(generate_receipt_candidates(rows), expected)
        self.assertEqual(
            generate_receipt_candidates(list(reversed(rows))),
            {key: list(reversed(ids)) for key, ids in expected.items()},
        )

    def test_till_receipt_separates_items_and_payable_amount_from_metadata(self) -> None:
        rows = text_rows(
            "Station Café", "11501451", "18 Operator", "Chk 4110 31Jan'19 07:39",
            "Take Away", "1 Waffle 1.45", "1 Latte 3.45", "Credit/Debit 4.90",
            "0.82 VAT TTL 4.90", "Net TTL 4.08", "Subtotal 4.90", "Payment 4.90",
            "Thank you", "Customer Service Partner", "Win £50",
        )
        self.assertEqual(
            generate_receipt_candidates(rows),
            {
                "merchant_candidates": ["r1"],
                "item_candidates": ["r6", "r7"],
                "date_candidates": ["r4"],
                "time_candidates": ["r4"],
                "subtotal_candidates": ["r10", "r11"],
                "tax_candidates": ["r9"],
                "total_candidates": ["r9"],
            },
        )

    def test_summary_rows_are_excluded_even_without_a_payable_label(self) -> None:
        rows = text_rows(
            "Tea 4.00", "Total Tax 0.50", "Subtotal 4.00", "Cash 10.00", "Change 5.50",
            "Tổng giảm giá 1.000", "Total Items 3",
        )
        self.assertEqual(generate_receipt_candidates(rows)["total_candidates"], ["r1"])

    def test_separates_split_subtotal_and_vat_from_the_payable_amount(self) -> None:
        rows = text_rows(
            "Cộng tiền hàng", "40.000 ₫", "Thuế GTGT (10%)", "4.000 ₫",
            "Tổng thanh toán", "44.000 ₫", "VAT registration 123456789",
            "VAT rate 10%", "VAT 10%",
        )
        expected = {
            "subtotal_candidates": ["r1", "r2"], "tax_candidates": ["r3", "r4"],
            "total_candidates": ["r5", "r6"], "item_candidates": [],
        }
        for key, ids in expected.items():
            self.assertEqual(generate_receipt_candidates(rows)[key], ids)
            self.assertEqual(generate_receipt_candidates(list(reversed(rows)))[key], ids[::-1])

    def test_accepts_french_vat_label_and_excludes_registration(self) -> None:
        rows = text_rows("Total excl. VAT 10.00", "TVA 2.00", "TVA Registration 123456", "Total €12.00")
        candidates = generate_receipt_candidates(rows)
        self.assertEqual(candidates["subtotal_candidates"], ["r1"])
        self.assertEqual(candidates["tax_candidates"], ["r2"])
        self.assertEqual(candidates["total_candidates"], ["r4"])


if __name__ == "__main__":
    unittest.main()
