"""Normalize selected OCR rows and reconcile receipt amounts in Python."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import date, time
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, TypedDict

from ai.ocr.currency_identification.codes import CURRENCY_CODES

from .candidates import generate_receipt_candidates, split_summary_labels
from .text_patterns import (
    COMBINED_VAT_TOTAL,
    DATE_PATTERN,
    DISCOUNT_LABEL,
    INCLUDED_TAX,
    TAX_LABEL,
    TAX_RATE,
    TIME_PATTERN,
    fold_receipt_text,
)

if TYPE_CHECKING:
    from ai.ocr.receipt_scanner import TextRow

    from .extraction import ReceiptDecisions


class ReceiptItem(TypedDict):
    name: str | None
    price: int | float | None


class NormalizedTransaction(TypedDict):
    merchant_name: str | None
    transaction_date: str | None
    transaction_time: str | None
    items: list[ReceiptItem]
    subtotal_amount: int | float | None
    tax_amount: int | float | None
    total_amount: int | float | None
    currency: str | None


class FinancialValidation(TypedDict):
    status: Literal["balanced", "mismatch", "insufficient_data"]
    items_sum: int | float | None
    discount_amount: int | float | None
    tax_amount: int | float | None
    calculated_total: int | float | None
    difference: int | float | None


_CODES = "USD|GBP|EUR|VND|JPY|CNY|CAD|AUD|NZD|SGD|HKD|CHF|THB|INR|KRW|RUB"
_SYMBOLS = {
    "£": "GBP",
    "€": "EUR",
    "₫": "VND",
    "đ": "VND",
    "₹": "INR",
    "₩": "KRW",
    "฿": "THB",
    "₽": "RUB",
}
_EXTRA_PRECISION = {"BHD": 3, "IQD": 3, "JOD": 3, "KWD": 3, "LYD": 3, "OMR": 3, "TND": 3, "CLF": 4, "UYW": 4}
_DOLLAR_CODES = frozenset({
    "ARS", "AUD", "BBD", "BMD", "BND", "BSD", "BZD", "CAD", "CLP", "COP", "CUP", "DOP",
    "FJD", "GYD", "HKD", "JMD", "LRD", "MXN", "NAD", "NZD", "SBD", "SGD", "SRD", "TTD",
    "TWD", "USD", "UYU", "XCD",
})


def _money_pattern(codes: str, precision: int = 2) -> re.Pattern[str]:
    marker = rf"(?:{codes}|[{re.escape(''.join(_SYMBOLS))}$¥])"
    fraction = rf"(?:[.,]\d{{1,{precision}}})?"
    number = rf"(?:\d{{1,3}}(?:[.,'’ ]\d{{3}})+{fraction}|\d+{fraction})"
    return re.compile(
        rf"(?<![\w.,'’/])(?P<sign>[+−-]\s*)?(?:(?P<prefix>{marker})\s*)?"
        rf"(?P<inner_sign>[+−-])?(?P<number>{number})(?:\s*(?P<suffix>{marker}))?"
        rf"(?![\w/]|[.,'’]\d|\s*%)",
        re.IGNORECASE,
    )


_MONEY = _money_pattern(_CODES)
_IMAGE_TOTAL_MONEY = {precision: _money_pattern("|".join(CURRENCY_CODES), precision) for precision in (2, 3, 4)}
_QTY = re.compile(r"^(?:\d+\s*[x×](?!\d)\s*|[x×]\s*\d+\s+)", re.IGNORECASE)
_MERCHANT_LABEL = re.compile(
    r"^(?:merchant|seller|business|store|cửa hàng)\s*[:=]\s*", re.IGNORECASE
)
_ADDRESS_THEN_NAME = re.compile(r"^\d+\s+.+?[a-z]\s+([A-Z]+(?:[ &'’.-]+[A-Z]+)+)$")
_SUMMARY = re.compile(r"\b(?:total|tong|ttl)\b")
_VIETNAMESE_CUES = re.compile(
    r"\b(?:hoa don|tong cong|tong thanh toan|giam gia|chiet khau|tien mat|thue|cua hang)\b"
)
_VIETNAMESE_TEXT = re.compile(r"[ăđơưạ-ỹ]", re.IGNORECASE)
_MONTH_NUMBERS = {
    name: index
    for index, name in enumerate(
        (
            "jan",
            "feb",
            "mar",
            "apr",
            "may",
            "jun",
            "jul",
            "aug",
            "sep",
            "oct",
            "nov",
            "dec",
        ),
        start=1,
    )
}


def _money(text: str, *, precision: int = 2) -> re.Match[str] | None:
    pattern = _MONEY if precision == 2 else _IMAGE_TOTAL_MONEY[precision]
    matches = list(pattern.finditer(text))
    # Prefer marked prices to unmarked integers such as an item quantity or code.
    priced = [
        m for m in matches if m["prefix"] or m["suffix"] or not m["number"].isdigit()
    ]
    return (priced or matches)[-1] if matches else None


def _total_in_currency(text: str, currency: str) -> re.Match[str] | None:
    matches = list(_IMAGE_TOTAL_MONEY[_EXTRA_PRECISION.get(currency, 2)].finditer(text))
    explicit = [match for match in matches if _currency([match], False) == (currency, False)]
    if explicit:
        return explicit[0] if len(explicit) == 1 else None
    if len(matches) == 1 and _currency(matches, False) == (None, False):
        match = matches[0]
        marks = (match["prefix"], match["suffix"])
        if ("¥" in marks and currency not in {"JPY", "CNY"}) or (
            "$" in marks and currency not in _DOLLAR_CODES
        ):
            return None
        return match
    return None


def has_printed_money(text: str) -> bool:
    """Check whether an OCR candidate includes an amount rather than a label or rate."""
    return _IMAGE_TOTAL_MONEY[4].search(unicodedata.normalize("NFKC", text)) is not None


def _summary_money(text: str, currency: str | None) -> re.Match[str] | None:
    if currency:
        return _total_in_currency(text, currency)
    matches = list(_IMAGE_TOTAL_MONEY[2].finditer(text))
    return matches[0] if len(matches) == 1 else None


def _payable_amount_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    if (combined := COMBINED_VAT_TOTAL.search(text.lower())) and _money(text[: combined.start()]):
        return text[combined.end() :]
    return text


def printed_payable_currency(text: str) -> str | None:
    """Resolve a single amount with an explicit code or unambiguous symbol."""
    matches = list(_IMAGE_TOTAL_MONEY[4].finditer(_payable_amount_text(text)))
    if len(matches) != 1:
        return None
    match = matches[0]
    for marker in (match["prefix"], match["suffix"]):
        if marker and marker.upper() in CURRENCY_CODES and marker != marker.upper():
            return None
    currency, conflict = _currency(matches, False)
    return currency if not conflict else None


def _amount(match: re.Match[str] | None, *, precision: int = 2) -> Decimal | None:
    if match is None:
        return None
    number = match["number"]
    decimal = re.search(rf"([.,])(\d{{1,{precision}}})$", number)
    if precision > 2 and decimal and decimal[1] in number[: decimal.start()]:
        decimal = None
    whole = number[: decimal.start()] if decimal else number
    digits = re.sub(r"\D", "", whole)
    value = Decimal(f"{digits}.{decimal[2]}" if decimal else digits)
    sign = match["sign"] or match["inner_sign"] or ""
    return -value if sign.startswith(("-", "−")) else value


def _json_number(value: Decimal | None) -> int | float | None:
    if value is None:
        return None
    return int(value) if value == value.to_integral_value() else float(value)


def _unique_printed_match(
    matches: Sequence[re.Match[str] | None], precision: int,
) -> re.Match[str] | None:
    readable = [match for match in matches if match is not None]
    _, conflict = _currency(readable, False)
    if conflict:
        return None
    by_amount = {_amount(match, precision=precision): match for match in readable}
    return next(iter(by_amount.values())) if len(by_amount) == 1 else None


def _currency(
    matches: Sequence[re.Match[str]], vietnamese: bool
) -> tuple[str | None, bool]:
    markers = {
        mark for match in matches for mark in (match["prefix"], match["suffix"]) if mark
    }
    codes = {
        _SYMBOLS.get(mark.casefold(), mark.upper()) for mark in markers - {"$", "¥"}
    }
    if len(codes) > 1 or ("$" in markers and "¥" in markers):
        return None, True
    if codes:
        code = next(iter(codes))
        if (
            "$" in markers and code not in _DOLLAR_CODES
        ) or ("¥" in markers and code not in {"JPY", "CNY"}):
            return None, True
        return code, False
    return ("VND" if vietnamese and not markers else None), False


def _receipt_date(text: str, vietnamese: bool) -> str | None:
    dates: set[date] = set()
    for match in DATE_PATTERN.finditer(fold_receipt_text(text)):
        token = match[0]
        numbers = re.findall(r"\d+", token)
        if len(numbers) == 3:
            a, b, c = map(int, numbers)
            if match["ymd"]:
                variants = [(a, b, c)]
            else:
                year = (
                    c if len(numbers[2]) == 4 else (2000 + c if c <= 68 else 1900 + c)
                )
                variants = [(year, b, a)]
                if not vietnamese and "thang" not in token and "." not in token:
                    variants.append((year, a, b))
            for variant in variants:
                try:
                    dates.add(date(*variant))
                except ValueError:
                    continue
        elif month := re.search(r"[a-z]{3}", token):
            day, year = map(int, numbers)
            if len(numbers[1]) == 2:
                year += 2000 if year <= 68 else 1900
            try:
                dates.add(date(year, _MONTH_NUMBERS[month[0]], day))
            except ValueError:
                continue
    return next(iter(dates)).isoformat() if len(dates) == 1 else None


def _receipt_time(text: str) -> str | None:
    times: set[time] = set()
    for match in TIME_PATTERN.finditer(fold_receipt_text(text)):
        token = match[0]
        hour, minute, *_ = map(int, re.findall(r"\d+", token))
        if token.endswith(("am", "pm")):
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if token.endswith("pm") else 0)
        times.add(time(hour, minute))
    return next(iter(times)).isoformat(timespec="minutes") if len(times) == 1 else None


def _adjustment_amount(
    lines: list[tuple[re.Match[str] | None, bool]],
    *,
    is_discount: bool = False,
    precision: int = 2,
) -> Decimal | None:
    summaries = []
    amounts = []
    for match, is_summary in lines:
        amount = _amount(match, precision=precision)
        if is_discount and amount is not None:
            amount = abs(amount)
        amounts.append(amount)
        if is_summary:
            summaries.append(amount)
    if summaries:
        return summaries[0] if len(set(summaries)) == 1 else None
    if any(value is None for value in amounts):
        return None
    return sum((value for value in amounts if value is not None), Decimal(0))


def normalize_receipt(
    rows: Sequence[TextRow],
    decisions: ReceiptDecisions,
    *,
    currency_from_image: str | None = None,
) -> tuple[NormalizedTransaction, FinancialValidation]:
    """Resolve Jev's IDs against all original rows and check the printed total."""
    by_id = {row["id"]: row["text"].strip() for row in rows}
    if len(by_id) != len(rows):
        raise ValueError("OCR row IDs must be unique.")
    merchant = by_id[decisions["merchant"]] if decisions["merchant"] is not None else ""
    date_text = by_id[decisions["date"]] if decisions["date"] is not None else ""
    time_text = by_id[decisions["time"]] if decisions["time"] is not None else ""
    total_text = (
        by_id[decisions["total_amount"]]
        if decisions["total_amount"] is not None
        else ""
    )
    subtotal_id = decisions.get("subtotal_amount")
    tax_id = decisions.get("tax_amount")
    split_amounts = split_summary_labels(rows)
    precision = _EXTRA_PRECISION.get(currency_from_image or "", 2)

    merchant = _MERCHANT_LABEL.sub("", merchant)
    if address := _ADDRESS_THEN_NAME.fullmatch(merchant):
        merchant = address[1]

    items: list[ReceiptItem] = []
    prices: list[Decimal] = []
    matched_amounts: list[re.Match[str]] = []
    item_names: list[str] = []
    positions = {row["id"]: position for position, row in enumerate(rows)}
    item_ids = set(decisions["items"])
    selected_ids = item_ids | split_amounts.keys() | {
        decisions["merchant"], decisions["date"], decisions["time"], decisions["total_amount"],
        subtotal_id, tax_id,
    }
    for row_id in decisions["items"]:
        text = _QTY.sub("", unicodedata.normalize("NFKC", by_id[row_id])).strip()
        match = _money(text, precision=precision)
        name = text
        if match:
            start = match.start()
            before_price = text[:start]
            unit_price = _money(before_price, precision=precision)
            if (
                unit_price
                and not before_price[unit_price.end() :].strip()
                and (
                    unit_price["prefix"]
                    or unit_price["suffix"]
                    or not unit_price["number"].isdigit()
                )
            ):
                start = unit_price.start()
            name = text[:start] + " " + text[match.end() :]
        elif any(char.isalpha() for char in name):
            # Accept a split price only when it borders one selected item and
            # no other selected field owns the amount.
            adjacent_prices = []
            position = positions[row_id]
            for neighbor in (position - 1, position + 1):
                if not 0 <= neighbor < len(rows):
                    continue
                amount_row = rows[neighbor]
                if amount_row["id"] in selected_ids:
                    continue
                opposite = 2 * neighbor - position
                if 0 <= opposite < len(rows) and rows[opposite]["id"] in item_ids:
                    continue
                amount_text = unicodedata.normalize("NFKC", amount_row["text"]).strip()
                if amount_match := _IMAGE_TOTAL_MONEY[precision].fullmatch(amount_text):
                    adjacent_prices.append(amount_match)
            if len(adjacent_prices) == 1:
                match = adjacent_prices[0]
        price = _amount(match, precision=precision)
        name = " ".join(name.strip(" :|−-=").split())
        items.append({"name": name or None, "price": _json_number(price)})
        if name and price is not None:
            prices.append(price)
        if match:
            matched_amounts.append(match)
        item_names.append(name)

    total_match = _summary_money(_payable_amount_text(total_text), currency_from_image)
    total = _amount(total_match, precision=precision)
    if total_match:
        matched_amounts.append(total_match)
    subtotal_text = unicodedata.normalize("NFKC", by_id[subtotal_id]) if subtotal_id else ""
    subtotal_match = _summary_money(subtotal_text, currency_from_image)
    if subtotal_match is None:
        subtotal_candidates = generate_receipt_candidates(rows)["subtotal_candidates"]
        subtotal_match = _unique_printed_match([
            _summary_money(unicodedata.normalize("NFKC", by_id[row_id]), currency_from_image)
            for row_id in subtotal_candidates
        ], precision)
    subtotal = _amount(subtotal_match, precision=precision)
    if subtotal_match:
        matched_amounts.append(subtotal_match)

    discounts: list[tuple[re.Match[str] | None, bool]] = []
    taxes: list[tuple[re.Match[str] | None, bool]] = []
    rate_only_tax_labels: dict[str, set[Decimal]] = {}
    readable_tax_labels: dict[str, set[Decimal | None]] = {}
    included_tax_printed = False
    printed_taxes: dict[str, tuple[re.Match[str] | None, bool]] = {}
    split_tax_labels = {
        label["id"]: amount_id
        for amount_id, (field, label) in split_amounts.items()
        if field == "tax"
    }
    for row_id, text in by_id.items():
        text = unicodedata.normalize("NFKC", text)
        match = _money(text, precision=precision)
        label = fold_receipt_text(
            text[: match.start()] + " " + text[match.end() :] if match else text
        )
        if DISCOUNT_LABEL.match(label):
            discounts.append((match, bool(_SUMMARY.search(label))))
            if match:
                matched_amounts.append(match)
            continue

        split_id = split_tax_labels.get(row_id)
        tax_text = unicodedata.normalize("NFKC", by_id[split_id]) if split_id else text
        combined = COMBINED_VAT_TOTAL.search(text.lower())
        included = bool(INCLUDED_TAX.search(label))
        if combined and _summary_money(text[combined.end() :], currency_from_image):
            tax_match = _summary_money(text[: combined.start()], currency_from_image)
            if tax_match is not None:
                included_tax_printed = True
                printed_taxes[row_id] = tax_match, True
                if row_id == tax_id:
                    matched_amounts.append(tax_match)
                continue
        if tax_label := TAX_LABEL.match(label):
            tax_match = _summary_money(tax_text, currency_from_image)
            is_summary = bool(_SUMMARY.search(label))
            included_tax_printed |= included
            rate_match = TAX_RATE.search(label)
            rate = Decimal(rate_match[0].removesuffix("%").strip().replace(",", ".")) if rate_match else None
            if not included:
                if tax_match is None and rate is not None and not has_printed_money(tax_text):
                    rate_only_tax_labels.setdefault(tax_label[0], set()).add(rate)
                    continue
                taxes.append((tax_match, is_summary))
            if tax_match:
                if not included:
                    readable_tax_labels.setdefault(tax_label[0], set()).add(rate)
                printed_taxes[split_id or row_id] = tax_match, is_summary
                matched_amounts.append(tax_match)

    for label, rates in rate_only_tax_labels.items():
        priced = readable_tax_labels.get(label, set())
        if rates <= priced or (None in priced and len(rates | (priced - {None})) == 1):
            continue
        taxes.append((None, False))
        break
    printed_tax = None
    if tax_id is not None and tax_id in printed_taxes:
        selected_tax, is_tax_summary = printed_taxes[tax_id]
        if is_tax_summary or len(printed_taxes) == 1:
            printed_tax = _amount(selected_tax, precision=precision)
    if printed_tax is None:
        tax_summaries = [match for match, is_summary in printed_taxes.values() if is_summary]
        if not tax_summaries and len(printed_taxes) == 1 and all(match for match, _ in taxes):
            tax_summaries = [match for match, _ in printed_taxes.values()]
        printed_tax = _amount(_unique_printed_match(tax_summaries, precision), precision=precision)

    folded_receipt = fold_receipt_text("\n".join(by_id.values()))
    cues = set(_VIETNAMESE_CUES.findall(folded_receipt))
    marked_items = sum(bool(_VIETNAMESE_TEXT.search(name)) for name in item_names)
    vietnamese = (
        bool(re.search(r"\bviet nam\b", folded_receipt))
        or len(cues) >= 2
        or (bool(cues) and marked_items > 0)
        or (marked_items >= 2 and bool(prices) and max(prices) >= 1000)
    )
    currency, conflict = _currency(matched_amounts, vietnamese and currency_from_image is None)
    if currency_from_image is not None:
        conflict = conflict or (currency is not None and currency != currency_from_image)
        currency = currency_from_image
    transaction: NormalizedTransaction = {
        "merchant_name": merchant or None,
        "transaction_date": _receipt_date(date_text, vietnamese or currency == "VND"),
        "transaction_time": _receipt_time(time_text),
        "items": items,
        "subtotal_amount": _json_number(subtotal),
        "tax_amount": _json_number(printed_tax),
        "total_amount": _json_number(total),
        "currency": currency,
    }

    items_sum = sum(prices, Decimal(0)) if items and len(prices) == len(items) else None
    discount = _adjustment_amount(discounts, is_discount=True, precision=precision)
    tax = _adjustment_amount(taxes, precision=precision)
    # A printed subtotal can anchor reconciliation when item prices are incomplete
    # and there is no uncertainty about whether discounts are already reflected.
    base = items_sum if items_sum is not None else subtotal if discount == 0 else None
    calculated = None
    if (
        not conflict
        and base is not None
        and discount is not None
        and tax is not None
    ):
        calculated = base - discount + tax
    difference = (
        total - calculated if total is not None and calculated is not None else None
    )
    # A subtotal may be before or after discounts. Included VAT makes its
    # relationship to gross item prices ambiguous unless the receipt says more.
    subtotal_mismatch = (
        not included_tax_printed
        and subtotal is not None
        and items_sum is not None
        and discount is not None
        and subtotal not in (items_sum, items_sum - discount)
    )
    validation: FinancialValidation = {
        "status": "insufficient_data"
        if difference is None
        else "balanced"
        if difference == 0 and not subtotal_mismatch
        else "mismatch",
        "items_sum": _json_number(items_sum),
        "discount_amount": _json_number(discount),
        "tax_amount": _json_number(tax),
        "calculated_total": _json_number(calculated),
        "difference": _json_number(difference),
    }
    return transaction, validation
