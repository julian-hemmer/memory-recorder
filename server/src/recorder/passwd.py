"""`python -m recorder.passwd`: asks for the web UI password and prints its argon2 hash for `.env`."""

from __future__ import annotations

import getpass
import sys

from argon2 import PasswordHasher


def main() -> int:
    password = getpass.getpass("Web UI password: ")
    if len(password) < 12:
        print("Use at least 12 characters.", file=sys.stderr)
        return 1
    if getpass.getpass("Again: ") != password:
        print("The two passwords differ.", file=sys.stderr)
        return 1
    # Single quotes: otherwise compose reads each `$` of the hash as the start of a variable.
    print(f"WEB_PASSWORD_HASH='{PasswordHasher().hash(password)}'")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
