"""Rank spending categories and write a short description of the leading tags."""

from collections.abc import Iterable
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from ai.ocr.tag_assignment.spending_tags import SPENDING_TAGS
from ai.openai_responses import request_json

PROFILE_TAGS = frozenset(SPENDING_TAGS) - {"Other"}
INSTRUCTIONS = """Write a short title and one funny sentence in natural Vietnamese.
Use polite, deadpan humor with a slightly dark edge. Pick one concrete scene for the
leading spending category and land the joke on a short, unexpected final beat. The
wallet can act like it is negotiating a truce, awaiting a verdict, or quietly planning
its escape. Aim the joke at the wallet or the categories. Keep it playful and gentle
around health, family, and debt. Avoid insults, profanity, violence, and real tragedy.
Example for Travel followed by Education: “Ví được quyền im lặng” / “Du lịch khai hết,
Giáo dục xin giảm nhẹ, còn cái ví giữ quyền im lặng vì mở miệng lần nào cũng tốn tiền.”
Vary the scene and wording.
Use only the provided categories and relative shares. Avoid listing all categories,
inventing purchases or percentages, guessing about the person, or giving financial
advice. Return plain text without markdown in the title and description fields."""


class PersonaSlice(BaseModel):
    tag: str | None
    share_tenths: int


class SpendingProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]


def spending_pattern(categories: Iterable[tuple[str | None, int]]) -> list[PersonaSlice]:
    positive = [(tag, amount) for tag, amount in categories if amount > 0]
    total = sum(amount for _, amount in positive)
    if not total:
        return []

    ranked = sorted(
        ((tag, amount) for tag, amount in positive if tag in PROFILE_TAGS),
        key=lambda entry: (-entry[1], entry[0] or ""),
    )[:3]
    remainder = total - sum(amount for _, amount in ranked)
    rows = [*ranked, (None, remainder)] if remainder else ranked
    fractions = [divmod(amount * 1000, total) for _, amount in rows]
    shares = [whole for whole, _ in fractions]
    # Give rounding units to the largest fractional shares so the chart adds to 100%.
    by_fraction = sorted(range(len(shares)), key=lambda index: fractions[index][1], reverse=True)
    for index in by_fraction[:1000 - sum(shares)]:
        shares[index] += 1
    return [PersonaSlice(tag=tag, share_tenths=share) for (tag, _), share in zip(rows, shares, strict=True)]


def generate_profile(pattern: list[PersonaSlice], api_key: str) -> SpendingProfile:
    context = [
        {"tag": row.tag, "share_percent": row.share_tenths / 10}
        for row in pattern if row.tag is not None
    ]
    return request_json(
        SpendingProfile, "spending_profile", INSTRUCTIONS, context, api_key, max_output_tokens=320, timeout=20,
    )
