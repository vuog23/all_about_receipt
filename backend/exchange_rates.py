"""Convert a receipt total to Vietnamese đồng using Frankfurter."""

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from urllib.request import urlopen

from ai.ocr.currency_identification.codes import CURRENCY_CODES

_RATE_ENDPOINT = "https://api.frankfurter.dev/v2/rate"


class ExchangeRateError(RuntimeError):
    """The exchange rate is unavailable or invalid."""


def round_dong(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


def convert_total_to_vnd(amount: float | Decimal, currency: str) -> tuple[int, str | None]:
    """Return whole dong and the reference rate date, if an exchange was needed."""
    total = Decimal(str(amount))
    if not total.is_finite() or currency not in CURRENCY_CODES:
        raise ExchangeRateError("Invalid source amount or currency.")
    if currency == "VND":
        return round_dong(total), None

    rate, rate_date = get_vnd_rate(currency)
    return round_dong(total * rate), rate_date


def get_vnd_rate(currency: str) -> tuple[Decimal, str]:
    if currency not in CURRENCY_CODES:
        raise ExchangeRateError("Invalid source currency.")
    try:
        with urlopen(f"{_RATE_ENDPOINT}/{currency.lower()}/vnd", timeout=5) as response:
            quote = json.loads(response.read(8192), parse_float=Decimal)
        if not isinstance(quote, dict) or quote.get("base") != currency or quote.get("quote") != "VND":
            raise ValueError("Unexpected currency pair.")
        rate = quote["rate"]
        if type(rate) not in (int, Decimal) or not Decimal(rate).is_finite() or rate <= 0:
            raise ValueError("Invalid exchange rate.")
        rate_date = date.fromisoformat(quote["date"]).isoformat()
        return Decimal(rate), rate_date
    except (OSError, ArithmeticError, ValueError, KeyError, TypeError) as exc:
        raise ExchangeRateError("Could not obtain a VND reference rate.") from exc
