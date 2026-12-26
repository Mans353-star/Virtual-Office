import pytest

import app as mintora_app
from budget_ledger import set_tenant_budget_policy
from app import AIError, call_with_fallback


def test_daily_budget_block_happens_before_external_provider_call(monkeypatch, tmp_path):
    wallet_db = tmp_path / "wallet.sqlite3"
    monkeypatch.setattr(mintora_app, "WALLET_DB_PATH", str(wallet_db))
    set_tenant_budget_policy(
        wallet_db, "tenant-budget-gate",
        daily_limit_units=10, monthly_limit_units=100,
        actor_user_id="platform-admin", reason="isolated integration test",
    )

    provider_calls = []
    monkeypatch.setattr(mintora_app, "_wallet_ledger_enforced_for_tenant", lambda _tenant: True)
    monkeypatch.setattr(mintora_app, "current_search_tenant_id", lambda: "tenant-budget-gate")
    monkeypatch.setattr(
        mintora_app, "_wallet_policy_snapshot_for_task",
        lambda _task_id: {
            "policy_version_id": "policy-test-v1",
            "rate_card": {"version": "rate-test-v1"},
            "commercial_policy": {},
        },
    )
    monkeypatch.setattr(mintora_app, "_estimate_wallet_units", lambda *_args, **_kwargs: 50)
    monkeypatch.setattr(mintora_app, "tenant_wallet_balance", lambda *_args: {"available_units": 1000})
    monkeypatch.setattr(mintora_app, "reserve_ai_tokens", lambda *_args: "ai-reservation")
    monkeypatch.setattr(mintora_app, "transition_ai_reservation", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(mintora_app, "transition_wallet_reservation", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(mintora_app, "create_or_get_spend_approval", lambda **_kwargs: {
        "status": "approved", "approval_id": "approval-test",
    })
    monkeypatch.setitem(
        mintora_app.PROVIDERS, "gemini",
        lambda *_args, **_kwargs: provider_calls.append("called") or "unexpected provider response",
    )

    with pytest.raises(AIError, match="BLOCKED_DAILY_BUDGET"):
        call_with_fallback(
            "gemini", "gemini-3.8-flash", "system", "user",
            chain=["gemini-3.8-flash"], task_id=77, agent_role="executor",
        )

    assert provider_calls == []
