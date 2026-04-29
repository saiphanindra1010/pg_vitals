"""Reusable UI components.

These widgets are used across multiple panes or form the core layout
of the application (like the sidebar).
"""

from __future__ import annotations

from typing import Literal

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import ListItem, ListView, Static

Severity = Literal["ok", "warn", "bad"]


class MetricCard(Vertical):
    """A label / value / detail card used in dashboards.

    Severity recolors the border to draw attention to warnings or errors.
    """

    def __init__(self, label: str, value: str = "—", detail: str = "", *, id: str | None = None):
        super().__init__(id=id)
        self._label = label
        self._value = value
        self._detail = detail
        self._severity: Severity = "ok"

    def compose(self) -> ComposeResult:
        yield Static(self._label, classes="metric-label")
        yield Static(self._value, classes="metric-value")
        yield Static(self._detail, classes="metric-detail")

    def update_value(self, value: str, detail: str = "", severity: Severity = "ok") -> None:
        self.query_one(".metric-value", Static).update(value)
        self.query_one(".metric-detail", Static).update(detail)
        if severity != self._severity:
            self.remove_class("warn", "bad")
            if severity == "warn":
                self.add_class("warn")
            elif severity == "bad":
                self.add_class("bad")
            self._severity = severity


class DbSelected(Message):
    """Posted when the user picks a database in the sidebar."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name


class DbSidebar(Vertical):
    """List of configured databases. Click or arrow-keys to switch."""

    def __init__(self, names: list[str], current: str, *, id: str | None = None):
        super().__init__(id=id)
        self._names = names
        self._current = current

    def compose(self) -> ComposeResult:
        yield Static("Databases", classes="sidebar-title")
        items = [
            ListItem(Static(self._label_for(name)), id=self._item_id(name)) for name in self._names
        ]
        yield ListView(*items, id="db-list")

    def on_mount(self) -> None:
        lv = self.query_one("#db-list", ListView)
        try:
            lv.index = self._names.index(self._current)
        except ValueError:
            lv.index = 0

    def _label_for(self, name: str) -> str:
        # Avoid the name `_render` — Textual's Widget defines that method.
        marker = "● " if name == self._current else "  "
        return f"{marker}{name}"

    @staticmethod
    def _item_id(name: str) -> str:
        safe = "".join(c if c.isalnum() else "_" for c in name)
        return f"db-{safe}"

    def set_current(self, name: str) -> None:
        if name == self._current:
            return
        self._current = name
        for n in self._names:
            try:
                item = self.query_one(f"#{self._item_id(n)}", ListItem)
                item.query_one(Static).update(self._label_for(n))
            except Exception:  # noqa: BLE001 — best-effort UI update
                pass

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if event.item is None or event.item.id is None:
            return
        for name in self._names:
            if self._item_id(name) == event.item.id:
                self.set_current(name)
                self.post_message(DbSelected(name))
                break
