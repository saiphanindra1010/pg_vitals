from __future__ import annotations

import logging

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Checkbox, Static, TextArea, Tree
from textual.widgets.tree import TreeNode

from pgperf.db import DatabaseClient, run_explain
from pgperf.models import ExplainNode

logger = logging.getLogger(__name__)


_DEFAULT_EXPLAIN_QUERY = (
    "SELECT n.nspname, c.relname, c.reltuples\n"
    "FROM pg_class c\n"
    "JOIN pg_namespace n ON n.oid = c.relnamespace\n"
    "WHERE c.relkind = 'r'\n"
    "ORDER BY c.reltuples DESC\n"
    "LIMIT 20;"
)


class ExplainPane(Vertical):
    """Plan-only by default. Toggle ANALYZE to actually execute (rolled back)."""

    def __init__(self, client: DatabaseClient, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._client: DatabaseClient = client

    def set_client(self, client: DatabaseClient) -> None:
        self._client = client

    def refresh_now(self) -> None:
        # No-op; explain runs on user button-press, not on a tick.
        return

    def compose(self) -> ComposeResult:
        yield Static("EXPLAIN Plan Inspector", classes="section-title")
        yield TextArea(text=_DEFAULT_EXPLAIN_QUERY, id="explain-input")
        with Horizontal():
            yield Checkbox(
                "ANALYZE (executes the query in a rolled-back txn)",
                value=False,
                id="explain-analyze",
            )
            yield Button("Run EXPLAIN", id="explain-run", variant="primary")
        yield Static("", id="explain-status")
        yield Tree("plan", id="explain-output")

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "explain-run":
            return
        query = self.query_one("#explain-input", TextArea).text.strip().rstrip(";")
        if not query:
            self.query_one("#explain-status", Static).update("[yellow]enter a query first[/]")
            return
        analyze = self.query_one("#explain-analyze", Checkbox).value

        self.query_one("#explain-status", Static).update("running...")
        try:
            plan = await run_explain(self._client, query, analyze=analyze)
        except Exception as e:
            logger.exception("explain failed")
            self.query_one("#explain-status", Static).update(
                f"[bold red]error[/]: {type(e).__name__}: {e}"
            )
            return

        # NOTE: pass plain `Tree`, not `Tree[None]`. Textual's query_one does an
        # isinstance() check at runtime, and subscripted generics raise TypeError.
        tree = self.query_one("#explain-output", Tree)
        tree.clear()
        tree.root.set_label(self._label(plan))
        self._populate(tree.root, plan)
        tree.root.expand_all()
        mode = "ANALYZE" if analyze else "PLAN"
        self.query_one("#explain-status", Static).update(f"[green]{mode} ok[/]")

    def _populate(self, parent: TreeNode[None], node: ExplainNode) -> None:
        for child in node.children:
            n = parent.add(self._label(child), expand=True)
            self._populate(n, child)

    @staticmethod
    def _label(node: ExplainNode) -> str:
        bits: list[str] = [f"[b]{node.node_type}[/]"]
        if node.relation_name:
            alias = f" ({node.alias})" if node.alias and node.alias != node.relation_name else ""
            bits.append(f"on {node.relation_name}{alias}")
        if node.actual_total_time is not None:
            bits.append(f"[dim]·[/] {node.time_pretty}")
        if node.actual_rows is not None and node.plan_rows is not None:
            err = node.row_estimation_error
            if err is not None and err >= 10:
                bits.append(
                    f"[bold red]rows: {node.actual_rows:,} (est {node.plan_rows:,}, x{err:.0f})[/]"
                )
            else:
                bits.append(f"rows: {node.actual_rows:,} (est {node.plan_rows:,})")
        elif node.plan_rows is not None:
            bits.append(f"est {node.plan_rows:,}")
        return " ".join(bits)
