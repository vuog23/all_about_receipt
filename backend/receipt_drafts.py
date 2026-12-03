"""Keep scanned receipts and approved payment data bound to their owner."""

import base64
import hmac
import json
import time
from hashlib import sha256
from secrets import token_bytes
from typing import TypeVar
from uuid import UUID

from pydantic import BaseModel, Field

from .auth import AccountError
from .receipts import ReceiptEdit, ReceiptScan

Draft = TypeVar("Draft", bound=BaseModel)
MAX_TOKEN_LENGTH = 1_000_000


class DraftReference(BaseModel):
    draft_token: str = Field(min_length=1, max_length=MAX_TOKEN_LENGTH)


class ReceiptDraftEdit(DraftReference):
    edit: ReceiptEdit


class ScannedDraft(BaseModel):
    receipt: ReceiptScan
    image_digest: str
    share_id: UUID
    edited: bool = False
    evidence_selected: bool = False


def account_owner(user: UUID) -> bytes:
    return sha256(b"account-receipts:" + user.bytes).digest()


class DraftTokens:
    def __init__(self, secret: str):
        self.key = secret.encode() if secret else token_bytes(32)

    def _signature(self, purpose: str, owner: bytes, body: str) -> str:
        return hmac.digest(self.key, purpose.encode() + b":" + owner + body.encode("ascii"), "sha256").hex()

    def issue(self, purpose: str, owner: bytes, draft: BaseModel) -> str:
        payload = {"expires_at": int(time.time()) + 1800, "draft": draft.model_dump(mode="json")}
        body = base64.urlsafe_b64encode(json.dumps(payload, ensure_ascii=False).encode()).decode("ascii")
        return f"{body}.{self._signature(purpose, owner, body)}"

    def read(self, token: str, purpose: str, owner: bytes | None, model: type[Draft]) -> Draft:
        try:
            body, signature = token.split(".", 1)
            if owner is None or not signature.isascii() or not hmac.compare_digest(
                signature, self._signature(purpose, owner, body),
            ):
                raise ValueError
            payload = json.loads(base64.urlsafe_b64decode(body))
            if payload["expires_at"] <= time.time():
                raise ValueError
            return model.model_validate(payload["draft"])
        except ValueError as exc:
            raise AccountError(409, "draft_unavailable", "This receipt preview has expired or is unavailable.") from exc
