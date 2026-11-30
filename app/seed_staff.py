"""Create a fictional local support agent using a generated password."""

from secrets import token_urlsafe

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.core.settings import database_path
from app.db import make_engine
from app.models import User


def main() -> None:
    login = "helpdesk@example.test"
    engine = make_engine(database_path())
    try:
        with Session(engine) as db:
            existing = db.scalar(select(User).where(User.login == login))
            if existing is not None:
                if existing.role != "staff":
                    raise ValueError("The demo staff login already belongs to a different role")
                print("Demo staff account already exists.")
                return
            password = token_urlsafe(18)
            db.add(User(login=login, password_hash=hash_password(password), role="staff"))
            db.commit()
    finally:
        engine.dispose()
    print(f"{login}  {password}")


if __name__ == "__main__":
    main()
