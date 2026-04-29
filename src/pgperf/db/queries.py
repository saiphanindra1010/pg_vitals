from __future__ import annotations

import asyncio
import json
from typing import Any

from psycopg import errors as pg_errors

from pgperf.db.client import DatabaseClient
from pgperf.models import (
    ActivityRow,
    DashboardSnapshot,
    ExplainNode,
    FunctionRow,
    IndexRow,
    LockRow,
    MemorySetting,
    MemorySnapshot,
    SlowQuery,
)

# ---------------------------------------------------------------------------
# Extension probing
# ---------------------------------------------------------------------------

SQL_HAS_PSS = """
SELECT EXISTS (
    SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'
) AS present
"""


async def has_pg_stat_statements(client: DatabaseClient) -> bool:
    """Check if the pg_stat_statements extension is installed in the current DB."""
    return bool(await client.fetch_scalar(SQL_HAS_PSS))


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

# Single round-trip via a CTE bundle for a consistent point-in-time snapshot.
SQL_DASHBOARD = """
WITH
conn AS (
    SELECT
        count(*) FILTER (WHERE state = 'active')                         AS active,
        count(*) FILTER (WHERE state = 'idle')                           AS idle,
        count(*) FILTER (WHERE state = 'idle in transaction')            AS idle_in_txn,
        count(*)                                                          AS total
    FROM pg_stat_activity
    WHERE backend_type = 'client backend'
),
conn_max AS (
    SELECT setting::int AS max_conn FROM pg_settings WHERE name = 'max_connections'
),
db AS (
    SELECT
        sum(blks_hit)::bigint                                AS blks_hit,
        sum(blks_read)::bigint                               AS blks_read,
        sum(xact_commit)::bigint                             AS xact_commit,
        sum(xact_rollback)::bigint                           AS xact_rollback,
        sum(deadlocks)::bigint                               AS deadlocks
    FROM pg_stat_database
    WHERE datname IS NOT NULL
),
size AS (
    SELECT pg_database_size(current_database())::bigint AS db_bytes
),
biggest AS (
    SELECT
        c.relname AS rel,
        pg_total_relation_size(c.oid)::bigint AS bytes
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p', 'm')
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
    ORDER BY bytes DESC
    LIMIT 1
),
ver AS (
    SELECT current_setting('server_version') AS server_version,
           pg_is_in_recovery()               AS in_recovery,
           extract(epoch FROM (now() - pg_postmaster_start_time())) AS uptime_s,
           CASE
             WHEN pg_is_in_recovery()
             THEN extract(epoch FROM (now() - pg_last_xact_replay_timestamp()))
             ELSE NULL
           END AS replication_lag_s
)
SELECT
    ver.server_version,
    ver.in_recovery,
    ver.uptime_s,
    ver.replication_lag_s,
    conn.active, conn.idle, conn.idle_in_txn, conn.total,
    conn_max.max_conn,
    db.blks_hit, db.blks_read, db.xact_commit, db.xact_rollback, db.deadlocks,
    size.db_bytes,
    biggest.rel  AS largest_rel,
    biggest.bytes AS largest_bytes
FROM ver, conn, conn_max, db, size
LEFT JOIN biggest ON TRUE
"""


async def fetch_dashboard(client: DatabaseClient) -> DashboardSnapshot:
    """Fetch high-level server vitals for the dashboard."""
    row = await client.fetch_one(SQL_DASHBOARD)
    if row is None:
        raise RuntimeError("Dashboard query returned no row")

    blks_hit = int(row["blks_hit"] or 0)
    blks_read = int(row["blks_read"] or 0)
    cache_total = blks_hit + blks_read
    cache_hit_ratio = (blks_hit / cache_total) if cache_total > 0 else 1.0

    # Use server uptime as a stable denominator. This is "rate since server start"
    # rather than "rate since stats reset" — slightly less precise after an explicit
    # pg_stat_reset() but always meaningful and free.
    uptime = float(row["uptime_s"] or 1.0) or 1.0

    return DashboardSnapshot(
        server_version=str(row["server_version"]),
        uptime_seconds=float(row["uptime_s"] or 0.0),
        is_in_recovery=bool(row["in_recovery"]),
        connections_active=int(row["active"] or 0),
        connections_idle=int(row["idle"] or 0),
        connections_idle_in_txn=int(row["idle_in_txn"] or 0),
        connections_total=int(row["total"] or 0),
        connections_max=int(row["max_conn"] or 0),
        cache_hit_ratio=max(0.0, min(1.0, cache_hit_ratio)),
        txn_commit_per_sec=float(row["xact_commit"] or 0) / uptime,
        txn_rollback_per_sec=float(row["xact_rollback"] or 0) / uptime,
        deadlocks_total=int(row["deadlocks"] or 0),
        database_size_bytes=int(row["db_bytes"] or 0),
        largest_table_bytes=int(row["largest_bytes"] or 0),
        largest_table_name=row["largest_rel"],
        replication_lag_seconds=(
            float(row["replication_lag_s"]) if row["replication_lag_s"] is not None else None
        ),
    )


# ---------------------------------------------------------------------------
# Live activity
# ---------------------------------------------------------------------------

SQL_ACTIVITY = """
SELECT
    pid,
    datname,
    usename,
    application_name,
    client_addr::text AS client_addr,
    state,
    wait_event_type,
    wait_event,
    query,
    query_start,
    state_change,
    backend_start,
    xact_start
FROM pg_stat_activity
WHERE backend_type = 'client backend'
  AND pid <> pg_backend_pid()
ORDER BY
    -- Active first, then idle-in-txn (often the interesting villains).
    CASE state
        WHEN 'active' THEN 0
        WHEN 'idle in transaction' THEN 1
        WHEN 'idle in transaction (aborted)' THEN 2
        ELSE 3
    END,
    query_start NULLS LAST
"""


async def fetch_activity(client: DatabaseClient) -> list[ActivityRow]:
    """Fetch live sessions from pg_stat_activity."""
    rows = await client.fetch_all(SQL_ACTIVITY)
    out: list[ActivityRow] = []
    for r in rows:
        # Coerce unknown states to 'unknown' rather than failing validation.
        state = r.get("state") or "unknown"
        if state not in ActivityRow.model_fields["state"].annotation.__args__:  # type: ignore[union-attr]
            state = "unknown"
        out.append(ActivityRow(**{**r, "state": state}))
    return out


# ---------------------------------------------------------------------------
# Slow queries (pg_stat_statements)
# ---------------------------------------------------------------------------

SQL_SLOW = """
SELECT
    s.queryid,
    d.datname,
    r.rolname,
    s.query,
    s.calls,
    s.total_exec_time   AS total_exec_ms,
    s.mean_exec_time    AS mean_exec_ms,
    s.stddev_exec_time  AS stddev_exec_ms,
    s.min_exec_time     AS min_exec_ms,
    s.max_exec_time     AS max_exec_ms,
    s.rows,
    s.shared_blks_hit,
    s.shared_blks_read
FROM pg_stat_statements s
LEFT JOIN pg_database d ON d.oid = s.dbid
LEFT JOIN pg_roles    r ON r.oid = s.userid
WHERE s.calls > 0
ORDER BY s.total_exec_time DESC
LIMIT %s
"""


async def fetch_slow_queries(
    client: DatabaseClient, *, limit: int = 50, graceful: bool = True
) -> list[SlowQuery]:
    """Fetch top-N statements by total time. Returns [] if extension isn't installed."""
    try:
        rows = await client.fetch_all(SQL_SLOW, (limit,))
    except pg_errors.UndefinedTable:
        if graceful:
            return []
        raise
    return [SlowQuery(**r) for r in rows]


# ---------------------------------------------------------------------------
# Locks
# ---------------------------------------------------------------------------

# pg_blocking_pids() does the hard work of resolving the lock graph.
SQL_LOCKS = """
WITH blocked AS (
    SELECT
        a.pid                      AS blocked_pid,
        a.usename                  AS blocked_user,
        a.query                    AS blocked_query,
        EXTRACT(EPOCH FROM (now() - a.query_start)) AS blocked_duration_s,
        unnest(pg_blocking_pids(a.pid)) AS blocking_pid
    FROM pg_stat_activity a
    WHERE cardinality(pg_blocking_pids(a.pid)) > 0
)
SELECT
    b.blocked_pid,
    b.blocked_user,
    b.blocked_query,
    b.blocked_duration_s,
    b.blocking_pid,
    b2.usename            AS blocking_user,
    b2.query              AS blocking_query,
    b2.state              AS blocking_state,
    l.locktype            AS lock_type,
    l.mode                AS mode,
    CASE
        WHEN l.relation IS NOT NULL THEN
            (SELECT n.nspname || '.' || c.relname
             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE c.oid = l.relation)
    END                   AS relation
FROM blocked b
JOIN pg_stat_activity b2 ON b2.pid = b.blocking_pid
LEFT JOIN LATERAL (
    SELECT locktype, mode, relation
    FROM pg_locks
    WHERE pid = b.blocked_pid AND NOT granted
    LIMIT 1
) l ON TRUE
ORDER BY b.blocked_duration_s DESC NULLS LAST
"""


async def fetch_locks(client: DatabaseClient) -> list[LockRow]:
    """Fetch blocked and blocking sessions to diagnose lock contention."""
    rows = await client.fetch_all(SQL_LOCKS)
    return [
        LockRow(
            blocked_pid=r["blocked_pid"],
            blocked_user=r["blocked_user"],
            blocked_query=r["blocked_query"] or "",
            blocked_duration_seconds=(
                float(r["blocked_duration_s"]) if r["blocked_duration_s"] is not None else None
            ),
            blocking_pid=r["blocking_pid"],
            blocking_user=r["blocking_user"],
            blocking_query=r["blocking_query"] or "",
            blocking_state=r["blocking_state"],
            lock_type=r["lock_type"] or "—",
            mode=r["mode"] or "—",
            relation=r["relation"],
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------
# EXPLAIN
# ---------------------------------------------------------------------------


async def run_explain(client: DatabaseClient, query: str, *, analyze: bool = False) -> ExplainNode:
    """Run EXPLAIN [ANALYZE].

    With analyze=True, the query executes inside an auto-rolled-back
    transaction so writes don't persist.
    """
    options = "(FORMAT JSON, VERBOSE, COSTS)"
    if analyze:
        options = "(ANALYZE, BUFFERS, FORMAT JSON, VERBOSE, COSTS)"
    sql = f"EXPLAIN {options} {query}"

    async with (
        client.connection() as conn,
        conn.transaction(force_rollback=True),
        conn.cursor() as cur,
    ):
        await cur.execute(sql)
        row = await cur.fetchone()

    if not row:
        raise RuntimeError("EXPLAIN returned no rows")
    raw = next(iter(row.values()))
    if isinstance(raw, str):
        raw = json.loads(raw)
    return _parse_explain(raw[0]["Plan"])


def _parse_explain(node: dict[str, Any]) -> ExplainNode:
    """Recursively parse the JSON output of EXPLAIN into a tree of ExplainNodes."""
    children = [_parse_explain(c) for c in node.get("Plans", [])]
    return ExplainNode(
        node_type=str(node.get("Node Type", "?")),
        relation_name=node.get("Relation Name"),
        alias=node.get("Alias"),
        actual_total_time=node.get("Actual Total Time"),
        actual_rows=node.get("Actual Rows"),
        plan_rows=node.get("Plan Rows"),
        shared_hit_blocks=node.get("Shared Hit Blocks"),
        shared_read_blocks=node.get("Shared Read Blocks"),
        children=children,
    )


# ---------------------------------------------------------------------------
# Indexes
# ---------------------------------------------------------------------------

# pg_stat_user_indexes is per-database, so this view only sees indexes in the
# database we're currently connected to. Excludes catalog and TOAST schemas.
SQL_INDEXES = """
SELECT
    n.nspname                                  AS schema_name,
    c.relname                                  AS table_name,
    i.relname                                  AS index_name,
    am.amname                                  AS am,
    ix.indisunique                             AS is_unique,
    ix.indisprimary                            AS is_primary,
    pg_relation_size(i.oid)::bigint            AS size_bytes,
    COALESCE(s.idx_scan, 0)::bigint            AS scans,
    COALESCE(s.idx_tup_read, 0)::bigint        AS tuples_read,
    COALESCE(s.idx_tup_fetch, 0)::bigint       AS tuples_fetched,
    pg_get_indexdef(i.oid)                     AS definition
FROM pg_index ix
JOIN pg_class i      ON i.oid = ix.indexrelid
JOIN pg_class c      ON c.oid = ix.indrelid
JOIN pg_namespace n  ON n.oid = c.relnamespace
JOIN pg_am am        ON am.oid = i.relam
LEFT JOIN pg_stat_user_indexes s ON s.indexrelid = i.oid
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
ORDER BY pg_relation_size(i.oid) DESC
LIMIT 200
"""


async def fetch_indexes(client: DatabaseClient) -> list[IndexRow]:
    """Fetch all indexes in the current database, along with usage stats."""
    rows = await client.fetch_all(SQL_INDEXES)
    return [IndexRow(**r) for r in rows]


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------

# Pulls the memory-relevant subset of pg_settings. We let Postgres do the
# unit conversion via pg_size_bytes / pg_size_pretty so we don't have to
# reimplement '8kB', '16MB' etc.
SQL_MEMORY_SETTINGS = """
SELECT
    name,
    setting AS raw_value,
    unit,
    short_desc,
    CASE
        WHEN unit IN ('kB','8kB','16kB','32kB','64kB','MB','GB','TB') THEN
            pg_size_pretty(
                CASE unit
                    WHEN 'kB'   THEN setting::bigint * 1024
                    WHEN '8kB'  THEN setting::bigint * 8192
                    WHEN '16kB' THEN setting::bigint * 16384
                    WHEN '32kB' THEN setting::bigint * 32768
                    WHEN '64kB' THEN setting::bigint * 65536
                    WHEN 'MB'   THEN setting::bigint * 1024 * 1024
                    WHEN 'GB'   THEN setting::bigint * 1024 * 1024 * 1024
                    WHEN 'TB'   THEN setting::bigint * 1024 * 1024 * 1024 * 1024
                END
            )
        ELSE setting
    END AS pretty_value
FROM pg_settings
WHERE name IN (
    'shared_buffers',
    'effective_cache_size',
    'work_mem',
    'maintenance_work_mem',
    'autovacuum_work_mem',
    'wal_buffers',
    'temp_buffers',
    'max_wal_size',
    'min_wal_size',
    'max_connections',
    'huge_pages',
    'shared_memory_type'
)
ORDER BY name
"""

# Cumulative temp-file activity since stats reset. A growing temp_bytes
# is the canonical signal that work_mem is too low for the workload.
SQL_MEMORY_TEMP = """
SELECT
    COALESCE(sum(temp_files), 0)::bigint AS temp_files_total,
    COALESCE(sum(temp_bytes), 0)::bigint AS temp_bytes_total
FROM pg_stat_database
WHERE datname IS NOT NULL
"""


async def fetch_memory(client: DatabaseClient) -> MemorySnapshot:
    """Fetch memory configuration and cumulative temp-file usage."""
    settings_rows, temp_row = await asyncio.gather(
        client.fetch_all(SQL_MEMORY_SETTINGS),
        client.fetch_one(SQL_MEMORY_TEMP),
    )
    settings = [MemorySetting(**r) for r in settings_rows]
    temp_files = int((temp_row or {}).get("temp_files_total") or 0)
    temp_bytes = int((temp_row or {}).get("temp_bytes_total") or 0)
    return MemorySnapshot(
        settings=settings,
        temp_files_total=temp_files,
        temp_bytes_total=temp_bytes,
    )


# ---------------------------------------------------------------------------
# Functions / procedures
# ---------------------------------------------------------------------------

# prokind requires PG 11+. Stats columns are populated only when
# track_functions is 'pl' or 'all' (default: 'none').
SQL_FUNCTIONS = """
SELECT
    n.nspname                                AS schema_name,
    p.proname                                AS name,
    CASE p.prokind
        WHEN 'f' THEN 'function'
        WHEN 'p' THEN 'procedure'
        WHEN 'a' THEN 'aggregate'
        WHEN 'w' THEN 'window'
    END                                      AS kind,
    l.lanname                                AS language,
    pg_get_function_arguments(p.oid)         AS arguments,
    pg_get_function_result(p.oid)            AS result_type,
    CASE p.provolatile
        WHEN 'i' THEN 'immutable'
        WHEN 's' THEN 'stable'
        WHEN 'v' THEN 'volatile'
    END                                      AS volatility,
    s.calls,
    s.total_time                             AS total_time_ms,
    s.self_time                              AS self_time_ms
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
JOIN pg_language  l ON l.oid = p.prolang
LEFT JOIN pg_stat_user_functions s ON s.funcid = p.oid
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND p.prokind IN ('f', 'p')
ORDER BY COALESCE(s.total_time, 0) DESC, p.proname
LIMIT 200
"""

SQL_TRACK_FUNCTIONS = "SELECT setting FROM pg_settings WHERE name = 'track_functions'"


async def fetch_functions(client: DatabaseClient) -> list[FunctionRow]:
    """Fetch user-defined functions and their execution stats."""
    rows = await client.fetch_all(SQL_FUNCTIONS)
    return [FunctionRow(**r) for r in rows]


async def get_track_functions(client: DatabaseClient) -> str:
    """Returns 'none', 'pl', or 'all'. Used to decide whether to surface a banner."""
    val = await client.fetch_scalar(SQL_TRACK_FUNCTIONS)
    return str(val or "none")
