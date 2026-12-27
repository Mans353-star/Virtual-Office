"""Helpers for tests that need a real, registry-backed platform-admin session."""
import os
import sqlite3

from platform_admin_store import (
    bootstrap_platform_admin,
    init_platform_admin_db,
)


def set_platform_admin_session(client, app_module, csrf_token="test-csrf"):
    # Existing legacy-route regression tests opt into compatibility explicitly;
    # the independent acceptance subprocess removes this flag and tests default-deny.
    os.environ["MINTORA_TEST_ALLOW_LEGACY_API"] = "1"
    app_module.app.config["MINTORA_TEST_ALLOW_LEGACY_API"] = True
    database = app_module.PLATFORM_ADMIN_DB_PATH
    init_platform_admin_db(
        database,
        app_module.app.config.get("ADMIN_USERNAME", ""),
        app_module.app.config.get("ADMIN_PASSWORD_HASH", ""),
    )
    with sqlite3.connect(database) as conn:
        row = conn.execute(
            "SELECT id,token_version FROM platform_admins WHERE status='active' "
            "AND role='superadmin' ORDER BY created_at LIMIT 1"
        ).fetchone()
    if row is None:
        bootstrap_platform_admin(database, "ci-security-admin", "CI-Only-Platform-Admin-Password-2026!")
        with sqlite3.connect(database) as conn:
            row = conn.execute(
                "SELECT id,token_version FROM platform_admins WHERE username=?",
                ("ci-security-admin",),
            ).fetchone()

    for base_url in ("http://localhost", "http://127.0.0.1"):
        with client.session_transaction(base_url=base_url) as state:
            state.clear()
            state["mintora_authenticated"] = True
            state["tenant_id"] = "legacy"
            state["tenant_role"] = "superadmin"
            state["platform_admin_id"] = row[0]
            state["platform_admin_token_version"] = row[1]
            state["tenant_email"] = app_module.app.config.get("ADMIN_USERNAME", "platform-admin")
            state["mintora_csrf"] = csrf_token
    return {"Host": "127.0.0.1", "X-CSRF-Token": csrf_token}
