"""Optional persistence. `open_store()` never raises and never needs a database.

    store = open_store()                # DATABASE_URL unset -> MemoryStore (stdlib)
    store = open_store("postgresql://...")   # PgStore, or MemoryStore plus one warning if unusable
"""
from __future__ import annotations

import logging
import os

from .base import Store, StoreUnavailable, redact_url, scrub
from .memory import MemoryStore

log = logging.getLogger("ujaga.storage")

__all__ = ["Store", "MemoryStore", "StoreUnavailable", "open_store", "redact_url"]


def open_store(url=None):
    """Return a Store. A missing driver or a dead database falls back to MemoryStore."""
    url = url if url is not None else os.environ.get("DATABASE_URL")
    if not url:
        return MemoryStore()
    try:
        from .postgres import PgStore
        store = PgStore(url)
    except Exception as e:  # noqa: BLE001 - any failure means "run without the database"
        log.warning("PostgreSQL persistence disabled, using in-memory store (%s): %s",
                    redact_url(url), scrub("%s: %s" % (type(e).__name__, e), url))
        return MemoryStore()
    log.info("PostgreSQL persistence enabled (%s)", redact_url(url))
    return store
