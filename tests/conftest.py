"""Shared test isolation defaults for Mintora."""
import pytest


@pytest.fixture(autouse=True)
def use_test_runtime_environment(monkeypatch):
    monkeypatch.setenv("MINTORA_ENV", "test")
    monkeypatch.setenv("MINTORA_WALLET_LEDGER_REQUIRED", "false")
    monkeypatch.setenv("MINTORA_WALLET_PREFLIGHT_REQUIRED", "false")
