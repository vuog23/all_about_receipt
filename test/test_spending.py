from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

from psycopg import OperationalError

from backend.exchange_rates import ExchangeRateError
from backend.receipt_drafts import account_owner
from backend.spending import summarize_spending
from test.workspace_fixture import USER, workspace_client


def receipt(number, day, total, *, currency="VND", vnd=None, tag="Food & Drinks",
            time="12:00", item="Cơm gà", merchant="Quán A"):
    return {
        "id": UUID(int=number),
        "spend_date": date(2026, 11, day),
        "tag": tag,
        "transaction": {
            "merchant_name": merchant, "transaction_time": time,
            "total_amount": total, "currency": currency, "total_amount_vnd": vnd,
            "items": [{"name": item}],
        },
    }


class SpendingTests(TestCase):
    def setUp(self):
        self.client = workspace_client(database_url="test")
        self.enterContext(patch("backend.account_db.session_user", return_value=USER))
        self.path = "/api/v1/spending?month=2026-11"

    @patch("backend.spending.get_vnd_rate", side_effect=ExchangeRateError)
    @patch("backend.main.db", autospec=True)
    def test_aggregates_saved_transactions_for_this_browser_and_month(self, database, rate):
        self.client.get("/spending")
        database.spending_receipts.return_value = [
            receipt(6, 30, -20000),
            receipt(5, 22, 2.50, currency="USD", vnd=65000, item="Cà phê sữa"),
            receipt(4, 15, 3, currency="EUR", tag=None),
            receipt(3, 8, 100000, tag="Groceries", merchant="Siêu thị B"),
            receipt(2, 5, 35000, time="07:40"),
            receipt(1, 1, 50000, time=None),
        ]
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        database.spending_receipts.assert_called_once_with(
            "test", account_owner(USER), "2026-11"
        )
        data = response.json()["data"]
        self.assertEqual((data["total_vnd"], data["receipt_count"], data["excluded_count"]),
                         (230000, 6, 0))
        self.assertEqual(data["pending_conversion_count"], 1)
        rate.assert_called_once_with("EUR")
        self.assertEqual(data["categories"], [
            {"name": "Food & Drinks", "total_vnd": 130000},
            {"name": "Groceries", "total_vnd": 100000},
        ])
        self.assertEqual([week["total_vnd"] for week in data["weeks"]],
                         [85000, 100000, 0, 65000, -20000])
        self.assertEqual(data["top_merchants"][0], {"name": "Quán A", "total_vnd": 130000})
        self.assertEqual(data["recent"][2]["currency"], "EUR")
        self.assertEqual(data["recent"][2]["total_amount"], 3)

    @patch("backend.main.db", autospec=True)
    def test_requires_account_session_and_reports_storage_error(self, database):
        guest = workspace_client(signed_in=False)
        response = guest.get(self.path)
        self.assertEqual(response.status_code, 401)
        database.spending_receipts.assert_not_called()

        self.client.get("/spending")
        database.spending_receipts.side_effect = OperationalError
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "storage_unavailable")

    def test_rejects_invalid_month(self):
        for month in ("2026-13", "2026-1", "0000-12"):
            with self.subTest(month=month):
                self.assertEqual(self.client.get(f"/api/v1/spending?month={month}").status_code, 422)

    def test_limits_recent_to_30_without_limiting_totals(self):
        rows = [receipt(37, 2, None)]
        rows += [receipt(number, 2, 5000, time="18:30") for number in range(36, 0, -1)]
        data = summarize_spending(rows, date(2026, 11, 1))
        self.assertEqual([entry.id.int for entry in data.recent], list(range(36, 6, -1)))
        self.assertEqual(data.total_vnd, 180000)
        self.assertEqual(data.receipt_count, 37)

    def test_reports_unconfigured_storage(self):
        client = workspace_client(database_url="")
        response = client.get(self.path)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "auth_unavailable")

    @patch("backend.spending.get_vnd_rate")
    @patch("backend.main.db.spending_receipts")
    def test_all_time_converts_missing_foreign_values_and_omits_unknown_totals(self, read, rate):
        rate.return_value = Decimal(25000), "2026-12-02"
        self.client.get("/spending")
        read.return_value = [
            dict(receipt(4, 20, 10000), spend_date=date(2026, 12, 1)),
            receipt(3, 19, 2, currency="USD", tag=None),
            receipt(2, 18, 1.25, currency="USD"),
            receipt(1, 17, None),
        ]
        response = self.client.get("/api/v1/spending")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(read.call_args.args[2])
        rate.assert_called_once_with("USD")
        data = response.json()["data"]
        self.assertEqual((data["total_vnd"], data["receipt_count"], data["excluded_count"]),
                         (91250, 4, 1))
        self.assertEqual([row["total_vnd"] for row in data["recent"]], [10000, 50000, 31250])
        self.assertEqual(data["months"], [
            {"name": "11/2026", "total_vnd": 81250},
            {"name": "12/2026", "total_vnd": 10000},
        ])

    def test_keeps_known_amount_when_currency_is_unknown(self):
        data = summarize_spending(
            [receipt(1, 2, 9000, currency=None)], None,
        )
        self.assertEqual(data.excluded_count, 0)
        self.assertEqual(data.pending_conversion_count, 1)
        self.assertEqual(data.recent[0].total_amount, 9000)
        self.assertIsNone(data.recent[0].total_vnd)
