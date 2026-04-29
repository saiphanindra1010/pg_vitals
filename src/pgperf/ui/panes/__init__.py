from __future__ import annotations

from pgperf.ui.panes.activity import ActivityPane
from pgperf.ui.panes.base import RefreshablePane
from pgperf.ui.panes.dashboard import DashboardPane
from pgperf.ui.panes.explain import ExplainPane
from pgperf.ui.panes.functions import FunctionsPane
from pgperf.ui.panes.indexes import IndexesPane
from pgperf.ui.panes.locks import LocksPane
from pgperf.ui.panes.memory import MemoryPane
from pgperf.ui.panes.slow import SlowQueriesPane

__all__ = [
    "ActivityPane",
    "DashboardPane",
    "ExplainPane",
    "FunctionsPane",
    "IndexesPane",
    "LocksPane",
    "MemoryPane",
    "RefreshablePane",
    "SlowQueriesPane",
]
