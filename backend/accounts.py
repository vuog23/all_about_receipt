"""Member profiles, friend requests, and bank receive codes."""

import re
from binascii import crc_hqx
from datetime import datetime
from typing import Annotated, Literal
from unicodedata import combining, normalize
from uuid import UUID

import cv2
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, field_validator, model_validator

from . import account_db
from .auth import AccountError, Auth
from .http import Data


def normalize_phone(phone: str) -> str:
    value = re.sub(r"[ ()\-]", "", phone)
    if re.fullmatch(r"0[0-9]{9}", value):
        value = "+84" + value[1:]
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", value):
        raise ValueError("Enter a Vietnamese mobile number or international number.")
    return value


class PhoneSearch(BaseModel):
    phone: Annotated[str, Field(max_length=32)]

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        return normalize_phone(value)


class Member(BaseModel):
    user_id: UUID
    display_name: str


class Connection(Member):
    status: Literal["incoming", "outgoing", "friend"]
    has_qr: bool


class ProfileFields(BaseModel):
    display_name: Annotated[str, Field(min_length=1, max_length=80)]
    phone: Annotated[str, Field(max_length=32)] | None = None
    bank_bin: Annotated[str, Field(pattern=r"^[0-9]{6}$")] | None = None
    bank_account: Annotated[str, Field(pattern=r"^[\x21-\x7e]{1,19}$")] | None = None

    @field_validator("display_name", mode="before")
    @classmethod
    def trim_name(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str | None) -> str | None:
        return normalize_phone(value) if value is not None else None

    @model_validator(mode="after")
    def bank_fields_together(self):
        if (self.bank_bin is None) != (self.bank_account is None):
            raise ValueError("Enter both the bank BIN and account number.")
        return self


class Profile(ProfileFields):
    user_id: UUID


class AccountState(BaseModel):
    enabled: bool
    profile: Profile | None


def transfer_note(note: str) -> str:
    decomposed = normalize("NFD", note.replace("đ", "d").replace("Đ", "D"))
    return "".join(character for character in decomposed if not combining(character))


class PaymentRequestFields(BaseModel):
    amount_vnd: Annotated[int, Field(strict=True, ge=1, le=9_999_999_999_999)]
    note: Annotated[str, Field(max_length=25)] = ""

    @field_validator("note")
    @classmethod
    def validate_note(cls, value: str) -> str:
        note = value.strip()
        if note and not re.fullmatch(r"[A-Za-z0-9 .,/-]{1,25}", transfer_note(note)):
            raise ValueError("Use letters, numbers, spaces or . , / - in the note.")
        return note


class ReceivedPaymentRequest(PaymentRequestFields):
    id: UUID
    sender_name: str
    created_at: datetime


def vietqr_payload(bank_bin: str, bank_account: str, *, amount_vnd: int | None = None, note: str = "") -> str:
    def field(tag: str, value: str) -> str:
        return f"{tag}{len(value):02d}{value}"

    beneficiary = field("00", bank_bin) + field("01", bank_account)
    transfer = field("00", "A000000727") + field("01", beneficiary) + field("02", "QRIBFTTA")
    initiation = "11" if amount_vnd is None else "12"
    amount = "" if amount_vnd is None else field("54", str(amount_vnd))
    additional = field("62", field("08", transfer_note(note))) if note else ""
    payload = (
        "000201" + field("01", initiation) + field("38", transfer)
        + "5303704" + amount + "5802VN" + additional + "6304"
    )
    return f"{payload}{crc_hqx(payload.encode('ascii'), 0xFFFF):04X}"


def qr_image(payload: str) -> Response:
    matrix = cv2.QRCodeEncoder_create().encode(payload)
    quiet_zone = cv2.copyMakeBorder(matrix, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
    image = cv2.resize(quiet_zone, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST)
    ok, png = cv2.imencode(".png", image)
    if not ok:
        raise AccountError(503, "qr_unavailable", "Receive QR is unavailable.")
    return Response(png.tobytes(), media_type="image/png")


def account_router(auth: Auth) -> APIRouter:
    router = APIRouter(prefix="/api/v1")
    database = auth.database_url
    member = Depends(auth.require_user)
    current_user = Depends(auth.current_user)

    def limit_social(user: UUID):
        if not account_db.allow_social_action(database, user):
            raise AccountError(429, "social_rate_limited", "Try again in a minute.")

    @router.get("/account", response_model=Data[AccountState])
    def account(user: UUID | None = current_user):
        return {"data": {"enabled": auth.enabled, "profile": account_db.profile(database, user) if user else None}}

    @router.put("/account", response_model=Data[Profile])
    def update_account(fields: ProfileFields, user: UUID = member):
        return {"data": account_db.update_profile(database, user, **fields.model_dump())}

    @router.get("/friends", response_model=Data[list[Connection]])
    def list_friends(user: UUID = member):
        return {"data": account_db.friends(database, user)}

    @router.post("/friends/search", response_model=Data[list[Member]])
    def search(query: PhoneSearch, user: UUID = member):
        limit_social(user)
        return {"data": account_db.find_by_phone(database, user, query.phone)}

    @router.post("/friends/{target}", status_code=204)
    def send(target: UUID, user: UUID = member):
        if target == user:
            raise AccountError(422, "invalid_friend", "Choose another member.")
        limit_social(user)
        if not account_db.request_friend(database, user, target):
            raise AccountError(409, "friend_unavailable", "Member unavailable or request already exists.")

    @router.put("/friends/{target}", status_code=204)
    def accept(target: UUID, user: UUID = member):
        if not account_db.accept_friend(database, user, target):
            raise AccountError(404, "friend_request_missing", "Friend request not found.")

    @router.delete("/friends/{target}", status_code=204)
    def remove(target: UUID, user: UUID = member):
        account_db.remove_friend(database, user, target)

    @router.put("/friends/{target}/payment-requests/{request_id}", status_code=204)
    def send_payment(target: UUID, request_id: UUID, fields: PaymentRequestFields, user: UUID = member):
        limit_social(user)
        result = account_db.create_payment_request(database, user, target, request_id, fields.amount_vnd, fields.note)
        if result == "unavailable":
            raise AccountError(409, "payment_request_unavailable", "An accepted friend and your bank details are required.")
        if result == "conflict":
            raise AccountError(409, "payment_request_conflict", "This request ID was already used with different details.")

    @router.get("/payment-requests", response_model=Data[list[ReceivedPaymentRequest]])
    def inbox(user: UUID = member):
        return {"data": account_db.received_payment_requests(database, user)}

    @router.get("/payment-requests/{request_id}/qr", response_class=Response,
                responses={200: {"content": {"image/png": {}}}})
    def requested_qr(request_id: UUID, user: UUID = member):
        if not (rows := account_db.received_payment_requests(database, user, request_id)):
            raise AccountError(404, "qr_unavailable", "Receive QR is unavailable.")
        row = rows[0]
        return qr_image(vietqr_payload(
            row["bank_bin"], row["bank_account"], amount_vnd=row["amount_vnd"], note=row["note"],
        ))

    @router.get("/payments/{target}/qr", response_class=Response,
                responses={200: {"content": {"image/png": {}}}})
    def receive_qr(target: UUID, user: UUID = member):
        details = account_db.payment_details(database, user, target)
        if details is None:
            raise AccountError(404, "qr_unavailable", "Receive QR is unavailable.")
        return qr_image(vietqr_payload(details["bank_bin"], details["bank_account"]))

    return router
