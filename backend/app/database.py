from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session
from typing import Generator

from app.config import settings

if settings.DATABASE_URL.startswith("sqlite"):
    options: dict = {"connect_args": {"check_same_thread": False}}
else:
    # A request keeps its connection while it waits for one of 40 threads, so there must be
    # more connections than threads or a rush of phones freezes everyone. PostgreSQL allows 100.
    # Never wait forever for a row someone else holds: phones try again after an error.
    options = {"pool_size": 20, "max_overflow": 40, "connect_args": {"options": "-c lock_timeout=20000"}}

engine = create_engine(settings.DATABASE_URL, pool_pre_ping=True, **options)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency that provides a database session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
