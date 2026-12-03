"""Preview an OCR-based split and deliver the amounts and notes the payer approved."""

import re
from collections import Counter
from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, StringConstraints, model_validator

from ai.share.assignment import AssignmentUnavailable, suggest_assignments
from ai.share.split import split_bill

from . import account_db, bill_share_db, db
from .accounts import transfer_note
from .auth import AccountError, Auth
from .bill_share_db import BillDeliveryError, send_bill
from .exchange_rates import ExchangeRateError, get_vnd_rate, round_dong
from .http import Data
from .receipt_drafts import (
    MAX_TOKEN_LENGTH,
    DraftReference,
    DraftTokens,
    ScannedDraft,
    account_owner,
)
from .receipts import ReceiptScan, Transaction

MAX_AMOUNT = 9_999_999_999_999
MISMATCH = "Hãy mô tả ai trả cho từng mục trên hóa đơn và chỉ dùng tên những người đã chọn."


class SuggestionInput(BaseModel):
    draft_token: str | None = Field(default=None, min_length=1, max_length=MAX_TOKEN_LENGTH)
    receipt_id: UUID | None = None
    members: Annotated[list[UUID], Field(min_length=1, max_length=12)]
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2400)]

    @model_validator(mode="after")
    def one_source(self) -> "SuggestionInput":
        if (self.draft_token is None) == (self.receipt_id is None):
            raise ValueError("Supply a receipt preview or an archived receipt ID.")
        return self


def archived_amounts(transaction: Transaction) -> tuple[list[int | None], int | None]:
    amount = Decimal(str(transaction.total_amount)) if transaction.total_amount is not None else Decimal(0)
    currency = transaction.currency
    if not amount.is_finite() or amount <= 0 or currency is None:
        return [], None
    stored_total = transaction.total_amount_vnd
    if currency == "VND":
        rate = Decimal(1)
    elif stored_total is not None and stored_total > 0:
        # Keep the split anchored to the converted total the user already saved.
        rate = Decimal(stored_total) / amount
    else:
        try:
            rate, _ = get_vnd_rate(currency)
        except ExchangeRateError as exc:
            raise AccountError(503, "conversion_unavailable", "Chưa thể quy đổi hóa đơn sang đồng Việt Nam.") from exc
    prices = [Decimal(str(item.price)) if item.price is not None else None for item in transaction.items]
    amounts = [
        round_dong(price * rate) if price is not None and price.is_finite() and price >= 0 else None
        for price in prices
    ]
    return amounts, stored_total if stored_total is not None else round_dong(amount * rate)

class Share(BaseModel):
    member_id: UUID
    name: str
    items: list[str]
    amount_vnd: int
    note: str
    receives_request: bool


class BillDetails(BaseModel):
    merchant_name: str | None
    total_vnd: int
    shares: list[Share]
    adjustment_vnd: int


class BillPreview(BillDetails):
    approval_token: str


class BillRecordKey(BaseModel):
    id: UUID
    created_at: datetime


class BillRecordSummary(BillRecordKey):
    merchant_name: str | None
    total_vnd: int


class BillRecord(BillRecordKey, BillDetails):
    pass


class BillApproval(BaseModel):
    share_id: UUID
    payments: dict[UUID, tuple[int, str]]
    details: BillDetails


def bill_share_router(auth: Auth, api_key: str, tokens: DraftTokens) -> APIRouter:
    router = APIRouter(prefix="/api/v1/bill-shares")
    signed_in = Depends(auth.require_user)
    database = auth.database_url

    def member_names(user: UUID, members: list[UUID]) -> list[str]:
        if len(members) != len(set(members)) or set(members) == {user}:
            raise AccountError(422, "bill_members_required", "Chọn ít nhất một người bạn.")
        friends = [friend for friend in account_db.friends(database, user) if friend["status"] == "friend"]
        counts = Counter(friend["display_name"].lower() for friend in friends)
        names = {}
        for index, friend in enumerate(friends, 1):
            name = friend["display_name"]
            names[friend["user_id"]] = f"{name} ({index})" if counts[name.lower()] > 1 else name
        if user in members:
            profile = account_db.profile(database, user)
            names[user] = profile["display_name"] if profile else "Bạn"
        if not set(members) <= names.keys():
            raise AccountError(403, "bill_member_unavailable", "Một người tham gia không còn trong danh sách bạn bè.")
        return [names[member] for member in members]

    def limit_activity(user: UUID) -> None:
        if not account_db.allow_social_action(database, user):
            raise AccountError(429, "social_rate_limited", "Hãy thử lại sau một phút.")

    @router.post("/assign", response_model=Data[BillPreview])
    def preview(draft: SuggestionInput, user: UUID = signed_in):
        owner = account_owner(user)
        if draft.draft_token is not None:
            scanned = tokens.read(draft.draft_token, "receipt", owner, ScannedDraft)
            receipt, share_id = scanned.receipt, scanned.share_id
        else:
            assert draft.receipt_id is not None
            stored = db.get_receipt(database, owner, draft.receipt_id)
            if stored is None:
                raise AccountError(404, "receipt_not_found", "Không tìm thấy hóa đơn đã lưu.")
            receipt = ReceiptScan.model_validate({**stored, "rows": stored.get("rows") or []})
            share_id = draft.receipt_id
        transaction = receipt.transaction
        items = [item.name for item in transaction.items] if transaction else []
        prices = receipt.bill_item_amounts_vnd or []
        total = transaction.total_amount_vnd if transaction else None
        if draft.receipt_id is not None and transaction is not None and 1 <= len(items) <= 60 and all(items):
            prices, total = archived_amounts(transaction)
        if (
            transaction is None or not 1 <= len(items) <= 60 or not all(items) or len(items) != len(prices)
            or any(price is None or not 0 <= price <= MAX_AMOUNT for price in prices)
            or not sum(prices) or total is None or not 1 <= total <= MAX_AMOUNT
        ):
            raise AccountError(422, "bill_receipt_incomplete", "Cần có đủ tên mục, giá, tổng tiền và loại tiền để chia.")
        names = member_names(user, draft.members)
        if not api_key:
            raise AccountError(503, "bill_suggestions_unavailable", "Tính năng chia hóa đơn tạm thời không khả dụng.")
        limit_activity(user)
        try:
            matched = suggest_assignments(
                [row.text for row in receipt.rows], items, names,
                draft.members.index(user) if user in draft.members else None, draft.prompt, api_key,
            )
        except AssignmentUnavailable as exc:
            raise AccountError(503, "bill_suggestions_unavailable", "Chưa thể tạo bản chia. Hãy thử lại.") from exc
        if matched.clarification.strip():
            raise AccountError(422, "bill_prompt_mismatch", matched.clarification.strip())
        assignments = sorted(matched.assignments, key=lambda row: row.item)
        if [row.item for row in assignments] != list(range(len(items))) or any(
            not row.people or len(set(row.people)) != len(row.people) for row in assignments
        ) or {person for row in assignments for person in row.people} != set(range(len(names))):
            raise AccountError(422, "bill_prompt_mismatch", MISMATCH)

        allocated = split_bill(prices, total, draft.members, [
            [draft.members[index] for index in row.people] for row in assignments
        ])
        shares = []
        payments = {}
        for index, (member, name) in enumerate(zip(draft.members, names, strict=True)):
            amount = allocated[member]
            assigned = [(items[row.item], len(row.people)) for row in assignments if index in row.people]
            receives_request = member != user and amount > 0
            note = ""
            if receives_request:
                item_note = re.sub(r"[^A-Za-z0-9 .,/-]", " ", transfer_note(assigned[0][0]))
                item_note = " ".join(item_note.split())
                note = f"Chia {item_note}"[:25].rstrip() if item_note else "Chia hoa don"
                payments[member] = (amount, note)
            shares.append(Share(
                member_id=member, name=name, amount_vnd=amount, note=note, receives_request=receives_request,
                items=[f"{item} (1/{count})" if count > 1 else item for item, count in assigned],
            ))
        if not payments:
            raise AccountError(422, "bill_prompt_mismatch", "Ít nhất một người bạn phải có phần tiền lớn hơn 0 ₫.")
        details = BillDetails(
            merchant_name=transaction.merchant_name, total_vnd=total,
            shares=shares, adjustment_vnd=total - sum(prices),
        )
        approval = BillApproval(share_id=share_id, payments=payments, details=details)
        return {"data": {**details.model_dump(), "approval_token": tokens.issue("bill", owner, approval)}}

    @router.post("/records", response_model=Data[BillRecordKey])
    def save_record(approval: DraftReference, user: UUID = signed_in):
        reviewed = tokens.read(approval.draft_token, "bill", account_owner(user), BillApproval)
        return {"data": bill_share_db.save_bill_record(
            database, user, reviewed.share_id, reviewed.details.model_dump(mode="json"),
        )}

    @router.get("/records", response_model=Data[list[BillRecordSummary]])
    def list_records(limit: Annotated[int, Query(ge=1, le=50)] = 20, user: UUID = signed_in):
        return {"data": bill_share_db.list_bill_records(database, user, limit)}

    @router.get("/records/{record_id}", response_model=Data[BillRecord])
    def get_record(record_id: UUID, user: UUID = signed_in):
        record = bill_share_db.get_bill_record(database, user, record_id)
        if record is None:
            raise AccountError(404, "bill_record_not_found", "Bản chia này không còn trong lịch sử.")
        return {"data": {**record["snapshot"], "id": record["id"], "created_at": record["created_at"]}}

    @router.delete("/records/{record_id}", status_code=204)
    def remove_record(record_id: UUID, user: UUID = signed_in):
        if not bill_share_db.delete_bill_record(database, user, record_id):
            raise AccountError(404, "bill_record_not_found", "Bản chia này không còn trong lịch sử.")

    @router.post("/send", status_code=204)
    def send(approval: DraftReference, user: UUID = signed_in):
        reviewed = tokens.read(approval.draft_token, "bill", account_owner(user), BillApproval)
        limit_activity(user)
        try:
            send_bill(database, user, reviewed.share_id, reviewed.payments, reviewed.details.model_dump(mode="json"))
        except BillDeliveryError as exc:
            raise AccountError(409, str(exc), "Không thể gửi yêu cầu chuyển tiền.") from exc

    return router
