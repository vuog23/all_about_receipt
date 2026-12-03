import unittest

from ai.ocr.content_filter.candidates import generate_receipt_candidates
from ai.ocr.content_filter.extraction import ReceiptDecisions
from ai.ocr.content_filter.normalization import normalize_receipt
from ai.ocr.receipt_scanner import TextRow


def receipt(*lines: str) -> list[TextRow]:
    return [{"id": f"r{i}", "text": line} for i, line in enumerate(lines, start=1)]


class ReceiptNormalizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.decisions: ReceiptDecisions = {
            "merchant": "r1",
            "date": "r2",
            "time": "r2",
            "items": ["r3", "r4"],
            "total_amount": "r6",
        }

    def test_compact_till_date_and_combined_vat_total(self) -> None:
        rows = receipt(
            "Station Cafe", "Chk 4110 31Jan’19 07:39", "Waffle 1.45", "Latte 3.45",
            "Subtotal 4.90", "0.82 VAT TTL 4.90",
        )
        transaction, validation = normalize_receipt(
            rows, {**self.decisions, "tax_amount": "r6"}, currency_from_image="GBP"
        )
        self.assertEqual(transaction["transaction_date"], "2019-01-31")
        self.assertEqual(transaction["transaction_time"], "07:39")
        self.assertEqual(transaction["total_amount"], 4.90)
        self.assertEqual(transaction["tax_amount"], 0.82)
        self.assertEqual(validation["tax_amount"], 0)
        self.assertEqual(validation["status"], "balanced")

    def test_coupon_and_vietqr_tender_leave_one_item_and_reconcile_total(self) -> None:
        rows = receipt(
            "Cafe", "Phin Sua Da L 45.000", "-Ecode Coupon gian -29.000",
            "Tong tien: 16.000", "VietQRPay 16.000",
        )
        candidates = generate_receipt_candidates(rows)
        self.assertEqual(candidates["item_candidates"], ["r2"])
        self.assertEqual(candidates["total_candidates"], ["r4"])
        transaction, validation = normalize_receipt(rows, {
            "merchant": "r1", "items": ["r2"], "total_amount": "r4", "date": None, "time": None,
        }, currency_from_image="VND")
        self.assertEqual(transaction["items"], [{"name": "Phin Sua Da L", "price": 45000}])
        self.assertEqual(transaction["total_amount"], 16000)
        self.assertEqual(validation["discount_amount"], 29000)
        self.assertEqual(validation["status"], "balanced")

    def test_keeps_the_requested_printed_amounts_and_reports_the_difference(self) -> None:
        rows = receipt(
            "Christian Dior Boutique", "2026-03-18 22:52",
            "Lady Dior Mini Bag 4,900.00", "Dior Tribales Earrings 620.00",
            "Subtotal 5,520.00", "Sales tax 489.00", "Total USD 6,009.90",
        )
        transaction, validation = normalize_receipt(rows, {
            **self.decisions, "subtotal_amount": "r5", "tax_amount": "r6", "total_amount": "r7",
        }, currency_from_image="USD")
        self.assertEqual(transaction, {
            "merchant_name": "Christian Dior Boutique",
            "transaction_date": "2026-03-18",
            "transaction_time": "22:52",
            "items": [{"name": "Lady Dior Mini Bag", "price": 4900},
                      {"name": "Dior Tribales Earrings", "price": 620}],
            "subtotal_amount": 5520,
            "tax_amount": 489,
            "total_amount": 6009.9,
            "currency": "USD",
        })
        self.assertEqual(validation["status"], "mismatch")
        self.assertEqual(validation["difference"], 0.9)

    def test_split_vat_is_reported_and_subtotal_anchors_reconciliation(self) -> None:
        rows = receipt(
            "Tiệm cà phê", "Tạm tính", "40.000 ₫", "Thuế GTGT (10%)", "4.000 ₫",
            "Tổng thanh toán", "44.000 ₫", "VAT registration 123456789",
        )
        transaction, validation = normalize_receipt(rows, {
            "merchant": "r1", "date": None, "time": None, "items": [],
            "subtotal_amount": "r3", "tax_amount": "r5", "total_amount": "r7",
        }, currency_from_image="VND")
        self.assertEqual(transaction["subtotal_amount"], 40000)
        self.assertEqual(transaction["tax_amount"], 4000)
        self.assertEqual(validation["status"], "balanced")
        self.assertIsNone(validation["items_sum"])

    def test_vat_rate_metadata_only_matches_tax_of_the_same_scope(self) -> None:
        for monetary_tax, status in (
            ("VAT 1.00", "balanced"),
            ("VAT 10.0% 1.00", "balanced"),
            ("VAT 5% 1.00", "insufficient_data"),
        ):
            with self.subTest(monetary_tax=monetary_tax):
                rows = receipt(
                    "Shop", "2026-12-01 14:30", "Bread 6.00", "Coffee 4.00",
                    "VAT 10%", "Total 11.00", monetary_tax,
                )
                transaction, validation = normalize_receipt(rows, {**self.decisions, "tax_amount": "r7"})
                self.assertEqual(transaction["tax_amount"], 1)
                self.assertEqual(validation["status"], status)

    def test_flags_inconsistent_subtotal_even_when_total_balances_against_items(self) -> None:
        rows = receipt(
            "Shop", "2026-12-01 14:30", "Bread 6.00", "Coffee 4.00",
            "Subtotal 15.00", "Total 11.00", "Sales tax 1.00",
        )
        _, validation = normalize_receipt(rows, {
            **self.decisions, "subtotal_amount": "r5", "tax_amount": "r7",
        })
        self.assertEqual(validation["difference"], 0)
        self.assertEqual(validation["status"], "mismatch")

    def test_does_not_guess_among_conflicting_subtotals_or_separate_tax_components(self) -> None:
        rows = receipt(
            "Shop", "2026-12-01 14:30", "Bread 6.00", "Coffee 4.00",
            "Subtotal 10.00", "Total 11.00", "Net Total 9.00",
            "State Tax 0.75", "Local Tax 0.25",
        )
        transaction, validation = normalize_receipt(rows, self.decisions)
        self.assertIsNone(transaction["subtotal_amount"])
        self.assertIsNone(transaction["tax_amount"])
        self.assertEqual(validation["tax_amount"], 1)

    def test_image_currency_selects_the_matching_amount_on_a_dual_currency_total(self) -> None:
        rows = receipt(
            "Example shop", "02/12/2026 07:35", "Tea EUR 4.00", "Cake EUR 5.00",
            "Thank you", "Total EUR 9.00 / USD 10.00",
        )
        transaction, validation = normalize_receipt(
            rows, self.decisions, currency_from_image="EUR"
        )
        self.assertEqual(transaction["currency"], "EUR")
        self.assertEqual(transaction["total_amount"], 9)
        self.assertEqual(validation["status"], "balanced")
        unknown, validation = normalize_receipt(rows, self.decisions)
        self.assertIsNone(unknown["total_amount"])
        self.assertEqual(validation["status"], "insufficient_data")

    def test_uses_unambiguous_adjacent_price_for_a_split_item(self) -> None:
        rows = receipt(
            "Café", "02/12/2026 07:35", "Tea 4.00", "Cake", "5.00", "Total 9.00",
        )
        transaction, validation = normalize_receipt(
            rows, self.decisions, currency_from_image="GBP",
        )
        self.assertEqual(transaction["items"][1], {"name": "Cake", "price": 5})
        self.assertEqual(validation["status"], "balanced")

        ambiguous = receipt(
            "Café", "02/12/2026 07:35", "4.00", "Cake", "5.00", "Total 9.00",
        )
        transaction, validation = normalize_receipt(
            ambiguous, {**self.decisions, "items": ["r4"]}, currency_from_image="GBP",
        )
        self.assertIsNone(transaction["items"][0]["price"])
        self.assertEqual(validation["status"], "insufficient_data")

    def test_image_currency_keeps_three_decimal_places_for_the_payable_amount(self) -> None:
        rows = receipt(
            "Example shop", "02/12/2026 07:35", "Tea KWD 4.005", "Cake KWD 5.250",
            "Thank you", "Total KWD 9.255",
        )
        transaction, validation = normalize_receipt(
            rows, self.decisions, currency_from_image="KWD"
        )
        self.assertEqual(transaction["total_amount"], 9.255)
        self.assertEqual(validation["status"], "balanced")

    def test_vietnamese_receipt_uses_unselected_discount_row(self) -> None:
        rows = receipt(
            "Highlands Coffee",
            "01/12/2026 07:35",
            "Phin sữa đá 39.000",
            "Bánh mì 29 000",
            "Giảm giá −10.000",
            "Tổng cộng 58.000",
        )
        transaction, validation = normalize_receipt(rows, self.decisions)
        self.assertEqual(
            transaction,
            {
                "merchant_name": "Highlands Coffee",
                "transaction_date": "2026-12-01",
                "transaction_time": "07:35",
                "items": [
                    {"name": "Phin sữa đá", "price": 39000},
                    {"name": "Bánh mì", "price": 29000},
                ],
                "subtotal_amount": None,
                "tax_amount": None,
                "total_amount": 58000,
                "currency": "VND",
            },
        )
        self.assertEqual(
            validation,
            {
                "status": "balanced",
                "items_sum": 68000,
                "discount_amount": 10000,
                "tax_amount": 0,
                "calculated_total": 58000,
                "difference": 0,
            },
        )

    def test_separate_tax_uses_exact_cents_and_excludes_promotional_currency(
        self,
    ) -> None:
        rows = receipt(
            "332 North Garden SHAKE SHACK",
            "Host: Amber 07/14/2017 12:56 PM",
            "Fries 0.10",
            "Burger 0.20",
            "Tax 0.03",
            "To Stay Total 0.33",
            "Win $50",
        )
        transaction, validation = normalize_receipt(rows, self.decisions)
        self.assertEqual(transaction["merchant_name"], "SHAKE SHACK")
        self.assertEqual(transaction["transaction_date"], "2017-07-14")
        self.assertEqual(transaction["transaction_time"], "12:56")
        self.assertIsNone(transaction["currency"])
        self.assertEqual(validation["status"], "balanced")
        self.assertEqual(validation["calculated_total"], 0.33)

    def test_discount_summary_and_included_tax_are_not_counted_twice(self) -> None:
        rows = receipt(
            "Merchant: Shop",
            "01/02/2026 3.45 PM",
            "2x Coffee £2.00 £4.00",
            "£2.00 Cake",
            "Line discount -£1.00",
            "Total £4.50",
            "Order discount -£0.50",
            "Discount Total -£1.50",
            "VAT included £0.90",
        )
        transaction, validation = normalize_receipt(rows, self.decisions)
        self.assertIsNone(transaction["transaction_date"])
        self.assertEqual(transaction["transaction_time"], "15:45")
        self.assertEqual(transaction["currency"], "GBP")
        self.assertEqual(
            transaction["items"],
            [{"name": "Coffee", "price": 4}, {"name": "Cake", "price": 2}],
        )
        self.assertEqual(validation["status"], "balanced")
        self.assertEqual(validation["discount_amount"], 1.5)
        self.assertEqual(validation["tax_amount"], 0)

    def test_reports_mismatch_without_replacing_printed_total(self) -> None:
        rows = receipt(
            "Shop",
            "2026-12-01 14h30",
            "Bread 3.00",
            "Coffee 1.00",
            "Subtotal 4.00",
            "Total 5.00",
        )
        transaction, validation = normalize_receipt(rows, self.decisions)
        self.assertEqual(transaction["total_amount"], 5)
        self.assertEqual(validation["status"], "mismatch")
        self.assertEqual(validation["calculated_total"], 4)
        self.assertEqual(validation["difference"], 1)

    def test_negative_tax_keeps_its_sign(self) -> None:
        rows = receipt(
            "Shop",
            "2026-12-01 14:30",
            "Bread -3.00",
            "Coffee -1.00",
            "Tax -0.30",
            "Total -4.30",
        )
        _, validation = normalize_receipt(rows, self.decisions)
        self.assertEqual(validation["status"], "balanced")
        self.assertEqual(validation["tax_amount"], -0.3)

    def test_missing_adjustment_and_conflicting_currencies_are_insufficient(
        self,
    ) -> None:
        rows = receipt(
            "Shop",
            "1 Dec 2026 12:00 AM",
            "Coffee EUR 1,25",
            "Cake £2.00",
            "Discount 10%",
            "TOTAL EUR 3.25",
        )
        transaction, validation = normalize_receipt(rows, self.decisions)
        self.assertIsNone(transaction["currency"])
        self.assertEqual(transaction["transaction_date"], "2026-12-01")
        self.assertEqual(transaction["transaction_time"], "00:00")
        self.assertIsNone(validation["discount_amount"])
        self.assertEqual(validation["status"], "insufficient_data")

    def test_missing_item_amount_does_not_become_zero(self) -> None:
        rows = receipt(
            "Shop", "not a date", "Coffee $2.00", "Milk", "Cash $10", "Total $2.00"
        )
        transaction, validation = normalize_receipt(rows, self.decisions)
        self.assertIsNone(transaction["currency"])
        self.assertIsNone(transaction["items"][1]["price"])
        self.assertEqual(validation["status"], "insufficient_data")
