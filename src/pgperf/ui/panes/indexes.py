from __future__ import annotations

import logging

from textual.app import ComposeResult
from textual.widgets import DataTable, Static

from pgperf.db import fetch_indexes
from pgperf.ui.panes.base import RefreshablePane

logger = logging.getLogger(__name__)


def _truncate(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


class IndexesPane(RefreshablePane):
    """Per-database index inventory: size, scan count, definition.

    Sorted by size desc. Indexes that are non-PK, non-unique, and have
    zero scans are flagged red — strong drop candidates.
    """

    def compose(self) -> ComposeResult:
        yield Static("Indexes (current database) · sorted by size", classes="section-title")
        yield DataTable(id="indexes-table", zebra_stripes=True)
        yield Static("", id="indexes-status")

    def on_mount(self) -> None:
        table = self.query_one("#indexes-table", DataTable)
        table.cursor_type = "row"
        table.add_columns(
            "Schema.Table",
            "Index",
            "Type",
            "Tag",
            "Size",
            "Scans",
            "Tup. Read",
            "Definition",
        )
        super().on_mount()

    async def refresh_data(self) -> None:
        try:
            rows = await fetch_indexes(self._client)
        except Exception as e:
            logger.exception("indexes refresh failed")
            self.query_one("#indexes-status", Static).update(
                f"[bold red]error[/]: {type(e).__name__}: {e}"
            )
            return

        table = self.query_one("#indexes-table", DataTable)
        table.clear()
        unused = 0
        for r in rows:
            scans_cell = f"[bold red]{r.scans:,}[/]" if r.is_unused else f"{r.scans:,}"
            if r.is_unused:
                unused += 1
            table.add_row(
                f"{r.schema_name}.{r.table_name}",
                r.index_name,
                r.am,
                r.tags,
                r.size_pretty,
                scans_cell,
                f"{r.tuples_read:,}",
                _truncate(r.definition, 80),
            )
        msg = f"{len(rows)} index(es)"
        if unused:
            msg += f" · [bold red]{unused} unused[/] (zero scans, non-unique)"
        msg += f" · refreshed every {self._interval:g}s"
        self.query_one("#indexes-status", Static).update(msg)
