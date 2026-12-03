"""Persist reviewed bill records and deliver approved payment requests."""

import json
from hashlib import sha256
from uuid import UUID, uuid5

from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from .db import connect


class BillDeliveryError(Exception):
    """The split cannot be delivered to every recipient."""


_SAVE_RECORD = """
    INSERT INTO receipt_app.bill_records (owner_id, id, snapshot)
    VALUES (%s, %s, %s)
    ON CONFLICT (owner_id, id) DO UPDATE SET snapshot = EXCLUDED.snapshot
    RETURNING id, created_at
"""


def save_bill_record(database_url: str, user: UUID, share_id: UUID, snapshot: dict) -> DictRow | None:
    with connect(database_url) as connection:
        return connection.execute(_SAVE_RECORD, (user, share_id, Jsonb(snapshot))).fetchone()


def list_bill_records(database_url: str, user: UUID, limit: int) -> list[DictRow]:
    with connect(database_url) as connection:
        return connection.execute(
            """
            SELECT id, created_at, snapshot->>'merchant_name' AS merchant_name,
                   (snapshot->>'total_vnd')::bigint AS total_vnd
            FROM receipt_app.bill_records WHERE owner_id = %s
            ORDER BY created_at DESC, id DESC LIMIT %s
            """,
            (user, limit),
        ).fetchall()


def get_bill_record(database_url: str, user: UUID, share_id: UUID) -> DictRow | None:
    with connect(database_url) as connection:
        return connection.execute(
            "SELECT id, created_at, snapshot FROM receipt_app.bill_records WHERE owner_id = %s AND id = %s",
            (user, share_id),
        ).fetchone()


def delete_bill_record(database_url: str, user: UUID, share_id: UUID) -> bool:
    with connect(database_url) as connection:
        return connection.execute(
            "DELETE FROM receipt_app.bill_records WHERE owner_id = %s AND id = %s",
            (user, share_id),
        ).rowcount == 1


def send_bill(
    database_url: str, user: UUID, share_id: UUID, payments: dict[UUID, tuple[int, str]], snapshot: dict,
) -> None:
    recipients = sorted(payments)
    amounts, notes = zip(*(payments[recipient] for recipient in recipients), strict=True)
    digest = sha256(json.dumps({str(recipient): payments[recipient] for recipient in recipients}).encode()).digest()
    with connect(database_url) as connection:
        inserted = connection.execute(
            """
            INSERT INTO receipt_app.bill_shares (sender_id, id, request_digest)
            VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
            """,
            (user, share_id, digest),
        ).rowcount
        if not inserted:
            prior = connection.execute(
                "SELECT request_digest FROM receipt_app.bill_shares WHERE sender_id = %s AND id = %s",
                (user, share_id),
            ).fetchone()
            if prior and prior["request_digest"] == digest:
                return
            raise BillDeliveryError("bill_already_sent")

        delivered = connection.execute(
            """
            INSERT INTO receipt_app.payment_requests
                (id, sender_id, recipient_id, amount_vnd, note, bank_bin, bank_account)
            SELECT request.id, p.user_id, request.recipient, request.amount, request.note, p.bank_bin, p.bank_account
            FROM unnest(%s::uuid[], %s::uuid[], %s::bigint[], %s::text[]) AS request(id, recipient, amount, note)
            JOIN receipt_app.profiles p ON p.user_id = %s AND p.bank_account IS NOT NULL
            JOIN receipt_app.friendships f ON f.first_user = least(p.user_id, request.recipient)
                AND f.second_user = greatest(p.user_id, request.recipient) AND f.accepted
            FOR SHARE OF p, f
            """,
            ([uuid5(share_id, f"{user}:{recipient}") for recipient in recipients], recipients, list(amounts), list(notes), user),
        ).rowcount
        if delivered != len(recipients):
            raise BillDeliveryError("bill_delivery_unavailable")
        connection.execute(_SAVE_RECORD, (user, share_id, Jsonb(snapshot)))
