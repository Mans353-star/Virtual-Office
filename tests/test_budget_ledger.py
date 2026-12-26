from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from budget_ledger import (
    BudgetBlocked,
    get_tenant_budget_policy,
    init_budget_ledger,
    list_budget_reservations,
    reserve_budget,
    set_tenant_budget_policy,
    transition_budget_reservation,
)


def test_daily_budget_reservation_is_atomic_under_concurrency(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    init_budget_ledger(path)

    def reserve(index):
        try:
            reserve_budget(path, "tenant-a", f"event-{index}", 60,
                           default_daily=100, default_monthly=500)
            return "reserved"
        except BudgetBlocked as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(reserve, range(12)))

    assert results.count("reserved") == 1
    assert results.count("BLOCKED_DAILY_BUDGET") == 11


def test_monthly_budget_blocks_even_when_daily_budget_has_capacity(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    reserve_budget(path, "tenant-a", "event-1", 80,
                   default_daily=1000, default_monthly=100)
    with pytest.raises(BudgetBlocked) as exc:
        reserve_budget(path, "tenant-a", "event-2", 30,
                       default_daily=1000, default_monthly=100)
    assert exc.value.code == "BLOCKED_MONTHLY_BUDGET"


def test_unlimited_is_not_implicit_and_requires_explicit_expiring_approval(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    with pytest.raises(BudgetBlocked) as exc:
        reserve_budget(path, "tenant-a", "blocked", 11,
                       default_daily=10, default_monthly=10)
    assert exc.value.code == "BLOCKED_DAILY_BUDGET"

    expiry = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    with pytest.raises(ValueError):
        set_tenant_budget_policy(
            path, "tenant-a", daily_limit_units=0, monthly_limit_units=0,
            actor_user_id="platform-admin", reason="approved test",
            unlimited_enabled=True, unlimited_expires_at=expiry,
        )
    policy = set_tenant_budget_policy(
        path, "tenant-a", daily_limit_units=0, monthly_limit_units=0,
        actor_user_id="platform-admin", reason="approved test",
        unlimited_enabled=True, approval_ref="APPROVAL-TEST-1",
        unlimited_expires_at=expiry,
    )
    assert policy["unlimited_enabled"] is True
    reserve_budget(path, "tenant-a", "unlimited-ok", 5000,
                   default_daily=10, default_monthly=10)
    snapshot = get_tenant_budget_policy(path, "tenant-a",
                                        default_daily=1, default_monthly=1)
    assert snapshot["unlimited_valid"] is True


def test_submitted_budget_reservation_cannot_be_released_as_unspent(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    reserve_budget(path, "tenant-a", "event-1", 25,
                   default_daily=100, default_monthly=100)
    assert transition_budget_reservation(path, "event-1", "submitted")
    assert transition_budget_reservation(path, "event-1", "released") is False
    assert transition_budget_reservation(path, "event-1", "review", actual_units=25)
    assert list_budget_reservations(path)[0]["state"] == "review"

def test_missing_tenant_policy_fails_closed_instead_of_becoming_unlimited(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    with pytest.raises(BudgetBlocked) as exc:
        reserve_budget(path, "tenant-unconfigured", "event-no-policy", 1)
    assert exc.value.code == "BLOCKED_BUDGET_POLICY"


def test_released_budget_event_id_cannot_be_reused(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    reserve_budget(path, "tenant-a", "event-released", 25,
                   default_daily=100, default_monthly=100)
    assert transition_budget_reservation(path, "event-released", "released")
    with pytest.raises(BudgetBlocked) as exc:
        reserve_budget(path, "tenant-a", "event-released", 25,
                       default_daily=100, default_monthly=100)
    assert exc.value.code == "BLOCKED_BUDGET_POLICY"

