"""One-time provisioning of a brand-new dedicated Staging DCR database.

This command never upgrades or overwrites an existing database. It is deliberately
gated by MINTORA_ENV=staging and MINTORA_DCR_STAGING_INIT=1.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

from dcr_schema import initialize_dcr_staging_database


def main() -> int:
    path = os.environ.get("MINTORA_DCR_DB_PATH", "").strip()
    root = os.environ.get("MINTORA_STAGING_DATA_DIR", "").strip()
    if not path or not root:
        print("MINTORA_DCR_DB_PATH and MINTORA_STAGING_DATA_DIR are required.", file=sys.stderr)
        return 2
    protected = [
        os.environ.get("MINTORA_RBAC_DB_PATH"),
        os.environ.get("MINTORA_PLATFORM_ADMIN_DB_PATH"),
        os.environ.get("MINTORA_TENANT_REGISTRY_PATH"),
        os.environ.get("MINTORA_LEGACY_DB_PATH"),
        os.environ.get("MINTORA_PRODUCTION_DB_PATH"),
    ]
    try:
        result = initialize_dcr_staging_database(path, root, protected_paths=protected)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Staging DCR provisioning refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
