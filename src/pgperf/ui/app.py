from __future__ import annotations

import logging
from pathlib import Path

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import Footer, Header, Static, TabbedContent, TabPane

from pgperf import __version__
from pgperf.config import AppConfig
from pgperf.db import PoolManager
from pgperf.ui.panes import (
    ActivityPane,
    DashboardPane,
    ExplainPane,
    FunctionsPane,
    IndexesPane,
    LocksPane,
    MemoryPane,
    SlowQueriesPane,
)
from pgperf.ui.widgets import DbSelected, DbSidebar

logger = logging.getLogger(__name__)


class PgPerfApp(App[None]):
    """Top-level Textual application."""

    TITLE = "pgperf"
    SUB_TITLE = f"v{__version__}"
    CSS_PATH = Path(__file__).with_name("theme.tcss")

    BINDINGS = [  # noqa: RUF012 — Textual's documented class-level idiom
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh_now", "Refresh"),
        Binding("c", "cycle_db", "Switch DB"),
        Binding("d", "show_tab('dashboard')", "Dashboard"),
        Binding("a", "show_tab('activity')", "Activity"),
        Binding("s", "show_tab('slow')", "Slow"),
        Binding("l", "show_tab('locks')", "Locks"),
        Binding("i", "show_tab('indexes')", "Indexes"),
        Binding("m", "show_tab('memory')", "Memory"),
        Binding("f", "show_tab('functions')", "Functions"),
        Binding("e", "show_tab('explain')", "Explain"),
    ]

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._config = config
        self._pools = PoolManager(config)
        self._current_db = self._pools.first().name

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="body"):
            yield DbSidebar(self._pools.names(), self._current_db, id="sidebar")
            with TabbedContent(id="main-tabs", initial="tab-dashboard"):
                with TabPane("Dashboard", id="tab-dashboard"):
                    yield DashboardPane(
                        self._pools.first(), self._config.refresh_interval, id="pane-dashboard"
                    )
                with TabPane("Activity", id="tab-activity"):
                    yield ActivityPane(
                        self._pools.first(), self._config.refresh_interval, id="pane-activity"
                    )
                with TabPane("Slow", id="tab-slow"):
                    yield SlowQueriesPane(
                        self._pools.first(), self._config.refresh_interval, id="pane-slow"
                    )
                with TabPane("Locks", id="tab-locks"):
                    yield LocksPane(
                        self._pools.first(), self._config.refresh_interval, id="pane-locks"
                    )
                with TabPane("Indexes", id="tab-indexes"):
                    yield IndexesPane(
                        self._pools.first(), self._config.refresh_interval, id="pane-indexes"
                    )
                with TabPane("Memory", id="tab-memory"):
                    yield MemoryPane(
                        self._pools.first(), self._config.refresh_interval, id="pane-memory"
                    )
                with TabPane("Functions", id="tab-functions"):
                    yield FunctionsPane(
                        self._pools.first(),
                        self._config.refresh_interval,
                        id="pane-functions",
                    )
                with TabPane("Explain", id="tab-explain"):
                    yield ExplainPane(self._pools.first(), id="pane-explain")
        yield Static(self._status_text(), id="status-bar")
        yield Footer()

    def _status_text(self) -> str:
        return (
            f" connected: [b]{self._current_db}[/]   "
            f"refresh: {self._config.refresh_interval:g}s   "
            f"timeout: {self._config.statement_timeout_ms}ms   "
            f"q quit · r refresh · c switch DB · d/a/s/l/i/m/f/e tabs"
        )

    # --- actions -----------------------------------------------------------

    def action_show_tab(self, tab_id: str) -> None:
        tabs = self.query_one("#main-tabs", TabbedContent)
        try:
            tabs.active = f"tab-{tab_id}"
        except Exception:
            logger.exception("could not activate tab %s", tab_id)

    _REFRESHABLE_PANE_IDS = (
        "pane-dashboard",
        "pane-activity",
        "pane-slow",
        "pane-locks",
        "pane-indexes",
        "pane-memory",
        "pane-functions",
    )
    _ALL_PANE_IDS = (*_REFRESHABLE_PANE_IDS, "pane-explain")

    def action_refresh_now(self) -> None:
        # Refresh fires even when data hasn't changed. Toast confirms the
        # keypress was received so 'r' doesn't feel like a no-op.
        self.notify("refreshed", timeout=1)
        for pane_id in self._REFRESHABLE_PANE_IDS:
            try:
                pane = self.query_one(f"#{pane_id}")
                if hasattr(pane, "refresh_now"):
                    pane.refresh_now()
            except Exception:  # noqa: BLE001
                pass

    def action_cycle_db(self) -> None:
        names = self._pools.names()
        if len(names) < 2:
            self.notify(
                "only 1 database configured — add more under [[databases]] in pgperf.toml",
                severity="warning",
                timeout=3,
            )
            return
        idx = (names.index(self._current_db) + 1) % len(names)
        self._switch_to(names[idx])
        self.query_one("#sidebar", DbSidebar).set_current(self._current_db)

    # --- messages ----------------------------------------------------------

    def on_db_selected(self, message: DbSelected) -> None:
        self._switch_to(message.name)

    def _switch_to(self, name: str) -> None:
        if name == self._current_db:
            return
        try:
            client = self._pools.get(name)
        except KeyError:
            self.notify(f"unknown database: {name}", severity="error")
            return
        self._current_db = name

        for pane_id in self._ALL_PANE_IDS:
            try:
                pane = self.query_one(f"#{pane_id}")
                if hasattr(pane, "set_client"):
                    pane.set_client(client)
            except Exception:
                logger.exception("failed to update pane %s", pane_id)

        self.query_one("#status-bar", Static).update(self._status_text())
        self.notify(f"switched to {name}", timeout=2)

    async def on_unmount(self) -> None:
        await self._pools.close_all()


def _dev_app() -> PgPerfApp:
    """Factory for `textual run --dev`."""
    from pgperf.config import load_config

    return PgPerfApp(load_config())
