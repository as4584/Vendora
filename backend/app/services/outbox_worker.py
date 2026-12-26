"""Runs provider outbox jobs after commit, plus a periodic sweep for retries.

After a commit that wrote outbox rows (flagged via ``session.info``), a daemon
thread processes them with its own session, so the request never waits on
the marketplace. Anything that fails stays ``pending`` with backoff and is picked up
by the periodic sweep (started from the app lifespan) or a manual retry.
"""
from __future__ import annotations

import asyncio
import logging
import threading

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from app.config import settings

logger = logging.getLogger(__name__)

SWEEP_SECONDS = 60


def _run_once() -> None:
    from app.database import SessionLocal
    from app.services.outbox import process_outbox

    db = SessionLocal()
    try:
        asyncio.run(process_outbox(db))
    except Exception:  # noqa: BLE001 - worker must never crash the app
        logger.exception("provider outbox processing failed")
    finally:
        db.close()


def kick() -> None:
    threading.Thread(target=_run_once, name="provider-outbox", daemon=True).start()


@event.listens_for(Session, "after_commit")
def _after_commit(session: Session) -> None:
    if not session.info.pop("provider_outbox_pending", False):
        return
    if settings.ENVIRONMENT == "testing":
        return  # tests drive process_outbox directly
    kick()


def _pull_sheets_once() -> None:
    from app.database import SessionLocal
    from app.services.google_sheets import pull_all

    db = SessionLocal()
    try:
        asyncio.run(pull_all(db))
    except Exception:  # noqa: BLE001 - worker must never crash the app
        logger.exception("google sheets periodic pull failed")
    finally:
        db.close()


def _auto_sync_once() -> None:
    from app.database import SessionLocal
    from app.services.auto_sync import run_due

    db = SessionLocal()
    try:
        asyncio.run(run_due(db))
    except Exception:  # noqa: BLE001 - worker must never crash the app
        logger.exception("auto-sync sweep failed")
    finally:
        db.close()


def _aging_alerts_once() -> None:
    from app.database import SessionLocal
    from app.services.aging import run_daily

    db = SessionLocal()
    try:
        asyncio.run(run_daily(db))
    except Exception:  # noqa: BLE001 - worker must never crash the app
        logger.exception("aging alerts sweep failed")
    finally:
        db.close()


async def _estimates_once() -> None:
    from app.database import SessionLocal
    from app.services.estimates import run_due

    try:
        # Pin the session lock to one physical connection across work commits.
        with SessionLocal() as db, db.get_bind().connect() as lock:
            try:
                acquired = lock.execute(text("SELECT pg_try_advisory_lock(39039)")).scalar()
                lock.commit()
                if acquired:
                    db.info["estimate_sweep"] = True
                    await run_due(db)
            finally:
                try:
                    lock.rollback()
                    lock.execute(text("SELECT pg_advisory_unlock(39039)"))
                except BaseException:
                    lock.invalidate()
                    raise
    except Exception:  # noqa: BLE001 - worker must never crash the app
        logger.exception("estimates sweep failed")


async def _on_own_thread(work) -> None:
    """Run work() on its own loop: matching and database reads must not hold up requests.

    Cancelling this cancels the work too, and waits until it has let go of its lock.
    """
    inner: dict = {}

    async def main() -> None:
        inner["loop"], inner["task"] = asyncio.get_running_loop(), asyncio.current_task()
        await work()

    def run() -> None:
        try:
            asyncio.run(main())
        except asyncio.CancelledError:
            pass

    thread = asyncio.ensure_future(asyncio.to_thread(run))
    try:
        await asyncio.shield(thread)
    except asyncio.CancelledError:
        if "task" in inner and not thread.done():
            inner["loop"].call_soon_threadsafe(inner["task"].cancel)
        await asyncio.gather(thread, return_exceptions=True)
        raise


async def _estimate_loop() -> None:
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        await _on_own_thread(_estimates_once)


async def sweep_forever() -> None:  # pragma: no cover - long-running loop
    estimates = asyncio.create_task(_estimate_loop())
    try:
        while True:
            await asyncio.sleep(SWEEP_SECONDS)
            await asyncio.to_thread(_run_once)
            await asyncio.to_thread(_pull_sheets_once)
            await asyncio.to_thread(_auto_sync_once)
            await asyncio.to_thread(_aging_alerts_once)
    finally:
        estimates.cancel()
        await asyncio.gather(estimates, return_exceptions=True)
