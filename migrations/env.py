from alembic import context

from app import models
from app import chat_models  # Register chat turn and memory tables.
from app import phase2_models  # Register Phase 2 tables for Alembic.
from app.core.settings import database_path
from app.db import make_engine


def run_migrations():
    if context.is_offline_mode():
        context.configure(
            dialect_name="sqlite", target_metadata=models.Base.metadata, render_as_batch=True
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    # SQLite batch migrations can rebuild tables referenced by other tables.
    # Validate the complete foreign-key graph before the transaction commits.
    engine = make_engine(database_path(), foreign_keys=False)
    try:
        with engine.begin() as connection:
            context.configure(
                connection=connection,
                target_metadata=models.Base.metadata,
                render_as_batch=True,
            )
            context.run_migrations()
            if connection.exec_driver_sql("PRAGMA foreign_key_check").first():
                raise RuntimeError("Migration would leave invalid foreign-key references")
    finally:
        engine.dispose()


run_migrations()
