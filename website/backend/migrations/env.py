"""Alembic schema management for the backend deployment database."""

from alembic import context

from app import models  # Registers all tables on Base.metadata.
from app.db import Base, engine


if context.is_offline_mode():
    context.configure(url=engine.url.render_as_string(hide_password=False), target_metadata=Base.metadata,
                      literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()
else:
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
