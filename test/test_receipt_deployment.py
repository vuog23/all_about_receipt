"""Verify the hosted upload, worker authorization and draft boundary."""

import os
from unittest import TestCase
from unittest.mock import patch

import httpx
import psycopg
from fastapi.testclient import TestClient

from ai.ocr.receipt_scanner import OCRRuntimeError
from backend.main import create_app
from backend.receipt_worker import ReceiptWorker, WorkerBusy, create_worker
from backend.receipts import ReceiptRejected, ReceiptScan
from test.workspace_fixture import ORIGIN, TOKEN, USER


class ReceiptDeploymentTests(TestCase):
    def test_vercel_container_scans_in_process_with_hosted_upload_limit(self):
        configuration = {"VERCEL": "1", "RECEIPT_OCR_IN_PROCESS": "1", "RECEIPT_WORKER_URL": "",
                         "RECEIPT_WORKER_TOKEN": "", "RECEIPT_DRAFT_SECRET": "stable-draft-key"}
        with patch.dict(os.environ, configuration):
            client = TestClient(create_app(database_url="fixture", supabase_url="https://test.supabase.co",
                                           supabase_key="fixture", app_origin=ORIGIN),
                                headers={"Origin": ORIGIN}, cookies={"account_session": TOKEN})

        with (
            patch("backend.account_db.session_user", return_value=USER),
            patch("backend.receipt_routes.analyze_receipt", return_value=ReceiptScan(rows=[])) as analyze,
        ):
            self.assertIn('content="4000000"', client.get("/scan").text)
            self.assertEqual(client.post("/api/v1/receipts", content=b"photo", headers={
                "Content-Type": "image/jpeg", "Content-Length": "4000001",
            }).status_code, 413)
            analyze.assert_not_called()
            scan = client.post("/api/v1/receipts", content=b"photo", headers={"Content-Type": "image/jpeg"})
            self.assertEqual(scan.status_code, 200)
            analyze.assert_called_once()
            self.assertEqual(analyze.call_args.args[0], b"photo")

    def test_vercel_requires_remote_worker_and_stable_draft_secret(self):
        with patch.dict(os.environ, {"VERCEL": "1", "RECEIPT_WORKER_URL": "",
                                     "RECEIPT_WORKER_TOKEN": "", "RECEIPT_DRAFT_SECRET": ""}):
            with self.assertRaisesRegex(ValueError, "RECEIPT_WORKER_URL"):
                create_app()
            with (
                patch.dict(os.environ, {"RECEIPT_WORKER_URL": "https://worker.example", "RECEIPT_WORKER_TOKEN": "key"}),
                self.assertRaisesRegex(ValueError, "RECEIPT_DRAFT_SECRET"),
            ):
                create_app()

    def test_hosted_upload_forwards_safe_fields_and_uses_shared_draft_key(self):
        configuration = {"VERCEL": "1", "RECEIPT_WORKER_URL": "https://worker.example",
                         "RECEIPT_WORKER_TOKEN": "worker-key", "RECEIPT_DRAFT_SECRET": "stable-draft-key"}
        app_args = {
            "database_url": "fixture", "supabase_url": "https://test.supabase.co",
            "supabase_key": "fixture", "app_origin": ORIGIN,
        }
        with patch.dict(os.environ, configuration):
            first, second = (TestClient(create_app(**app_args), headers={"Origin": ORIGIN},
                                        cookies={"account_session": TOKEN}) for _ in range(2))
        scan = ReceiptScan.model_validate({
            "rows": [], "transaction": {"merchant_name": "Store", "transaction_date": None,
                                        "transaction_time": None, "currency": "VND", "items": [],
                                        "total_amount": 50000},
        })
        reply = httpx.Response(200, json={"receipt": scan.model_dump(mode="json"), "evidence_selected": True},
                               request=httpx.Request("POST", "https://worker.example/analyze"))
        with (
            patch("backend.account_db.session_user", return_value=USER),
            patch("backend.receipt_worker.http_client.post", return_value=reply) as worker,
            patch("backend.receipt_routes.analyze_receipt") as local,
            patch("backend.db.save_receipt", side_effect=psycopg.OperationalError) as save,
        ):
            self.assertIn('content="4000000"', first.get("/scan").text)
            oversized = first.post("/api/v1/receipts", content=b"a", headers={
                "Content-Type": "image/jpeg", "Content-Length": "4000001",
            })
            self.assertEqual(oversized.status_code, 413)
            worker.assert_not_called()
            data = first.post("/api/v1/receipts", content=b"photo",
                              headers={"Content-Type": "image/jpeg"}).json()["data"]
            self.assertTrue(data["draft_token"])
            save.assert_not_called()
            # The second app can verify the first app's token and attempts the archive.
            result = second.post("/api/v1/receipts/archive", json={"draft_token": data["draft_token"]})
            self.assertEqual(result.status_code, 503)
            save.assert_called_once()
            self.assertTrue(save.call_args.args[3].transaction.ocr_evidence_selected)
            local.assert_not_called()
        worker.assert_called_once()
        self.assertEqual(worker.call_args.args, ("https://worker.example/analyze",))
        self.assertEqual(worker.call_args.kwargs["headers"], {
            "Content-Type": "image/jpeg", "Authorization": "Bearer worker-key",
        })
        self.assertEqual(worker.call_args.kwargs["content"], b"photo")
        self.assertEqual(worker.call_args.kwargs["params"], {"share": "true"})

    def test_worker_refuses_unauthorized_and_only_runs_analysis(self):
        worker = TestClient(create_worker(token="worker-key", openai_key="", jev_key=""))
        with patch("backend.receipt_worker.analyze_receipt", return_value=ReceiptScan(rows=[])) as analyze:
            self.assertEqual(worker.post("/analyze", content=b"photo").status_code, 401)
            authorized = {"Authorization": "Bearer worker-key", "Content-Type": "image/png"}
            self.assertEqual(worker.post("/analyze?share=true", content=b"photo", headers=authorized).status_code, 200)
            analyze.assert_called_once()
            self.assertTrue(analyze.call_args.kwargs["share"])

    def test_worker_failures_are_translated_for_the_workspace(self):
        worker = ReceiptWorker("https://worker.example", "key")
        request = httpx.Request("POST", "https://worker.example/analyze")
        for failure, expected in (
            (httpx.Response(422, request=request, json={"error": {"code": "severe_blur", "message": "Retake."}}),
             ReceiptRejected),
            (httpx.Response(503, request=request, json={"error": {"code": "scan_busy"}}), WorkerBusy),
            (httpx.Response(200, request=request, json={"unexpected": True}), OCRRuntimeError),
            (httpx.ConnectTimeout("unavailable"), OCRRuntimeError),
        ):
            with (
                self.subTest(failure=failure),
                patch("backend.receipt_worker.http_client.post", side_effect=[failure]) as post,
                self.assertRaises(expected),
            ):
                worker.analyze(b"photo", "image/png", share=False)
            post.assert_called_once()

    def test_worker_returns_readiness_and_rejects_missing_or_invalid_uploads(self):
        worker = TestClient(create_worker(token="key"))
        headers = {"Authorization": "Bearer key"}
        with patch("backend.receipt_worker.analyze_receipt") as analyze:
            self.assertEqual(worker.get("/health").json(), {"ok": True})
            self.assertEqual(worker.post("/analyze", headers=headers).status_code, 415)
            headers["Content-Type"] = "image/jpeg"
            self.assertEqual(worker.post("/analyze", headers=headers).status_code, 422)
            headers["Content-Length"] = "30000000"
            self.assertEqual(worker.post("/analyze", headers=headers, content=b"photo").status_code, 413)
            analyze.assert_not_called()
