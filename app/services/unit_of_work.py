from contextlib import contextmanager
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.models import User
from app.phase2_models import AuditEvent


class BusinessError(Exception):
    def __init__(self, status: int, reason: str):
        self.status = status
        self.reason = reason
        super().__init__(reason)


@contextmanager
def write_transaction(db: Session, actor_id: int, role: str):
    # Authentication opened a read transaction. Release it before reserving the writer.
    db.rollback()
    try:
        with db.begin():
            db.connection(execution_options={"reserve_writer": True})
            actor = db.get(User, actor_id)
            if actor is None or not actor.active or actor.role != role:
                raise BusinessError(403, "actor_no_longer_authorized")
            yield
    except OperationalError as error:
        code = getattr(error.orig, "sqlite_errorcode", 0)
        if code & 255 in (SQLITE_BUSY, SQLITE_LOCKED):
            raise BusinessError(503, "database_busy") from error
        raise


def audit(db: Session, actor: int, action: str, ref: str, outcome: str, now: int) -> None:
    db.add(AuditEvent(
        actor_id=actor, action=action, resource_ref=ref, outcome=outcome, created_at=now
    ))
