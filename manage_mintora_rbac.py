"""Initialize Mintora RBAC and securely bootstrap the first Super Admin."""
from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path

from mintora_rbac import init_rbac_db, seed_superadmin


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize the Mintora scoped RBAC database.")
    parser.add_argument(
        "--db",
        default=os.environ.get(
            "MINTORA_RBAC_DB_PATH",
            str(Path(__file__).resolve().parent / "var" / "mintora_rbac.sqlite3"),
        ),
    )
    parser.add_argument("--seed-superadmin", action="store_true")
    parser.add_argument("--email", help="Initial Super Admin email address")
    parser.add_argument("--display-name", default="Mintora Platform Administrator")
    args = parser.parse_args()

    init_rbac_db(args.db)
    if args.seed_superadmin:
        if not args.email:
            parser.error("--email is required with --seed-superadmin")
        password = getpass.getpass("Super Admin password (16+ characters): ")
        confirm = getpass.getpass("Confirm Super Admin password: ")
        if password != confirm:
            parser.error("Passwords do not match.")
        try:
            seed_superadmin(args.db, args.email, args.display_name, password)
        except (ValueError, Exception) as exc:
            parser.error(str(exc))
        print("RBAC database initialized and the first Super Admin was seeded.")
    else:
        print("RBAC database initialized; system roles are ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
