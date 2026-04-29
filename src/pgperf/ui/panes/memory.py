from __future__ import annotations

import logging

from textual.app import ComposeResult
from textual.containers import Grid
from textual.widgets import DataTable, Static

from pgperf.db import fetch_memory
from pgperf.ui.panes.base import RefreshablePane
from pgperf.ui.widgets import MetricCard, Severity

logger = logging.getLogger(__name__)


def _truncate(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


class MemoryPane(RefreshablePane):
    """Server memory configuration + temp-file pressure indicators.

    Postgres exposes mostly *configured* memory limits, not OS RSS. The
    canonical signal that work_mem is too small for the workload is
    growing temp file usage — surfaced at the top.
    """

    def compose(self) -> ComposeResult:
        yield Static("Server Memory", classes="section-title")
        with Grid(classes="metric-grid"):
            yield MetricCard("SHARED BUFFERS", id="mem-card-shared")
            yield MetricCard("WORK MEM", id="mem-card-work")
            yield MetricCard("EFFECTIVE CACHE SIZE", id="mem-card-cache")
            yield MetricCard("MAINTENANCE WORK MEM", id="mem-card-maint")
            yield MetricCard("WAL BUFFERS", id="mem-card-wal")
            yield MetricCard("TEMP FILES (cumulative)", id="mem-card-temp")
        yield Static("All memory-relevant settings", classes="section-title")
        yield DataTable(id="memory-table", zebra_stripes=True)
        yield Static("", id="memory-status")

    def on_mount(self) -> None:
        table = self.query_one("#memory-table", DataTable)
        table.cursor_type = "row"
        table.add_columns("Setting", "Value", "Unit", "Description")
        super().on_mount()

    async def refresh_data(self) -> None:
        try:
            snap = await fetch_memory(self._client)
        except Exception as e:
            logger.exception("memory refresh failed")
            self.query_one("#memory-status", Static).update(
                f"[bold red]error[/]: {type(e).__name__}: {e}"
            )
            return

        def card(card_id: str, setting_name: str, fallback_label: str = "—") -> None:
            s = snap.get(setting_name)
            if s is None:
                self.query_one(f"#{card_id}", MetricCard).update_value(fallback_label, "")
                return
            detail = s.short_desc[:60] if s.short_desc else ""
            self.query_one(f"#{card_id}", MetricCard).update_value(s.pretty_value, detail)

        card("mem-card-shared", "shared_buffers")
        card("mem-card-work", "work_mem")
        card("mem-card-cache", "effective_cache_size")
        card("mem-card-maint", "maintenance_work_mem")
        card("mem-card-wal", "wal_buffers")

        # Temp files are a derived signal — render manually with severity.
        sev: Severity = "ok"
        if snap.temp_bytes_total > 10 * 1024**3:  # > 10 GB cumulative
            sev = "bad"
        elif snap.temp_bytes_total > 1 * 1024**3:  # > 1 GB
            sev = "warn"
        self.query_one("#mem-card-temp", MetricCard).update_value(
            snap.temp_bytes_pretty,
            f"{snap.temp_files_total:,} files · work_mem spillage",
            sev,
        )

        table = self.query_one("#memory-table", DataTable)
        table.clear()
        for s in snap.settings:
            table.add_row(
                s.name,
                s.pretty_value,
                s.unit or "—",
                _truncate(s.short_desc, 60),
            )
        self.query_one("#memory-status", Static).update(f"refreshed every {self._interval:g}s")
