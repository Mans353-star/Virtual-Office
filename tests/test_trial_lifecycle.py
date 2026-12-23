from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from mintora_tenants import (
    activate_first_package, get_trial_status, init_registry,
    provision_tenant, record_first_paid_conversion, set_tenant_status,
)


def _tenant(tmp_path):
    registry = tmp_path / "registry.sqlite3"
    data_dir = tmp_path / "data"
    init_registry(str(registry), str(data_dir))
    tenant = provision_tenant(
        str(registry), str(data_dir), "Trial Tenant",
        "trial-owner@example.invalid", "TrialPassword-Strong-123",
    )
    with sqlite3.connect(registry) as conn:
        created_at = conn.execute(
            "SELECT created_at FROM tenants WHERE id=?", (tenant["tenant_id"],)
        ).fetchone()[0]
    return registry, data_dir, tenant, datetime.fromisoformat(created_at)


def test_trial_starts_on_first_package_activation_for_seven_days(tmp_path):
    registry, _data, tenant, created = _tenant(tmp_path)
    activation = created + timedelta(days=10)
    result = activate_first_package(
        str(registry), tenant["tenant_id"], activation,
    )
    assert result["trial_status"] == "active"
    assert datetime.fromisoformat(result["first_package_activation_at"]) == activation
    assert datetime.fromisoformat(result["trial_expires_at"]) == activation + timedelta(days=7)

    repeated = activate_first_package(
        str(registry), tenant["tenant_id"], activation + timedelta(days=2),
    )
    assert repeated == result
    expired = get_trial_status(
        str(registry), tenant["tenant_id"], activation + timedelta(days=7),
    )
    assert expired["trial_status"] == "expired"


def test_trial_activation_after_fourteen_days_is_ineligible(tmp_path):
    registry, _data, tenant, created = _tenant(tmp_path)
    result = activate_first_package(
        str(registry), tenant["tenant_id"], created + timedelta(days=15),
    )
    assert result["trial_status"] == "ineligible"
    assert result["trial_expires_at"] is None


def test_first_paid_conversion_records_velocity_once(tmp_path):
    registry, _data, tenant, created = _tenant(tmp_path)
    activation = created + timedelta(days=2)
    activate_first_package(str(registry), tenant["tenant_id"], activation)
    paid_at = activation + timedelta(days=3, hours=4)
    result = record_first_paid_conversion(
        str(registry), tenant["tenant_id"], paid_at,
    )
    assert result["conversion_velocity_seconds"] == int(timedelta(days=3, hours=4).total_seconds())
    status = get_trial_status(str(registry), tenant["tenant_id"], paid_at)
    assert status["trial_status"] == "converted"
    repeated = record_first_paid_conversion(
        str(registry), tenant["tenant_id"], paid_at + timedelta(days=1),
    )
    assert repeated == result


def test_paid_before_first_package_activation_never_starts_trial(tmp_path):
    registry, _data, tenant, created = _tenant(tmp_path)
    record_first_paid_conversion(
        str(registry), tenant["tenant_id"], created + timedelta(days=1),
    )
    result = activate_first_package(
        str(registry), tenant["tenant_id"], created + timedelta(days=2),
    )
    assert result["trial_status"] == "converted"
    assert result["trial_expires_at"] is None


def test_suspended_or_invalid_tenant_cannot_activate_trial(tmp_path):
    registry, _data, tenant, _created = _tenant(tmp_path)
    set_tenant_status(str(registry), tenant["tenant_id"], "suspended")
    with pytest.raises(ValueError, match="Suspended"):
        activate_first_package(str(registry), tenant["tenant_id"])
    assert get_trial_status(str(registry), "not-a-tenant") is None
