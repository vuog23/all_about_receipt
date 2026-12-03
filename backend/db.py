"""Server-side access to the private Supabase PostgreSQL schema."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from psycopg import Connection, sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from .receipts import ReceiptScan, SavedReceiptDetail, Transaction

_RECEIPT_COLUMNS = sql.SQL('id, created_at, transaction_data AS "transaction", validation, tag')


def _transaction_data(transaction: Transaction) -> Jsonb:
    data = transaction.model_dump()
    if transaction.manually_edited:
        data["manually_edited"] = True
    if transaction.ocr_manually_edited:
        data["ocr_manually_edited"] = True
    if transaction.ocr_evidence_selected:
        data["ocr_evidence_selected"] = True
    return Jsonb(data)


@contextmanager
def connect(database_url: str) -> Iterator[Connection[DictRow]]:
    sslmode = conninfo_to_dict(database_url).get("sslmode", "require")
    with Connection[DictRow].connect(
        database_url, sslmode=sslmode, connect_timeout=5, row_factory=dict_row,
    ) as connection:
        connection.execute("SET LOCAL statement_timeout = '5s'")
        yield connection


def save_receipt(
    database_url: str, owner_key: bytes, image_digest: bytes, receipt: ReceiptScan,
) -> DictRow | None:
    assert receipt.transaction is not None and receipt.validation is not None
    with connect(database_url) as connection:
        return connection.execute(
            sql.SQL("""
            INSERT INTO receipt_app.receipts AS stored
                (owner_key, image_digest, transaction_data, validation, tag, ocr_rows)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (owner_key, image_digest) DO UPDATE SET
                transaction_data = (CASE WHEN stored.transaction_data->>'manually_edited' = 'true'
                    AND EXCLUDED.transaction_data->>'manually_edited' IS DISTINCT FROM 'true'
                    THEN stored.transaction_data ELSE EXCLUDED.transaction_data END)
                    || CASE WHEN stored.transaction_data->>'ocr_manually_edited' = 'true'
                         OR EXCLUDED.transaction_data->>'ocr_manually_edited' = 'true'
                         THEN jsonb_build_object('ocr_manually_edited', true) ELSE jsonb_build_object() END,
                validation = CASE WHEN stored.transaction_data->>'manually_edited' = 'true'
                    AND EXCLUDED.transaction_data->>'manually_edited' IS DISTINCT FROM 'true'
                    THEN stored.validation ELSE EXCLUDED.validation END,
                tag = CASE WHEN stored.transaction_data->>'manually_edited' = 'true'
                    AND EXCLUDED.transaction_data->>'manually_edited' IS DISTINCT FROM 'true'
                    THEN stored.tag ELSE EXCLUDED.tag END,
                ocr_rows = CASE WHEN stored.transaction_data->>'ocr_manually_edited' = 'true'
                    AND EXCLUDED.transaction_data->>'ocr_manually_edited' IS DISTINCT FROM 'true'
                    THEN stored.ocr_rows ELSE EXCLUDED.ocr_rows END
            RETURNING {fields}, ocr_rows AS rows
            """).format(fields=_RECEIPT_COLUMNS),
            (
                owner_key, image_digest, _transaction_data(receipt.transaction),
                Jsonb(receipt.validation.model_dump()), receipt.tag,
                Jsonb([row.model_dump() for row in receipt.rows]),
            ),
        ).fetchone()


def list_receipts(database_url: str, owner_key: bytes, limit: int) -> list[DictRow]:
    with connect(database_url) as connection:
        return connection.execute(
            sql.SQL("""
            SELECT {fields},
                   CASE
                       WHEN transaction_data->>'manually_edited' IS DISTINCT FROM 'true'
                        AND (transaction_data->>'subtotal_amount' IS NULL
                          OR transaction_data->>'tax_amount' IS NULL)
                       THEN ocr_rows
                       ELSE '[]'::jsonb
                   END AS rows
            FROM receipt_app.receipts
            WHERE owner_key = %s
            ORDER BY created_at DESC, id DESC
            LIMIT %s
            """).format(fields=_RECEIPT_COLUMNS),
            (owner_key, limit),
        ).fetchall()


def get_receipt(database_url: str, owner_key: bytes, receipt_id: UUID) -> DictRow | None:
    with connect(database_url) as connection:
        return connection.execute(
            sql.SQL("""
            SELECT {fields}, ocr_rows AS rows
            FROM receipt_app.receipts
            WHERE owner_key = %s AND id = %s
            """).format(fields=_RECEIPT_COLUMNS),
            (owner_key, receipt_id),
        ).fetchone()


def delete_receipt(database_url: str, owner_key: bytes, receipt_id: UUID) -> bool:
    with connect(database_url) as connection:
        return connection.execute(
            "DELETE FROM receipt_app.receipts WHERE owner_key = %s AND id = %s",
            (owner_key, receipt_id),
        ).rowcount == 1


def update_receipt(
    database_url: str, owner_key: bytes, receipt: SavedReceiptDetail, previous: DictRow,
) -> DictRow | None:
    with connect(database_url) as connection:
        return connection.execute(
            sql.SQL("""
            UPDATE receipt_app.receipts
            SET transaction_data = %s, validation = %s, tag = %s
            WHERE owner_key = %s AND id = %s AND transaction_data = %s
              AND validation = %s AND tag IS NOT DISTINCT FROM %s
            RETURNING {fields}, ocr_rows AS rows
            """).format(fields=_RECEIPT_COLUMNS),
            (
                _transaction_data(receipt.transaction),
                Jsonb(receipt.validation.model_dump()), receipt.tag, owner_key, receipt.id,
                Jsonb(previous["transaction"]), Jsonb(previous["validation"]), previous["tag"],
            ),
        ).fetchone()


def spending_receipts(database_url: str, owner_key: bytes, month: str | None) -> list[DictRow]:
    with connect(database_url) as connection:
        return connection.execute(
            """
            SELECT id, tag, transaction_data AS "transaction", spend_date
            FROM (
                SELECT id, tag, transaction_data, created_at,
                       COALESCE(NULLIF(transaction_data->>'transaction_date', '')::date,
                                (created_at AT TIME ZONE INTERVAL '+07:00')::date) AS spend_date
                FROM receipt_app.receipts
                WHERE owner_key = %s
            ) AS owned
            WHERE %s::text IS NULL OR to_char(spend_date, 'YYYY-MM') = %s
            ORDER BY spend_date DESC, transaction_data->>'transaction_time' DESC NULLS LAST,
                     created_at DESC, id DESC
            """,
            (owner_key, month, month),
        ).fetchall()
