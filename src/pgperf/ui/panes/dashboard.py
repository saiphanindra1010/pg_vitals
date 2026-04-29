from __future__ import annotations

import logging

from textual.app import ComposeResult
from textual.containers import Grid
from textual.widgets import Static

from pgperf.db import fetch_dashboard
from pgperf.ui.panes.base import RefreshablePane
from pgperf.ui.widgets import MetricCard, Severity

logger = logging.getLogger(__name__)


def _conn_severity(used: int, maximum: int) -> Severity:
    if maximum <= 0:
        return "ok"
    pct = used / maximum
    if pct >= 0.9:
        return "bad"
    if pct >= 0.75:
        return "warn"
    return "ok"


def _cache_severity(ratio: float) -> Severity:
    # Folklore: anything below 99% on an OLTP workload deserves a look.
    if ratio < 0.95:
        return "bad"
    if ratio < 0.99:
        return "warn"
    return "ok"


def _replication_severity(seconds: float | None) -> Severity:
    if seconds is None:
        return "ok"
    if seconds > 60:
        return "bad"
    if seconds > 5:
        return "warn"
    return "ok"


class DashboardPane(RefreshablePane):
    def compose(self) -> ComposeResult:
        yield Static("Server Vitals", classes="section-title")
        with Grid(classes="metric-grid"):
            yield MetricCard("CONNECTIONS", id="card-conn")
            yield MetricCard("CACHE HIT", id="card-cache")
            yield MetricCard("TXN / SEC", id="card-txn")
            yield MetricCard("DATABASE SIZE", id="card-size")
            yield MetricCard("UPTIME", id="card-uptime")
            yield MetricCard("REPLICATION LAG", id="card-lag")
        yield Static("", id="dashboard-error")

    async def refresh_data(self) -> None:
        try:
            snap = await fetch_dashboard(self._client)
        except Exception as e:
            logger.exception("dashboard refresh failed")
            self.query_one("#dashboard-error", Static).update(
                f"[bold red]error[/]: {type(e).__name__}: {e}"
            )
            return
        self.query_one("#dashboard-error", Static).update("")

        self.query_one("#card-conn", MetricCard).update_value(
            f"{snap.connections_total} / {snap.connections_max}",
            f"active {snap.connections_active} · idle {snap.connections_idle} · "
            f"idle-in-txn {snap.connections_idle_in_txn}",
            _conn_severity(snap.connections_total, snap.connections_max),
        )
        self.query_one("#card-cache", MetricCard).update_value(
            f"{snap.cache_hit_pct:.2f}%",
            "shared buffers (server-wide)",
            _cache_severity(snap.cache_hit_ratio),
        )
        self.query_one("#card-txn", MetricCard).update_value(
            f"{snap.txn_commit_per_sec:,.1f} commit/s",
            f"rollback {snap.txn_rollback_per_sec:,.1f}/s · deadlocks {snap.deadlocks_total}",
        )
        self.query_one("#card-size", MetricCard).update_value(
            snap.database_size_pretty, f"largest: {snap.largest_table_pretty}"
        )
        self.query_one("#card-uptime", MetricCard).update_value(
            snap.uptime_pretty, f"PostgreSQL {snap.server_version}"
        )
        if snap.is_in_recovery:
            self.query_one("#card-lag", MetricCard).update_value(
                snap.replication_lag_pretty,
                "replica · behind primary",
                _replication_severity(snap.replication_lag_seconds),
            )
        else:
            self.query_one("#card-lag", MetricCard).update_value("—", "primary (not in recovery)")
