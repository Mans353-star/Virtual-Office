import csv
import hashlib
import io
import json
import sqlite3
import zipfile

import pytest

from platform_usage_ledger import create_month_archive, month_summary, record_usage, usage_trends


def _record(path, **overrides):
    values = dict(
        tenant_id="tenant-a", task_id=41, agent_role="executor",
        provider="openai", model="gpt-test", input_units=100,
        output_units=40, total_units=140, cached_units=10,
        provider_request_id="req-1", usage_source="provider_reported",
        occurred_at="2026-12-10T12:00:00+00:00", event_id="event-1",
    )
    values.update(overrides)
    return record_usage(path, **values)


def test_usage_ledger_is_idempotent_and_append_only(tmp_path):
    path = tmp_path / "platform-usage.sqlite3"
    assert _record(path) is True
    assert _record(path) is False
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM provider_usage_events").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE provider_usage_events SET total_units=999 WHERE event_id='event-1'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM provider_usage_events WHERE event_id='event-1'")


def test_month_summary_keeps_tenants_and_providers_separate(tmp_path):
    path = tmp_path / "usage.sqlite3"
    _record(path)
    _record(path, event_id="event-2", tenant_id="tenant-b", provider="gemini",
            model="gemini-test", input_units=20, output_units=5, total_units=25,
            cached_units=0, provider_request_id="gem-2")
    _record(path, event_id="event-3", tenant_id="tenant-a", occurred_at="2027-01-01T00:00:00+00:00")
    rows = month_summary(path, "2026-12")
    assert len(rows) == 2
    assert {row["tenant_id"] for row in rows} == {"tenant-a", "tenant-b"}
    assert sum(row["total_units"] for row in rows) == 165


def test_simulated_usage_never_enters_provider_archive(tmp_path):
    path = tmp_path / "usage.sqlite3"
    _record(path, usage_source="simulated")
    archive, manifest = create_month_archive(path, "2026-12")
    assert manifest["record_count"] == 0
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        rows = list(csv.DictReader(io.StringIO(zf.read("usage.csv").decode("utf-8"))))
        assert rows == []


def test_month_archive_hashes_and_manifest_are_verifiable(tmp_path):
    path = tmp_path / "usage.sqlite3"
    _record(path)
    archive, manifest = create_month_archive(path, "2026-12")
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        usage = zf.read("usage.csv")
        saved_manifest = json.loads(zf.read("manifest.json"))
        sums = json.loads(zf.read("SHA256SUMS.json"))
    assert saved_manifest == manifest
    assert hashlib.sha256(usage).hexdigest() == sums["usage.csv"]
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode()
    assert hashlib.sha256(manifest_bytes).hexdigest() == sums["manifest.json"]
    assert b"private prompt" not in usage


@pytest.mark.parametrize("field,value", [
    ("input_units", -1), ("output_units", True), ("cached_units", 999),
])
def test_invalid_usage_values_are_rejected(tmp_path, field, value):
    with pytest.raises(ValueError):
        _record(tmp_path / "usage.sqlite3", **{field: value})

def test_usage_database_file_permissions_are_owner_only_on_posix(tmp_path):
    import os
    import stat

    if os.name != "posix":
        pytest.skip("POSIX file permission semantics only")
    path = tmp_path / "private-usage.sqlite3"
    _record(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600



def test_month_summary_can_be_scoped_to_one_tenant(tmp_path):
    path = tmp_path / "tenant-filter.sqlite3"
    _record(path, tenant_id="tenant-a", event_id="tenant-a-1")
    _record(path, tenant_id="tenant-b", event_id="tenant-b-1")
    rows = month_summary(path, "2026-12", include_simulated=True, tenant_id="tenant-a")
    assert len(rows) == 1
    assert rows[0]["tenant_id"] == "tenant-a"



def test_provider_usage_event_pins_policy_version(tmp_path):
    path = tmp_path / "usage-policy.sqlite3"
    assert _record(
        path, event_id="policy-event-1",
        policy_version_id="wallet-policy-v7-immutable",
    ) is True
    with sqlite3.connect(path) as conn:
        row = conn.execute(
            "SELECT policy_version_id FROM provider_usage_events WHERE event_id=?",
            ("policy-event-1",),
        ).fetchone()
    assert row[0] == "wallet-policy-v7-immutable"



def test_usage_trends_split_platform_from_customer_totals_and_exclude_simulation(tmp_path):
    path = tmp_path / "usage-trends.sqlite3"
    _record(path, event_id="platform-1", tenant_id="legacy",
            occurred_at="2026-12-05T08:00:00+00:00", input_units=10,
            output_units=4, total_units=14, estimated_cost=0.02)
    _record(path, event_id="customer-a-1", tenant_id="tenant-a",
            occurred_at="2026-12-05T09:00:00+00:00", input_units=100,
            output_units=40, total_units=140, estimated_cost=0.10, mintora_total_units=12)
    _record(path, event_id="customer-a-2", tenant_id="tenant-a",
            occurred_at="2026-12-06T09:00:00+00:00", input_units=50,
            output_units=20, total_units=70, estimated_cost=None)
    _record(path, event_id="customer-b-1", tenant_id="tenant-b",
            occurred_at="2026-01-02T09:00:00+00:00", input_units=7,
            output_units=3, total_units=10, estimated_cost=0.01, cached_units=0)
    _record(path, event_id="simulated-1", tenant_id="tenant-a",
            occurred_at="2026-12-05T10:00:00+00:00", usage_source="simulated",
            input_units=999, output_units=999, total_units=1998)

    result = usage_trends(path, "2026-12")
    assert len(result["daily"]) == 31
    assert len(result["monthly"]) == 12
    dec5 = next(row for row in result["daily"] if row["period"] == "2026-12-05")
    assert dec5["platform_total_units"] == 14
    assert dec5["customers_total_units"] == 140
    assert sum(row["customers_total_units"] for row in result["monthly"]) == 220
    customers = {row["tenant_id"]: row for row in result["customers"]}
    assert set(customers) == {"tenant-a"}
    assert customers["tenant-a"]["input_units"] == 150
    assert customers["tenant-a"]["output_units"] == 60
    assert customers["tenant-a"]["estimated_cost"] == pytest.approx(0.10)
    assert customers["tenant-a"]["unpriced_cost_calls"] == 1
    assert customers["tenant-a"]["mintora_total_units"] == 12
    assert customers["tenant-a"]["unpriced_mintora_calls"] == 1

def test_usage_event_id_is_explicit_and_unique(tmp_path):
    path = tmp_path / "platform-usage.sqlite3"
    assert _record(path, event_id="usage-event-a") is True
    with sqlite3.connect(path) as conn:
        row = conn.execute(
            "SELECT event_id,usage_event_id FROM provider_usage_events WHERE event_id=?",
            ("usage-event-a",),
        ).fetchone()
    assert row == ("usage-event-a", "usage-event-a")

    duplicate = _record(path, event_id="different-event", provider_request_id="req-2")
    # Existing helper uses a different event_id; make the usage_event_id collision explicit.
    assert duplicate is True
    with sqlite3.connect(path) as conn:
        conn.execute(
            "UPDATE provider_usage_events SET usage_event_id='usage-event-a' WHERE event_id='different-event'"
        )
