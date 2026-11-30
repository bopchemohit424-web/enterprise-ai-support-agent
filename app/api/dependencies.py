from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.security import session_user
from app.models import User


def open_db(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine, expire_on_commit=False) as db:
        yield db


Database = Annotated[Session, Depends(open_db)]
bearer = HTTPBearer(auto_error=False)


def unauthorized() -> HTTPException:
    return HTTPException(401, "Invalid credentials", headers={"WWW-Authenticate": "Bearer"})


def current_user(
    db: Database,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User:
    user: User | None = session_user(db, credentials.credentials) if credentials else None
    if user is None:
        raise unauthorized()
    return user


AuthenticatedUser = Annotated[User, Depends(current_user)]


def current_customer(user: AuthenticatedUser) -> int:
    if user.role != "customer":
        raise HTTPException(403, "Customer account required")
    return user.id


Customer = Annotated[int, Depends(current_customer)]


def current_staff(user: AuthenticatedUser) -> int:
    if user.role != "staff":
        raise HTTPException(403, "Staff account required")
    return user.id


Staff = Annotated[int, Depends(current_staff)]
