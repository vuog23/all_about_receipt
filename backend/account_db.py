"""Database operations for signed-in members and their connections."""

from typing import Literal
from uuid import UUID

from .db import connect


def start_session(database_url: str, user: UUID, digest: bytes, previous: bytes | None, age: int):
    with connect(database_url) as connection:
        connection.execute("INSERT INTO receipt_app.profiles (user_id) VALUES (%s) ON CONFLICT DO NOTHING", (user,))
        connection.execute(
            "DELETE FROM receipt_app.account_sessions WHERE expires_at <= now() OR token_digest = %s",
            (previous,),
        )
        connection.execute(
            """
            INSERT INTO receipt_app.account_sessions (user_id, token_digest, expires_at)
            VALUES (%s, %s, now() + %s * interval '1 second')
            """,
            (user, digest, age),
        )


def session_user(database_url: str, digest: bytes) -> UUID | None:
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT user_id FROM receipt_app.account_sessions WHERE token_digest = %s AND expires_at > now()",
            (digest,),
        ).fetchone()
        return row["user_id"] if row else None


def end_session(database_url: str, digest: bytes):
    with connect(database_url) as connection:
        connection.execute("DELETE FROM receipt_app.account_sessions WHERE token_digest = %s", (digest,))


def profile(database_url: str, user: UUID):
    with connect(database_url) as connection:
        return connection.execute(
            """
            SELECT user_id, display_name, phone, bank_bin, bank_account
            FROM receipt_app.profiles WHERE user_id = %s
            """,
            (user,),
        ).fetchone()


def update_profile(database_url: str, user: UUID, display_name: str, phone: str | None,
                   bank_bin: str | None, bank_account: str | None):
    with connect(database_url) as connection:
        return connection.execute(
            """
            UPDATE receipt_app.profiles SET display_name = %s, phone = %s, bank_bin = %s, bank_account = %s
            WHERE user_id = %s RETURNING user_id, display_name, phone, bank_bin, bank_account
            """,
            (display_name, phone, bank_bin, bank_account, user),
        ).fetchone()


def allow_social_action(database_url: str, user: UUID) -> bool:
    with connect(database_url) as connection:
        row = connection.execute(
            """
            INSERT INTO receipt_app.social_limits AS quota (user_id, window_start, attempts)
            VALUES (%s, date_trunc('minute', now()), 1)
            ON CONFLICT (user_id) DO UPDATE
            SET attempts = CASE WHEN quota.window_start = EXCLUDED.window_start THEN quota.attempts + 1 ELSE 1 END,
                window_start = EXCLUDED.window_start
            WHERE quota.window_start <> EXCLUDED.window_start OR quota.attempts < 15
            RETURNING attempts
            """,
            (user,),
        ).fetchone()
        return row is not None


def find_by_phone(database_url: str, user: UUID, phone: str):
    with connect(database_url) as connection:
        return connection.execute(
            """
            SELECT user_id, display_name FROM receipt_app.profiles
            WHERE phone = %s AND user_id <> %s ORDER BY display_name, user_id LIMIT 20
            """,
            (phone, user),
        ).fetchall()


def friends(database_url: str, user: UUID):
    with connect(database_url) as connection:
        return connection.execute(
            """
            SELECT p.user_id, p.display_name,
                   CASE WHEN f.accepted THEN 'friend' WHEN f.requested_by = %s THEN 'outgoing'
                        ELSE 'incoming' END AS status,
                   f.accepted AND p.bank_account IS NOT NULL AS has_qr
            FROM receipt_app.friendships f
            JOIN receipt_app.profiles p ON p.user_id = CASE WHEN f.first_user = %s THEN f.second_user ELSE f.first_user END
            WHERE f.first_user = %s OR f.second_user = %s
            ORDER BY f.accepted, p.display_name, p.user_id
            """,
            (user, user, user, user),
        ).fetchall()


def request_friend(database_url: str, user: UUID, target: UUID) -> bool:
    first, second = sorted((user, target))
    with connect(database_url) as connection:
        return connection.execute(
            """
            INSERT INTO receipt_app.friendships (first_user, second_user, requested_by)
            SELECT %s, %s, %s FROM receipt_app.profiles p WHERE p.user_id = %s AND p.phone IS NOT NULL
            ON CONFLICT DO NOTHING
            """,
            (first, second, user, target),
        ).rowcount == 1


def accept_friend(database_url: str, user: UUID, target: UUID) -> bool:
    first, second = sorted((user, target))
    with connect(database_url) as connection:
        return connection.execute(
            """
            UPDATE receipt_app.friendships SET accepted = true
            WHERE first_user = %s AND second_user = %s AND requested_by = %s
            """,
            (first, second, target),
        ).rowcount == 1


def remove_friend(database_url: str, user: UUID, target: UUID):
    with connect(database_url) as connection:
        connection.execute(
            "DELETE FROM receipt_app.friendships WHERE first_user = %s AND second_user = %s",
            tuple(sorted((user, target))),
        )


def payment_details(database_url: str, user: UUID, target: UUID):
    with connect(database_url) as connection:
        return connection.execute(
            """
            SELECT bank_bin, bank_account FROM receipt_app.profiles
            WHERE user_id = %s AND bank_account IS NOT NULL AND (
                user_id = %s OR EXISTS (
                    SELECT 1 FROM receipt_app.friendships WHERE first_user = %s AND second_user = %s AND accepted
                )
            )
            """,
            (target, user, *sorted((user, target))),
        ).fetchone()


def create_payment_request(
    database_url: str, sender: UUID, recipient: UUID, request_id: UUID, amount_vnd: int, note: str,
) -> Literal["sent", "unavailable", "conflict"]:
    first, second = sorted((sender, recipient))
    with connect(database_url) as connection:
        inserted = connection.execute(
            """
            INSERT INTO receipt_app.payment_requests (id, sender_id, recipient_id, amount_vnd, note, bank_bin, bank_account)
            SELECT %s, p.user_id, %s, %s, %s, p.bank_bin, p.bank_account
            FROM receipt_app.profiles p
            JOIN receipt_app.friendships f ON f.first_user = %s AND f.second_user = %s AND f.accepted
            WHERE p.user_id = %s AND p.bank_account IS NOT NULL
            FOR SHARE OF p, f
            ON CONFLICT (id) DO NOTHING
            """,
            (request_id, recipient, amount_vnd, note, first, second, sender),
        ).rowcount
        if inserted:
            return "sent"
        prior = connection.execute(
            """
            SELECT recipient_id, amount_vnd, note FROM receipt_app.payment_requests
            WHERE id = %s AND sender_id = %s
            """,
            (request_id, sender),
        ).fetchone()
        if prior is None:
            return "unavailable"
        previous = (prior["recipient_id"], prior["amount_vnd"], prior["note"])
        return "sent" if previous == (recipient, amount_vnd, note) else "conflict"


def received_payment_requests(database_url: str, recipient: UUID, request_id: UUID | None = None):
    with connect(database_url) as connection:
        return connection.execute(
            """
            SELECT r.id, p.display_name AS sender_name, r.amount_vnd, r.note, r.created_at, r.bank_bin, r.bank_account
            FROM receipt_app.payment_requests r
            JOIN receipt_app.profiles p ON p.user_id = r.sender_id
                AND p.bank_bin = r.bank_bin AND p.bank_account = r.bank_account
            JOIN receipt_app.friendships f ON f.first_user = least(r.sender_id, r.recipient_id)
                AND f.second_user = greatest(r.sender_id, r.recipient_id) AND f.accepted
            WHERE r.recipient_id = %s AND (%s::uuid IS NULL OR r.id = %s)
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT 50
            """,
            (recipient, request_id, request_id),
        ).fetchall()
