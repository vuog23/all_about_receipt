import unittest
from hashlib import sha256
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import cv2
import httpx
import numpy as np
from fastapi.testclient import TestClient

from backend.auth import ACCOUNT_COOKIE, CALLBACK, PKCE_COOKIE, challenge
from backend.main import create_app
from backend.receipts import ReceiptScan

ORIGIN = "http://testserver"
USER = UUID(int=11)
FRIEND = UUID(int=22)
EMAIL = "a@example.test"
PASSWORD = "example password"
PROVIDER_SESSION = {"access_token": "fixture-only", "user": {"id": str(USER), "email_confirmed_at": "verified"}}
PROVIDER_REQUEST = httpx.Request("POST", "https://example.supabase.co/auth/v1/token")


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(create_app(
            database_url="test", jev_key="", supabase_url="https://example.supabase.co",
            supabase_key="fixture", app_origin=ORIGIN,
        ), headers={"Origin": ORIGIN})

    def test_account_page_and_cross_origin_mutation(self):
        self.assertEqual(self.client.get("/account").status_code, 200)
        response = self.client.post("/api/v1/auth/login", headers={"Origin": "https://other.test"},
                                    json={"email": "a@example.test", "password": "example password"})
        self.assertEqual(response.status_code, 403)

    def test_loopback_account_page_opens_on_the_configured_callback_origin(self):
        origin = "http://localhost:8000"
        alias = "http://127.0.0.1:8000"
        with TestClient(create_app(
            database_url="test", jev_key="", supabase_url="https://example.supabase.co",
            supabase_key="fixture", app_origin=origin,
        ), base_url=alias) as client:
            response = client.get("/account", follow_redirects=False)
            self.assertEqual(response.status_code, 307)
            self.assertEqual(response.headers["location"], f"{origin}/account")
            self.assertNotIn("set-cookie", response.headers)
            self.assertEqual(client.post("/api/v1/auth/google", headers={"Origin": alias}).status_code, 403)
            response = client.post(f"{origin}/api/v1/auth/google", headers={"Origin": origin})
            self.assertEqual(response.status_code, 200)
            redirect_to = parse_qs(urlsplit(response.json()["data"]).query)["redirect_to"]
            self.assertEqual(redirect_to, [origin + CALLBACK])

    @patch("backend.auth.httpx.post")
    @patch("backend.account_db.start_session")
    def test_signup_confirmation_then_email_login(self, start, provider):
        provider.side_effect = [
            httpx.Response(200, json={"id": str(USER)}, request=PROVIDER_REQUEST),
            httpx.Response(200, json=PROVIDER_SESSION, request=PROVIDER_REQUEST),
        ]
        signup = self.client.post("/api/v1/auth/signup", json={"email": EMAIL, "password": PASSWORD})
        self.assertEqual(signup.json(), {"data": {"signed_in": False}})
        verifier = self.client.cookies[PKCE_COOKIE]
        self.assertEqual(provider.call_args.kwargs["params"], {"redirect_to": ORIGIN + CALLBACK})
        self.assertEqual(provider.call_args.kwargs["json"]["code_challenge"], challenge(verifier)["code_challenge"])
        start.assert_not_called()
        self.assertEqual(self.client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD}).status_code, 200)
        token = self.client.cookies[ACCOUNT_COOKIE]
        self.assertEqual(start.call_args.args[1:4], (USER, sha256(token.encode()).digest(), None))
        self.assertEqual(provider.call_args.kwargs["params"], {"grant_type": "password"})

    @patch("backend.auth.httpx.post")
    @patch("backend.account_db.start_session")
    def test_google_callback_requires_same_browser_and_keeps_provider_tokens_server_side(self, start, provider):
        provider.return_value = httpx.Response(200, json=PROVIDER_SESSION, request=PROVIDER_REQUEST)
        response = self.client.get(CALLBACK, params={"code": "fixture-code"}, follow_redirects=False)
        self.assertEqual(response.headers["location"], "/account?auth=failed")
        provider.assert_not_called()
        response = self.client.post("/api/v1/auth/google")
        verifier = self.client.cookies[PKCE_COOKIE]
        target = urlsplit(response.json()["data"])
        self.assertEqual((target.netloc, target.path), ("example.supabase.co", "/auth/v1/authorize"))
        self.assertEqual(parse_qs(target.query)["code_challenge"], [challenge(verifier)["code_challenge"]])
        response = self.client.get(CALLBACK, params={"code": "fixture-code"}, follow_redirects=False)
        self.assertEqual(response.headers["location"], "/")
        self.assertNotIn("fixture-only", str(response.headers))
        self.assertNotIn(PKCE_COOKIE, self.client.cookies)
        self.assertEqual(provider.call_args.kwargs["json"], {"auth_code": "fixture-code", "code_verifier": verifier})
        start.assert_called_once()

    @patch("backend.auth.httpx.post", return_value=httpx.Response(400))
    def test_login_rejection_returns_generic_error(self, provider):
        response = self.client.post("/api/v1/auth/login", json={"email": EMAIL, "password": PASSWORD})
        self.assertEqual(response.json()["error"]["code"], "invalid_credentials")
        self.assertNotIn(ACCOUNT_COOKIE, self.client.cookies)

    @patch("backend.account_db.end_session")
    @patch("backend.account_db.session_user", return_value=None)
    def test_revoked_session_never_falls_back_to_guest_receipts(self, session, end):
        self.client.cookies.set("receipt_session", "a" * 43)
        self.client.cookies.set(ACCOUNT_COOKIE, "z" * 43, domain="testserver.local", path="/")
        self.assertEqual(self.client.get("/api/v1/receipts").status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/logout").status_code, 204)
        end.assert_called_once_with("test", sha256(("z" * 43).encode()).digest())
        self.assertNotIn(ACCOUNT_COOKIE, self.client.cookies)

    def test_social_and_qr_require_sign_in(self):
        self.assertEqual(self.client.post("/api/v1/friends/search", json={"phone": "0912345678"}).status_code, 401)
        self.assertEqual(self.client.get(f"/api/v1/payments/{FRIEND}/qr").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/payment-requests").status_code, 401)

    def test_guest_can_only_reach_sign_in_and_auth_bootstrap(self):
        self.client.cookies.set("receipt_session", "a" * 43)
        for path in ("/", "/scan", "/spending", "/notifications", "/docs", "/redoc", "/openapi.json"):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=False)
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.headers["location"], "/account")
                self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.client.get("/account").status_code, 200)
        self.assertEqual(self.client.get("/assets/styles.css").status_code, 200)
        self.assertIsNone(self.client.get("/api/v1/account").json()["data"]["profile"])

    @patch("backend.receipt_routes.analyze_receipt")
    @patch("backend.main.db.spending_receipts")
    def test_guest_cannot_call_workspace_functions_directly(self, spending, analyze):
        self.client.cookies.set("receipt_session", "a" * 43)
        for method, path in [
            ("GET", "/api/v1/receipts"),
            ("POST", "/api/v1/receipts?mode=preview"),
            ("POST", "/api/v1/receipts/archive"),
            ("GET", "/api/v1/receipt-categories"),
            ("GET", "/api/v1/spending"),
            ("POST", "/api/v1/spending/persona"),
            ("PUT", "/api/v1/account"),
            ("POST", "/api/v1/bill-shares/assign"),
        ]:
            with self.subTest(method=method, path=path):
                response = self.client.request(method, path, content=b"img", headers={"Content-Type": "image/png"})
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["error"]["code"], "sign_in_required")
        spending.assert_not_called()
        analyze.assert_not_called()

    @patch("backend.account_db.session_user", return_value=USER)
    def test_send_payment_request_validates_amount_and_note_before_storage(self, session):
        self.client.cookies.set(ACCOUNT_COOKIE, "a" * 43)
        path = f"/api/v1/friends/{FRIEND}/payment-requests/{UUID(int=42)}"
        for payload in (
            {"amount_vnd": 0}, {"amount_vnd": 10**13}, {"amount_vnd": "1000"}, {"amount_vnd": 1.25},
            {"amount_vnd": 1000, "note": "a" * 26}, {"amount_vnd": 1000, "note": "☕"},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.put(path, json=payload).status_code, 422)

    @patch("backend.account_db.allow_social_action", return_value=True)
    @patch("backend.account_db.create_payment_request", side_effect=["sent", "sent", "unavailable", "conflict"])
    @patch("backend.account_db.session_user", return_value=USER)
    def test_send_payment_request_uses_authenticated_sender_and_handles_retries(self, session, save, limit):
        self.client.cookies.set(ACCOUNT_COOKIE, "a" * 43)
        request_id = UUID(int=42)
        path = f"/api/v1/friends/{FRIEND}/payment-requests/{request_id}"
        for status in (204, 204, 409, 409):
            response = self.client.put(path, json={"amount_vnd": 150000, "note": " Tiền cà phê "})
            self.assertEqual(response.status_code, status)
        self.assertEqual(response.json()["error"]["code"], "payment_request_conflict")
        save.assert_called_with("test", USER, FRIEND, request_id, 150000, "Tiền cà phê")
        limit.return_value = False
        self.assertEqual(self.client.put(path, json={"amount_vnd": 1}).status_code, 429)
        self.assertEqual(save.call_count, 4)

    @patch("backend.account_db.received_payment_requests")
    @patch("backend.account_db.session_user", return_value=FRIEND)
    def test_payment_request_qr_is_read_from_the_recipient_inbox(self, session, inbox):
        self.client.cookies.set(ACCOUNT_COOKIE, "a" * 43)
        request_id = UUID(int=42)
        note = "Tiền cà phê"
        row = {
            "id": request_id, "sender_name": "Bạn", "amount_vnd": 150000, "note": note,
            "created_at": "2026-12-03T12:00:00Z", "bank_bin": "970403", "bank_account": "0011012345678",
        }
        inbox.side_effect = [[row], [row], []]
        result = self.client.get("/api/v1/payment-requests").json()["data"]
        self.assertEqual(result[0]["note"], note)
        self.assertNotIn("bank_account", result[0])
        inbox.assert_called_once_with("test", FRIEND)
        path = f"/api/v1/payment-requests/{request_id}/qr"
        response = self.client.get(path)
        self.assertEqual(response.headers["content-type"], "image/png")
        image = cv2.imdecode(np.frombuffer(response.content, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(image)
        self.assertTrue(decoded.startswith("000201010212"))
        self.assertIn("530370454061500005802VN62150811Tien ca phe6304", decoded)
        inbox.assert_called_with("test", FRIEND, request_id)
        session.return_value = USER
        self.assertEqual(self.client.get(path).status_code, 404)
        inbox.assert_called_with("test", USER, request_id)

    def test_receipt_workspace_uses_account_identity_across_browsers(self):
        with (
            patch("backend.account_db.session_user", side_effect=[USER, USER, USER, USER, FRIEND, FRIEND]),
            patch("backend.db.list_receipts", return_value=[]) as history,
            patch("backend.db.spending_receipts", return_value=[]) as spending,
        ):
            for token in ("a" * 43, "b" * 43, "c" * 43):
                self.client.cookies.set("account_session", token)
                self.assertEqual(self.client.get("/api/v1/receipts").status_code, 200)
                self.assertEqual(self.client.get("/api/v1/spending").status_code, 200)
        first, second, third = [call.args[1] for call in history.call_args_list]
        self.assertEqual(first, second)
        self.assertNotEqual(first, third)
        self.assertEqual([call.args[1] for call in spending.call_args_list], [first, second, third])

    @patch("backend.db.get_receipt")
    @patch("backend.db.save_receipt")
    @patch("backend.receipt_routes.analyze_receipt")
    @patch("backend.account_db.session_user", side_effect=[USER, USER, FRIEND])
    def test_upload_and_detail_use_the_same_account_scope(self, session, analyze, save, detail):
        self.client.cookies.set(ACCOUNT_COOKIE, "a" * 43)
        analyze.return_value = ReceiptScan.model_validate({
            "rows": [{"id": "r1", "text": "Total VND 40000"}],
            "transaction": {
                "merchant_name": None, "transaction_date": None, "transaction_time": None,
                "items": [], "total_amount": 40000, "currency": "VND",
            },
            "validation": {
                "status": "insufficient_data", "items_sum": None, "discount_amount": None,
                "tax_amount": None, "calculated_total": None, "difference": None,
            },
        })
        receipt_id = UUID(int=123)
        record = {**analyze.return_value.model_dump(), "id": receipt_id, "created_at": "2026-12-03T12:00:00Z"}
        save.return_value = record
        response = self.client.post("/api/v1/receipts?mode=archive", content=b"image",
                                    headers={"Content-Type": "image/png"})
        self.assertEqual(response.status_code, 201)
        self.assertNotIn("set-cookie", response.headers)
        original_owner = save.call_args.args[1]
        detail.side_effect = lambda _, owner, __: record if owner == original_owner else None
        for token, status in (("b" * 43, 200), ("c" * 43, 404)):
            self.client.cookies.set(ACCOUNT_COOKIE, token)
            self.assertEqual(self.client.get(f"/api/v1/receipts/{receipt_id}").status_code, status)

    @patch("backend.account_db.allow_social_action", return_value=True)
    @patch("backend.account_db.find_by_phone")
    @patch("backend.account_db.session_user", return_value=USER)
    def test_search_normalizes_exact_phone_and_omits_private_fields(self, session, search, limits):
        self.client.cookies.set(ACCOUNT_COOKIE, "a" * 43)
        search.return_value = [{"user_id": FRIEND, "display_name": "Bạn", "bank_account": "001"}]
        response = self.client.post("/api/v1/friends/search", json={"phone": "0912 345 678"})
        self.assertEqual(response.json(), {"data": [{"user_id": str(FRIEND), "display_name": "Bạn"}]})
        search.assert_called_once_with("test", USER, "+84912345678")
        self.assertEqual(self.client.post("/api/v1/friends/search", json={"phone": "0912"}).status_code, 422)
        limits.return_value = False
        self.assertEqual(self.client.post("/api/v1/friends/search", json={"phone": "0912345678"}).status_code, 429)
        search.assert_called_once()

    @patch("backend.account_db.allow_social_action", return_value=True)
    @patch("backend.account_db.request_friend", return_value=True)
    @patch("backend.account_db.accept_friend", side_effect=[False, True])
    @patch("backend.account_db.remove_friend")
    @patch("backend.account_db.session_user", side_effect=[USER, USER, USER, FRIEND, FRIEND])
    def test_friend_request_and_recipient_acceptance(self, session, remove, accept, send, limit):
        self.client.cookies.set(ACCOUNT_COOKIE, "a" * 43)
        self.assertEqual(self.client.post(f"/api/v1/friends/{USER}").status_code, 422)
        self.assertEqual(self.client.post(f"/api/v1/friends/{FRIEND}").status_code, 204)
        send.assert_called_once_with("test", USER, FRIEND)
        self.assertEqual(self.client.put(f"/api/v1/friends/{FRIEND}").status_code, 404)
        self.assertEqual(self.client.put(f"/api/v1/friends/{USER}").status_code, 204)
        self.assertEqual(accept.call_args.args, ("test", FRIEND, USER))
        self.assertEqual(self.client.delete(f"/api/v1/friends/{USER}").status_code, 204)
        remove.assert_called_once_with("test", FRIEND, USER)

    @patch("backend.account_db.payment_details")
    @patch("backend.account_db.session_user", return_value=USER)
    def test_qr_round_trips_static_vietqr_and_denies_unavailable_recipient(self, session, payment):
        self.client.cookies.set(ACCOUNT_COOKIE, "a" * 43)
        payment.side_effect = [{"bank_bin": "970403", "bank_account": "0011012345678"}, None]
        response = self.client.get(f"/api/v1/payments/{USER}/qr")
        self.assertEqual(response.headers["content-type"], "image/png")
        image = cv2.imdecode(np.frombuffer(response.content, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(image)
        self.assertEqual(
            decoded, "00020101021138570010A00000072701270006970403011300110123456780208QRIBFTTA53037045802VN63049E6F",
        )
        self.assertEqual(self.client.get(f"/api/v1/payments/{FRIEND}/qr").status_code, 404)
        self.assertEqual(payment.call_args.args, ("test", USER, FRIEND))
