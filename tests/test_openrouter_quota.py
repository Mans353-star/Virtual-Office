import pytest

from concurrent.futures import ThreadPoolExecutor

from openrouter_quota import (
    reserve_daily_free_request,
    transition_daily_free_request,
)


def test_shared_pool_allocates_one_request_and_releases_unused_slot(tmp_path):
    path = tmp_path / "wallet-policy.sqlite3"
    first = reserve_daily_free_request("tenant-a", "request-a", 1, quota_day="2026-12-24", path=path)
    second = reserve_daily_free_request("tenant-b", "request-b", 1, quota_day="2026-12-24", path=path)
    assert first["state"] == "reserved"
    assert second["state"] == "pending"
    assert second["queue_position"] == 1
    assert transition_daily_free_request(
        "tenant-a", "request-a", "released",
        quota_day="2026-12-24", capacity=1, path=path,
    )
    retry = reserve_daily_free_request("tenant-b", "request-b", 1, quota_day="2026-12-24", path=path)
    assert retry["state"] == "reserved"


def test_shared_pool_is_one_per_tenant_per_day_and_resets_daily(tmp_path):
    path = tmp_path / "wallet-policy.sqlite3"
    assert reserve_daily_free_request(
        "tenant-a", "request-a", 2, quota_day="2026-12-24", path=path,
    )["allocated"]
    assert transition_daily_free_request(
        "tenant-a", "request-a", "submitted",
        quota_day="2026-12-24", capacity=2, path=path,
    )
    assert transition_daily_free_request(
        "tenant-a", "request-a", "consumed",
        quota_day="2026-12-24", capacity=2, path=path,
    )
    assert reserve_daily_free_request(
        "tenant-a", "another-request", 2, quota_day="2026-12-24", path=path,
    )["state"] == "already_requested_today"
    next_day = reserve_daily_free_request(
        "tenant-a", "request-next-day", 2, quota_day="2026-12-25", path=path,
    )
    assert next_day["state"] == "reserved"


def test_shared_pool_uses_last_served_day_for_rotation(tmp_path):
    path = tmp_path / "wallet-policy.sqlite3"
    reserve_daily_free_request("tenant-a", "a-day1", 1, quota_day="2026-12-24", path=path)
    transition_daily_free_request(
        "tenant-a", "a-day1", "submitted",
        quota_day="2026-12-24", capacity=1, path=path,
    )
    transition_daily_free_request(
        "tenant-a", "a-day1", "consumed",
        quota_day="2026-12-24", capacity=1, path=path,
    )
    first = reserve_daily_free_request("tenant-b", "b-day2", 1, quota_day="2026-12-25", path=path)
    second = reserve_daily_free_request("tenant-a", "a-day2", 1, quota_day="2026-12-25", path=path)
    assert first["state"] == "reserved"
    assert second["state"] == "pending"


def test_shared_pool_concurrent_requests_never_overallocate(tmp_path):
    path = tmp_path / "wallet-policy.sqlite3"
    def reserve(index):
        return reserve_daily_free_request(
            f"tenant-{index}", f"request-{index}", 3,
            quota_day="2026-12-24", path=path,
        )
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(reserve, range(12)))
    assert sum(1 for item in results if item["allocated"]) == 3


def test_zero_provider_capacity_fails_closed(tmp_path):
    result = reserve_daily_free_request(
        "tenant-a", "request-a", 0, quota_day="2026-12-24",
        path=tmp_path / "wallet-policy.sqlite3",
    )
    assert result["state"] == "disabled"
    assert result["allocated"] is False



def test_submitted_quota_request_cannot_be_retried_or_reallocated(tmp_path):
    path = tmp_path / "wallet-policy.sqlite3"
    first = reserve_daily_free_request(
        "tenant-a", "request-a", 1, quota_day="2026-12-24", path=path,
    )
    assert first["allocated"]
    assert transition_daily_free_request(
        "tenant-a", "request-a", "submitted",
        quota_day="2026-12-24", capacity=1, path=path,
    )
    retry = reserve_daily_free_request(
        "tenant-a", "request-a", 1, quota_day="2026-12-24", path=path,
    )
    assert retry["state"] == "submitted"
    assert retry["allocated"] is False
    other = reserve_daily_free_request(
        "tenant-b", "request-b", 1, quota_day="2026-12-24", path=path,
    )
    assert other["state"] == "pending"



def test_quota_lifecycle_audit_events_are_append_only(tmp_path):
    import sqlite3
    path = tmp_path / "wallet-policy.sqlite3"
    reserve_daily_free_request("tenant-a", "audit-request", 1, quota_day="2026-12-24", path=path)
    transition_daily_free_request(
        "tenant-a", "audit-request", "submitted",
        quota_day="2026-12-24", capacity=1, path=path,
    )
    transition_daily_free_request(
        "tenant-a", "audit-request", "consumed",
        quota_day="2026-12-24", capacity=1, path=path,
    )
    with sqlite3.connect(path) as conn:
        events = conn.execute(
            "SELECT event_type FROM openrouter_free_quota_events ORDER BY event_id",
        ).fetchall()
        assert [row[0] for row in events] == ["requested", "allocated", "submitted", "consumed"]
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM openrouter_free_quota_events")
