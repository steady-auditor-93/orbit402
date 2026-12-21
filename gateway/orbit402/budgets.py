"""Delegation and budget enforcement for Orbit402.

This module is the off-chain mirror of the Soroban contract's delegation
rules (`contracts/orbit402`). The gateway uses it to fail fast before
touching the network; the contract remains the on-chain source of truth
when the agent pays through `pay()`.

A *delegation* is a bounded spending mandate from a human owner to an
agent key:

* ``daily_cap``    -- max stroops the agent may spend per UTC day
* ``per_call_cap`` -- max stroops for a single API call
* ``expiry_ledger``-- Stellar ledger sequence after which the mandate dies
* ``allowlist``    -- optional set of service ids the agent may buy

All amounts are integer stroops (1 XLM = 10_000_000 stroops).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

STROOPS_PER_XLM = 10_000_000
DAY_SECONDS = 86_400


def xlm_to_stroops(xlm: float) -> int:
    return int(round(xlm * STROOPS_PER_XLM))


def stroops_to_xlm(stroops: int) -> float:
    return stroops / STROOPS_PER_XLM


class BudgetError(Exception):
    """Raised when a payment would violate the delegation."""


@dataclass
class Delegation:
    owner: str
    agent: str
    daily_cap: int
    per_call_cap: int
    expiry_ledger: int
    allowlist: set[str] = field(default_factory=set)
    active: bool = True

    def __post_init__(self) -> None:
        if self.daily_cap <= 0 or self.per_call_cap <= 0:
            raise ValueError("caps must be positive")
        if self.per_call_cap > self.daily_cap:
            raise ValueError("per_call_cap must not exceed daily_cap")


@dataclass
class BudgetTracker:
    """Tracks an agent's spend against its delegation, per UTC day."""

    delegation: Delegation
    _spent_by_day: dict[int, int] = field(default_factory=dict)
    _used_nonces: set[int] = field(default_factory=set)

    @staticmethod
    def current_day(now: float | None = None) -> int:
        return int((now if now is not None else time.time()) // DAY_SECONDS)

    def spent_today(self, now: float | None = None) -> int:
        return self._spent_by_day.get(self.current_day(now), 0)

    def check(
        self,
        service_id: str,
        price: int,
        nonce: int,
        ledger_seq: int,
        now: float | None = None,
    ) -> None:
        """Raise BudgetError if paying `price` for `service_id` is not allowed."""
        d = self.delegation
        if not d.active:
            raise BudgetError("delegation revoked")
        if ledger_seq > d.expiry_ledger:
            raise BudgetError("delegation expired")
        if d.allowlist and service_id not in d.allowlist:
            raise BudgetError(f"service {service_id!r} not in delegation allowlist")
        if price <= 0:
            raise BudgetError("price must be positive")
        if price > d.per_call_cap:
            raise BudgetError(
                f"price {price} exceeds per-call cap {d.per_call_cap}"
            )
        if nonce in self._used_nonces:
            raise BudgetError("nonce already used (replay)")
        if self.spent_today(now) + price > d.daily_cap:
            raise BudgetError(
                f"daily cap exceeded: spent {self.spent_today(now)} + {price}"
                f" > {d.daily_cap}"
            )

    def record(self, price: int, nonce: int, now: float | None = None) -> None:
        day = self.current_day(now)
        self._spent_by_day[day] = self._spent_by_day.get(day, 0) + price
        self._used_nonces.add(nonce)

    def remaining_today(self, now: float | None = None) -> int:
        return self.delegation.daily_cap - self.spent_today(now)


def split_amounts(price: int, splits_bps: list[int]) -> list[int]:
    """Split `price` by basis points; the last share takes the remainder.

    Mirrors the contract's rounding rule so off-chain quotes always match
    on-chain settlement to the stroop.
    """
    if not splits_bps:
        return [price]
    if sum(splits_bps) != 10_000 or any(b <= 0 for b in splits_bps):
        raise ValueError("splits must be positive and sum to 10000 bps")
    amounts: list[int] = []
    distributed = 0
    for i, bps in enumerate(splits_bps):
        if i == len(splits_bps) - 1:
            amount = price - distributed
        else:
            amount = price * bps // 10_000
        amounts.append(amount)
        distributed += amount
    return amounts
