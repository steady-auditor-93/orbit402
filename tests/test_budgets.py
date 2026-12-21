"""Unit tests for Orbit402 delegation/budget logic (no network)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))

import pytest  # noqa: E402

from orbit402.budgets import (  # noqa: E402
    BudgetError,
    BudgetTracker,
    Delegation,
    split_amounts,
    xlm_to_stroops,
)

NOW = 1_767_225_600.0  # 2026-01-01T00:00:00Z


def make_tracker(**kw) -> BudgetTracker:
    d = Delegation(
        owner="GOWNER",
        agent="GAGENT",
        daily_cap=kw.get("daily_cap", xlm_to_stroops(0.5)),
        per_call_cap=kw.get("per_call_cap", xlm_to_stroops(0.1)),
        expiry_ledger=kw.get("expiry_ledger", 10_000),
        allowlist=kw.get("allowlist", {"forecast", "sentiment"}),
        active=kw.get("active", True),
    )
    return BudgetTracker(d)


def test_happy_path_records_spend():
    t = make_tracker()
    t.check("forecast", 500_000, nonce=1, ledger_seq=100, now=NOW)
    t.record(500_000, nonce=1, now=NOW)
    assert t.spent_today(NOW) == 500_000
    assert t.remaining_today(NOW) == xlm_to_stroops(0.5) - 500_000


def test_per_call_cap():
    t = make_tracker(per_call_cap=100_000)
    with pytest.raises(BudgetError, match="per-call cap"):
        t.check("forecast", 500_000, nonce=1, ledger_seq=100, now=NOW)


def test_daily_cap():
    t = make_tracker(daily_cap=500_000, per_call_cap=500_000)
    t.record(500_000, nonce=1, now=NOW)
    with pytest.raises(BudgetError, match="daily cap"):
        t.check("forecast", 300_000, nonce=2, ledger_seq=100, now=NOW)


def test_daily_cap_resets_next_day():
    t = make_tracker(daily_cap=500_000, per_call_cap=500_000)
    t.record(500_000, nonce=1, now=NOW)
    t.check("forecast", 500_000, nonce=2, ledger_seq=100, now=NOW + 86_400)


def test_replay_nonce_rejected():
    t = make_tracker()
    t.record(500_000, nonce=7, now=NOW)
    with pytest.raises(BudgetError, match="replay"):
        t.check("forecast", 500_000, nonce=7, ledger_seq=100, now=NOW)


def test_expired_and_revoked():
    t = make_tracker(expiry_ledger=200)
    with pytest.raises(BudgetError, match="expired"):
        t.check("forecast", 500_000, nonce=1, ledger_seq=201, now=NOW)
    t2 = make_tracker(active=False)
    with pytest.raises(BudgetError, match="revoked"):
        t2.check("forecast", 500_000, nonce=1, ledger_seq=100, now=NOW)


def test_allowlist():
    t = make_tracker(allowlist={"forecast"})
    with pytest.raises(BudgetError, match="allowlist"):
        t.check("sentiment", 300_000, nonce=1, ledger_seq=100, now=NOW)


def test_invalid_delegation_caps():
    with pytest.raises(ValueError):
        Delegation("o", "a", daily_cap=100, per_call_cap=200, expiry_ledger=1)


def test_split_amounts_exact_and_remainder_to_last():
    assert split_amounts(500_000, [9_000, 1_000]) == [450_000, 50_000]
    # Odd price: last share absorbs rounding, total stays exact.
    amounts = split_amounts(333_333, [9_000, 1_000])
    assert sum(amounts) == 333_333
    assert amounts[0] == 299_999
    assert split_amounts(123, []) == [123]
    with pytest.raises(ValueError):
        split_amounts(100, [5_000])
