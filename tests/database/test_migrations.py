"""La migrazione si applica, si annulla e si riapplica; i modelli coincidono con lo schema."""

from alembic import command
from tests.conftest import alembic_config


def test_downgrade_e_upgrade(engine, test_url):
    config = alembic_config(test_url)
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    command.check(config)  # solleva un'eccezione se i modelli divergono dallo schema
