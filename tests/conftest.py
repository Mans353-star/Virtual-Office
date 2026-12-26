"""Shared test isolation defaults for Mintora."""
import os

import pytest

# Set the environment before test modules import app.py.
os.environ.setdefault("MINTORA_ENV", "test")
os.environ.setdefault("MINTORA_WALLET_LEDGER_REQUIRED", "false")
os.environ.setdefault("MINTORA_WALLET_PREFLIGHT_REQUIRED", "false")
os.environ.setdefault("MINTORA_TEST_ALLOW_LEGACY_API", "1")


@pytest.fixture(autouse=True)
def use_test_runtime_environment(monkeypatch):
    monkeypatch.setenv("MINTORA_ENV", "test")
    monkeypatch.setenv("MINTORA_WALLET_LEDGER_REQUIRED", "false")
    monkeypatch.setenv("MINTORA_WALLET_PREFLIGHT_REQUIRED", "false")
    monkeypatch.setenv("MINTORA_TEST_ALLOW_LEGACY_API", "1")
    import app as mintora_app
    monkeypatch.setitem(mintora_app.app.config, "MINTORA_TEST_ALLOW_LEGACY_API", True)
