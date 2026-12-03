import json
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import UUID

import httpx

from ai.persona.spending import SpendingProfile, spending_pattern
from backend.persona_db import PersonaRefreshInProgress, daily_profile
from backend.receipt_drafts import account_owner
from test.test_spending import receipt
from test.workspace_fixture import USER, workspace_client

PATH = "/api/v1/spending/persona?month=2026-11"
ORIGIN = {"Origin": "http://testserver"}
PROFILE = {
    "title": "Tín đồ ẩm thực",
    "description": "Ăn uống dẫn đầu, tiếp theo là giải trí và mua sắm.",
}


def generated_profile(content=PROFILE):
    return httpx.Response(200, request=httpx.Request("POST", "https://api.openai.com/v1/responses"), json={
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(content)}]}],
    })


class SpendingPersonaTests(TestCase):
    def setUp(self):
        self.client = workspace_client(openai_key="fixture")
        self.enterContext(patch("backend.account_db.session_user", return_value=USER))
        self.enterContext(patch("backend.main.daily_profile", side_effect=lambda url, owner, month, generate: generate()))

    def test_rounding_is_exact_and_only_three_named_tags_are_ranked(self):
        pattern = spending_pattern([
            ("Shopping", 1), ("Groceries", 1), ("Travel", 1), ("Healthcare", 1),
            ("Transportation", 1), ("Pets", 1), ("Housing", -20),
        ])
        self.assertEqual([(row.tag, row.share_tenths) for row in pattern], [
            ("Groceries", 167), ("Healthcare", 167), ("Pets", 166), (None, 500),
        ])
        self.assertEqual(sum(row.share_tenths for row in pattern), 1000)
        self.assertEqual(spending_pattern([("Travel", -1)]), [])

    @patch("httpx.post", return_value=generated_profile())
    @patch("backend.main.db.spending_receipts")
    def test_chart_and_profile_use_the_same_owned_period(self, read, openai):
        read.return_value = [
            receipt(1, 1, 700, merchant="Private shop", item="Private item"),
            receipt(2, 2, -50),
            receipt(3, 3, 200, tag="Entertainment"),
            receipt(4, 4, 100, tag="Shopping"),
            receipt(5, 5, 30, tag="Other"),
            receipt(6, 6, 20, tag=None),
            receipt(7, 7, -200, tag="Housing"),
            receipt(8, 8, 900, tag="Travel", currency=None),
        ]
        expected = [
            {"tag": "Food & Drinks", "share_tenths": 650},
            {"tag": "Entertainment", "share_tenths": 200},
            {"tag": "Shopping", "share_tenths": 100},
            {"tag": None, "share_tenths": 50},
        ]
        data = self.client.get("/api/v1/spending?month=2026-11").json()["data"]
        self.assertEqual(data.get("persona"), expected)
        openai.assert_not_called()

        self.assertTrue(data["persona_token"])
        response = self.client.post(PATH, headers=ORIGIN, json={"persona_token": data["persona_token"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"], {"profile": PROFILE, "pattern": expected})
        self.assertEqual(response.headers["cache-control"], "no-store")
        read.assert_called_once_with("fixture", account_owner(USER), "2026-11")
        payload = openai.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "gpt-6-luna")
        self.assertFalse(payload["store"])
        self.assertEqual(json.loads(payload["input"]), [
            {"tag": row["tag"], "share_percent": row["share_tenths"] / 10}
            for row in expected[:3]
        ])

    @patch("httpx.post")
    @patch("backend.main.db.spending_receipts", return_value=[
        receipt(1, 1, 100, tag="Other"),
        receipt(2, 2, -20),
    ])
    def test_uncategorized_spending_keeps_chart_without_generating(self, read, openai):
        response = self.client.post(PATH, headers=ORIGIN)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"], {
            "profile": None, "pattern": [{"tag": None, "share_tenths": 1000}],
        })
        openai.assert_not_called()

    @patch("httpx.post", return_value=generated_profile())
    @patch("backend.main.db.spending_receipts")
    def test_another_accounts_snapshot_cannot_supply_the_persona_inputs(self, read, openai):
        read.return_value = [receipt(1, 1, 100, tag="Shopping")]
        token = self.client.get("/api/v1/spending?month=2026-11").json()["data"]["persona_token"]
        read.return_value = [receipt(1, 1, 100, tag="Travel")]
        with patch("backend.account_db.session_user", return_value=UUID(int=42)):
            response = self.client.post(PATH, headers=ORIGIN, json={"persona_token": token})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["data"]["pattern"], [{"tag": "Travel", "share_tenths": 1000}])
        read.assert_called_with("fixture", account_owner(UUID(int=42)), "2026-11")

    @patch("httpx.post")
    @patch("backend.main.db.spending_receipts")
    def test_generation_requires_same_origin_and_valid_month(self, read, openai):
        self.assertEqual(self.client.post(PATH, headers={"Origin": "https://other.test"}).status_code, 403)
        self.assertEqual(self.client.post(PATH.replace("2026-11", "0000-11"), headers=ORIGIN).status_code, 422)
        read.assert_not_called()
        openai.assert_not_called()

    @patch("httpx.post", return_value=generated_profile({"title": " ", "description": " "}))
    @patch("backend.main.db.spending_receipts", return_value=[receipt(1, 1, 100)])
    def test_invalid_model_copy_is_a_retryable_error(self, read, openai):
        response = self.client.post(PATH, headers=ORIGIN)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "persona_unavailable")
        self.assertEqual(self.client.get("/api/v1/spending").json()["data"]["persona"], [
            {"tag": "Food & Drinks", "share_tenths": 1000},
        ])

    @patch("httpx.post")
    @patch("backend.main.db.spending_receipts", return_value=[receipt(1, 1, 100)])
    def test_missing_openai_key_leaves_spending_data_available(self, read, openai):
        client = workspace_client()
        client.get("/spending")
        self.assertEqual(client.get("/api/v1/spending").status_code, 200)
        response = client.post(PATH, headers=ORIGIN)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "persona_not_configured")
        openai.assert_not_called()


class DailyPortraitTests(TestCase):
    def setUp(self):
        connect = self.enterContext(patch("backend.persona_db.connect"))
        self.connection = connect.return_value.__enter__.return_value
        self.generate = Mock(return_value=SpendingProfile.model_validate(PROFILE))
        self.owner = account_owner(USER)

    def test_fresh_profile_skips_generation(self):
        self.connection.execute.return_value.fetchone.return_value = {"profile": PROFILE}
        result = daily_profile("db", self.owner, "2026-11", self.generate)
        self.assertEqual(result.model_dump(), PROFILE)
        sql, key = self.connection.execute.call_args.args
        self.assertIn("interval '24 hours'", sql)
        self.assertEqual(key, (self.owner, "2026-11"))
        self.connection.execute.assert_called_once()
        self.generate.assert_not_called()

    def test_missing_or_expired_profile_is_refreshed_and_saved(self):
        execute = self.connection.execute
        execute.return_value.fetchone.side_effect = [None, {"acquired": True}, None]
        result = daily_profile("db", self.owner, None, self.generate)
        self.assertEqual(result.model_dump(), PROFILE)
        self.generate.assert_called_once_with()
        sql, values = execute.call_args.args
        self.assertIn("ON CONFLICT (owner_key, period) DO UPDATE", sql)
        self.assertEqual(values[:2], (self.owner, "all"))
        self.assertEqual(values[2].obj, PROFILE)

    def test_a_second_request_does_not_generate_while_refresh_is_in_progress(self):
        self.connection.execute.return_value.fetchone.side_effect = [None, {"acquired": False}]
        with self.assertRaises(PersonaRefreshInProgress):
            daily_profile("db", self.owner, None, self.generate)
        self.generate.assert_not_called()
