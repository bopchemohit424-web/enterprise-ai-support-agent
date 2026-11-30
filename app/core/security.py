import hashlib
import secrets
from time import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import LoginSession, User

TOKEN_LIFETIME = 1800


def derive_password_key(password: str, salt: bytes) -> str:
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**16, r=8, p=2,
        maxmem=128 * 1024**2, dklen=32,
    ).hex()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt-v1${salt.hex()}${derive_password_key(password, salt)}"


def verify_password(password: str, encoded: str) -> bool:
    algorithm, salt, expected = encoded.split("$")
    return algorithm == "scrypt-v1" and secrets.compare_digest(
        derive_password_key(password, bytes.fromhex(salt)), expected
    )


DUMMY_HASH = hash_password(secrets.token_urlsafe(32))


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def authenticate(db: Session, login: str, password: str) -> str | None:
    user = db.scalar(select(User).where(User.login == login.casefold()))
    valid = verify_password(password, user.password_hash if user else DUMMY_HASH)
    if not valid or user is None or not user.active:
        return None

    token = secrets.token_urlsafe(32)
    db.add(LoginSession(
        token_digest=digest(token), user_id=user.id, expires_at=int(time()) + TOKEN_LIFETIME
    ))
    db.commit()
    return token


def session_user(db: Session, token: str) -> User | None:
    if len(token) != 43 or not token.isascii():
        return None
    return db.scalar(
        select(User).join(LoginSession).where(
            LoginSession.token_digest == digest(token),
            LoginSession.expires_at > int(time()),
            User.active.is_(True),
        )
    )
