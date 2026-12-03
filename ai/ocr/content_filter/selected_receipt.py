"""Validate model evidence and normalize the printed receipt deterministically."""

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations, pairwise

from ai.ocr.currency_identification.codes import CURRENCY_CODES

from .normalization import (
    _DOLLAR_CODES,
    _EXTRA_PRECISION,
    _SYMBOLS,
    FinancialValidation,
    NormalizedTransaction,
    ReceiptItem,
    _json_number,
    _receipt_date,
    _receipt_time,
)
from .selection import FieldRefs, ReceiptEvidence, ReceiptSelection
from .text_patterns import fold_receipt_text

_MARKER = "|".join((*CURRENCY_CODES, *map(re.escape, _SYMBOLS), r"\$", "¥", "Đ"))
_CURRENCY_MARKER = re.compile(rf"(?:{_MARKER})")
_MONEY = re.compile(
    rf"(?P<sign>[+\-−])?\s*(?P<prefix>{_MARKER})?\s*(?P<sign2>[+\-−])?\s*"
    rf"(?P<number>[0-9]+(?:[., '’][0-9]+)*)\s*(?P<trailing>[-−])?\s*"
    rf"(?:(?P<suffix>{_MARKER})\s*(?P<suffix_sign>[-−])?)?"
)
_TRAILING_SIGN = re.compile(rf"\s*(?:(?:{_MARKER})\s*)?[-−](?![0-9]|\s+[0-9])")
_ZERO_MINOR = {"BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF",
               "UGX", "UYI", "VND", "VUV", "XAF", "XOF", "XPF"}
_ADJUSTMENT_LABELS = {
    "discount": r"discount|coupon|rebate|savings|giam gia|chiet khau|khuyen mai",
    "tax": r"\b(?:vat|gst|hst|tax|tva|iva|thue|gtgt|mwst)\b",
    "service_fee": r"service|surcharge|\bfee\b|phi",
    "tip": r"\btip\b|gratuity|tien boa",
    "rounding": r"rounding|lam tron",
}
_INCLUDED = re.compile(r"\b(?:incl\.?|included|including|inclusive|da gom|da bao gom|trong gia|trong do|of which)\b")
_NON_PAYABLE_LABEL = re.compile(
    r"(?:^|\s)(?:sub[ -]?total|tam tinh|cash|tendered|change|tien thua|tien khach dua|"
    r"invoice (?:no|number|id)|receipt (?:no|number|id)|ma hoa don)\s*[:#=]?\s*$"
)
_PAYABLE_LABEL = re.compile(r"\b(?:total|amount due|payable|tong cong|tong tien|thanh toan)\s*[:=]?\s*$")
_SECONDARY_LABEL = re.compile(r"\b(?:equivalent|approx(?:\.|imate)?|converted|quy doi)\s*[:=]?\s*$")


@dataclass(frozen=True)
class Span:
    box_id: str
    start: int
    end: int
    text: str

    def overlaps(self, other: "Span") -> bool:
        return self.box_id == other.box_id and max(self.start, other.start) < min(self.end, other.end)


@dataclass
class ResolvedReceipt:
    transaction: NormalizedTransaction
    validation: FinancialValidation
    warnings: list[str]
    provenance: dict[str, list[Span]]
    printed_total: Decimal | None
    printed_item_amounts: list[Decimal | None]


class InvalidEvidence(ValueError):
    pass


class EvidenceResolver:
    def __init__(self, evidence: ReceiptEvidence):
        self.boxes = {box["id"]: box for box in evidence["boxes"]}
        self.rows = {box_id: row["box_ids"] for row in evidence["rows"] for box_id in row["box_ids"]}
        if (
            len(self.boxes) != len(evidence["boxes"]) or set(self.rows) != self.boxes.keys()
            or sum(len(row["box_ids"]) for row in evidence["rows"]) != len(self.rows)
        ):
            raise InvalidEvidence("Inconsistent evidence IDs.")

    def resolve(self, refs: FieldRefs) -> list[Span]:
        if refs is None:
            return []
        if not refs:
            raise InvalidEvidence("Empty selection.")
        spans = []
        for ref in refs:
            if ref.box_id not in self.boxes:
                raise InvalidEvidence("Unknown box ID.")
            raw = self.boxes[ref.box_id]["text"]
            text = raw if ref.text is None else ref.text
            start = raw.find(text)
            if not text.strip() or start == -1 or (ref.text is not None and raw.find(text, start + 1) != -1):
                raise InvalidEvidence("Missing or ambiguous span.")
            span = Span(ref.box_id, start, start + len(text), text)
            if any(span.overlaps(previous) for previous in spans):
                raise InvalidEvidence("Repeated or overlapping span.")
            spans.append(span)
        return spans

    def row_coordinates(self, spans: list[Span]) -> tuple[str, list[tuple[int, int]]]:
        """Project exact box spans into their single shared OCR row."""
        ids = self.rows[spans[0].box_id]
        if any(self.rows[span.box_id] != ids for span in spans):
            raise InvalidEvidence("Amount references multiple OCR rows.")
        offsets = {}
        position = 0
        for box_id in ids:
            offsets[box_id] = position
            position += len(self.boxes[box_id]["text"]) + 1
        ranges = [(offsets[span.box_id] + span.start, offsets[span.box_id] + span.end) for span in spans]
        if any(start < end for (_, end), (start, _) in pairwise(ranges)):
            raise InvalidEvidence("Amount references are out of reading order.")
        return " ".join(self.boxes[box_id]["text"] for box_id in ids), ranges


def _text(spans: list[Span]) -> str:
    return " ".join(span.text.strip() for span in spans)


def _marker_code(marker: str) -> str | None:
    return marker if marker in CURRENCY_CODES else _SYMBOLS.get(marker.casefold())


def _parse_number(number: str, precision: int, *, quantity: bool = False) -> Decimal | None:
    # Test grouping and decimal interpretations separately. A value is usable
    # only when every surviving interpretation yields the same number.
    group = "[., '’]"
    integers = rf"(?:[0-9]+|[1-9][0-9]{{0,2}}(?P<group>{group})[0-9]{{3}}(?:(?P=group)[0-9]{{3}})*)"
    values = set()
    if re.fullmatch(integers, number):
        values.add(Decimal(re.sub(r"[^0-9]", "", number)))
    if precision and (match := re.fullmatch(rf"({integers})([.,])([0-9]{{1,{precision}}})", number)):
        whole, separator, fraction = match[1], match[3], match[4]
        if match["group"] != separator and (not quantity or match["group"] is None):
            values.add(Decimal(re.sub(r"[^0-9]", "", whole) + "." + fraction))
    value = next(iter(values)) if len(values) == 1 else None
    return value if value is not None and value <= 10**15 else None


def _amount_text(text: str, currency: str | None, *, quantity: bool = False) -> Decimal | None:
    token = unicodedata.normalize("NFKC", text).strip()
    parenthesized = token.startswith("(") and token.endswith(")")
    if parenthesized:
        token = token[1:-1].strip()
    match = _MONEY.fullmatch(token)
    if match is None:
        return None
    signs = [sign for name in ("sign", "sign2", "trailing", "suffix_sign") if (sign := match[name])]
    if len(signs) > 1:
        return None
    markers = [m for m in (match["prefix"], match["suffix"]) if m]
    codes = {code for marker in markers if (code := _marker_code(marker))}
    if (
        (parenthesized and signs) or (quantity and (markers or parenthesized))
        or len(codes) > 1 or (currency and codes - {currency})
        or ("$" in markers and currency is not None and currency not in _DOLLAR_CODES)
        or ("¥" in markers and currency not in (None, "JPY", "CNY"))
    ):
        return None
    precision = 4 if quantity else 0 if currency in _ZERO_MINOR else _EXTRA_PRECISION.get(currency or "", 2)
    value = _parse_number(match["number"], precision, quantity=quantity)
    if value is not None and (parenthesized or any(sign in ("-", "−") for sign in signs)):
        return -value
    return value


def _confirm_currency(
    selection: ReceiptSelection, resolver: EvidenceResolver, payable: list[Span], markers: list[Span],
) -> str | None:
    hint = selection.currency
    if not payable or not markers or hint.code not in CURRENCY_CODES:
        return None
    if hint.basis not in ("explicit_code", "explicit_symbol"):
        return None
    joined, ranges = resolver.row_coordinates(payable)
    if resolver.rows[markers[0].box_id] != resolver.rows[payable[0].box_id]:
        return None
    _, marker_ranges = resolver.row_coordinates(markers)
    start, end = ranges[0][0], ranges[-1][1]
    for span, (left, right) in zip(markers, marker_ranges, strict=True):
        marker = span.text.strip()
        if not _CURRENCY_MARKER.fullmatch(marker) or _marker_code(marker) != hint.code:
            return None
        if (left and joined[left - 1].isalpha()) or (right < len(joined) and joined[right].isalpha()):
            return None
        gap = joined[right:start] if right <= start else joined[end:left] if left >= end else ""
        if gap.strip(" ()"):
            return None
        # A marker between two prices can belong to either amount. Prefer
        # evidence that shares its box with just the selected numerical value.
        neighbor = joined[:left] if right <= start else joined[right:] if left >= end else ""
        if (
            (right <= start and re.search(r"[0-9]\s*$", neighbor))
            or (left >= end and re.match(r"\s*[0-9]", neighbor))
        ):
            return None
    if not any((span.text.strip() in CURRENCY_CODES) == (hint.basis == "explicit_code") for span in markers):
        return None
    attached_codes = {
        code for marker in _CURRENCY_MARKER.findall(joined[start:end]) if (code := _marker_code(marker))
    }
    return hint.code if not (attached_codes - {hint.code}) else None


def resolve_receipt(selection: ReceiptSelection, evidence: ReceiptEvidence) -> ResolvedReceipt | None:
    resolver = EvidenceResolver(evidence)
    warnings = dict.fromkeys(selection.warnings)
    if "multiple_receipts" in warnings:
        return None
    fields: dict[str, list[Span]] = {}
    money_fields: set[str] = set()

    def field(key: str, refs: FieldRefs, *, numeric: bool = False) -> None:
        try:
            spans = resolver.resolve(refs)
            if not spans:
                return
            if numeric:
                row, ranges = resolver.row_coordinates(spans)
                if any(row[end:start].strip() for (_, end), (start, _) in pairwise(ranges)):
                    raise InvalidEvidence("Amount skips intervening OCR text.")
                if any(resolver.boxes[span.box_id]["edge_cut"] for span in spans):
                    raise InvalidEvidence("Potentially clipped amount.")
                money_fields.add(key)
            fields[key] = spans
        except InvalidEvidence:
            warnings["invalid_evidence"] = None

    field("merchant", selection.merchant)
    field("date", selection.date)
    field("time", selection.time)
    field("subtotal", selection.subtotal, numeric=True)
    field("payable", selection.total_amount, numeric=True)
    field("currency", selection.currency.evidence)
    for index, item in enumerate(selection.items):
        field(f"item.{index}.name", item.name)
        for role in ("quantity", "unit_price", "line_total", "line_discount"):
            field(f"item.{index}.{role}", getattr(item, role), numeric=True)
    for index, adjustment in enumerate(selection.adjustments):
        field(f"adjustment.{index}.amount", adjustment.amount, numeric=True)
        field(f"adjustment.{index}.label", adjustment.label)

    conflicts = {
        key for left, right in combinations(sorted(money_fields), 2)
        if any(a.overlaps(b) for a in fields[left] for b in fields[right])
        for key in (left, right)
    }
    if conflicts:
        warnings["invalid_evidence"] = None
        for key in conflicts:
            del fields[key]

    try:
        currency = _confirm_currency(selection, resolver, fields.get("payable", []), fields.get("currency", []))
    except InvalidEvidence:
        currency = None

    def amount(key: str, *, quantity: bool = False) -> Decimal | None:
        if not (spans := fields.get(key)):
            return None
        row, ranges = resolver.row_coordinates(spans)
        start, end = ranges[0][0], ranges[-1][1]
        # The exact selection must include the whole number and any sign. A
        # shortened substring of a genuine OCR number is still invalid evidence.
        before, after = row[:start], row[end:]
        first, last = spans[0], spans[-1]
        same_box_before = resolver.boxes[first.box_id]["text"][:first.start]
        same_box_after = resolver.boxes[last.box_id]["text"][last.end:]
        prefix = re.sub(rf"\s*(?:{_MARKER})\s*$", "", before)
        clipped = (
            re.search(r"[0-9][.,]?$", before)
            or re.match(r"(?:[0-9]|[.,][0-9]|\)|\s*%)", after)
            or re.search(r"[-−+(]\s*$", before)
            or _TRAILING_SIGN.match(same_box_after)
            or (re.search(r"[0-9][\s'’]+$", same_box_before) and re.match(r"[0-9]{3}(?![0-9])", first.text))
            or (re.search(r"[0-9]$", last.text) and re.match(r"[\s'’]+[0-9]{3}(?![0-9])", same_box_after))
        )
        non_payable = False
        if key == "payable":
            context = fold_receipt_text(prefix)
            row_codes = {code for marker in _CURRENCY_MARKER.findall(row) if (code := _marker_code(marker))}
            non_payable = bool(_NON_PAYABLE_LABEL.search(context) or _SECONDARY_LABEL.search(context))
            if len(row_codes) > 1 and not _PAYABLE_LABEL.search(context):
                non_payable = True
        token = row[start:end]
        if len(spans) > 1:
            token = re.sub(r"(?<=[0-9])\s*([.,])\s*(?=[0-9])", r"\1", token)
        value = None if clipped or non_payable else _amount_text(token, currency, quantity=quantity)
        if value is None:
            warnings["invalid_evidence"] = None
            del fields[key]
        return value

    total = amount("payable")
    if total is None:
        currency = None
        warnings["missing_total"] = None
    if currency is None and (selection.currency.code or selection.currency.evidence):
        warnings["ambiguous_currency"] = None
        fields.pop("currency", None)
    subtotal = amount("subtotal")

    merchant = _text(fields.get("merchant", [])) or None
    date_text = _text(fields.get("date", []))
    vietnamese_date = bool(re.search(
        r"\b(?:ngay\s*[:.-]?\s*[0-9]|hoa don\b|thanh toan\b)",
        fold_receipt_text(" ".join(box["text"] for box in evidence["boxes"])),
    ))
    date = _receipt_date(date_text, vietnamese_date)
    time = _receipt_time(_text(fields.get("time", [])))
    if (date_text and date is None) or (fields.get("time") and time is None):
        warnings["ambiguous_field"] = None

    items: list[ReceiptItem] = []
    prices = []
    printed_prices: list[Decimal | None] = []
    line_mismatch = False
    line_adjustments_unknown = False
    line_discount_applied = False
    complete = selection.items_status == "complete" and not (
        {"truncated_receipt", "incomplete_items", "multiple_receipts"} & warnings.keys()
        or any(box["edge_cut"] for box in evidence["boxes"])
    )
    seen_names: list[Span] = []
    for index in range(len(selection.items)):
        prefix = f"item.{index}."
        name_spans = fields.get(prefix + "name", [])
        item_amount_spans = [
            span for key in money_fields if key.startswith(prefix) for span in fields.get(key, [])
        ]
        if any(span.overlaps(prior) for span in name_spans for prior in seen_names + item_amount_spans):
            complete = False
            warnings["invalid_evidence"] = None
            name_spans = []
            fields.pop(prefix + "name", None)
        seen_names.extend(name_spans)
        name = _text(name_spans) or None
        qty = amount(prefix + "quantity", quantity=True)
        unit, price, discount = (amount(prefix + role) for role in ("unit_price", "line_total", "line_discount"))
        net_price = price
        product = qty * unit if qty is not None and unit is not None else None
        if discount and price is not None:
            discount_row, _ = resolver.row_coordinates(fields[prefix + "line_discount"])
            explicit_discount = discount < 0 or re.search(
                _ADJUSTMENT_LABELS["discount"], fold_receipt_text(discount_row),
            )
            if product is None:
                line_adjustments_unknown = True
            elif price == product and explicit_discount:
                net_price = price - abs(discount)
                line_discount_applied = True
            elif price == product - abs(discount):
                line_discount_applied = True
            else:
                line_adjustments_unknown = True
                line_mismatch = price != product or line_mismatch
        elif product is not None and price is not None and price != product:
            line_mismatch = True
        if name is not None:
            items.append({"name": name, "price": _json_number(price)})
            printed_prices.append(price)
            if net_price is not None:
                prices.append(net_price)
        if name is None or price is None:
            complete = False

    if selection.items and not complete:
        warnings["incomplete_items"] = None
    items_sum = sum(prices, Decimal(0)) if items and len(prices) == len(items) else None
    discount_total = Decimal(0)
    additive_tax = Decimal(0)
    printed_tax: Decimal | None = None
    net_adjustments = Decimal(0)
    ambiguous_adjustments = line_adjustments_unknown
    for index, adjustment in enumerate(selection.adjustments):
        amount_key = f"adjustment.{index}.amount"
        value = amount(amount_key)
        labels = fields.get(f"adjustment.{index}.label", [])
        label = fold_receipt_text(_text(labels))
        context = fold_receipt_text(" ".join(
            resolver.boxes[box_id]["text"]
            for box_id in dict.fromkeys(
                box_id for span in labels + fields.get(amount_key, []) for box_id in resolver.rows[span.box_id]
            )
        ))
        pattern = _ADJUSTMENT_LABELS.get(adjustment.kind)
        if (
            value is None or not label or (pattern and not re.search(pattern, label))
            or adjustment.scope != "receipt" or adjustment.treatment == "unknown"
            or (adjustment.treatment != "included" and _INCLUDED.search(context))
            or (adjustment.kind == "discount" and adjustment.treatment == "add")
            or (adjustment.kind == "discount" and adjustment.treatment == "subtract" and line_discount_applied)
        ):
            ambiguous_adjustments = True
            continue
        if adjustment.kind == "tax":
            printed_tax = (printed_tax or Decimal(0)) + value
            if adjustment.treatment == "add":
                additive_tax += value
        if adjustment.treatment == "subtract":
            net_adjustments -= abs(value)
            if adjustment.kind == "discount":
                discount_total += abs(value)
        elif adjustment.treatment == "add":
            net_adjustments += value

    if ambiguous_adjustments:
        warnings["ambiguous_adjustments"] = None
    if line_mismatch:
        warnings["item_amount_mismatch"] = None
    calculated = items_sum + net_adjustments if complete and not ambiguous_adjustments and items_sum is not None else None
    difference = total - calculated if total is not None and calculated is not None else None
    subtotal_mismatch = (
        complete and items_sum is not None and subtotal is not None
        and subtotal not in (
            items_sum, items_sum - discount_total,
            sum((price for price in printed_prices if price is not None), Decimal(0)),
        )
        and (printed_tax is None or subtotal != items_sum - printed_tax)
    )
    status = "insufficient_data" if difference is None else "balanced"
    if difference is not None and (difference or line_mismatch or subtotal_mismatch):
        status = "mismatch"
    if not items and all(value is None for value in (merchant, date, time, subtotal, total, printed_tax)):
        return None
    return ResolvedReceipt(
        transaction={
            "merchant_name": merchant, "transaction_date": date, "transaction_time": time, "items": items,
            "subtotal_amount": _json_number(subtotal), "tax_amount": _json_number(printed_tax),
            "total_amount": _json_number(total), "currency": currency,
        },
        validation={
            "status": status, "items_sum": _json_number(items_sum),
            "discount_amount": _json_number(discount_total) if not ambiguous_adjustments else None,
            "tax_amount": _json_number(additive_tax) if not ambiguous_adjustments else None,
            "calculated_total": _json_number(calculated), "difference": _json_number(difference),
        },
        warnings=list(warnings), provenance=fields, printed_total=total, printed_item_amounts=printed_prices,
    )
