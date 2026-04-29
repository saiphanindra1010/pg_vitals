from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# --- helpers ---------------------------------------------------------------


def _humanise_bytes(num: int | float) -> str:
    """Format a byte count as e.g. ``1.42 GB``. SI-style for operator-friendliness."""
    n = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(n) < 1024.0:
            return f"{n:,.2f} {unit}" if unit != "B" else f"{int(n):,} B"
        n /= 1024.0
    return f"{n:,.2f} EB"


def _humanise_duration(td: timedelta | float | int | None) -> str:
    """Format a duration. Accepts timedelta or seconds (float/int)."""
    if td is None:
        return "—"
    seconds = td.total_seconds() if isinstance(td, timedelta) else float(td)
    if seconds < 0.001:
        return f"{seconds * 1_000_000:.0f}µs"
    if seconds < 1:
        return f"{seconds * 1000:.1f}ms"
    if seconds < 60:
        return f"{seconds:.2f}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m{int(seconds % 60):02d}s"
    return f"{int(seconds // 3600)}h{int((seconds % 3600) // 60):02d}m"


# --- dashboard -------------------------------------------------------------


class DashboardSnapshot(BaseModel):
    """Aggregate metrics shown on the dashboard tab."""

    model_config = ConfigDict(frozen=True)

    server_version: str
    uptime_seconds: float
    is_in_recovery: bool

    connections_active: int
    connections_idle: int
    connections_idle_in_txn: int
    connections_total: int
    connections_max: int

    cache_hit_ratio: float = Field(..., ge=0.0, le=1.0)
    txn_commit_per_sec: float
    txn_rollback_per_sec: float
    deadlocks_total: int

    database_size_bytes: int
    largest_table_bytes: int
    largest_table_name: str | None

    # Replica only.
    replication_lag_seconds: float | None = None

    @property
    def cache_hit_pct(self) -> float:
        return self.cache_hit_ratio * 100.0

    @property
    def database_size_pretty(self) -> str:
        return _humanise_bytes(self.database_size_bytes)

    @property
    def largest_table_pretty(self) -> str:
        if not self.largest_table_name:
            return "—"
        return f"{self.largest_table_name} ({_humanise_bytes(self.largest_table_bytes)})"

    @property
    def uptime_pretty(self) -> str:
        return _humanise_duration(self.uptime_seconds)

    @property
    def replication_lag_pretty(self) -> str:
        return _humanise_duration(self.replication_lag_seconds)


# --- pg_stat_activity ------------------------------------------------------


ActivityState = Literal[
    "active",
    "idle",
    "idle in transaction",
    "idle in transaction (aborted)",
    "fastpath function call",
    "disabled",
    "unknown",
]


class ActivityRow(BaseModel):
    """One row from ``pg_stat_activity``."""

    model_config = ConfigDict(frozen=True)

    pid: int
    datname: str | None
    usename: str | None
    application_name: str | None
    client_addr: str | None
    state: ActivityState
    wait_event_type: str | None
    wait_event: str | None
    query: str
    query_start: datetime | None
    state_change: datetime | None
    backend_start: datetime | None
    xact_start: datetime | None

    @property
    def duration(self) -> timedelta | None:
        """How long the current query has been running."""
        if self.query_start is None:
            return None
        return datetime.now(tz=self.query_start.tzinfo) - self.query_start

    @property
    def duration_pretty(self) -> str:
        return _humanise_duration(self.duration)

    @property
    def wait(self) -> str:
        if self.wait_event_type and self.wait_event:
            return f"{self.wait_event_type}:{self.wait_event}"
        if self.wait_event_type:
            return self.wait_event_type
        return "—"


# --- pg_stat_statements ----------------------------------------------------


class SlowQuery(BaseModel):
    """One row from ``pg_stat_statements`` enriched with derived fields."""

    model_config = ConfigDict(frozen=True)

    queryid: int
    datname: str | None
    rolname: str | None
    query: str
    calls: int
    total_exec_ms: float
    mean_exec_ms: float
    stddev_exec_ms: float
    min_exec_ms: float
    max_exec_ms: float
    rows: int
    shared_blks_hit: int
    shared_blks_read: int

    @property
    def cache_hit_ratio(self) -> float | None:
        denom = self.shared_blks_hit + self.shared_blks_read
        if denom == 0:
            return None
        return self.shared_blks_hit / denom

    @property
    def cache_hit_pretty(self) -> str:
        ratio = self.cache_hit_ratio
        return f"{ratio * 100:.1f}%" if ratio is not None else "—"

    @property
    def total_pretty(self) -> str:
        return _humanise_duration(self.total_exec_ms / 1000.0)

    @property
    def mean_pretty(self) -> str:
        return _humanise_duration(self.mean_exec_ms / 1000.0)


# --- pg_locks --------------------------------------------------------------


class LockRow(BaseModel):
    """A blocked / blocking pair derived from ``pg_locks`` + ``pg_stat_activity``."""

    model_config = ConfigDict(frozen=True)

    blocked_pid: int
    blocked_user: str | None
    blocked_query: str
    blocked_duration_seconds: float | None

    blocking_pid: int
    blocking_user: str | None
    blocking_query: str
    blocking_state: str | None

    lock_type: str
    mode: str
    relation: str | None

    @property
    def blocked_duration_pretty(self) -> str:
        return _humanise_duration(self.blocked_duration_seconds)


# --- explain plan ----------------------------------------------------------


class ExplainNode(BaseModel):
    """A node in an EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) plan tree."""

    node_type: str
    relation_name: str | None = None
    alias: str | None = None
    actual_total_time: float | None = None
    actual_rows: int | None = None
    plan_rows: int | None = None
    shared_hit_blocks: int | None = None
    shared_read_blocks: int | None = None
    children: list[ExplainNode] = Field(default_factory=list)

    @property
    def row_estimation_error(self) -> float | None:
        """How far off the planner's estimate was. >10 is usually a red flag."""
        if self.actual_rows is None or self.plan_rows is None or self.plan_rows == 0:
            return None
        return max(self.actual_rows, 1) / self.plan_rows

    @property
    def time_pretty(self) -> str:
        return _humanise_duration(
            self.actual_total_time / 1000.0 if self.actual_total_time else None
        )


ExplainNode.model_rebuild()


# --- indexes ---------------------------------------------------------------


class IndexRow(BaseModel):
    """One row from the indexes pane: pg_index + pg_class + pg_stat_user_indexes."""

    model_config = ConfigDict(frozen=True)

    schema_name: str
    table_name: str
    index_name: str
    am: str  # access method: btree, gin, gist, hash, brin, ...
    is_unique: bool
    is_primary: bool
    size_bytes: int
    scans: int
    tuples_read: int
    tuples_fetched: int
    definition: str

    @property
    def size_pretty(self) -> str:
        return _humanise_bytes(self.size_bytes)

    @property
    def is_unused(self) -> bool:
        # A defined-but-never-scanned index pays write-amplification for nothing.
        return self.scans == 0 and not self.is_primary and not self.is_unique

    @property
    def tags(self) -> str:
        if self.is_primary:
            return "PK"
        if self.is_unique:
            return "UNQ"
        return "—"


# --- memory ----------------------------------------------------------------


class MemorySetting(BaseModel):
    """One row of pg_settings filtered to memory-relevant knobs."""

    model_config = ConfigDict(frozen=True)

    name: str
    raw_value: str
    unit: str | None
    pretty_value: str  # bytes-formatted when applicable, raw otherwise
    short_desc: str


class MemorySnapshot(BaseModel):
    """Server memory configuration + cumulative pressure indicators."""

    model_config = ConfigDict(frozen=True)

    settings: list[MemorySetting]
    temp_files_total: int  # cumulative across all DBs since stats reset
    temp_bytes_total: int

    @property
    def temp_bytes_pretty(self) -> str:
        return _humanise_bytes(self.temp_bytes_total)

    def get(self, name: str) -> MemorySetting | None:
        return next((s for s in self.settings if s.name == name), None)


# --- functions / procedures ------------------------------------------------


FunctionKind = Literal["function", "procedure", "aggregate", "window"]
Volatility = Literal["immutable", "stable", "volatile"]


class FunctionRow(BaseModel):
    """One user-defined function or procedure with optional execution stats."""

    model_config = ConfigDict(frozen=True)

    schema_name: str
    name: str
    kind: FunctionKind
    language: str
    arguments: str
    result_type: str
    volatility: Volatility
    # The following are populated only when track_functions != 'none'.
    calls: int | None = None
    total_time_ms: float | None = None
    self_time_ms: float | None = None

    @property
    def total_pretty(self) -> str:
        if self.total_time_ms is None:
            return "—"
        return _humanise_duration(self.total_time_ms / 1000.0)

    @property
    def self_pretty(self) -> str:
        if self.self_time_ms is None:
            return "—"
        return _humanise_duration(self.self_time_ms / 1000.0)

    @property
    def signature(self) -> str:
        args = self.arguments or ""
        return f"{self.schema_name}.{self.name}({args})"
