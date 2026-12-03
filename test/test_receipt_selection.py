"""Run the receipt evidence, provider, preview and save paths without API keys."""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

import cv2
import httpx
import numpy as np
from pydantic import ValidationError

from ai.ocr.content_filter.jev_client import JevError
from ai.ocr.content_filter.selected_receipt import (
    EvidenceResolver,
    InvalidEvidence,
    resolve_receipt,
)
from ai.ocr.content_filter.selection import (
    EvidenceRef,
    ExtractionSettings,
    ReceiptSelection,
    build_receipt_evidence,
    select_receipt,
)
from ai.ocr.receipt_scanner import scan_prepared_receipt
from ai.openai_responses import StructuredOutputUnavailable
from backend.exchange_rates import ExchangeRateError
from backend.receipts import SavedReceiptDetail
from test.workspace_fixture import USER, workspace_client


def ref(box, text=None):
    return [{"box_id": f"B{box:03}", "text": text}]


def item(name, total, **fields):
    return {"name": name, "quantity": None, "unit_price": None, "line_total": total,
            "line_discount": None, **fields}


def adjustment(kind, label, amount, treatment, *, scope="receipt"):
    return {"kind": kind, "label": label, "amount": amount, "scope": scope, "treatment": treatment}


def decision(**overrides):
    return {
        "merchant": ref(1), "date": None, "time": None, "items": [], "items_status": "unknown",
        "subtotal": None, "adjustments": [], "total_amount": None, "warnings": [],
        "currency": {"code": None, "evidence": None, "basis": "unknown"}, **overrides,
    }


def scan_fixture(*lines, cut_last=False):
    frame = np.full((600, 300, 3), 250, dtype=np.uint8)
    frame[:100] = (25, 60, 190)
    rows = [
        {"segments": [{
            "text": line, "confidence": 0.95, "bbox": [10, y, 280, y + 12],
            "edge_cut": cut_last and index == len(lines) - 1,
        }]}
        for index, line in enumerate(lines) for y in [20 + index * 24]
    ]
    return {
        "schema_version": 1, "status": "ok", "ocr_model": "fixture",
        "ocr_image": {"width_px": 300, "height_px": 600},
        "rows": rows[:-1] if cut_last else rows, "evidence_rows": rows,
        **({"cropped_rows_ignored": True} if cut_last else {}),
    }, frame


def structured_response(payload, *, status="completed", kind="output_text"):
    return httpx.Response(200, request=httpx.Request("POST", "https://example.com"), json={
        "status": status, "output": [{"type": "message", "content": [
            {"type": kind, "text": json.dumps(payload, ensure_ascii=False)},
        ]}],
    })


class ReceiptSelectionTests(TestCase):
    def test_amount_requires_complete_space_grouping_and_refund_sign(self):
        for line, selected, code, expected in (
            ("Total 12 345 VND", "345", "VND", None),
            ("Total 12 345 VND", "12 345", "VND", 12345),
            ("Total USD 12.50-", "12.50", "USD", None),
            ("Total USD 12.50-", "12.50-", "USD", -12.50),
            ("Total 12.50 USD-", "12.50", "USD", None),
            ("Total 12.50 USD-", "12.50 USD-", "USD", -12.50),
        ):
            with self.subTest(line=line, selected=selected):
                result = resolve_receipt(ReceiptSelection.model_validate(decision(
                    total_amount=ref(2, selected),
                    currency={"code": code, "evidence": ref(2, code), "basis": "explicit_code"},
                )), build_receipt_evidence(*scan_fixture("Merchant", line)))
                self.assertEqual(result.transaction["total_amount"], expected)

    def test_shortened_tax_label_cannot_hide_included_tax(self):
        result = resolve_receipt(ReceiptSelection.model_validate(decision(
            items=[item(ref(2, "Tea"), ref(2, "10.00"))], items_status="complete",
            total_amount=ref(4, "11.00"),
            adjustments=[adjustment("tax", ref(3, "Tax"), ref(3, "1.00"), "add")],
            currency={"code": "USD", "evidence": ref(4, "USD"), "basis": "explicit_code"},
        )), build_receipt_evidence(*scan_fixture(
            "Merchant", "Tea 10.00", "Tax included 1.00", "Total 11.00 USD",
        )))
        self.assertEqual(result.validation["status"], "insufficient_data")
        self.assertIn("ambiguous_adjustments", result.warnings)

    def test_preserves_orientation_frame_raw_text_and_cut_boxes(self):
        frame = np.full((600, 300, 3), 250, dtype=np.uint8)
        frame[80:110, :4] = 0
        prediction = {
            "doc_preprocessor_res": {"output_img": frame}, "dt_polys": [None] * 3,
            "rec_texts": ["TỔNG", " Tiệm Café ", " ₫ "], "rec_scores": [0.98, 0.98, None],
            "rec_boxes": [[0, 80, 100, 110], [30, 20, 200, 45], [120, 80, 140, 110]],
            "rec_polys": [[[0, 80], [100, 80], [100, 110], [0, 110]]] * 3,
        }
        with patch("ai.ocr.receipt_scanner._predict", return_value=prediction):
            scan, aligned = scan_prepared_receipt(np.rot90(frame), include_evidence=True)
        self.assertIs(aligned, frame)
        self.assertEqual(len(scan["rows"]), 1)
        evidence = build_receipt_evidence(scan, aligned)
        self.assertEqual(evidence, build_receipt_evidence(scan, aligned))
        self.assertEqual([box["text"] for box in evidence["boxes"]], [" Tiệm Café ", "TỔNG", " ₫ "])
        self.assertEqual(evidence["rows"], [
            {"id": "R001", "box_ids": ["B001"]}, {"id": "R002", "box_ids": ["B002", "B003"]},
        ])
        self.assertEqual(evidence["boxes"][0]["bbox"], [100, 33, 667, 75])
        self.assertTrue(evidence["boxes"][1]["edge_cut"])
        self.assertIsNone(evidence["boxes"][2]["confidence"])
        self.assertEqual(scan["evidence_rows"][1]["segments"][0]["polygon"][0], [0, 80])
        with self.assertRaises(StructuredOutputUnavailable):
            build_receipt_evidence(scan, np.rot90(frame))
        with self.assertRaises(StructuredOutputUnavailable):
            build_receipt_evidence({**scan, "evidence_rows": []}, frame)

    def test_schema_is_strict_and_requires_nullable_properties(self):
        schema = ReceiptSelection.model_json_schema()
        for model in (schema, *schema["$defs"].values()):
            self.assertFalse(model["additionalProperties"])
            self.assertEqual(set(model["required"]), set(model["properties"]))
        for payload in (
            decision(items=[{"name": ref(1)}]),
            decision(merchant=[{"box_id": "B001", "text": None, "offset": 0}]),
            decision(merchant=[{"box_id": 1, "text": None}]),
            decision(items_status="best_guess"),
        ):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                ReceiptSelection.model_validate(payload)

    def test_resolver_rejects_invented_or_ambiguous_text_and_duplicate_ids(self):
        evidence = build_receipt_evidence(*scan_fixture("Café Café 12.50", "03/12/2026 18:30"))
        resolver = EvidenceResolver(evidence)
        for refs in (ref(99), ref(1, "Ca phe"), ref(1, "Café"), ref(1, ""), [], ref(1) * 2):
            with self.subTest(refs=refs), self.assertRaises(InvalidEvidence):
                resolver.resolve([EvidenceRef.model_validate(part) for part in refs])
        date, time = resolver.resolve([
            EvidenceRef.model_validate(ref(2, "03/12/2026")[0]),
            EvidenceRef.model_validate(ref(2, "18:30")[0]),
        ])
        self.assertEqual((date.start, date.end, time.start, time.end), (0, 10, 11, 16))
        with self.assertRaises(InvalidEvidence):
            EvidenceResolver({**evidence, "boxes": evidence["boxes"] * 2})

    def test_repeated_and_wrapped_items_with_printed_adjustments(self):
        evidence = build_receipt_evidence(*scan_fixture(
            "Tiệm Café", "Ngày 03/12/2026 18:30", "Latte 2 35.000 70.000", "Latte",
            "đá 70,000", "Giảm giá 10.000", "Phí dịch vụ 5.000", "Đã bao gồm VAT 10.000",
            "Tổng cộng 135.000đ",
        ))
        result = resolve_receipt(ReceiptSelection.model_validate(decision(
            date=ref(2, "03/12/2026"), time=ref(2, "18:30"),
            items=[
                item(ref(3, "Latte"), ref(3, "70.000"), quantity=ref(3, "2"), unit_price=ref(3, "35.000")),
                item(ref(4) + ref(5, "đá"), ref(5, "70,000")),
            ], items_status="complete",
            adjustments=[
                adjustment("discount", ref(6, "Giảm giá"), ref(6, "10.000"), "subtract"),
                adjustment("service_fee", ref(7, "Phí dịch vụ"), ref(7, "5.000"), "add"),
                adjustment("tax", ref(8, "Đã bao gồm VAT"), ref(8, "10.000"), "included"),
            ],
            total_amount=ref(9, "135.000"),
            currency={"code": "VND", "evidence": ref(9, "đ"), "basis": "explicit_symbol"},
        )), evidence)
        self.assertEqual(result.transaction["transaction_date"], "2026-12-03")
        self.assertEqual(result.transaction["transaction_time"], "18:30")
        self.assertEqual(result.transaction["items"], [
            {"name": "Latte", "price": 70000}, {"name": "Latte đá", "price": 70000},
        ])
        self.assertEqual(result.transaction["tax_amount"], 10000)
        self.assertEqual(result.transaction["total_amount"], 135000)
        self.assertEqual(result.validation, {
            "status": "balanced", "items_sum": 140000, "tax_amount": 0,
            "discount_amount": 10000, "calculated_total": 135000, "difference": 0,
        })
        self.assertFalse(result.warnings)

    def test_currency_requires_match_to_a_complete_payable_span(self):
        for line, number, marker, code, expected_amount, expected_currency in (
            ("Total CAD 1,234.56", "1,234.56", "CAD", "CAD", 1234.56, "CAD"),
            ("Total €1.234,56", "1.234,56", "€", "EUR", 1234.56, "EUR"),
            ("Total USD (12.50)", "(12.50)", "USD", "USD", -12.50, "USD"),
            ("Total (12.50 USD)", "12.50", "USD", "USD", None, None),
            ("Total ¥1200", "1200", "¥", "JPY", 1200, None),
            ("Total $18.00", "18.00", "$", "USD", 18.00, None),
            ("Total USD 18.00 / 500.000 VND", "18.00", "VND", "VND", 18.00, None),
            ("Total USD 18.00 / 500.000 VND", "500.000", "VND", "VND", None, None),
            ("Total USD 18.00", "18", "USD", "USD", None, None),
            ("Total USD -18.00", "18.00", "USD", "USD", None, None),
            ("Tổng cộng 135.000 ₫", "135.000", "₫", "VND", 135000, "VND"),
            ("Change USD 100.00", "100.00", "USD", "USD", None, None),
        ):
            with self.subTest(line=line, number=number):
                evidence = build_receipt_evidence(*scan_fixture("Merchant", line))
                result = resolve_receipt(ReceiptSelection.model_validate(decision(
                    total_amount=ref(2, number),
                    currency={"code": code, "evidence": ref(2, marker),
                              "basis": "explicit_code" if marker.isascii() and marker.isalpha()
                              else "explicit_symbol"},
                )), evidence)
                self.assertEqual(result.transaction["currency"], expected_currency)
                self.assertEqual(result.transaction["total_amount"], expected_amount)

    def test_partial_or_overlapping_evidence_cannot_mark_receipt_balanced(self):
        evidence = build_receipt_evidence(*scan_fixture(
            "Merchant", "03/12/2026 18:30", "Tea 12.50", "Total 12.50 USD", "Service fee 2.00",
        ))
        for payload in (
            decision(items=[item(ref(3, "Tea"), ref(3, "12.50"))], items_status="partial"),
            decision(items=[item(ref(3, "Tea"), ref(3, "12.50")), item(ref(3, "Tea"), ref(3, "12.50"))],
                     items_status="complete"),
            decision(items=[item(ref(3, "Tea"), ref(3, "12.50"))], items_status="complete",
                     adjustments=[adjustment("service_fee", ref(5, "Service fee"), ref(5, "2.00"), "unknown")]),
        ):
            payload.update(date=ref(2, "03/12/2026"), time=ref(2, "18:30"), total_amount=ref(4, "12.50"))
            result = resolve_receipt(ReceiptSelection.model_validate(payload), evidence)
            self.assertIsNone(result.transaction["transaction_date"])
            self.assertEqual(result.transaction["transaction_time"], "18:30")
            self.assertEqual(result.validation["status"], "insufficient_data")
        self.assertIsNone(resolve_receipt(ReceiptSelection.model_validate(decision(merchant=ref(99))), evidence))

    def test_fractional_quantity_checks_printed_line_and_total(self):
        evidence = build_receipt_evidence(*scan_fixture(
            "Merchant", "Rice 0,5 x 4.00 = 2.00", "Total 2.10 USD",
        ))
        selection = ReceiptSelection.model_validate(decision(
            items=[item(ref(2, "Rice"), ref(2, "2.00"), quantity=ref(2, "0,5"), unit_price=ref(2, "4.00"))],
            items_status="complete", total_amount=ref(3, "2.10"),
            currency={"code": "USD", "evidence": ref(3, "USD"), "basis": "explicit_code"},
        ))
        result = resolve_receipt(selection, evidence)
        self.assertEqual(result.validation["difference"], 0.1)
        self.assertEqual(result.validation["status"], "mismatch")
        self.assertNotIn("item_amount_mismatch", result.warnings)
        self.assertEqual(result.transaction["total_amount"], 2.1)

    def test_split_amount_boxes_stay_linked_to_the_same_payable(self):
        scan, frame = scan_fixture("Merchant", "12")
        scan["evidence_rows"][1]["segments"].extend([
            {"text": ".50", "bbox": [60, 44, 100, 56], "confidence": 0.9},
            {"text": "USD", "bbox": [110, 44, 140, 56], "confidence": 0.9},
        ])
        selection = ReceiptSelection.model_validate(decision(
            total_amount=ref(2) + ref(3),
            currency={"code": "USD", "evidence": ref(4), "basis": "explicit_code"},
        ))
        result = resolve_receipt(selection, build_receipt_evidence(scan, frame))
        self.assertEqual(result.transaction["total_amount"], 12.5)
        self.assertEqual(result.transaction["currency"], "USD")

    def test_line_discounts_preserve_printed_prices_and_do_not_apply_twice(self):
        for printed in ("12.50", "10.50"):
            with self.subTest(printed=printed):
                scan, frame = scan_fixture("Merchant", "Tea", "Line discount -2.00", "Total 10.50 USD", "Discount 2.00")
                scan["evidence_rows"][1]["segments"] = [
                    {"text": value, "bbox": [left, 44, left + 35, 56], "confidence": 0.9}
                    for left, value in zip((10, 120, 180, 240), ("Tea", "1", "12.50", printed), strict=True)
                ]
                evidence = build_receipt_evidence(scan, frame)
                payload = decision(
                    items=[item(ref(2), ref(5), quantity=ref(3), unit_price=ref(4), line_discount=ref(6, "-2.00"))],
                    items_status="complete", total_amount=ref(7, "10.50"),
                    currency={"code": "USD", "evidence": ref(7, "USD"), "basis": "explicit_code"},
                )
                result = resolve_receipt(ReceiptSelection.model_validate(payload), evidence)
                self.assertEqual(result.transaction["items"][0]["price"], float(printed))
                self.assertEqual(result.validation["calculated_total"], 10.5)
                self.assertEqual(result.validation["status"], "balanced")
                payload["adjustments"] = [
                    adjustment("discount", ref(8, "Discount"), ref(8, "2.00"), "subtract"),
                ]
                duplicate = resolve_receipt(ReceiptSelection.model_validate(payload), evidence)
                self.assertEqual(duplicate.validation["status"], "insufficient_data")
                self.assertIn("ambiguous_adjustments", duplicate.warnings)

    def test_transport_retries_only_transient_failures_and_rejects_invalid_responses(self):
        scan, image = scan_fixture("Merchant")
        evidence = build_receipt_evidence(scan, image)
        request = httpx.Request("POST", "https://example.com")
        valid = structured_response(decision())
        for failure in (httpx.ReadTimeout("private"), httpx.ConnectError("private"),
                        httpx.Response(429, request=request), httpx.Response(503, request=request)):
            with self.subTest(failure=failure), patch(
                "ai.openai_responses.httpx.post", side_effect=[failure, valid],
            ) as post:
                self.assertEqual(select_receipt(evidence, image, "fixture", ExtractionSettings()).merchant[0].box_id,
                                 "B001")
                self.assertEqual(post.call_count, 2)
        for failure in (httpx.Response(401, request=request), httpx.Response(400, request=request),
                        structured_response(decision(), status="incomplete"),
                        structured_response(decision(), kind="refusal"), structured_response({"bad": "schema"}),
                        httpx.Response(200, request=request, text="not JSON")):
            with self.subTest(failure=failure), patch("ai.openai_responses.httpx.post", return_value=failure) as post:
                with self.assertRaises(StructuredOutputUnavailable):
                    select_receipt(evidence, image, "fixture", ExtractionSettings())
                post.assert_called_once()
        with patch("ai.openai_responses.httpx.post", side_effect=httpx.ReadTimeout("private")) as post:
            with self.assertRaises(StructuredOutputUnavailable):
                select_receipt(evidence, image, "fixture", ExtractionSettings())
            self.assertEqual(post.call_count, 2)

    def test_excessively_long_image_uses_no_cloud_request(self):
        scan, _ = scan_fixture("Merchant")
        image = np.zeros((8193, 300, 3), dtype=np.uint8)
        scan["ocr_image"]["height_px"] = image.shape[0]
        with patch("ai.openai_responses.httpx.post") as post, self.assertRaises(StructuredOutputUnavailable):
            select_receipt(build_receipt_evidence(scan, image), image, "fixture", ExtractionSettings())
        post.assert_not_called()


class ReceiptSelectionAPITests(TestCase):
    def setUp(self):
        self.enterContext(patch("backend.account_db.session_user", return_value=USER))
        self.legacy_candidates = self.enterContext(patch("backend.receipts.generate_receipt_candidates"))
        self.legacy_currency = self.enterContext(patch("backend.receipts.identify_receipt_currency"))
        self.addCleanup(self.legacy_candidates.assert_not_called)
        self.addCleanup(self.legacy_currency.assert_not_called)
        self.client = workspace_client(
            openai_key="openai-fixture", jev_key="jev-fixture",
            extraction_settings=ExtractionSettings(model="gpt-6-luna", timeout=15, max_output_tokens=2048),
        )
        self.headers = {"Content-Type": "image/png"}

    def test_one_aligned_multimodal_request_and_explicit_save(self):
        scan, frame = scan_fixture("Tiệm Café", "Latte 50000", "Total 50000 VND", "cropped", cut_last=True)
        payload = decision(
            items=[item(ref(2, "Latte"), ref(2, "50000"))], items_status="partial",
            total_amount=ref(3, "50000"),
            currency={"code": "VND", "evidence": ref(3, "VND"), "basis": "explicit_code"},
        )

        def stored(_, owner, digest, receipt):
            self.assertTrue(receipt.transaction.ocr_evidence_selected)
            from backend.db import _transaction_data

            return {
                **receipt.model_dump(), "transaction": _transaction_data(receipt.transaction).obj,
                "id": UUID(int=900), "created_at": datetime(2026, 12, 3, tzinfo=UTC),
            }

        with (
            patch("backend.receipts.scan_receipt_with_image", return_value=(scan, frame)) as ocr,
            patch("ai.openai_responses.httpx.post", return_value=structured_response(payload)) as post,
            patch("backend.receipts.assign_receipt_tag", return_value="Food & Drinks") as tag,
            patch("backend.db.save_receipt", side_effect=stored) as save,
            self.assertLogs("ai.openai_responses", level="INFO") as logged,
        ):
            response = self.client.post("/api/v1/receipts", content=b"photo", headers=self.headers)
            self.assertEqual(response.status_code, 200)
            data = response.json()["data"]
            self.assertEqual(data["transaction"]["total_amount_vnd"], 50000)
            self.assertEqual(data["validation"]["status"], "insufficient_data")
            self.assertEqual(data["tag"], "Food & Drinks")
            self.assertEqual(data["bill_item_amounts_vnd"], [50000])
            self.assertIsNone(data["id"])
            self.assertEqual(len(data["rows"]), 3)
            save.assert_not_called()
            response = self.client.post("/api/v1/receipts/archive", json={"draft_token": data["draft_token"]})
            self.assertEqual(response.status_code, 201)
        ocr.assert_called_once_with(b"photo", include_evidence=True)
        post.assert_called_once()
        tag.assert_called_once()
        self.assertEqual(tag.call_args.args[0]["items"], [{"name": "Latte", "price": 50000}])
        save.assert_called_once()
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["model"], "gpt-6-luna")
        self.assertTrue(body["text"]["format"]["strict"])
        self.assertEqual(body["max_output_tokens"], 2048)
        self.assertEqual(body["reasoning"], {"effort": "low"})
        self.assertFalse(body["store"])
        self.assertNotIn("tools", body)
        text_input, image_input = body["input"][0]["content"]
        evidence = json.loads(text_input["text"])
        self.assertEqual(len(evidence["boxes"]), 4)
        self.assertTrue(evidence["boxes"][-1]["edge_cut"])
        mime, data_url = image_input["image_url"].split(",", 1)
        self.assertEqual(mime, "data:image/jpeg;base64")
        decoded = cv2.imdecode(np.frombuffer(base64.b64decode(data_url), dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(decoded.shape, frame.shape)
        self.assertLess(np.abs(decoded.astype(int) - frame).mean(), 2)
        for private in ("Tiệm Café", "openai-fixture", "base64", "cropped"):
            self.assertNotIn(private, "\n".join(logged.output))

    def test_missing_openai_key_or_unusable_response_returns_ocr_only(self):
        scan, frame = scan_fixture("Merchant")
        for key, response, warning in (
            ("", structured_response(decision()), "extraction_unavailable"),
            ("fixture", structured_response(decision(merchant=ref(999))), "invalid_extraction"),
            ("fixture", structured_response(decision(), kind="refusal"), "extraction_unavailable"),
        ):
            with (
                patch("backend.receipts.scan_receipt_with_image", return_value=(scan, frame)),
                patch("ai.openai_responses.httpx.post", return_value=response) as post,
                patch("backend.receipts.assign_receipt_tag") as tag,
                patch("backend.db.save_receipt") as save,
            ):
                client = workspace_client(openai_key=key, jev_key="fixture", extraction_settings=ExtractionSettings())
                data = client.post("/api/v1/receipts", content=b"photo", headers=self.headers).json()["data"]
                self.assertEqual(data["rows"], [{"id": "r1", "text": "Merchant"}])
                self.assertIsNone(data["transaction"])
                self.assertIsNone(data["draft_token"])
                self.assertEqual(data["warnings"], [warning])
                save.assert_not_called()
                tag.assert_not_called()
                self.assertEqual(post.call_count, bool(key))

    def test_fx_and_tag_failures_preserve_the_printed_total(self):
        scan, frame = scan_fixture("Merchant", "Total USD 12.50")
        response = structured_response(decision(
            total_amount=ref(2, "12.50"),
            currency={"code": "USD", "evidence": ref(2, "USD"), "basis": "explicit_code"},
        ))
        with (
            patch("backend.receipts.scan_receipt_with_image", return_value=(scan, frame)),
            patch("ai.openai_responses.httpx.post", return_value=response),
            patch("backend.receipts.assign_receipt_tag", side_effect=JevError),
            patch("backend.receipts.get_vnd_rate", side_effect=ExchangeRateError),
        ):
            data = self.client.post("/api/v1/receipts", content=b"photo", headers=self.headers).json()["data"]
        self.assertEqual(data["transaction"]["total_amount"], 12.50)
        self.assertIsNone(data["transaction"]["total_amount_vnd"])
        self.assertEqual(set(data["warnings"]), {"conversion_unavailable", "tag_unavailable"})

    def test_fx_uses_printed_decimal_before_json_number_rounding(self):
        amount = "999999999999999.49"
        scan, frame = scan_fixture("Merchant", f"Total USD {amount}")
        response = structured_response(decision(
            total_amount=ref(2, amount),
            currency={"code": "USD", "evidence": ref(2, "USD"), "basis": "explicit_code"},
        ))
        with (
            patch("backend.receipts.scan_receipt_with_image", return_value=(scan, frame)),
            patch("ai.openai_responses.httpx.post", return_value=response),
            patch("backend.receipts.assign_receipt_tag", return_value="Other"),
            patch("backend.receipts.get_vnd_rate", return_value=(Decimal(1), "2026-12-03")),
        ):
            data = self.client.post("/api/v1/receipts", content=b"photo", headers=self.headers).json()["data"]
        self.assertEqual(data["transaction"]["total_amount_vnd"], 999999999999999)

    def test_foreign_currency_lookup_can_run_while_category_is_generated(self):
        scan, frame = scan_fixture("Merchant", "Total USD 12.50")
        reply = structured_response(decision(
            total_amount=ref(2, "12.50"),
            currency={"code": "USD", "evidence": ref(2, "USD"), "basis": "explicit_code"},
        ))
        tagged = Event()

        def classify(*args, **kwargs):
            tagged.set()
            return "Other"

        def rate(currency):
            self.assertEqual(currency, "USD")
            self.assertTrue(tagged.wait(1), "Classification should start while FX is pending")
            return Decimal(2), "2026-12-03"

        with (
            patch("backend.receipts.scan_receipt_with_image", return_value=(scan, frame)),
            patch("ai.openai_responses.httpx.post", return_value=reply),
            patch("backend.receipts.assign_receipt_tag", side_effect=classify),
            patch("backend.receipts.get_vnd_rate", side_effect=rate),
        ):
            data = self.client.post("/api/v1/receipts", content=b"photo", headers=self.headers).json()["data"]
        self.assertEqual((data["tag"], data["transaction"]["total_amount_vnd"]), ("Other", 25))

    def test_history_does_not_fill_unselected_gpt_amounts_from_raw_rows(self):
        record = {
            "id": UUID(int=1), "created_at": datetime(2026, 12, 3, tzinfo=UTC), "tag": None,
            "transaction": {
                "merchant_name": "Merchant", "transaction_date": None, "transaction_time": None, "items": [],
                "total_amount": 44000, "currency": "VND", "ocr_evidence_selected": True,
            },
            "validation": {"status": "insufficient_data", "items_sum": None, "discount_amount": None,
                           "tax_amount": None, "calculated_total": None, "difference": None},
            "rows": [{"id": "r1", "text": "Tạm tính 40.000 ₫"}, {"id": "r2", "text": "Thuế GTGT 4.000 ₫"}],
        }
        detail = SavedReceiptDetail.from_record(record).model_dump()["transaction"]
        self.assertIsNone(detail["subtotal_amount"])
        self.assertIsNone(detail["tax_amount"])
        self.assertNotIn("ocr_evidence_selected", detail)

    def test_second_scan_is_rejected_while_provider_is_busy(self):
        scan, frame = scan_fixture("Merchant")
        started, release = Event(), Event()

        def respond(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise AssertionError("Test did not release the first request.")
            return structured_response(decision())

        def upload():
            return self.client.post("/api/v1/receipts", content=b"photo", headers=self.headers)

        with (
            patch("backend.receipts.scan_receipt_with_image", return_value=(scan, frame)),
            patch("ai.openai_responses.httpx.post", side_effect=respond) as post,
            patch("backend.receipts.assign_receipt_tag", return_value="Food & Drinks"),
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            first = executor.submit(upload)
            try:
                self.assertTrue(started.wait(5))
                second = upload()
                self.assertEqual(second.status_code, 503)
                self.assertEqual(second.json()["error"]["code"], "scan_busy")
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5).status_code, 200)
        post.assert_called_once()
