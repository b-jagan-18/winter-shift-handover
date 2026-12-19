"""Per-request timings: how long a request spent in the database and in the AI, and in total.

One log line per request, as JSON, with the route, the status code, timings and counts. It never logs
worker reports, questions or names, so it is safe to keep on. The same numbers go back to the browser
in a Server-Timing header (visible in the browser's developer tools, Network tab).

    {"timing": "POST /handover", "status": 200, "total_ms": 412.3, "db_ms": 61.2, "db_calls": 5,
     "ai_ms": 0.0, "ai_calls": 0, "ai_cache_hits": 1, "engine": "gemini"}
"""
from __future__ import annotations

import json
import logging
import threading
import time
from contextlib import contextmanager

log = logging.getLogger("wsh.timing")
log.setLevel(logging.INFO)  # Lambda shows INFO lines only when the logger allows them
_local = threading.local()  # the local test server handles requests on several threads


def start(route: str) -> None:
    _local.m = {"route": route, "t0": time.perf_counter(), "db_ms": 0.0, "db_calls": 0,
                "ai_ms": 0.0, "ai_calls": 0, "ai_cache_hits": 0}


def current() -> dict | None:
    return getattr(_local, "m", None)


@contextmanager
def timed(kind: str):
    """Add the time spent inside the block to this request's 'db' or 'ai' total."""
    t = time.perf_counter()
    try:
        yield
    finally:
        m = current()
        if m is not None:
            m[f"{kind}_ms"] += (time.perf_counter() - t) * 1000
            m[f"{kind}_calls"] += 1


def note(**fields) -> None:
    """Record a fact about this request, e.g. note(engine="gemini")."""
    m = current()
    if m is not None:
        m.update(fields)


def count(key: str) -> None:
    """Add one to a counter, e.g. count("ai_cache_hits")."""
    m = current()
    if m is not None:
        m[key] = m.get(key, 0) + 1


def finish(status: int) -> dict | None:
    """Log this request's timings and return them (None if timing wasn't started)."""
    m = current()
    if m is None:
        return None
    _local.m = None
    out = {"timing": m["route"], "status": status, "total_ms": round((time.perf_counter() - m["t0"]) * 1000, 1)}
    for k, v in m.items():
        if k not in ("route", "t0"):
            out[k] = round(v, 1) if isinstance(v, float) else v
    log.info(json.dumps(out))
    return out


def server_timing(t: dict | None) -> str:
    if not t:
        return ""
    return f"db;dur={t['db_ms']}, ai;dur={t['ai_ms']}, total;dur={t['total_ms']}"


class TimedStore:
    """Wraps a store so every database call is timed and counted. Everything else passes through."""

    _TIMED = ("put_issue", "get_issue", "list_issues", "add_update", "list_updates", "remember_request",
              "recall_request", "clear")

    def __init__(self, store) -> None:
        self._store = store

    def __getattr__(self, name):
        attr = getattr(self._store, name)
        if name in self._TIMED and callable(attr):
            def call(*args, **kwargs):
                with timed("db"):
                    return attr(*args, **kwargs)
            return call
        return attr
