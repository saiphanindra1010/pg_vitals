from __future__ import annotations

from textual.containers import Vertical
from textual.timer import Timer
from textual.worker import Worker, WorkerState

from pgperf.db import DatabaseClient


class RefreshablePane(Vertical):
    """Owns a periodic refresh timer and a single in-flight worker.

    Subclasses implement ``async refresh_data()``. The base wires up:

    * an immediate first fetch on mount, then a recurring tick
    * a worker per fetch so DB I/O never blocks the UI thread
    * cancellation when the active DB switches
    """

    def __init__(self, client: DatabaseClient, interval: float, *, id: str | None = None):
        super().__init__(id=id)
        self._client: DatabaseClient = client
        self._interval = interval
        self._timer: Timer | None = None
        self._inflight: Worker[None] | None = None

    def on_mount(self) -> None:
        self._tick()
        self._timer = self.set_interval(self._interval, self._tick, pause=False)

    def on_unmount(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    def set_client(self, client: DatabaseClient) -> None:
        if client is self._client:
            return
        self._client = client
        if self._inflight is not None and self._inflight.state == WorkerState.RUNNING:
            self._inflight.cancel()
            self._inflight = None
        self._tick()

    def refresh_now(self) -> None:
        self._tick()

    async def refresh_data(self) -> None:
        raise NotImplementedError

    def _tick(self) -> None:
        if self._inflight is not None and self._inflight.state == WorkerState.RUNNING:
            return
        self._inflight = self.run_worker(
            self.refresh_data(),
            exclusive=True,
            group=f"{self.__class__.__name__}-refresh",
            description=f"refresh {self.__class__.__name__}",
        )
