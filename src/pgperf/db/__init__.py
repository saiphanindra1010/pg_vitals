"""Database access layer.

This package handles connection pooling, safe query execution, and all
PostgreSQL queries used by the TUI.
"""

from __future__ import annotations

from pgperf.db.client import DatabaseClient, PoolManager
from pgperf.db.queries import (
    fetch_activity,
    fetch_dashboard,
    fetch_functions,
    fetch_indexes,
    fetch_locks,
    fetch_memory,
    fetch_slow_queries,
    get_track_functions,
    has_pg_stat_statements,
    run_explain,
)

__all__ = [
    "DatabaseClient",
    "PoolManager",
    "fetch_activity",
    "fetch_dashboard",
    "fetch_functions",
    "fetch_indexes",
    "fetch_locks",
    "fetch_memory",
    "fetch_slow_queries",
    "get_track_functions",
    "has_pg_stat_statements",
    "run_explain",
]
