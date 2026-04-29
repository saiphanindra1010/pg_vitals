from __future__ import annotations

import logging

from textual.app import ComposeResult
from textual.widgets import DataTable, Static

from pgperf.db import fetch_slow_queries, has_pg_stat_statements
from pgperf.ui.panes.base import RefreshablePane

logger = logging.getLogger(__name__)


def _truncate(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


class SlowQueriesPane(RefreshablePane):
    def compose(self) -> ComposeResult:
        yield Static("Top Queries by Total Time (pg_stat_statements)", classes="section-title")
        yield DataTable(id="slow-table", zebra_stripes=True)
        yield Static("", id="slow-status")

    def on_mount(self) -> None:
        table = self.query_one("#slow-table", DataTable)
        table.cursor_type = "row"
        table.add_columns("Calls", "Total", "Mean", "Rows", "Cache", "DB", "Query")
        super().on_mount()

    async def refresh_data(self) -> None:
        if not await has_pg_stat_statements(self._client):
            self.query_one("#slow-status", Static).update(
                "[yellow]pg_stat_statements is not installed in this database.[/]\n"
                "Install with: [b]CREATE EXTENSION pg_stat_statements;[/]\n"
                "Add to postgresql.conf: [b]shared_preload_libraries = 'pg_stat_statements'[/] "
                "and restart."
            )
            self.query_one("#slow-table", DataTable).clear()
            return

        try:
            rows = await fetch_slow_queries(self._client, limit=50)
        except Exception as e:
            logger.exception("slow query refresh failed")
            self.query_one("#slow-status", Static).update(
                f"[bold red]error[/]: {type(e).__name__}: {e}"
            )
            return

        table = self.query_one("#slow-table", DataTable)
        table.clear()
        for r in rows:
            table.add_row(
                f"{r.calls:,}",
                r.total_pretty,
                r.mean_pretty,
                f"{r.rows:,}",
                r.cache_hit_pretty,
                r.datname or "—",
                _truncate(r.query, 90),
            )
        self.query_one("#slow-status", Static).update(
            f"showing top {len(rows)} by total exec time · refreshed every {self._interval:g}s"
        )
