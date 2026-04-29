from __future__ import annotations

import logging

from textual.app import ComposeResult
from textual.widgets import DataTable, Static

from pgperf.db import fetch_locks
from pgperf.ui.panes.base import RefreshablePane

logger = logging.getLogger(__name__)


def _truncate(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


class LocksPane(RefreshablePane):
    def compose(self) -> ComposeResult:
        yield Static("Blocked / Blocking Sessions", classes="section-title")
        yield DataTable(id="locks-table", zebra_stripes=True)
        yield Static("", id="locks-status")

    def on_mount(self) -> None:
        table = self.query_one("#locks-table", DataTable)
        table.cursor_type = "row"
        table.add_columns(
            "Blocked PID",
            "User",
            "Duration",
            "Lock",
            "Mode",
            "Relation",
            "Blocking PID",
            "Blocking Query",
        )
        super().on_mount()

    async def refresh_data(self) -> None:
        try:
            rows = await fetch_locks(self._client)
        except Exception as e:
            logger.exception("locks refresh failed")
            self.query_one("#locks-status", Static).update(
                f"[bold red]error[/]: {type(e).__name__}: {e}"
            )
            return

        table = self.query_one("#locks-table", DataTable)
        table.clear()
        for r in rows:
            table.add_row(
                str(r.blocked_pid),
                r.blocked_user or "—",
                r.blocked_duration_pretty,
                r.lock_type,
                r.mode,
                r.relation or "—",
                str(r.blocking_pid),
                _truncate(r.blocking_query, 60),
            )

        if rows:
            self.query_one("#locks-status", Static).update(
                f"[bold red]{len(rows)} blocked session(s)[/] · refreshed every {self._interval:g}s"
            )
        else:
            self.query_one("#locks-status", Static).update(
                f"[green]no lock contention[/] · refreshed every {self._interval:g}s"
            )
