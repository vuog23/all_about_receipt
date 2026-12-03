"""Summarize saved receipts for a browser."""

from calendar import monthrange
from collections import Counter
from datetime import date
from decimal import Decimal
from uuid import UUID

from psycopg.rows import DictRow
from pydantic import BaseModel

from ai.persona.spending import PersonaSlice, spending_pattern

from .exchange_rates import ExchangeRateError, get_vnd_rate, round_dong


class SpendTotal(BaseModel):
    name: str | None
    total_vnd: int


class RecentTransaction(BaseModel):
    id: UUID
    date: date
    merchant_name: str | None
    tag: str | None
    total_amount: int | float | None
    currency: str | None
    total_vnd: int | None


class SpendingSummary(BaseModel):
    total_vnd: int
    receipt_count: int
    excluded_count: int
    pending_conversion_count: int
    categories: list[SpendTotal]
    persona: list[PersonaSlice]
    persona_token: str | None = None
    weeks: list[SpendTotal]
    months: list[SpendTotal]
    top_merchants: list[SpendTotal]
    recent: list[RecentTransaction]


def _receipt_vnd(
    amount: float,
    currency: str | None,
    stored_vnd: int | None,
    rates: dict[str, Decimal | None],
) -> int | None:
    if stored_vnd is not None:
        return round_dong(Decimal(str(stored_vnd)))
    if currency == "VND":
        return round_dong(Decimal(str(amount)))
    if not currency:
        return None
    if currency not in rates:
        try:
            rates[currency], _ = get_vnd_rate(currency)
        except ExchangeRateError:
            rates[currency] = None
    rate = rates[currency]
    return round_dong(Decimal(str(amount)) * rate) if rate is not None else None


def summarize_spending(rows: list[DictRow], month: date | None) -> SpendingSummary:
    days = monthrange(month.year, month.month)[1] if month else 0
    categories: Counter[str | None] = Counter()
    merchants: Counter[str] = Counter()
    monthly_totals: Counter[date] = Counter()
    rates: dict[str, Decimal | None] = {}
    weeks = [0] * ((days + 6) // 7)
    recent: list[RecentTransaction] = []
    excluded = 0
    pending = 0
    for row in rows:
        transaction = row["transaction"]
        merchant = transaction.get("merchant_name")
        currency = transaction.get("currency")
        amount = transaction.get("total_amount")
        spend_date = row["spend_date"]
        tag = row["tag"]
        if amount is None:
            excluded += 1
            continue
        total = _receipt_vnd(amount, currency, transaction.get("total_amount_vnd"), rates)
        if total is not None:
            categories[tag] += total
            if month:
                weeks[(spend_date.day - 1) // 7] += total
            else:
                monthly_totals[spend_date.replace(day=1)] += total
            if merchant:
                merchants[merchant] += total
        else:
            pending += 1

        if len(recent) < 30:
            recent.append(RecentTransaction(
                id=row["id"], date=spend_date, merchant_name=merchant, tag=tag,
                currency=currency, total_amount=amount, total_vnd=total,
            ))

    return SpendingSummary(
        total_vnd=categories.total(), receipt_count=len(rows), excluded_count=excluded,
        pending_conversion_count=pending,
        categories=[SpendTotal(name=tag, total_vnd=total) for tag, total in categories.most_common() if total],
        persona=spending_pattern(categories.items()),
        weeks=[SpendTotal(name=f"{start}–{min(start + 6, days)}", total_vnd=total)
               for start, total in zip(range(1, days + 1, 7), weeks)],
        months=[SpendTotal(name=f"{period.month:02}/{period.year}", total_vnd=monthly_totals[period])
                for period in sorted(monthly_totals)[-6:]],
        top_merchants=[SpendTotal(name=name, total_vnd=total) for name, total in merchants.most_common(5) if total],
        recent=recent,
    )
