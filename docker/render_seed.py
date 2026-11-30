"""Seed the disposable Render database without emitting credentials."""

import os

from sqlalchemy.orm import Session

from app.core.settings import database_path
from app.db import make_engine
from app.seed import seed


def main() -> None:
    accounts = {
        "nova@example.test": "RELAY_RENDER_NOVA_PASSWORD",
        "river@example.test": "RELAY_RENDER_RIVER_PASSWORD",
    }
    passwords = {}
    for login, key in accounts.items():
        password = os.environ.pop(key, "")
        if not 24 <= len(password) <= 256 or any(char.isspace() for char in password):
            raise SystemExit(f"Set {key} to a random password of 24–256 characters without whitespace.")
        passwords[login] = password
    if len(set(passwords.values())) != len(accounts):
        raise SystemExit("Set different passwords for the two Render demo accounts.")

    engine = make_engine(database_path())
    try:
        with Session(engine) as db:
            seed(db, passwords=passwords)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
