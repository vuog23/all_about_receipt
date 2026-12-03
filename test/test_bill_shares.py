"""Acceptance tests for the share-bill flow."""

import json
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from ai.ocr.content_filter.selection import ExtractionSettings
from ai.share.split import split_bill
from backend.bill_share_db import BillDeliveryError, send_bill
from backend.exchange_rates import ExchangeRateError
from backend.main import create_app
from backend.receipt_drafts import account_owner
from backend.receipts import ReceiptScan
from test.test_accounts import ACCOUNT_COOKIE, FRIEND, ORIGIN, USER

OTHER = UUID(int=23)
FRIENDS = [
    {"user_id": FRIEND, "display_name": "Minh", "status": "friend", "has_qr": False},
    {"user_id": OTHER, "display_name": "Nam", "status": "friend", "has_qr": False},
]
ITEMS = [
    {"name": name, "amount_vnd": amount}
    for name, amount in (
        ("Beef Pho", 65000), ("Chicken Pho", 55000), ("Iced Coffee", 30000),
        ("Orange Juice", 35000), ("Spring Rolls", 60000),
    )
]
ASSIGNMENTS = [[0], [1], [0], [1], [0, 1]]
PROMPT = "Minh had beef pho and coffee, Nam had chicken pho and orange juice. We shared spring rolls."


def sample_receipt(total=245000):
    return ReceiptScan.model_validate({
        "rows": [
            {"id": "r1", "text": "Beef Pho 65000"},
            {"id": "r2", "text": "CARD # ****9876"},
            {"id": "r3", "text": "Reference #: test-ref"},
        ],
        "bill_item_amounts_vnd": [item["amount_vnd"] for item in ITEMS],
        "transaction": {
            "merchant_name": "Pho", "transaction_date": None, "transaction_time": None,
            "items": [{"name": item["name"], "price": item["amount_vnd"]} for item in ITEMS],
            "total_amount": total, "total_amount_vnd": total, "currency": "VND",
        },
        "validation": {
            "status": "balanced", "items_sum": 245000, "discount_amount": 0, "tax_amount": total - 245000,
            "calculated_total": total, "difference": 0,
        },
    })


def openai_response(assignments=ASSIGNMENTS, clarification=""):
    data = {
        "assignments": [{"item": index, "people": people} for index, people in enumerate(assignments)],
        "clarification": clarification,
    }
    return httpx.Response(200, request=httpx.Request("POST", "https://api.openai.com/v1/responses"), json={
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(data)}]}],
    })


def editable_fields(receipt):
    transaction = {key: value for key, value in receipt["transaction"].items()
                   if key not in ("total_amount_vnd", "vnd_rate_date")}
    return {**transaction, "tag": receipt["tag"]}


class BillShareTests(TestCase):
    def setUp(self):
        self.client = TestClient(create_app(
            database_url="test", jev_key="fixture", supabase_url="https://example.supabase.co",
            supabase_key="fixture", app_origin=ORIGIN, openai_key="openai-fixture",
            extraction_settings=ExtractionSettings(provider="legacy_jev"),
        ), headers={"Origin": ORIGIN})
        self.client.cookies.set(ACCOUNT_COOKIE, "a" * 43)
        session = patch("backend.account_db.session_user", return_value=USER)
        friends = patch("backend.account_db.friends", return_value=FRIENDS)
        self.addCleanup(session.stop)
        self.addCleanup(friends.stop)
        session.start()
        friends.start()
        self.enterContext(patch("backend.account_db.allow_social_action", return_value=True))

    def scan(self, total=245000):
        with patch("backend.receipt_routes.analyze_receipt", return_value=sample_receipt(total)) as analyze:
            response = self.client.post("/api/v1/receipts?mode=preview", content=b"photo",
                                        headers={"Content-Type": "image/png"})
        self.assertEqual(response.status_code, 200)
        analyze.assert_called_once()
        self.assertEqual(analyze.call_args.args, (b"photo", "fixture"))
        self.assertTrue(analyze.call_args.kwargs["share"])
        return response.json()["data"]

    def suggest(self, token, members=(FRIEND, OTHER), prompt=PROMPT):
        return self.client.post("/api/v1/bill-shares/assign", json={
            "draft_token": token, "members": [str(member) for member in members], "prompt": prompt,
        })

    @patch("backend.bill_shares.get_vnd_rate")
    @patch("ai.openai_responses.httpx.post", return_value=openai_response())
    @patch("backend.db.get_receipt")
    def test_archived_receipt_splits_at_its_saved_vnd_total(self, get, post, rate):
        receipt_id = UUID(int=345)
        receipt = sample_receipt()
        receipt.transaction.currency = "USD"
        receipt.transaction.total_amount = 24.50
        for entry in receipt.transaction.items:
            entry.price /= 10000
        get.return_value = {
            **receipt.model_dump(), "id": receipt_id, "created_at": "2026-12-03T12:00:00Z",
        }
        payload = {"receipt_id": str(receipt_id), "members": [str(FRIEND), str(OTHER)], "prompt": PROMPT}
        response = self.client.post("/api/v1/bill-shares/assign", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["total_vnd"], 245000)
        self.assertEqual([share["amount_vnd"] for share in response.json()["data"]["shares"]], [125000, 120000])
        get.assert_called_once_with("test", account_owner(USER), receipt_id)
        post.assert_called_once()
        rate.assert_not_called()
        with patch("backend.bill_shares.send_bill") as send:
            sent = self.client.post("/api/v1/bill-shares/send", json={
                "draft_token": response.json()["data"]["approval_token"],
            })
        self.assertEqual(sent.status_code, 204)
        self.assertEqual(send.call_args.args[2], receipt_id)
        self.assertEqual({member: payment[0] for member, payment in send.call_args.args[3].items()},
                         {FRIEND: 125000, OTHER: 120000})

    @patch("ai.openai_responses.httpx.post")
    @patch("backend.db.get_receipt", return_value=None)
    def test_unowned_archived_receipt_is_unavailable(self, get, post):
        receipt_id = UUID(int=345)
        payload = {"receipt_id": str(receipt_id), "members": [str(FRIEND)], "prompt": PROMPT}
        response = self.client.post("/api/v1/bill-shares/assign", json=payload)
        self.assertEqual(response.status_code, 404)
        get.assert_called_once_with("test", account_owner(USER), receipt_id)
        post.assert_not_called()

    @patch("backend.bill_shares.get_vnd_rate")
    @patch("ai.openai_responses.httpx.post", return_value=openai_response())
    @patch("backend.db.get_receipt")
    def test_older_archived_receipt_without_conversion_uses_a_reference_rate(self, get, post, rate):
        receipt_id = UUID(int=346)
        receipt = sample_receipt()
        receipt.transaction.currency = "USD"
        receipt.transaction.total_amount = 24.50
        receipt.transaction.total_amount_vnd = None
        for entry in receipt.transaction.items:
            entry.price /= 10000
        get.return_value = {**receipt.model_dump(), "id": receipt_id, "created_at": "2026-12-03T12:00:00Z"}
        rate.side_effect = [ExchangeRateError("unavailable"), (Decimal(10000), "2026-12-03")]
        payload = {"receipt_id": str(receipt_id), "members": [str(FRIEND), str(OTHER)], "prompt": PROMPT}
        response = self.client.post("/api/v1/bill-shares/assign", json=payload)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "conversion_unavailable")
        post.assert_not_called()
        response = self.client.post("/api/v1/bill-shares/assign", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["total_vnd"], 245000)

    @patch("backend.receipt_routes.analyze_receipt")
    @patch("backend.db.save_receipt")
    def test_share_scan_returns_unsaved_result(self, save, analyze):
        analyze.return_value = ReceiptScan.model_validate({"rows": [], "transaction": {
            "merchant_name": None, "transaction_date": None, "transaction_time": None,
            "items": [{"name": "Pho", "price": 10000}], "total_amount": 10000, "currency": "VND",
        }})
        response = self.client.post("/api/v1/receipts?mode=preview", content=b"photo",
                                    headers={"Content-Type": "image/png"})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["data"]["id"])
        self.assertTrue(response.json()["data"]["draft_token"])
        save.assert_not_called()

    @patch("backend.receipt_routes.analyze_receipt")
    def test_share_scan_requires_sign_in(self, analyze):
        self.client.cookies.clear()
        response = self.client.post("/api/v1/receipts?mode=share", content=b"photo",
                                    headers={"Content-Type": "image/png"})
        self.assertEqual(response.status_code, 401)
        analyze.assert_not_called()

    @patch("backend.db.save_receipt")
    def test_member_can_archive_preview_without_rescanning(self, save):
        data = self.scan()
        save.assert_not_called()
        save.return_value = {
            **data, "id": str(UUID(int=300)), "created_at": "2026-12-03T09:00:00Z",
        }
        result = self.client.post("/api/v1/receipts/archive", json={"draft_token": data["draft_token"]})
        self.assertEqual(result.status_code, 201)
        self.assertTrue(result.json()["data"]["edit_revision"])
        self.assertIsNone(result.json()["data"]["draft_token"])
        save.assert_called_once()
        self.client.cookies.clear()
        self.assertEqual(self.suggest(data["draft_token"]).status_code, 401)

    @patch("backend.db.save_receipt")
    def test_edits_extracted_fields_before_archiving_and_splitting(self, save):
        data = self.scan()
        edit = editable_fields(data)
        edit["merchant_name"] = "Phở đã sửa"
        edit["total_amount"] = 250000
        edit["items"][0] = {"name": "Phở bò đã sửa", "price": 70000}
        edit["tag"] = "Food & Drinks"
        response = self.client.post("/api/v1/receipts/preview/edit", json={
            "draft_token": data["draft_token"], "edit": edit,
        })
        self.assertEqual(response.status_code, 200)
        preview = response.json()["data"]
        save.assert_not_called()
        self.assertIsNone(preview["id"])
        self.assertEqual(preview["rows"], data["rows"])
        self.assertEqual(preview["transaction"]["merchant_name"], edit["merchant_name"])
        self.assertEqual(preview["transaction"]["total_amount_vnd"], 250000)
        self.assertEqual(preview["bill_item_amounts_vnd"][0], 70000)
        def save_edited_receipt(database, owner, image_digest, receipt):
            self.assertTrue(receipt.transaction.manually_edited)
            return {**preview, "id": str(UUID(int=300)), "created_at": "2026-12-03T09:00:00Z"}

        save.side_effect = save_edited_receipt
        saved = self.client.post("/api/v1/receipts/archive", json={"draft_token": preview["draft_token"]})
        self.assertEqual(saved.status_code, 201)
        self.assertEqual(saved.json()["data"]["transaction"]["items"][0], edit["items"][0])
        with patch("ai.openai_responses.httpx.post", return_value=openai_response()) as post:
            self.assertEqual(self.suggest(preview["draft_token"]).status_code, 200)
            context = json.loads(post.call_args.kwargs["json"]["input"])
            self.assertEqual(context["receipt_ocr"], "Beef Pho 65000")
            self.assertEqual(context["items"][0], {"id": 0, "name": "Phở bò đã sửa"})

    @patch("backend.db.save_receipt")
    def test_another_browser_cannot_edit_the_preview(self, save):
        data = self.scan()
        self.client.cookies.clear()
        self.client.get("/scan")
        response = self.client.post("/api/v1/receipts/preview/edit", json={
            "draft_token": data["draft_token"],
            "edit": editable_fields(data),
        })
        self.assertEqual(response.status_code, 401)
        save.assert_not_called()

    @patch("backend.receipts.assign_receipt_tag", return_value="Shopping")
    @patch("backend.receipts.get_vnd_rate", return_value=(Decimal("25321.25"), "2026-12-03"))
    @patch("backend.receipts.identify_receipt_currency", return_value="USD")
    @patch("backend.receipts.extract_receipt_ids", return_value={"merchant": None, "total_amount": None})
    @patch("backend.receipts.normalize_receipt")
    @patch("backend.receipts.receipt_text_rows", return_value=[])
    @patch("backend.receipts.scan_receipt", return_value={"status": "ok"})
    def test_foreign_scan_prefills_items_and_total_at_the_same_rate(
        self, scan, rows, normalize, extract, currency, rate, tag,
    ):
        extract.return_value["merchant"] = "r1"
        normalize.return_value = (
            {"items": [{"name": "Bag", "price": 4900}, {"name": "Earrings", "price": 620}],
             "merchant_name": None, "transaction_date": None, "transaction_time": None, "total_amount": 5520},
            {"status": "balanced", "items_sum": 5520, "discount_amount": 0, "tax_amount": 0,
             "calculated_total": 5520, "difference": 0},
        )
        response = self.client.post("/api/v1/receipts?mode=preview", content=b"photo",
                                    headers={"Content-Type": "image/png"})
        self.assertEqual(response.status_code, 200)
        result = response.json()["data"]
        self.assertEqual(result["bill_item_amounts_vnd"], [124074125, 15699175])
        self.assertEqual(result["transaction"]["total_amount_vnd"], 139773300)
        rate.assert_called_once_with("USD")

    @patch("ai.openai_responses.httpx.post", return_value=openai_response())
    def test_openai_preview_reconciles_proportional_adjustment(self, post):
        for total, expected in ((245000, [125000, 120000]), (269500, [137500, 132000])):
            response = self.suggest(self.scan(total)["draft_token"])
            self.assertEqual(response.status_code, 200)
            rows = response.json()["data"]["shares"]
            self.assertEqual([row["amount_vnd"] for row in rows], expected)
            self.assertEqual(rows[0]["items"], ["Beef Pho", "Iced Coffee", "Spring Rolls (1/2)"])
            self.assertEqual(rows[0]["note"], "Chia Beef Pho")
        request = post.call_args.kwargs["json"]
        self.assertEqual(request["model"], "gpt-6-luna")
        self.assertFalse(request["store"])
        self.assertTrue(request["text"]["format"]["strict"])
        context = json.loads(request["input"])
        self.assertEqual(context["receipt_ocr"], "Beef Pho 65000")
        self.assertEqual([person["name"] for person in context["participants"]], ["Minh", "Nam"])
        self.assertEqual(context["description"], PROMPT)
        self.assertNotIn(str(FRIEND), request["input"])

    @patch("ai.openai_responses.httpx.post")
    def test_mismatched_prompt_and_invalid_model_assignments_require_clarification(self, post):
        token = self.scan()["draft_token"]
        self.assertEqual(self.suggest(token, (UUID(int=99), OTHER)).status_code, 403)
        post.assert_not_called()
        post.return_value = openai_response([], "Không tìm thấy pizza trên hóa đơn.")
        response = self.suggest(token, prompt="Nam had pizza.")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["message"], "Không tìm thấy pizza trên hóa đơn.")
        for invalid in ([[], *ASSIGNMENTS[1:]], [[5], *ASSIGNMENTS[1:]], ASSIGNMENTS[:-1]):
            post.return_value = openai_response(invalid)
            response = self.suggest(token)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["error"]["code"], "bill_prompt_mismatch")
        post.side_effect = httpx.ConnectError("offline")
        self.assertEqual(self.suggest(token).status_code, 503)

    @patch("ai.openai_responses.httpx.post")
    @patch("backend.account_db.profile", return_value={"display_name": "Owner"})
    @patch("backend.bill_shares.send_bill")
    def test_confirmation_sends_approved_amounts_and_notes_for_friends_only(self, send, profile, post):
        post.return_value = openai_response([[0, 1], [2], [1], [2], [1, 2]])
        token = self.scan()["draft_token"]
        response = self.suggest(token, (USER, FRIEND, OTHER))
        self.assertEqual(response.status_code, 200)
        preview = response.json()["data"]
        self.assertEqual(preview["shares"][0]["amount_vnd"], 32500)
        self.assertFalse(preview["shares"][0]["receives_request"])
        send.assert_not_called()
        path = "/api/v1/bill-shares/send"
        self.assertEqual(self.client.post(path, json={"draft_token": token}).status_code, 409)
        self.assertEqual(self.client.post(path, json={"draft_token": preview["approval_token"] + "!"}).status_code, 409)
        with patch("backend.account_db.session_user", return_value=OTHER):
            self.assertEqual(self.client.post(path, json={"draft_token": preview["approval_token"]}).status_code, 409)
        send.assert_not_called()
        response = self.client.post(path, json={"draft_token": preview["approval_token"]})
        self.assertEqual(response.status_code, 204)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[3], {FRIEND: (92500, "Chia Beef Pho"), OTHER: (120000, "Chia Chicken Pho")})
        snapshot = send.call_args.args[4]
        self.assertEqual(snapshot["total_vnd"], 245000)
        self.assertEqual(snapshot["shares"], preview["shares"])

    def test_split_keeps_exact_total_including_a_one_dong_remainder(self):
        self.assertEqual(split_bill([5], 7, [USER, FRIEND], [[USER, FRIEND]]), {USER: 4, FRIEND: 3})

    @patch("backend.bill_share_db.connect")
    @patch("backend.bill_shares.send_bill")
    @patch("ai.openai_responses.httpx.post", return_value=openai_response())
    def test_save_reviewed_split_before_sending_and_remove_only_saved_record(self, post, send, connect):
        token = self.suggest(self.scan()["draft_token"]).json()["data"]["approval_token"]
        path = "/api/v1/bill-shares/records"
        connection = connect.return_value.__enter__.return_value
        record_id = UUID(int=71)
        created_at = "2026-12-03T03:00:00Z"
        connection.execute.return_value.fetchone.return_value = {"id": record_id, "created_at": created_at}
        saved = self.client.post(path, json={"draft_token": token})
        self.assertEqual(saved.status_code, 200)
        sql, (owner, share_id, document) = connection.execute.call_args.args
        self.assertIn("ON CONFLICT (owner_id, id)", sql)
        self.assertEqual(owner, USER)
        self.assertIsInstance(share_id, UUID)
        self.assertEqual(document.obj["total_vnd"], 245000)
        self.assertEqual(document.obj["shares"][0]["amount_vnd"], 125000)
        self.assertEqual(document.obj["shares"][1]["note"], "Chia Chicken Pho")
        send.assert_not_called()
        connect.reset_mock()
        with patch("backend.account_db.session_user", return_value=OTHER):
            self.assertEqual(self.client.post(path, json={"draft_token": token}).status_code, 409)
        connect.assert_not_called()

        summary = {"id": record_id, "created_at": created_at, "merchant_name": "Pho", "total_vnd": 245000}
        connection.execute.return_value.fetchall.return_value = [summary]
        self.assertEqual(self.client.get(path).json()["data"][0]["total_vnd"], 245000)
        connection.execute.return_value.fetchone.return_value = {
            "id": record_id, "created_at": created_at, "snapshot": document.obj,
        }
        detail = self.client.get(f"{path}/{record_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["data"]["shares"][1]["amount_vnd"], 120000)
        send.assert_not_called()
        connection.execute.return_value.rowcount = 1
        self.assertEqual(self.client.delete(f"{path}/{record_id}").status_code, 204)
        sql, params = connection.execute.call_args.args
        self.assertIn("DELETE FROM receipt_app.bill_records WHERE owner_id = %s AND id = %s", sql)
        self.assertEqual(params, (USER, record_id))
        connection.execute.return_value.rowcount = 0
        self.assertEqual(self.client.delete(f"{path}/{record_id}").status_code, 404)

    @patch("backend.bill_share_db.connect")
    def test_new_delivery_saves_the_review_once_in_the_same_transaction(self, connect):
        connection = connect.return_value.__enter__.return_value
        share_id = UUID(int=109)
        payments = {FRIEND: (125000, "Chia Beef Pho")}
        snapshot = {"total_vnd": 125000, "merchant_name": "Pho"}
        connection.execute.side_effect = [MagicMock(rowcount=1), MagicMock(rowcount=1), MagicMock()]
        send_bill("test", USER, share_id, payments, snapshot)
        connect.assert_called_once_with("test")
        ledger, delivery, record = connection.execute.call_args_list
        self.assertIn("INSERT INTO receipt_app.bill_shares", ledger.args[0])
        self.assertIn("INSERT INTO receipt_app.payment_requests", delivery.args[0])
        self.assertIn("INSERT INTO receipt_app.bill_records", record.args[0])
        self.assertEqual(record.args[1][:2], (USER, share_id))
        self.assertEqual(record.args[1][2].obj, snapshot)

    @patch("backend.bill_share_db.connect")
    def test_batch_delivery_reuses_an_identical_send_and_rejects_an_incomplete_batch(self, connect):
        transaction = connect.return_value
        connection = transaction.__enter__.return_value
        share_id = UUID(int=109)
        shares = {FRIEND: (125000, "Chia Beef Pho"), OTHER: (120000, "Chia Chicken Pho")}
        snapshot = {"total_vnd": 245000}
        connection.execute.side_effect = [MagicMock(rowcount=1), MagicMock(rowcount=1)]
        with self.assertRaisesRegex(BillDeliveryError, "bill_delivery_unavailable"):
            send_bill("test", USER, share_id, shares, snapshot)
        self.assertIs(transaction.__exit__.call_args.args[0], BillDeliveryError)
        self.assertEqual(connection.execute.call_count, 2)
        self.assertEqual(connection.execute.call_args_list[1].args[1][3], ["Chia Beef Pho", "Chia Chicken Pho"])
        digest = connection.execute.call_args_list[0].args[1][2]
        connection.execute.reset_mock()
        connection.execute.side_effect = [MagicMock(rowcount=0), MagicMock(fetchone=lambda: {"request_digest": digest})]
        send_bill("test", USER, share_id, shares, snapshot)
        self.assertEqual(connection.execute.call_count, 2)
        connection.execute.side_effect = [
            MagicMock(rowcount=0), MagicMock(fetchone=lambda: {"request_digest": digest}),
        ]
        with self.assertRaisesRegex(BillDeliveryError, "bill_already_sent"):
            send_bill("test", USER, share_id, {**shares, FRIEND: (125000, "Changed note")}, snapshot)
