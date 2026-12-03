import unittest
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import UUID

import psycopg

from ai.ocr.content_filter.jev_client import JevError
from ai.ocr.receipt_scanner import OCRRuntimeError
from backend.exchange_rates import ExchangeRateError
from backend.receipts import ReceiptScan
from test.workspace_fixture import USER, workspace_client


def ocr_rows(*lines: str):
    return [{"segments": [{"text": text}]} for text in lines]


class ReceiptApiTests(unittest.TestCase):
    def setUp(self):
        self.client = workspace_client()
        self.enterContext(patch("backend.account_db.session_user", return_value=USER))
        self.enterContext(patch("backend.db.save_receipt", side_effect=psycopg.OperationalError))
        self.scan = {
            "status": "ok",
            "schema_version": 1,
            "ocr_model": "test",
            "ocr_image": {"width_px": 400, "height_px": 600},
            "rows": [{"segments": [{"text": "Cà phê"}, {"text": "45.000 ₫"}]}],
        }
        self.transaction = {
            "merchant_name": "Tiệm cà phê",
            "transaction_date": None,
            "transaction_time": None,
            "items": [],
            "subtotal_amount": 40000,
            "tax_amount": 5000,
            "total_amount": 45000,
            "currency": "VND",
            "total_amount_vnd": None,
            "vnd_rate_date": None,
            "notes": None,
        }
        self.validation = {
            "status": "insufficient_data",
            "items_sum": None,
            "discount_amount": 0,
            "tax_amount": 0,
            "calculated_total": None,
            "difference": None,
        }
        self.headers = {"Content-Type": "image/jpeg"}

    def test_scanner_has_both_image_sources_for_signed_in_accounts(self):
        response = self.client.get("/scan")
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="camera-input"', response.text)
        self.assertIn('id="file-input"', response.text)
        self.assertNotIn("set-cookie", response.headers)
        self.assertIn("object-src 'none'", response.headers["content-security-policy"])

    @patch("backend.db.connect")
    def test_delete_receipt_matches_both_record_and_browser_owner(self, connect):
        client = workspace_client(database_url="test", jev_key="")
        receipt_id = UUID(int=73)
        endpoint = f"/api/v1/receipts/{receipt_id}"
        connection = connect.return_value.__enter__.return_value
        connection.execute.return_value.rowcount = 1
        guest = workspace_client(signed_in=False)
        self.assertEqual(guest.delete(endpoint).status_code, 401)
        connect.assert_not_called()
        self.assertEqual(client.delete(endpoint).status_code, 204)
        sql, (owner, record_id) = connection.execute.call_args.args
        self.assertIn("WHERE owner_key = %s AND id = %s", sql)
        self.assertEqual(len(owner), 32)
        self.assertEqual(record_id, receipt_id)
        connection.execute.return_value.rowcount = 0
        self.assertEqual(client.delete(endpoint).status_code, 404)

    @patch("backend.receipts.scan_receipt")
    def test_ocr_still_returns_text_when_jev_is_unconfigured(self, scan_receipt):
        scan_receipt.return_value = self.scan
        response = self.client.post("/api/v1/receipts", content=b"image", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        result = response.json()["data"]
        self.assertEqual(result["rows"], [{"id": "r1", "text": "Cà phê 45.000 ₫"}])
        self.assertIsNone(result["transaction"])
        self.assertIsNone(result["id"])
        self.assertIn("extraction_unavailable", result["warnings"])

    @patch("backend.receipts.assign_receipt_tag", return_value="Food & Drinks")
    @patch("backend.receipts.identify_receipt_currency", return_value="VND")
    @patch("backend.receipts.extract_receipt_ids")
    @patch("backend.receipts.scan_receipt")
    def test_crop_uses_visible_lines_and_never_substitutes_item_price_for_total(
        self, scan_receipt, extract, identify, tag,
    ):
        scan_receipt.return_value = {
            **self.scan, "cropped_rows_ignored": True, "rows": ocr_rows("Coffee 45.000"),
        }
        extract.return_value = {
            "merchant": None, "items": ["r1"], "date": None, "time": None, "total_amount": None,
        }
        client = workspace_client(database_url="fixture", jev_key="test")
        response = client.post("/api/v1/receipts?mode=preview", content=b"image", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        data = response.json()["data"]
        self.assertIn("cropped_rows_ignored", data["warnings"])
        self.assertEqual(extract.call_args.args[1]["total_candidates"], [])
        self.assertIsNone(data["transaction"]["total_amount_vnd"])

    @patch("backend.receipts.identify_receipt_currency")
    @patch("backend.receipts.assign_receipt_tag")
    @patch("backend.receipts.extract_receipt_ids")
    @patch("backend.receipts.scan_receipt")
    def test_jev_failure_or_abstention_preserves_ocr_and_skips_enrichment(
        self, scan_receipt, extract, tag, identify,
    ):
        scan_receipt.return_value = self.scan
        grouped = [{"id": "r1", "text": "Cà phê 45.000 ₫"}]
        extract.side_effect = [
            JevError("unavailable"),
            {"merchant": None, "items": [], "date": None, "time": None, "total_amount": None},
        ]
        client = workspace_client(database_url="fixture", jev_key="test")
        for _ in range(2):
            result = client.post("/api/v1/receipts", content=b"image", headers=self.headers).json()["data"]
            self.assertIsNone(result["transaction"])
            self.assertEqual(result["rows"], grouped)
            self.assertEqual(result["warnings"], ["extraction_unavailable"])
        tag.assert_not_called()
        identify.assert_not_called()

    @patch("backend.receipts.scan_receipt")
    def test_reports_retake_and_rejects_invalid_uploads(self, scan_receipt):
        response = self.client.post("/api/v1/receipts", content=b"image")
        self.assertEqual(response.status_code, 415)
        response = self.client.post("/api/v1/receipts", content=b"", headers=self.headers)
        self.assertEqual(response.status_code, 422)
        response = self.client.post(
            "/api/v1/receipts", content=b"image",
            headers={**self.headers, "Content-Length": str(21 * 1024 * 1024)},
        )
        self.assertEqual(response.status_code, 413)
        scan_receipt.assert_not_called()
        scan_receipt.return_value = {
            "status": "retake_required",
            "schema_version": 1,
            "reason_code": "severe_glare",
            "message": "Retake the photo.",
        }
        response = self.client.post("/api/v1/receipts", content=b"image", headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "severe_glare")

    @patch("backend.db.list_receipts")
    @patch("backend.db.save_receipt")
    @patch("backend.receipt_routes.analyze_receipt")
    def test_saves_normalized_receipt_with_ocr_rows_and_lists_history_for_the_same_browser(
        self, analyze, save, list_receipts,
    ):
        client = workspace_client(database_url="postgresql://example", jev_key="test")
        receipt_id = UUID(int=1)
        rows = [{"id": "r1", "text": "Tiệm cà phê"}, {"id": "r2", "text": "Cà phê 45.000 ₫"}]
        stored = {
            "id": receipt_id,
            "created_at": datetime(2026, 12, 2, tzinfo=UTC),
            "transaction": self.transaction,
            "validation": self.validation,
            "tag": "Food & Drinks",
        }
        analyze.return_value = ReceiptScan.model_validate({
            "rows": rows, "transaction": self.transaction,
            "validation": self.validation, "tag": "Food & Drinks", "warnings": [],
        })
        save.return_value = stored
        list_receipts.return_value = [{**stored, "rows": rows}]
        response = client.post("/api/v1/receipts?mode=archive", content=b"image", headers=self.headers)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["data"]["id"], str(receipt_id))
        self.assertEqual(response.json()["data"]["tag"], "Food & Drinks")
        self.assertEqual(response.json()["data"]["rows"], rows)
        self.assertEqual(save.call_args.args[3].model_dump()["rows"], rows)
        self.assertEqual(save.call_args.args[3].model_dump()["transaction"], self.transaction)
        listed = client.get("/api/v1/receipts").json()["data"][0]
        self.assertEqual(listed["id"], str(receipt_id))
        self.assertEqual(listed["transaction"]["subtotal_amount"], 40000)
        self.assertEqual(listed["transaction"]["tax_amount"], 5000)
        self.assertNotIn("rows", listed)
        self.assertEqual(save.call_args.args[1], list_receipts.call_args.args[1])
        stranger = workspace_client(signed_in=False)
        self.assertEqual(stranger.get("/api/v1/receipts").status_code, 401)
        list_receipts.assert_called_once()

    @patch("backend.db.save_receipt", side_effect=psycopg.OperationalError)
    @patch("backend.receipt_routes.analyze_receipt")
    def test_preserves_analysis_when_the_database_is_unavailable(self, analyze, save):
        analyze.return_value = ReceiptScan.model_validate({
            "rows": [], "transaction": self.transaction,
            "validation": self.validation, "tag": None, "warnings": ["tag_unavailable"],
        })
        client = workspace_client(database_url="postgresql://example", jev_key="test")
        response = client.post("/api/v1/receipts?mode=archive", content=b"image", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        result = response.json()["data"]
        self.assertEqual(result["transaction"], self.transaction)
        self.assertIsNone(result["id"])
        self.assertIn("storage_unavailable", result["warnings"])

    @patch("backend.receipts.assign_receipt_tag", side_effect=JevError)
    @patch("backend.receipts.identify_receipt_currency", return_value="VND")
    @patch("backend.receipts.extract_receipt_ids")
    @patch("backend.receipts.scan_receipt")
    def test_enrichment_normalizes_original_rows_and_retains_result_if_tagging_fails(
        self, scan_receipt, extract, identify, tag,
    ):
        lines = ["Tiệm cà phê", "Cà phê 45.000 ₫", "Giảm giá 5.000 ₫", "Tổng cộng 40.000 ₫"]
        scan_receipt.return_value = {**self.scan, "rows": ocr_rows(*lines)}
        rows = [{"id": f"r{number}", "text": text} for number, text in enumerate(lines, start=1)]
        extract.return_value = {
            "merchant": "r1", "items": ["r2"], "date": None, "time": None, "total_amount": "r4",
        }
        client = workspace_client(database_url="fixture", jev_key="test")
        result = client.post("/api/v1/receipts?mode=archive", content=b"image", headers=self.headers).json()["data"]
        self.assertEqual(result["rows"], rows)
        selected_rows, candidates = extract.call_args.args
        self.assertEqual(selected_rows, rows)
        self.assertIn("r2", candidates["item_candidates"])
        self.assertIn("r4", candidates["total_candidates"])
        self.assertEqual(extract.call_args.kwargs["api_key"], "test")
        self.assertEqual(result["transaction"]["total_amount"], 40000)
        self.assertEqual(result["transaction"]["total_amount_vnd"], 40000)
        identify.assert_called_once_with(
            b"image", api_key="test", payable_row=lines[3], merchant_row=lines[0],
        )
        self.assertEqual(result["validation"]["status"], "balanced")
        self.assertEqual(result["validation"]["discount_amount"], 5000)
        self.assertEqual(result["warnings"], ["tag_unavailable", "storage_unavailable"])
        self.assertIsNone(result["tag"])

    @patch("backend.receipts.assign_receipt_tag", return_value="Food & Drinks")
    @patch("backend.receipts.identify_receipt_currency")
    @patch("backend.receipts.convert_total_to_vnd")
    @patch("backend.receipts.extract_receipt_ids")
    @patch("backend.receipts.scan_receipt")
    def test_converts_the_printed_total_only_with_a_confirmed_currency(
        self, scan_receipt, extract, convert, identify, tag,
    ):
        scan_receipt.return_value = {**self.scan, "rows": ocr_rows("Total CAD 12.50")}
        extract.return_value = {
            "merchant": None, "items": [], "date": None, "time": None, "total_amount": "r1",
        }
        identify.side_effect = ["CAD", None, "EUR", "CAD"]
        convert.side_effect = [(231250, "2026-12-02"), ExchangeRateError]
        client = workspace_client(database_url="fixture", jev_key="test")
        for expected_currency, expected_total, expected_vnd, warning in (
            ("CAD", 12.50, 231250, None),
            (None, 12.50, None, "currency_unavailable"),
            ("EUR", None, None, "currency_total_unavailable"),
            ("CAD", 12.50, None, "conversion_unavailable"),
        ):
            with self.subTest(currency=expected_currency, warning=warning):
                response = client.post("/api/v1/receipts?mode=archive", content=b"image", headers=self.headers)
                self.assertEqual(response.status_code, 200)
                data = response.json()["data"]
                self.assertEqual(data["transaction"]["currency"], expected_currency)
                self.assertEqual(data["transaction"]["total_amount"], expected_total)
                self.assertEqual(data["transaction"]["total_amount_vnd"], expected_vnd)
                self.assertEqual(
                    data["transaction"]["vnd_rate_date"], "2026-12-02" if expected_vnd else None
                )
                if warning:
                    self.assertIn(warning, data["warnings"])
        self.assertEqual(convert.call_count, 2)
        convert.assert_called_with(12.5, "CAD")

    @patch("backend.receipts.scan_receipt", side_effect=OCRRuntimeError("internal detail"))
    def test_reports_ocr_failure_without_revealing_internal_details(self, scan_receipt):
        response = self.client.post("/api/v1/receipts", content=b"image", headers=self.headers)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "ocr_unavailable")
        self.assertNotIn("internal detail", response.text)

    @patch("backend.db.get_receipt")
    def test_receipt_detail_is_scoped_to_the_browser_that_requested_it(self, get_receipt):
        client = workspace_client(database_url="postgresql://example", jev_key="")
        receipt_id = UUID(int=2)
        url = f"/api/v1/receipts/{receipt_id}"
        guest = workspace_client(signed_in=False)
        self.assertEqual(guest.get(url).status_code, 401)
        get_receipt.assert_not_called()
        rows = [{"id": "r1", "text": "Cà phê 45.000 ₫"}]
        get_receipt.return_value = {
            "id": receipt_id, "created_at": datetime(2026, 12, 2, tzinfo=UTC),
            "transaction": self.transaction, "validation": self.validation, "tag": None, "rows": rows,
        }
        detail = client.get(url).json()["data"]
        self.assertEqual(detail["id"], str(receipt_id))
        self.assertEqual(detail["rows"], rows)
        self.assertEqual(get_receipt.call_args.args[2], receipt_id)

    @patch("backend.db.get_receipt")
    @patch("backend.db.list_receipts")
    def test_history_and_detail_recover_missing_amounts_from_saved_ocr(self, list_receipts, get_receipt):
        client = workspace_client(database_url="postgresql://example", jev_key="")
        client.get("/")
        receipt_id = UUID(int=3)
        rows = [
            {"id": "r1", "text": "Tạm tính 40.000 ₫"},
            {"id": "r2", "text": "Thuế GTGT (10%) 4.000 ₫"},
            {"id": "r3", "text": "Tổng cộng 44.000 ₫"},
        ]
        recorded = {
            "id": receipt_id, "created_at": datetime(2026, 12, 2, tzinfo=UTC),
            "transaction": {**self.transaction, "total_amount": 44000,
                            "subtotal_amount": None, "tax_amount": None},
            "validation": self.validation, "tag": None, "rows": rows,
        }
        get_receipt.return_value = recorded
        list_receipts.return_value = [recorded]

        detail = client.get(f"/api/v1/receipts/{receipt_id}").json()["data"]
        listed = client.get("/api/v1/receipts").json()["data"][0]
        for result in (detail, listed):
            self.assertEqual(result["transaction"]["subtotal_amount"], 40000)
            self.assertEqual(result["transaction"]["tax_amount"], 4000)
        self.assertEqual(detail["rows"], rows)
        self.assertNotIn("rows", listed)
        self.assertIsNone(recorded["transaction"]["subtotal_amount"])
        self.assertIsNone(recorded["transaction"]["tax_amount"])

    @patch("backend.receipts.assign_receipt_tag", return_value="Food & Drinks")
    @patch("backend.receipts.extract_receipt_ids")
    @patch("backend.receipts.scan_receipt")
    def test_scan_uses_clear_printed_amounts_when_jev_leaves_them_blank(self, scan, extract, tag):
        scan.return_value = {
            **self.scan,
            "rows": ocr_rows("Tea shop", "Tea 40.000 ₫", "Tạm tính 40.000 ₫",
                             "Thuế GTGT 4.000 ₫", "Tổng cộng 44.000 ₫"),
        }
        extract.return_value = {
            "merchant": "r1", "date": None, "time": None, "items": ["r2"],
            "subtotal_amount": None, "tax_amount": None, "total_amount": "r5",
        }
        client = workspace_client(database_url="fixture", jev_key="test")
        response = client.post("/api/v1/receipts", content=b"image", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        result = response.json()["data"]
        self.assertEqual(result["transaction"]["subtotal_amount"], 40000)
        self.assertEqual(result["transaction"]["tax_amount"], 4000)
        self.assertEqual(result["validation"]["status"], "balanced")

    @patch("backend.db.update_receipt")
    @patch("backend.db.get_receipt")
    def test_edit_is_owner_scoped_and_returns_persisted_notes_and_corrections(self, get_receipt, update):
        client = workspace_client(database_url="postgresql://example", jev_key="")
        receipt_id = UUID(int=5)
        url = f"/api/v1/receipts/{receipt_id}"
        fields = {key: value for key, value in self.transaction.items()
                  if key not in {"total_amount_vnd", "vnd_rate_date"}}
        fields.update(merchant_name="My café", items=[{"name": "Iced tea", "price": 40000}],
                      tax_amount=None, total_amount=40000, notes="Team lunch\nReimbursable",
                      tag="Work & Business")
        guest = workspace_client(signed_in=False)
        self.assertEqual(guest.put(url, json=fields).status_code, 401)
        get_receipt.assert_not_called()
        row = {
            "id": receipt_id, "created_at": datetime(2026, 12, 2, tzinfo=UTC), "tag": None,
            "transaction": self.transaction, "validation": self.validation,
            "rows": [{"id": "r1", "text": "Thuế 5.000 ₫"}],
        }
        get_receipt.return_value = None
        self.assertEqual(client.put(url, json=fields).status_code, 404)
        update.assert_not_called()
        self.assertEqual(client.put(url, json={**fields, "total_amount": True}).status_code, 422)
        self.assertEqual(client.put(url, json={**fields, "total_amount_vnd": 1}).status_code, 422)
        self.assertEqual(client.put(url, json={**fields, "tag": "Custom"}).status_code, 422)
        get_receipt.return_value = row
        update.side_effect = lambda url, owner, receipt, previous: {
            **receipt.model_dump(),
            "transaction": {**receipt.transaction.model_dump(), "manually_edited": True},
        }
        original_revision = client.get(url).json()["data"]["edit_revision"]
        saved = client.put(url, json={**fields, "edit_revision": original_revision})
        self.assertEqual(saved.status_code, 200)
        data = saved.json()["data"]
        self.assertEqual(data["transaction"]["merchant_name"], "My café")
        self.assertIsNone(data["transaction"]["tax_amount"])
        self.assertEqual(data["transaction"]["notes"], "Team lunch\nReimbursable")
        self.assertEqual(data["transaction"]["total_amount_vnd"], 40000)
        self.assertEqual(data["tag"], "Work & Business")
        self.assertEqual(data["rows"], row["rows"])
        self.assertEqual(get_receipt.call_args.args[1], update.call_args.args[1])
        self.assertEqual(update.call_args.args[3], row)
        get_receipt.return_value = update.side_effect(*update.call_args.args)
        reopened = client.get(url).json()["data"]
        self.assertIsNone(reopened["transaction"]["tax_amount"])
        self.assertEqual(reopened["transaction"]["notes"], fields["notes"])
        self.assertNotEqual(reopened["edit_revision"], original_revision)
        update.reset_mock()
        stale = client.put(url, json={**fields, "notes": "Old form", "edit_revision": original_revision})
        self.assertEqual(stale.status_code, 409)
        update.assert_not_called()
