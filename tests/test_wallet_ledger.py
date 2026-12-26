import sqlite3
from datetime import datetime, timezone

import pytest

from wallet_ledger import (
    WalletInsufficientBalance,
    admin_release_wallet_reservation,
    approve_topup_request,
    create_topup_request,
    platform_wallet_balance,
    record_platform_funding,
    reject_topup_request,
    reserve_wallet_units,
    tenant_wallet_balance,
    tenant_wallet_credited_units,
    transition_wallet_reservation,
    wallet_reconciliation_summary,
)


def _fund_platform(path, units=1000):
    return record_platform_funding(
        path, transaction_id="fund-1", idempotency_key="fund-once",
        amount_units=units, amount_minor=2500, currency="EGP",
        receipt_ref="bank-receipt-001", actor_user_id="platform-owner",
    )


def test_double_entry_manual_funding_and_tenant_transfer(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 1000)
    request_id = create_topup_request(
        path, request_id="request-a", tenant_id="tenant-a",
        amount_minor=2500, currency="EGP", receipt_ref="customer-receipt-9",
        requested_by="tenant-owner",
    )
    tx = approve_topup_request(
        path, request_id=request_id, amount_units=700,
        idempotency_key="tenant-a-credit-1", actor_user_id="platform-gm",
    )
    assert tx == "transfer:request-a"
    assert platform_wallet_balance(path) == 300
    assert tenant_wallet_balance(path, "tenant-a") == {
        "balance_units": 700, "reserved_units": 0, "available_units": 700,
    }
    assert tenant_wallet_balance(path, "tenant-b")["balance_units"] == 0
    with sqlite3.connect(path) as conn:
        unbalanced = conn.execute(
            """SELECT transaction_id
               FROM wallet_entries
               GROUP BY transaction_id
               HAVING SUM(CASE WHEN direction='debit' THEN amount_units ELSE 0 END)
                   != SUM(CASE WHEN direction='credit' THEN amount_units ELSE 0 END)"""
        ).fetchall()
    assert unbalanced == []


def test_approved_topup_replay_must_match_original_amount_and_idempotency_key(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 500)
    create_topup_request(
        path, request_id="request-replay", tenant_id="tenant-replay",
        amount_minor=1000, currency="EGP", receipt_ref="receipt-replay",
        requested_by="owner-replay",
    )
    first = approve_topup_request(
        path, request_id="request-replay", amount_units=200,
        idempotency_key="credit-replay", actor_user_id="platform-gm",
    )
    assert approve_topup_request(
        path, request_id="request-replay", amount_units=200,
        idempotency_key="credit-replay", actor_user_id="platform-gm",
    ) == first
    with pytest.raises(ValueError, match="replay conflicts"):
        approve_topup_request(
            path, request_id="request-replay", amount_units=201,
            idempotency_key="credit-replay", actor_user_id="platform-gm",
        )
    with pytest.raises(ValueError, match="replay conflicts"):
        approve_topup_request(
            path, request_id="request-replay", amount_units=200,
            idempotency_key="different-key", actor_user_id="platform-gm",
        )
    assert tenant_wallet_balance(path, "tenant-replay")["balance_units"] == 200


def test_lifetime_customer_credits_are_scoped_to_the_requested_tenant(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 1000)
    for tenant, request, units in (("tenant-a", "credit-a", 100), ("tenant-b", "credit-b", 300)):
        create_topup_request(
            path, request_id=request, tenant_id=tenant,
            amount_minor=1000, currency="EGP", receipt_ref="receipt-" + request,
            requested_by="owner",
        )
        approve_topup_request(
            path, request_id=request, amount_units=units,
            idempotency_key="idem-" + request, actor_user_id="platform-gm",
        )
    assert tenant_wallet_credited_units(path, "tenant-a") == 100
    assert tenant_wallet_credited_units(path, "tenant-b") == 300


def test_wallet_reservation_blocks_overcommit_and_settles_actual_usage(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 500)
    create_topup_request(
        path, request_id="request-b", tenant_id="tenant-b",
        amount_minor=1000, currency="EGP", receipt_ref="receipt-b",
        requested_by="owner-b",
    )
    approve_topup_request(
        path, request_id="request-b", amount_units=400,
        idempotency_key="credit-b", actor_user_id="platform-gm",
    )
    reserve_wallet_units(
        path, "tenant-b", "reservation-1", 250,
        task_id=4, agent_role="executor", model="gpt-4o-mini",
    )
    assert tenant_wallet_balance(path, "tenant-b")["available_units"] == 150
    with pytest.raises(WalletInsufficientBalance):
        reserve_wallet_units(path, "tenant-b", "reservation-2", 151, task_id=5)
    assert transition_wallet_reservation(path, "reservation-1", "submitted") is True
    assert transition_wallet_reservation(
        path, "reservation-1", "settled", actual_units=200,
        usage_source="provider_reported",
    ) is True
    balance = tenant_wallet_balance(path, "tenant-b")
    assert balance["balance_units"] == 200
    assert balance["reserved_units"] == 0
    assert balance["available_units"] == 200
    with sqlite3.connect(path) as conn:
        entry = conn.execute(
            "SELECT direction,amount_units FROM wallet_entries WHERE transaction_id='usage:reservation-1' AND account_id='tenant:tenant-b'",
        ).fetchone()
    assert entry == ("debit", 200)


def test_wallet_settlement_cannot_overdraw_or_consume_other_reservations(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 500)
    create_topup_request(
        path, request_id="request-overrun", tenant_id="tenant-overrun",
        amount_minor=1000, currency="EGP", receipt_ref="receipt-overrun",
        requested_by="owner-overrun",
    )
    approve_topup_request(
        path, request_id="request-overrun", amount_units=100,
        idempotency_key="credit-overrun", actor_user_id="platform-gm",
    )
    reserve_wallet_units(path, "tenant-overrun", "reservation-a", 40)
    reserve_wallet_units(path, "tenant-overrun", "reservation-b", 50)
    transition_wallet_reservation(path, "reservation-a", "submitted")

    # The actual charge cannot consume units held for the second task.
    with pytest.raises(WalletInsufficientBalance, match="يتجاوز الرصيد المتاح"):
        transition_wallet_reservation(
            path, "reservation-a", "settled", actual_units=60,
            usage_source="provider_reported",
        )
    balance = tenant_wallet_balance(path, "tenant-overrun")
    assert balance == {
        "balance_units": 100, "reserved_units": 90, "available_units": 10,
    }
    with sqlite3.connect(path) as conn:
        state = conn.execute(
            "SELECT state FROM wallet_reservations WHERE reservation_id='reservation-a'"
        ).fetchone()[0]
        count = conn.execute(
            "SELECT COUNT(*) FROM wallet_transactions WHERE transaction_id='usage:reservation-a'"
        ).fetchone()[0]
    assert state == "submitted"
    assert count == 0

    # Once the other reservation is released, actual usage may exceed this
    # reservation's estimate, but must remain within the tenant's available balance.
    assert transition_wallet_reservation(path, "reservation-b", "released")
    assert transition_wallet_reservation(
        path, "reservation-a", "settled", actual_units=60,
        usage_source="provider_reported",
    )
    balance = tenant_wallet_balance(path, "tenant-overrun")
    assert balance == {
        "balance_units": 40, "reserved_units": 0, "available_units": 40,
    }


def test_sqlite_guard_rejects_direct_negative_tenant_debit(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 100)
    create_topup_request(
        path, request_id="request-trigger", tenant_id="tenant-trigger",
        amount_minor=100, currency="EGP", receipt_ref="receipt-trigger",
        requested_by="owner-trigger",
    )
    approve_topup_request(
        path, request_id="request-trigger", amount_units=25,
        idempotency_key="credit-trigger", actor_user_id="platform-gm",
    )
    with sqlite3.connect(path) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="cannot become negative"):
            conn.execute(
                """INSERT INTO wallet_entries
                   (transaction_id,account_id,direction,amount_units,created_at)
                   VALUES('direct-overdraft','tenant:tenant-trigger','debit',26,'2026-12-26T00:00:00Z')"""
            )
    assert tenant_wallet_balance(path, "tenant-trigger")["balance_units"] == 25


def test_wallet_reservation_release_does_not_debit(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 100)
    create_topup_request(
        path, request_id="request-c", tenant_id="tenant-c",
        amount_minor=500, currency="EGP", receipt_ref="receipt-c",
        requested_by="owner-c",
    )
    approve_topup_request(
        path, request_id="request-c", amount_units=80,
        idempotency_key="credit-c", actor_user_id="platform-gm",
    )
    reserve_wallet_units(path, "tenant-c", "reservation-c", 60)
    assert transition_wallet_reservation(path, "reservation-c", "released") is True
    balance = tenant_wallet_balance(path, "tenant-c")
    assert balance["balance_units"] == 80
    assert balance["reserved_units"] == 0


def test_manual_transfer_requires_funded_platform_account(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    create_topup_request(
        path, request_id="request-d", tenant_id="tenant-d",
        amount_minor=100, currency="EGP", receipt_ref="receipt-d",
        requested_by="owner-d",
    )
    with pytest.raises(WalletInsufficientBalance):
        approve_topup_request(
            path, request_id="request-d", amount_units=10,
            idempotency_key="credit-d", actor_user_id="platform-gm",
        )
    assert tenant_wallet_balance(path, "tenant-d")["balance_units"] == 0
    assert reject_topup_request(
        path, request_id="request-d", actor_user_id="platform-gm",
        reason="receipt not valid",
    ) is None


def test_wallet_transactions_and_entries_are_immutable(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 100)
    with sqlite3.connect(path) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE wallet_entries SET amount_units=1")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM wallet_transactions")



def test_submitted_hold_requires_audited_admin_release(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 200)
    create_topup_request(
        path, request_id="request-hold", tenant_id="tenant-hold",
        amount_minor=100, currency="EGP", receipt_ref="receipt-hold",
        requested_by="owner-hold",
    )
    approve_topup_request(
        path, request_id="request-hold", amount_units=150,
        idempotency_key="credit-hold", actor_user_id="platform-gm",
    )
    reserve_wallet_units(path, "tenant-hold", "hold-1", 120)
    transition_wallet_reservation(path, "hold-1", "submitted")
    with pytest.raises(ValueError):
        admin_release_wallet_reservation(
            path, reservation_id="hold-1", actor_user_id="platform-gm",
            reason="not confirmed", confirmed_no_charge=False,
        )
    assert tenant_wallet_balance(path, "tenant-hold")["reserved_units"] == 120
    assert admin_release_wallet_reservation(
        path, reservation_id="hold-1", actor_user_id="platform-gm",
        reason="Provider statement confirms request was rejected without charge.",
        confirmed_no_charge=True,
    ) is True
    assert tenant_wallet_balance(path, "tenant-hold")["available_units"] == 150


def test_platform_funding_idempotency_rejects_different_receipt_values(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 100)
    with pytest.raises(ValueError, match="idempotency key reused"):
        record_platform_funding(
            path, transaction_id="fund-other", idempotency_key="fund-once",
            amount_units=200, amount_minor=5000, currency="EGP",
            receipt_ref="different-receipt", actor_user_id="platform-owner",
        )



def test_wallet_reconciliation_separates_provider_reported_estimated_and_pending(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 1000)
    create_topup_request(
        path, request_id="request-recon", tenant_id="tenant-recon",
        amount_minor=1000, currency="EGP", receipt_ref="receipt-recon",
        requested_by="owner-recon",
    )
    approve_topup_request(
        path, request_id="request-recon", amount_units=800,
        idempotency_key="credit-recon", actor_user_id="platform-gm",
    )
    reserve_wallet_units(path, "tenant-recon", "recon-actual", 100)
    transition_wallet_reservation(path, "recon-actual", "submitted")
    transition_wallet_reservation(
        path, "recon-actual", "settled", actual_units=90,
        usage_source="provider_reported",
    )
    reserve_wallet_units(path, "tenant-recon", "recon-pending", 50)
    summary = wallet_reconciliation_summary(
        path, datetime.now(timezone.utc).strftime("%Y-%m"),
    )
    row = next(item for item in summary if item["tenant_id"] == "tenant-recon")
    assert row["wallet_provider_reported_units"] == 90
    assert row["wallet_provider_reported_calls"] == 1
    assert row["pending_reserved_units"] == 50
    assert row["pending_reservations"] == 1



def test_zero_unit_settlement_releases_hold_without_zero_value_transaction(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, 100)
    create_topup_request(
        path, request_id="zero-request", tenant_id="zero-tenant",
        amount_minor=100, currency="EGP", receipt_ref="zero-receipt",
        requested_by="zero-owner",
    )
    approve_topup_request(
        path, request_id="zero-request", amount_units=80,
        idempotency_key="zero-credit", actor_user_id="platform-gm",
    )
    reserve_wallet_units(path, "zero-tenant", "zero-hold", 10)
    transition_wallet_reservation(path, "zero-hold", "submitted")
    assert transition_wallet_reservation(
        path, "zero-hold", "settled", actual_units=0,
        usage_source="provider_reported",
    )
    balance = tenant_wallet_balance(path, "zero-tenant")
    assert balance["balance_units"] == 80
    assert balance["reserved_units"] == 0
    with sqlite3.connect(path) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM wallet_transactions WHERE transaction_id='usage:zero-hold'",
        ).fetchone()[0]
    assert count == 0



def test_wallet_rejects_fractional_and_boolean_financial_amounts(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    with pytest.raises(ValueError, match="whole integer"):
        record_platform_funding(
            path, transaction_id="fractional-fund", idempotency_key="fractional-key",
            amount_units=10.5, amount_minor=100, currency="EGP",
            receipt_ref="fractional-receipt", actor_user_id="platform-gm",
        )
    with pytest.raises(ValueError, match="whole integer"):
        create_topup_request(
            path, request_id="fractional-request", tenant_id="fractional-tenant",
            amount_minor=10.5, currency="EGP", receipt_ref="fractional-customer-receipt",
            requested_by="owner",
        )
    with pytest.raises(ValueError, match="whole integer"):
        reserve_wallet_units(path, "fractional-tenant", "fractional-hold", True)



def test_wallet_reservation_pins_policy_version_immutably(tmp_path):
    path = tmp_path / "wallet.sqlite3"
    _fund_platform(path, units=100)
    create_topup_request(
        path, request_id="policy-topup", tenant_id="tenant-policy",
        amount_minor=1000, currency="USD", receipt_ref="mock-policy-receipt",
        requested_by="tenant-owner",
    )
    approve_topup_request(
        path, request_id="policy-topup", amount_units=50,
        idempotency_key="policy-credit", actor_user_id="platform-gm",
    )
    reserve_wallet_units(
        path, "tenant-policy", "reservation-policy-1", 10,
        task_id=44, model="provider/model", policy_version_id="wallet-policy-v3-abcd",
    )
    with sqlite3.connect(path) as conn:
        row = conn.execute(
            "SELECT policy_version_id FROM wallet_reservations WHERE reservation_id=?",
            ("reservation-policy-1",),
        ).fetchone()
        assert row[0] == "wallet-policy-v3-abcd"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE wallet_reservations SET policy_version_id='wallet-policy-v4' WHERE reservation_id=?",
                ("reservation-policy-1",),
            )
    with pytest.raises(ValueError, match="idempotency conflict"):
        reserve_wallet_units(
            path, "tenant-policy", "reservation-policy-1", 10,
            task_id=44, model="provider/model", policy_version_id="wallet-policy-v4",
        )
