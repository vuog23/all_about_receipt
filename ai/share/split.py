"""Calculate whole-dong shares without rounding individual item portions early."""

from fractions import Fraction
from uuid import UUID


def split_bill(
    prices: list[int], total: int, members: list[UUID], assignments: list[list[UUID]],
) -> dict[UUID, int]:
    if len(prices) != len(assignments):
        raise ValueError("Assign every receipt item.")
    weights = dict.fromkeys(members, Fraction(0))
    for price, assigned in zip(prices, assignments, strict=True):
        if not assigned or len(set(assigned)) != len(assigned) or not set(assigned) <= weights.keys():
            raise ValueError("Assign every item to one or more selected participants.")
        for member in assigned:
            weights[member] += Fraction(price, len(assigned))

    subtotal = sum(prices)
    if subtotal <= 0:
        raise ValueError("The item subtotal must be positive.")
    exact = {member: weight * total / subtotal for member, weight in weights.items()}
    rounded = {member: int(value) for member, value in exact.items()}
    remainder = total - sum(rounded.values())
    # Stable sort gives ties to the earlier selected participant.
    by_remainder = sorted(members, key=lambda member: exact[member] - rounded[member], reverse=True)
    for member in by_remainder[:remainder]:
        rounded[member] += 1
    return rounded
