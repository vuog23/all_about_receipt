"""Adapt the receipt pipeline to the scan and history APIs."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    computed_field,
    field_validator,
)

from ai.ocr.content_filter.candidates import generate_receipt_candidates
from ai.ocr.content_filter.extraction import extract_receipt_ids
from ai.ocr.content_filter.jev_client import JevError
from ai.ocr.content_filter.normalization import (
    FinancialValidation,
    NormalizedTransaction,
    normalize_receipt,
)
from ai.ocr.content_filter.selected_receipt import InvalidEvidence, resolve_receipt
from ai.ocr.content_filter.selection import (
    ExtractionSettings,
    build_receipt_evidence,
    select_receipt,
)
from ai.ocr.currency_identification.codes import CURRENCY_CODES
from ai.ocr.currency_identification.jev import identify_receipt_currency
from ai.ocr.image_preprocessing import Pixels
from ai.ocr.receipt_scanner import (
    SuccessfulScan,
    receipt_text_rows,
    scan_receipt,
    scan_receipt_with_image,
)
from ai.ocr.receipt_scanner import (
    TextRow as OCRTextRow,
)
from ai.ocr.tag_assignment.spending_tags import SPENDING_TAGS, assign_receipt_tag
from ai.openai_responses import StructuredOutputUnavailable

from .exchange_rates import (
    ExchangeRateError,
    convert_total_to_vnd,
    get_vnd_rate,
    round_dong,
)

logger = logging.getLogger(__name__)
tagging_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="receipt-category")


class ReceiptRejected(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class TextRow(BaseModel):
    id: str
    text: str


class Item(BaseModel):
    name: str | None
    price: int | float | None


class Transaction(BaseModel):
    merchant_name: str | None
    transaction_date: str | None
    transaction_time: str | None
    items: list[Item]
    subtotal_amount: int | float | None = None
    tax_amount: int | float | None = None
    total_amount: int | float | None
    currency: str | None
    total_amount_vnd: int | None = None
    vnd_rate_date: str | None = None
    notes: str | None = None
    manually_edited: bool = Field(default=False, exclude=True)
    ocr_manually_edited: bool = Field(default=False, exclude=True)
    ocr_evidence_selected: bool = Field(default=False, exclude=True)


EditAmount = Annotated[StrictInt | StrictFloat, Field(ge=-10**15, le=10**15)]


class EditableItem(Item):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, Field(max_length=240)] | None
    price: EditAmount | None


class ReceiptEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    merchant_name: Annotated[str, Field(max_length=240)] | None
    transaction_date: date | None
    transaction_time: Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")] | None
    items: Annotated[list[EditableItem], Field(max_length=300)]
    subtotal_amount: EditAmount | None
    tax_amount: EditAmount | None
    total_amount: EditAmount | None
    currency: str | None
    tag: Annotated[str, Field(max_length=80)] | None
    notes: Annotated[str, Field(max_length=4000)] | None
    edit_revision: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None

    @field_validator("currency")
    @classmethod
    def supported_currency(cls, value: str | None) -> str | None:
        if value is not None and value not in CURRENCY_CODES:
            raise ValueError("Expected a supported ISO currency code.")
        return value

    @field_validator("tag")
    @classmethod
    def supported_tag(cls, value: str | None) -> str | None:
        if value is not None and value not in SPENDING_TAGS:
            raise ValueError("Expected an existing spending category.")
        return value


class FinancialCheck(BaseModel):
    status: Literal["balanced", "mismatch", "insufficient_data"]
    items_sum: int | float | None
    discount_amount: int | float | None
    tax_amount: int | float | None
    calculated_total: int | float | None
    difference: int | float | None


class SavedReceipt(BaseModel):
    id: UUID
    created_at: datetime
    transaction: Transaction
    validation: FinancialCheck
    tag: str | None

    def revision_token(self) -> str:
        data = self.model_dump(mode="json", include={"transaction", "tag"})
        return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class SavedReceiptDetail(SavedReceipt):
    rows: list[TextRow]

    @computed_field
    @property
    def edit_revision(self) -> str:
        return self.revision_token()

    @classmethod
    def from_record(cls, record: Mapping[str, object]) -> SavedReceiptDetail:
        receipt = cls.model_validate({**record, "rows": record.get("rows") or []})
        restore_receipt_amounts(receipt, receipt.rows)
        return receipt


def restore_receipt_amounts(receipt: SavedReceipt, rows: Sequence[TextRow]) -> None:
    """Recover unambiguous missing amounts from stored OCR for this response."""
    transaction = receipt.transaction
    if transaction.manually_edited or transaction.ocr_manually_edited or transaction.ocr_evidence_selected or not rows or (
        transaction.subtotal_amount is not None and transaction.tax_amount is not None
    ):
        return
    recovered, _ = normalize_receipt(
        [{"id": row.id, "text": row.text} for row in rows],
        {"merchant": None, "date": None, "time": None, "items": [], "total_amount": None},
        currency_from_image=transaction.currency,
    )
    if transaction.subtotal_amount is None:
        transaction.subtotal_amount = recovered["subtotal_amount"]
    if transaction.tax_amount is None:
        transaction.tax_amount = recovered["tax_amount"]


def apply_receipt_edit(receipt: SavedReceiptDetail | ReceiptScan, edit: ReceiptEdit) -> None:
    previous = receipt.transaction
    assert previous is not None
    changes = edit.model_dump(mode="json", exclude={"tag", "edit_revision"})
    transaction = Transaction.model_validate({
        **previous.model_dump(), **changes, "manually_edited": True,
        "ocr_manually_edited": previous.ocr_manually_edited,
        "ocr_evidence_selected": previous.ocr_evidence_selected,
    })
    conversion_changed = (transaction.total_amount, transaction.currency) != (
        previous.total_amount, previous.currency,
    )
    prices_changed = [item.price for item in transaction.items] != [item.price for item in previous.items]
    if isinstance(receipt, ReceiptScan) and (conversion_changed or prices_changed):
        transaction.total_amount_vnd = None
        transaction.vnd_rate_date = None
        receipt.bill_item_amounts_vnd = None
        receipt.warnings = [
            warning for warning in receipt.warnings
            if warning not in {"currency_unavailable", "currency_total_unavailable", "conversion_unavailable"}
        ]
        if transaction.currency is not None:
            _convert_share_amounts(receipt, transaction, transaction.currency)
        else:
            receipt.warnings.append("currency_unavailable")
    elif conversion_changed:
        transaction.total_amount_vnd = None
        transaction.vnd_rate_date = None
        if transaction.total_amount is not None and transaction.currency is not None:
            try:
                transaction.total_amount_vnd, transaction.vnd_rate_date = convert_total_to_vnd(
                    transaction.total_amount, transaction.currency,
                )
            except ExchangeRateError:
                logger.warning("Could not convert manually edited receipt total")
    if conversion_changed or prices_changed or (transaction.subtotal_amount, transaction.tax_amount) != (
        previous.subtotal_amount, previous.tax_amount,
    ):
        receipt.validation = FinancialCheck(
            status="insufficient_data", items_sum=None, discount_amount=None, tax_amount=None,
            calculated_total=None, difference=None,
        )
    receipt.transaction = transaction
    receipt.tag = edit.tag


class ReceiptScan(BaseModel):
    id: UUID | None = None
    created_at: datetime | None = None
    rows: list[TextRow]
    transaction: Transaction | None = None
    validation: FinancialCheck | None = None
    tag: str | None = None
    edit_revision: str | None = None
    warnings: list[str] = Field(default_factory=list)
    bill_item_amounts_vnd: list[int | None] | None = None
    draft_token: str | None = None


def _convert_share_amounts(
    result: ReceiptScan, transaction: Transaction, currency: str, *,
    printed_amounts: Sequence[Decimal | None] | None = None, printed_total: Decimal | None = None,
) -> None:
    try:
        rate, rate_date = (Decimal(1), None) if currency == "VND" else get_vnd_rate(currency)
    except ExchangeRateError:
        result.warnings.append("conversion_unavailable")
        return
    if printed_amounts is None:
        printed_amounts = [Decimal(str(item.price)) if item.price is not None else None for item in transaction.items]
    result.bill_item_amounts_vnd = [round_dong(price * rate) if price is not None else None for price in printed_amounts]
    if printed_total is None and transaction.total_amount is not None:
        printed_total = Decimal(str(transaction.total_amount))
    if printed_total is not None:
        transaction.total_amount_vnd = round_dong(printed_total * rate)
        transaction.vnd_rate_date = rate_date


def analyze_receipt(
    image: bytes, jev_key: str, *, share: bool = False, openai_key: str = "",
    settings: ExtractionSettings | None = None,
) -> ReceiptScan:
    settings = settings or ExtractionSettings()
    started = monotonic()
    if settings.provider == "legacy_jev":
        scan, aligned = scan_receipt(image), None
    else:
        scan, aligned = scan_receipt_with_image(image, include_evidence=True)
    logger.info("Receipt OCR status=%s seconds=%.2f", scan["status"], monotonic() - started)
    if scan["status"] != "ok":
        raise ReceiptRejected(scan["reason_code"], scan["message"])
    return analyze_scan(scan, aligned, jev_key, openai_key=openai_key, settings=settings, share=share, image=image)


def analyze_scan(
    scan: SuccessfulScan, aligned: Pixels | None, jev_key: str, *, openai_key: str,
    settings: ExtractionSettings, share: bool = False, image: bytes = b"",
) -> ReceiptScan:
    """Extract an already scanned receipt for the API or the notebook."""
    rows = receipt_text_rows(scan)
    result = ReceiptScan(rows=[TextRow.model_validate(row) for row in rows])
    cropped = scan.get("cropped_rows_ignored", False)
    if cropped:
        result.warnings.append("cropped_rows_ignored")
    resolved = None
    if settings.provider == "legacy_jev":
        selected = _legacy_selection(image, jev_key, rows, cropped)
        if selected is None:
            result.warnings.append("extraction_unavailable")
            return result
        transaction, validation, has_total_evidence = selected
    else:
        if not openai_key or aligned is None:
            result.warnings.append("extraction_unavailable")
            return result
        try:
            evidence = build_receipt_evidence(scan, aligned)
            selection = select_receipt(evidence, aligned, openai_key, settings)
            resolved = resolve_receipt(selection, evidence)
        except StructuredOutputUnavailable:
            logger.info("Receipt extraction unavailable")
            result.warnings.append("extraction_unavailable")
            return result
        except InvalidEvidence:
            resolved = None
        if resolved is None:
            result.warnings.append("invalid_extraction")
            return result
        transaction, validation = resolved.transaction, resolved.validation
        result.warnings.extend(resolved.warnings)
        has_total_evidence = selection.total_amount is not None

    currency = transaction["currency"]
    if currency is None:
        result.warnings.append("currency_unavailable")
    result.transaction = Transaction.model_validate(transaction)
    result.transaction.ocr_evidence_selected = settings.provider == "gpt"
    result.validation = FinancialCheck.model_validate(validation)
    logger.info("Receipt extraction provider=%s reconciliation=%s", settings.provider, result.validation.status)
    total = resolved.printed_total if resolved is not None else transaction["total_amount"]
    should_tag = (jev_key or settings.provider == "legacy_jev") and (
        transaction["merchant_name"] or any(item["name"] for item in transaction["items"])
        or settings.provider == "legacy_jev"
    )
    # Classification only reads the normalized transaction and does not need the exchange rate.
    pending_tag = None
    if should_tag and currency not in (None, "VND") and (share or total is not None):
        pending_tag = tagging_pool.submit(_tag_receipt, transaction, jev_key)
    if share and currency:
        _convert_share_amounts(
            result, result.transaction, currency,
            printed_amounts=resolved.printed_item_amounts if resolved is not None else None,
            printed_total=resolved.printed_total if resolved is not None else None,
        )
    elif currency and total is not None:
        try:
            total_vnd, rate_date = convert_total_to_vnd(total, currency)
        except ExchangeRateError:
            result.warnings.append("conversion_unavailable")
        else:
            result.transaction.total_amount_vnd = total_vnd
            result.transaction.vnd_rate_date = rate_date
    elif currency and has_total_evidence:
        result.warnings.append("currency_total_unavailable")
    if pending_tag is not None:
        result.tag = pending_tag.result()
    elif should_tag:
        result.tag = _tag_receipt(transaction, jev_key)
    if result.tag is None:
        result.warnings.append("tag_unavailable")
    return result


def _tag_receipt(transaction: NormalizedTransaction, jev_key: str) -> str | None:
    try:
        return assign_receipt_tag(transaction, api_key=jev_key)
    except JevError:
        logger.warning("Receipt tagging failed")
        return None


def _legacy_selection(
    image: bytes, jev_key: str, rows: list[OCRTextRow], cropped: bool,
) -> tuple[NormalizedTransaction, FinancialValidation, bool] | None:
    """Emergency rollback for extraction while the multimodal path is evaluated."""
    decisions = None
    if jev_key:
        try:
            candidates = generate_receipt_candidates(rows, require_payable_label=cropped)
            decisions = extract_receipt_ids(rows, candidates, api_key=jev_key)
        except (JevError, ValueError) as exc:
            logger.warning("Receipt extraction failed (%s)", type(exc).__name__)
    if decisions is None or not any(decisions.values()):
        return None

    try:
        by_id = {row["id"]: row["text"] for row in rows}
        currency = identify_receipt_currency(
            image,
            api_key=jev_key,
            payable_row=by_id.get(decisions["total_amount"] or "", ""),
            merchant_row=by_id.get(decisions["merchant"] or "", ""),
        )
    except JevError as exc:
        logger.warning("Receipt currency identification failed (%s)", type(exc).__name__)
        currency = None
    transaction, validation = normalize_receipt(rows, decisions, currency_from_image=currency)
    transaction["currency"] = currency
    return transaction, validation, decisions["total_amount"] is not None
