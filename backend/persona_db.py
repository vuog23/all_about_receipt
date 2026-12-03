"""Reuse a spending portrait for 24 hours across workspace instances."""

from collections.abc import Callable
from hashlib import sha256

from psycopg.types.json import Jsonb

from ai.persona.spending import SpendingProfile

from .db import connect


class PersonaRefreshInProgress(Exception):
    pass


_FRESH_PROFILE = """
    SELECT profile
    FROM receipt_app.spending_personas
    WHERE owner_key = %s AND period = %s
      AND generated_at > clock_timestamp() - interval '24 hours'
"""


def daily_profile(
    database_url: str, owner: bytes, month: str | None, generate: Callable[[], SpendingProfile],
) -> SpendingProfile:
    period = month or "all"
    key = (owner, period)
    with connect(database_url) as connection:
        existing = connection.execute(_FRESH_PROFILE, key).fetchone()
        if existing is not None:
            return SpendingProfile.model_validate(existing["profile"])

        digest = sha256(b"spending-persona:" + owner + period.encode()).digest()
        lock = int.from_bytes(digest[:8], "big", signed=True)
        acquired = connection.execute("SELECT pg_try_advisory_xact_lock(%s) AS acquired", (lock,)).fetchone()
        if not acquired or not acquired["acquired"]:
            raise PersonaRefreshInProgress
        # Another request may have refreshed it between the initial lookup and the lock.
        existing = connection.execute(_FRESH_PROFILE, key).fetchone()
        if existing is not None:
            return SpendingProfile.model_validate(existing["profile"])
        profile = generate()
        connection.execute("""
            INSERT INTO receipt_app.spending_personas (owner_key, period, profile, generated_at)
            VALUES (%s, %s, %s, clock_timestamp())
            ON CONFLICT (owner_key, period) DO UPDATE
            SET profile = EXCLUDED.profile, generated_at = EXCLUDED.generated_at
        """, (*key, Jsonb(profile.model_dump(mode="json"))))
        return profile
