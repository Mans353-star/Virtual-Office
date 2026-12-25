"""Explicitly seed two isolated demo tenants in development/test only.

Run with MINTORA_ENV=development and MINTORA_ALLOW_DEMO_TENANTS=1.
Generated passwords are printed once to stdout and only password hashes are stored.
"""
from __future__ import annotations

import os
import secrets
import shutil
import sqlite3
from pathlib import Path
from typing import Callable

from mintora_tenants import init_registry, provision_tenant


DEMO_TENANTS = (
    ("Mintora Demo Studio 1", "demo-owner-1@mintora.invalid"),
    ("Mintora Demo Agency 2", "demo-owner-2@mintora.invalid"),
)


def seed_demo_tenants(
    registry_path: str | Path,
    data_dir: str | Path,
    *,
    environment: str,
    allow_demo_seed: str,
    initialize_tenant_db: Callable[[str], None],
    password_factory: Callable[[], str] | None = None,
) -> list[dict]:
    if str(environment).lower() not in {"development", "test"}:
        raise PermissionError("Demo tenants may only be seeded in development or test")
    if allow_demo_seed != "1":
        raise PermissionError("Set MINTORA_ALLOW_DEMO_TENANTS=1 to explicitly seed demo tenants")
    password_factory = password_factory or (lambda: secrets.token_urlsafe(24))
    registry_path = str(registry_path)
    data_dir = str(data_dir)
    init_registry(registry_path, data_dir)
    created = []
    for name, email in DEMO_TENANTS:
        with sqlite3.connect(registry_path) as conn:
            existing = conn.execute(
                "SELECT tenant_id FROM tenant_users WHERE email=? COLLATE NOCASE",
                (email,),
            ).fetchone()
        if existing:
            continue
        password = password_factory()
        tenant = provision_tenant(registry_path, data_dir, name, email, password)
        try:
            initialize_tenant_db(tenant["db_path"])
        except Exception:
            with sqlite3.connect(registry_path) as conn:
                conn.execute("DELETE FROM tenant_users WHERE tenant_id=?", (tenant["tenant_id"],))
                conn.execute("DELETE FROM tenants WHERE id=?", (tenant["tenant_id"],))
            shutil.rmtree(Path(tenant["db_path"]).parent, ignore_errors=True)
            raise
        created.append({
            "tenant_id": tenant["tenant_id"],
            "name": name,
            "email": email,
            "password": password,
        })
    return created


if __name__ == "__main__":
    from app import init_db, TENANT_DATA_DIR, TENANT_REGISTRY_PATH

    registry = (
        os.environ.get("MINTORA_TENANT_REGISTRY_PATH")
        or os.environ.get("MINTORA_TENANT_REGISTRY")
        or TENANT_REGISTRY_PATH
    )
    data_dir = os.environ.get("MINTORA_TENANT_DATA_DIR") or TENANT_DATA_DIR
    created = seed_demo_tenants(
        registry, data_dir,
        environment=os.environ.get("MINTORA_ENV", ""),
        allow_demo_seed=os.environ.get("MINTORA_ALLOW_DEMO_TENANTS", ""),
        initialize_tenant_db=init_db,
    )
    if created:
        print("Save these one-time demo credentials securely; they will not be shown again.")
        for item in created:
            print(
                f"{item['name']} | {item['email']} | {item['password']} | "
                f"tenant_id={item['tenant_id']}"
            )
    else:
        print("Both demo tenant identities already exist; no credentials were rotated.")
