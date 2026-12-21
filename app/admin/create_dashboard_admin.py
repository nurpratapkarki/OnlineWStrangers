from __future__ import annotations

import getpass
import hmac
import sys

from .dashboard import create_admin_account, initialize_auth_db


def main() -> int:
    initialize_auth_db()
    password = getpass.getpass("Dashboard admin password (minimum 12 characters): ")
    confirmation = getpass.getpass("Confirm dashboard admin password: ")
    if not hmac.compare_digest(password, confirmation):
        print("Passwords do not match.", file=sys.stderr)
        return 1
    try:
        create_admin_account(password)
    except (RuntimeError, ValueError) as exc:
        print(f"Could not create dashboard admin: {exc}", file=sys.stderr)
        return 1
    print("Dashboard admin account created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
