from __future__ import annotations

import logging

from textual.app import ComposeResult
from textual.widgets import DataTable, Static

from pgperf.db import fetch_functions, get_track_functions
from pgperf.ui.panes.base import RefreshablePane

logger = logging.getLogger(__name__)


def _truncate(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


class FunctionsPane(RefreshablePane):
    """User-defined functions and procedures.

    Call counts and execution time are populated only when the server
    is configured with track_functions = 'pl' or 'all'. Default is
    'none' — we surface a banner when that's the case.
    """

    def compose(self) -> ComposeResult:
        yield Static("Functions & Procedures (current database)", classes="section-title")
        yield Static("", id="functions-banner")
        yield DataTable(id="functions-table", zebra_stripes=True)
        yield Static("", id="functions-status")

    def on_mount(self) -> None:
        table = self.query_one("#functions-table", DataTable)
        table.cursor_type = "row"
        table.add_columns(
            "Schema.Name",
            "Kind",
            "Lang",
            "Volatility",
            "Calls",
            "Total Time",
            "Self Time",
            "Returns",
        )
        super().on_mount()

    async def refresh_data(self) -> None:
        try:
            track = await get_track_functions(self._client)
            rows = await fetch_functions(self._client)
        except Exception as e:
            logger.exception("functions refresh failed")
            self.query_one("#functions-status", Static).update(
                f"[bold red]error[/]: {type(e).__name__}: {e}"
            )
            return

        banner = self.query_one("#functions-banner", Static)
        if track == "none":
            banner.update(
                "[yellow]track_functions = 'none'[/] · call counts are empty. "
                "Set [b]track_functions = 'pl'[/] in postgresql.conf and reload "
                "to populate execution stats."
            )
        else:
            banner.update(f"[green]track_functions = '{track}'[/] · stats are live")

        table = self.query_one("#functions-table", DataTable)
        table.clear()
        for r in rows:
            calls = f"{r.calls:,}" if r.calls is not None else "—"
            table.add_row(
                f"{r.schema_name}.{r.name}",
                r.kind,
                r.language,
                r.volatility,
                calls,
                r.total_pretty,
                r.self_pretty,
                _truncate(r.result_type, 24),
            )
        self.query_one("#functions-status", Static).update(
            f"{len(rows)} routine(s) · refreshed every {self._interval:g}s"
        )
