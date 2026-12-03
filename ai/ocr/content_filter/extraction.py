"""Use Jev to select receipt fields from OCR candidate row IDs."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict

from .jev_client import JEV_MODEL, JevError, call_jev, load_jev_key, read_choice
from .normalization import has_printed_money
from .text_patterns import DATE_PATTERN, TIME_PATTERN, fold_receipt_text

if TYPE_CHECKING:
    from ai.ocr.receipt_scanner import TextRow

    from .candidates import ReceiptCandidates


class ReceiptDecisions(TypedDict):
    merchant: str | None
    items: list[str]
    date: str | None
    time: str | None
    subtotal_amount: NotRequired[str | None]
    tax_amount: NotRequired[str | None]
    total_amount: str | None


_NO_MATCH = "no_matching_row"
_CHOICE_MINIMUM = 0.65
_ChoiceCandidates = Literal[
    "merchant_candidates", "date_candidates", "time_candidates",
    "subtotal_candidates", "tax_candidates", "total_candidates",
]
_SINGLE_FIELDS: tuple[tuple[str, _ChoiceCandidates, str], ...] = (
    (
        "merchant",
        "merchant_candidates",
        "Which row names the storefront or seller for this sale? Exclude operators, addresses, payment processors, and ads.",
    ),
    ("date", "date_candidates", "Which row gives the purchase date? Exclude print, promotion, and card expiry dates."),
    ("time", "time_candidates", "Which row gives the purchase time? Exclude opening hours and reprint times."),
    (
        "subtotal_amount",
        "subtotal_candidates",
        (
            "Which row prints the subtotal for all purchased goods or services before tax? "
            "Look for Subtotal, Net Total, Tạm tính, or Cộng tiền hàng. Exclude individual prices, "
            "standalone discounts, taxable bases for one tax rate, and the payable total. "
            "If the label and amount are on separate rows, select the amount row."
        ),
    ),
    (
        "tax_amount",
        "tax_candidates",
        (
            "Which row prints the receipt-wide monetary tax, whether charged separately or already included? "
            "Look for Tax, VAT, Thuế GTGT, or Tiền thuế. Prefer an aggregate when several taxes are listed. "
            "If there are only separate components and no aggregate, abstain. Exclude rates, taxable bases, "
            "registration numbers, and the payable amount. Select the row with the tax amount itself."
        ),
    ),
    (
        "total_amount",
        "total_candidates",
        (
            "Which row contains the final amount payable for this transaction after discounts "
            "and applicable tax? Exclude subtotals, tax-only lines, tenders, change, individual "
            "prices, and advertised or prize amounts. Select a row containing the amount itself."
        ),
    ),
)


def extract_receipt_ids(
    rows: Sequence[TextRow],
    candidates: ReceiptCandidates,
    *,
    api_key: str | None = None,
    noul_threshold: float = 0.70,
) -> ReceiptDecisions:
    """Return one original OCR ID per scalar field and accepted item IDs in order."""
    if not 0 <= noul_threshold <= 1:
        raise ValueError("The Noul threshold must be between 0 and 1.")
    row_ids = {row["id"] for row in rows}
    if len(row_ids) != len(rows) or _NO_MATCH in row_ids:
        raise ValueError(
            "OCR row IDs must be unique and distinct from the no-match option."
        )
    item_ids = set(candidates["item_candidates"])
    candidate_ids = item_ids.copy()
    for _, candidate_key, _ in _SINGLE_FIELDS:
        candidate_ids.update(candidates[candidate_key])
    if missing := candidate_ids - row_ids:
        raise ValueError(
            f"Unknown OCR candidate row IDs: {', '.join(sorted(missing))}."
        )

    state = [
        {"id": row["id"], "text": row["text"]}
        for row in rows
        if row["id"] in candidate_ids
    ]
    questions: dict[str, dict[str, object]] = {}
    choice_options: dict[str, set[str]] = {}
    for field, candidate_key, instructions in _SINGLE_FIELDS:
        field_ids = set(candidates[candidate_key])
        criteria = {}
        for row in state:
            if row["id"] not in field_ids:
                continue
            text = fold_receipt_text(row["text"])
            # Keep label-only rows as context for neighboring values.
            if field == "date" and not DATE_PATTERN.search(text):
                continue
            if field == "time" and not TIME_PATTERN.search(text):
                continue
            if field.endswith("_amount") and not has_printed_money(row["text"]):
                continue
            criteria[row["id"]] = row["text"]
        if not criteria:
            continue
        if len(criteria) >= 255:
            raise ValueError(
                f"Jev Choice supports at most 254 receipt candidates for {field} with abstention."
            )
        criteria[_NO_MATCH] = "No listed row provides clear evidence for this field."
        choice_options[field] = set(criteria)
        questions[field] = {
            "type": "choice",
            "instructions": instructions
            + " Pick no_matching_row if the field is missing or unclear.",
            "criteria": criteria,
        }

    item_questions: dict[str, str] = {}
    for row in state:
        row_id = row["id"]
        if row_id in item_ids:
            name = f"item_{row_id}"
            item_questions[name] = row_id
            questions[name] = {
                "type": "noul",
                "instructions": (
                    f"Does row {row_id} name a product, service, or add-on bought in this sale? "
                    "Use neighboring rows for context. A price-only row is insufficient."
                ),
                "criteria": {
                    "true": "A purchased product, service, or explicitly purchased add-on.",
                    "false": "A discount, tax, subtotal, total, tender, change, promotion, or unrelated detail.",
                },
            }

    selected: dict[str, str | None] = {}
    items: list[str] = []
    if questions:
        key = api_key.strip() if api_key is not None else load_jev_key()
        if not key:
            raise JevError(
                "Set TYPESAFE_API_KEY in the notebook kernel environment to run live Jev extraction."
            )
        answers = call_jev(
            {"model": JEV_MODEL, "state": state, "questions": questions}, key
        )
        for name, question in questions.items():
            answer = answers.get(name)
            if name in choice_options:
                choice = read_choice(
                    answer, choice_options[name], question=name,
                    abstain=_NO_MATCH, minimum_probability=_CHOICE_MINIMUM,
                )
                selected[name] = None if choice == _NO_MATCH else choice
            else:
                if not isinstance(answer, dict) or answer.get("type") != question["type"]:
                    raise JevError(f"Missing or invalid Jev answer for {name}.")
                probability = answer.get("noul")
                if (
                    isinstance(probability, bool)
                    or not isinstance(probability, (int, float))
                    or not 0 <= probability <= 1
                ):
                    raise JevError(f"Invalid Jev Noul probability for {name}.")
                if probability >= noul_threshold:
                    items.append(item_questions[name])

    return {
        "merchant": selected.get("merchant"),
        "items": items,
        "date": selected.get("date"),
        "time": selected.get("time"),
        "subtotal_amount": selected.get("subtotal_amount"),
        "tax_amount": selected.get("tax_amount"),
        "total_amount": selected.get("total_amount"),
    }


def selected_receipt_rows(
    rows: Sequence[TextRow], decisions: ReceiptDecisions
) -> list[TextRow]:
    """Build the downstream context from selected rows in OCR reading order."""
    selected = {
        decisions["merchant"],
        decisions["date"],
        decisions["time"],
        decisions.get("subtotal_amount"),
        decisions.get("tax_amount"),
        decisions["total_amount"],
        *decisions["items"],
    }
    return [row for row in rows if row["id"] in selected]
