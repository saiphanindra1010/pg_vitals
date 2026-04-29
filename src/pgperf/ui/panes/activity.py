from __future__ import annotations

import logging

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Checkbox, DataTable, Static

from pgperf.db import fetch_activity
from pgperf.models import ActivityRow
from pgperf.ui.panes.base import RefreshablePane

logger = logging.getLogger(__name__)


def _truncate(s: str, n: int) -> str:
    """Collapse whitespace and clip to ``n`` chars (with an ellipsis)."""
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


class ActivityPane(RefreshablePane):
    def compose(self) -> ComposeResult:
        yield Static("Live Activity (pg_stat_activity)", classes="section-title")
        with Horizontal(id="activity-controls"):
            yield Checkbox("Active only", value=False, id="filter-active")
            yield Checkbox("Hide pgperf", value=True, id="filter-hide-self")
        yield DataTable(id="activity-table", zebra_stripes=True)
        yield Static("", id="activity-status")

    def on_mount(self) -> None:
        table = self.query_one("#activity-table", DataTable)
        table.cursor_type = "row"
        table.add_columns("PID", "User", "DB", "App", "State", "Wait", "Duration", "Query")
        super().on_mount()

    def on_checkbox_changed(self, _event: Checkbox.Changed) -> None:
        self.refresh_now()

    async def refresh_data(self) -> None:
        try:
            rows = await fetch_activity(self._client)
        except Exception as e:
            logger.exception("activity refresh failed")
            self.query_one("#activity-status", Static).update(
                f"[bold red]error[/]: {type(e).__name__}: {e}"
            )
            return

        active_only = self.query_one("#filter-active", Checkbox).value
        hide_self = self.query_one("#filter-hide-self", Checkbox).value
        rows = [r for r in rows if self._keep(r, active_only=active_only, hide_self=hide_self)]

        table = self.query_one("#activity-table", DataTable)
        table.clear()
        for r in rows:
            table.add_row(
                str(r.pid),
                r.usename or "—",
                r.datname or "—",
                _truncate(r.application_name or "—", 18),
                r.state,
                _truncate(r.wait, 22),
                r.duration_pretty,
                _truncate(r.query, 80),
            )
        self.query_one("#activity-status", Static).update(
            f"{len(rows)} session(s) · refreshed every {self._interval:g}s"
        )

    @staticmethod
    def _keep(row: ActivityRow, *, active_only: bool, hide_self: bool) -> bool:
        if active_only and row.state != "active":
            return False
        return not (hide_self and (row.application_name or "").startswith("pgperf"))
