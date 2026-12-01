"""Independent, bounded financial reconciliation. Never creates a payment or refund."""
import asyncio
import time
from sqlalchemy import text
from app.db import Session
from app.auth import cache
from app.catalog_finance import poll

def main():
    lock = None
    if Session.kw["bind"].dialect.name == "postgresql":
        lock = Session.kw["bind"].connect()
        if not lock.execute(text("SELECT pg_try_advisory_lock(730209)")).scalar():
            raise SystemExit("Finance worker already running")
        lock.commit()
    while True:
        if lock is not None:
            # Losing this connection loses the advisory lock: stop, let the
            # supervisor restart and acquire it rather than poll without it.
            lock.execute(text("SELECT 1"))
            lock.commit()
        try:
            cache.setex("worker:finance", 180, str(time.time()))
        except Exception as exc:
            print("finance_heartbeat_error", type(exc).__name__, flush=True)
        try:
            asyncio.run(poll(Session))
        except Exception as exc:
            print("finance_poll_error", type(exc).__name__, flush=True)
        time.sleep(5)

if __name__ == "__main__":
    main()
