"""Ambiente Alembic: URL da .env, metadati dai modelli dell'app."""

from logging.config import fileConfig

from sqlalchemy import create_engine, pool

from alembic import context
from app.db import database_url
from app.models import Base

config = context.config

if config.config_file_name is not None:
    # Senza spegnere i logger già creati: le migrazioni girano anche nello stesso processo
    # dell'app (test, misure) e i log della giornata sparirebbero.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def get_url() -> str:
    # Chi chiama Alembic da codice (es. i test) può passare l'URL come attributo.
    return config.attributes.get("database_url") or database_url(admin=True)


def run_migrations_offline() -> None:
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(get_url(), poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
