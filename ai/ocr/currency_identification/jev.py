"""Identify the payable currency from OCR evidence or the receipt photo."""

from ai.ocr.content_filter.jev_client import JEV_MODEL, call_jev, read_choice
from ai.ocr.content_filter.normalization import printed_payable_currency
from ai.ocr.jev_image import receipt_photo_context

from .codes import CURRENCY_CODES

_UNKNOWN = "unknown"
_CRITERIA = {
    **{code: f"The final payable amount is in ISO 4217 currency {code}." for code in CURRENCY_CODES},
    _UNKNOWN: "The payable currency is ambiguous, unreadable, absent, or outside the choices.",
}


def identify_receipt_currency(
    image_bytes: bytes, *, api_key: str, payable_row: str = "", merchant_row: str = ""
) -> str | None:
    """Use explicit payable-row evidence before asking Jev to inspect the photo."""
    if currency := printed_payable_currency(payable_row):
        return currency
    context = receipt_photo_context(image_bytes)
    if payable_row:
        context["state"]["ocr_payable_row"] = payable_row
    if merchant_row:
        context["state"]["ocr_merchant_row"] = merchant_row
    answers = call_jev(
        {
            "model": JEV_MODEL,
            **context,
            "questions": {
                "currency": {
                    "type": "choice",
                    "instructions": (
                        "Which currency is used for the final amount the merchant charged in `photo`? "
                        "Check the photo against the OCR hints, if present. Prefer the currency next to "
                        "the payable amount. Exclude optional conversions, tender and change. Use location "
                        "to disambiguate shared symbols only. Choose unknown if the payable currency is unclear."
                    ),
                    "criteria": _CRITERIA,
                },
            },
        },
        api_key,
    )
    choice = read_choice(
        answers.get("currency"), _CRITERIA, question="currency",
        abstain=_UNKNOWN, minimum_probability=0.80,
    )
    return None if choice == _UNKNOWN else choice
