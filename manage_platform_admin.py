"""Rotate the isolated Mintora platform-admin password without printing or storing it in plaintext.

Usage:
  python manage_platform_admin.py bootstrap --username platform-admin\n  python manage_platform_admin.py reset --username platform-admin
"""
from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path

from werkzeug.security import generate_password_hash

from platform_admin_store import bootstrap_platform_admin, init_platform_admin_db, set_platform_admin_password


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage the Mintora platform administrator credential.")
    parser.add_argument("action", choices=("bootstrap", "reset"))
    parser.add_argument("--username", required=True)
    parser.add_argument("--db", default=os.environ.get(
        "MINTORA_PLATFORM_ADMIN_DB_PATH",
        str(Path(__file__).resolve().parent / "var" / "platform_admin.sqlite3"),
    ))
    args = parser.parse_args()
    init_platform_admin_db(args.db)
    password = getpass.getpass("New platform-admin password (16+ characters): ")
    confirm = getpass.getpass("Confirm new password: ")
    if password != confirm:
        parser.error("Passwords do not match.")
    try:
        if args.action == "bootstrap":
            bootstrap_platform_admin(args.db, args.username, password)
            print("Platform administrator created in the isolated admin database.")
            print("Save the username securely; the password is stored only as a one-way hash.")
            return 0
        changed = set_platform_admin_password(args.db, args.username, password)
    except ValueError as exc:
        parser.error(str(exc))
    if not changed:
        parser.error("Active platform administrator not found.")
    print("Platform-admin password rotated. Existing admin sessions have been revoked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
