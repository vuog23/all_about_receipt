"""Find candidate receipt rows using their OCR text and reading order."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, TypedDict

from .text_patterns import (
    COMBINED_VAT_TOTAL,
    DATE_PATTERN,
    DISCOUNT_LABEL,
    SUBTOTAL_LABEL,
    TAX_LABEL,
    TIME_PATTERN,
    fold_receipt_text,
)

if TYPE_CHECKING:
    from ai.ocr.receipt_scanner import TextRow


class ReceiptCandidates(TypedDict):
    merchant_candidates: list[str]
    item_candidates: list[str]
    date_candidates: list[str]
    time_candidates: list[str]
    subtotal_candidates: list[str]
    tax_candidates: list[str]
    total_candidates: list[str]


_PRICE_NUMBER = r"(?:\d{1,3}(?:[.,'’ ]\d{3})+(?:[.,]\d{1,2})?|\d+[.,]\d{1,2})"
_CURRENCY = r"(?:[$£€¥₫₹₩฿₽]|(?:usd|gbp|eur|vnd|jpy|cad|aud|chf|thb|inr))"
_PRICE = re.compile(
    rf"(?<![\w.,/])(?:{_CURRENCY}\s*[+-]?\s*(?:{_PRICE_NUMBER}|\d+)|"
    rf"(?:{_PRICE_NUMBER}|\d+)\s*(?:{_CURRENCY}|d)|"
    # OCR sometimes reads a pound sign as E immediately before a decimal price.
    rf"e?{_PRICE_NUMBER})(?![\w/]|[.,]\d|\s*%)"
)
_TOTAL = re.compile(
    r"^(?:(?:(?:grand|gross|final|order|receipt|to stay|take away) )?(?:total|ttl)(?!\s+(?:tax|vat|savings?|"
    r"discount|(?:\d+\s+)?items?|tendered|net|paid|points|before tax)\b)|(?:total )?(?:amount|balance) (?:due|payable)|"
    r"tong(?: cong| tien(?: thanh toan)?| thanh toan| phai tra)?(?!\s+(?:giam|thue|sl|so|mon)\b)|"
    r"(?:so tien )?(?:can |phai )?thanh toan|(?:so tien )?phai tra)\b"
)
_STANDALONE_AMOUNT = re.compile(rf"[+−-]?\s*(?:{_PRICE.pattern}|\d+)")
_OTHER_SUMMARY = re.compile(
    r"^(?:(?:total |line |transaction |order )?(?:discount|coupon|savings?|tax|vat|tva|gst|hst|pst|qst)|"
    r"sub[ -]?total|(?:net|tax|vat|tendered|discount) (?:total|ttl)|net amount|"
    r"cash(?: back)?|change|(?:credit|debit)(?:\s*/\s*(?:credit|debit))?(?=\s*(?:card\b|[:=]|$))|"
    r"card(?: payment)?|payment|viet\s*qr(?:\s*pay)?|amount paid|total paid|paid by|tendered|"
    r"cash received|tam tinh|thanh tien|(?:tong )?giam gia|chiet khau|tien mat|tien thua|thue|"
    r"(?:\d+\s*x?\s*)?items? sold|total (?:(?:\d+\s+)?items?|net|tendered|points)|tong (?:sl|so|mon))\b"
)
_HEADER = re.compile(
    r"^(?:(?:sales? )?receipt|(?:tax )?invoice|hoa don|bien lai|"
    r"qty\s+(?:item|description|price)|stt\s+(?:ten|mat)|ten hang\s+(?:sl|so luong)|"
    r"tel(?:ephone)?|phone|address|tax id|mst|dia chi|thank you|cam on|"
    r"reference|(?:order|transaction)\s+(?:id|no|number)|barcode|"
    r"(?:chk|check|table|cashier|server|host|thu ngan)\s*[:#=]?\s+(?=\d)|"
    r"cashier|server|host|thu ngan|dine[ -]in|take[ -]?away|eat[ -]in|to go|"
    r"any comments|(?:please )?visit|(?:win|chance to win)|survey)\b|^(?:www\.|https?://)|"
    r"^\d+\s+.+\b(?:road|street|avenue|lane|boulevard|rd|st|ave)\b[.,](?:\s|$)"
)
_QUANTITY = re.compile(r"(?<!\w)(?:\d+\s*[x×](?!\d)|[x×]\s*\d+(?!\w))")
_EDGE_INTEGER = re.compile(r"^\d{3,}(?=\s)|(?<![\w.,/])\d{3,}$")
_LABELED_INTEGER = re.compile(r"^\d+(?=\s)|(?<![\w.,/])\d+$")
_INTEGER = re.compile(r"[+−-]?\d+")
_NUMERIC_CHAIN = re.compile(r"\d+(?:[.,/]\d+){2,}")
_NUMBER_AND_NAME = re.compile(r"\d{1,3}\s+[^\W\d_]+")
_DATE_LABEL = re.compile(r"(?:(?:receipt |order )?date|ngay)\s*[:=]?")
_TIME_LABEL = re.compile(r"(?:(?:receipt |order )?time|gio)\s*[:=]?")


def split_summary_labels(rows: Sequence[TextRow]) -> dict[str, tuple[str, TextRow]]:
    """Map standalone amounts to adjacent subtotal, tax, or payable labels."""
    labels: dict[int, str] = {}
    amounts: set[int] = set()
    for position, row in enumerate(rows):
        text = fold_receipt_text(row["text"])
        if _STANDALONE_AMOUNT.fullmatch(text):
            amounts.add(position)
        elif not (_PRICE.search(text) or _LABELED_INTEGER.search(text)):
            if SUBTOTAL_LABEL.match(text):
                labels[position] = "subtotal"
            elif TAX_LABEL.match(text):
                labels[position] = "tax"
            elif _TOTAL.match(text):
                labels[position] = "total"

    # When a value sits between two labels, follow the receipt's dominant
    # label/value order. Prefer label-first on a tie.
    before = sum(position - 1 in amounts for position in labels)
    after = sum(position + 1 in amounts for position in labels)
    direction = 1 if after >= before else -1
    pairs = {}
    for offset in (direction, -direction):
        for position, field in labels.items():
            if position + direction in amounts and offset != direction:
                continue
            value = position + offset
            if value in amounts:
                pairs.setdefault(rows[value]["id"], (field, rows[position]))
    return pairs


def generate_receipt_candidates(
    rows: Sequence[TextRow], *, require_payable_label: bool = False,
) -> ReceiptCandidates:
    """Return matching row IDs in receipt order, with overlap across categories."""
    candidates: ReceiptCandidates = {
        "merchant_candidates": [],
        "item_candidates": [],
        "date_candidates": [],
        "time_candidates": [],
        "subtotal_candidates": [],
        "tax_candidates": [],
        "total_candidates": [],
    }
    item_positions: set[int] = set()
    plain_text_positions: set[int] = set()
    subtotal_positions: set[int] = set()
    tax_positions: set[int] = set()
    summary_positions: set[int] = set()
    standalone_amounts: set[int] = set()
    payable_positions: set[int] = set()
    fallback_totals: set[int] = set()
    dated_positions: set[int] = set()
    split_amounts = split_summary_labels(rows)
    positions_by_id = {row["id"]: position for position, row in enumerate(rows)}
    for position, row in enumerate(rows):
        row_id = row["id"]
        text = fold_receipt_text(row["text"])
        has_date = DATE_PATTERN.search(text) or _DATE_LABEL.fullmatch(text)
        has_time = TIME_PATTERN.search(text) or _TIME_LABEL.fullmatch(text)
        if has_date:
            candidates["date_candidates"].append(row_id)
            dated_positions.add(position)
        if has_time:
            candidates["time_candidates"].append(row_id)

        amount_text = TIME_PATTERN.sub(" ", DATE_PATTERN.sub(" ", text)).strip()
        description = _PRICE.sub(" ", amount_text).strip(" :−=+-")
        label_text = _LABELED_INTEGER.sub("", description).strip(" :−=+-")
        subtotal = SUBTOTAL_LABEL.match(label_text)
        tax = TAX_LABEL.match(label_text)
        total = not (subtotal or tax) and _TOTAL.match(label_text)
        combined = COMBINED_VAT_TOTAL.search(amount_text)
        combined_total = bool(
            combined
            and _STANDALONE_AMOUNT.fullmatch(amount_text[: combined.start()].strip())
            and _STANDALONE_AMOUNT.fullmatch(amount_text[combined.end() :].strip(" :="))
        )
        is_summary = (
            subtotal or tax or total or combined_total
            or _OTHER_SUMMARY.match(label_text) or DISCOUNT_LABEL.match(label_text)
        )
        if is_summary:
            summary_positions.add(position)
        is_header = _HEADER.match(text)
        quantity = _QUANTITY.search(description)
        has_description = any(
            char.isalpha() for char in _QUANTITY.sub(" ", description)
        )
        formatted_price = _PRICE.search(amount_text)
        price = formatted_price or (
            has_description
            and not (has_date or has_time)
            and _EDGE_INTEGER.search(amount_text)
        )
        labeled_amount = formatted_price or _LABELED_INTEGER.search(amount_text)
        if subtotal and labeled_amount:
            subtotal_positions.add(position)
        if combined_total or (tax and labeled_amount):
            tax_positions.add(position)
        if combined_total or (total and labeled_amount):
            payable_positions.add(position)
        elif price and not (is_summary or is_header):
            fallback_totals.add(position)
        if has_description and (price or quantity) and not (is_summary or is_header):
            item_positions.add(position)
        if not (has_date or has_time) and (
            _INTEGER.fullmatch(text) or (price and not description)
        ):
            standalone_amounts.add(position)
        if has_description and not (
            has_date
            or has_time
            or price
            or quantity
            or is_summary
            or is_header
            or _NUMERIC_CHAIN.search(text)
            or _NUMBER_AND_NAME.fullmatch(text)
        ):
            plain_text_positions.add(position)

    summary_candidates = {
        "subtotal": subtotal_positions, "tax": tax_positions, "total": payable_positions,
    }
    for value_id, (field, label_row) in split_amounts.items():
        position = positions_by_id[value_id]
        summary_candidates[field].update({position, positions_by_id[label_row["id"]]})
        fallback_totals.discard(position)

    priced_items = item_positions.copy()
    for position in standalone_amounts:
        if rows[position]["id"] in split_amounts:
            continue
        neighbors = {position - 1, position + 1}
        if neighbors & summary_positions == neighbors:
            fallback_totals.discard(position)
            continue
        # Near an item block, a bare amount can belong to a split item. When no
        # priced items were found, keep adjacent description/amount pairs for Jev.
        nearby = set(range(position - 2, position + 3))
        if priced_items and not (priced_items & nearby):
            fallback_totals.discard(position)
            continue
        descriptions = neighbors & plain_text_positions
        if descriptions:
            item_positions.update(descriptions | {position})
            fallback_totals.add(position)

    total_positions = payable_positions if require_payable_label else payable_positions or fallback_totals
    merchant_positions = plain_text_positions
    if priced_items and dated_positions:
        first_item = min(priced_items)
        if min(dated_positions) < first_item:
            header_positions = {position for position in plain_text_positions if position < first_item}
            merchant_positions = header_positions or plain_text_positions

    for position, row in enumerate(rows):
        row_id = row["id"]
        if position in item_positions:
            candidates["item_candidates"].append(row_id)
        if position in total_positions:
            candidates["total_candidates"].append(row_id)
        if position in subtotal_positions:
            candidates["subtotal_candidates"].append(row_id)
        if position in tax_positions:
            candidates["tax_candidates"].append(row_id)
        if position in merchant_positions:
            candidates["merchant_candidates"].append(row_id)
    return candidates
