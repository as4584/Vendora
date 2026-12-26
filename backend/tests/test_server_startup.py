"""What only shows when the real server runs: logs after migrations, and a rush of phones."""
import logging

from alembic import command
from alembic.config import Config

from app.database import engine


def test_errors_are_still_logged_after_the_startup_migrations():
    log = logging.getLogger("app.routers.auth")
    log.disabled = False
    handlers, level = logging.root.handlers[:], logging.root.level
    try:
        command.current(Config("alembic.ini"))
        assert not log.disabled
    finally:
        logging.root.handlers[:] = handlers
        logging.root.setLevel(level)


def test_there_are_more_connections_than_request_threads():
    assert engine.pool.size() + engine.pool._max_overflow > 40
