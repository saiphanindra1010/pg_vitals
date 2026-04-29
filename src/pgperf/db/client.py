from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from pgperf.config import AppConfig, DatabaseConfig

logger = logging.getLogger(__name__)


class DatabaseClient:
    """A thin wrapper around one ``AsyncConnectionPool``.

    Every query executed through this client gets a fresh ``statement_timeout``
    applied to it. This guarantees that a misbehaving target database can never
    freeze the TUI.
    """

    def __init__(self, db: DatabaseConfig, statement_timeout_ms: int) -> None:
        self.config = db
        self._statement_timeout_ms = statement_timeout_ms

        # min_size=0 keeps idle pools cheap when the user is looking at a different DB.
        self._pool = AsyncConnectionPool(
            conninfo=db.to_conninfo(),
            min_size=0,
            max_size=4,
            timeout=5.0,
            kwargs={"row_factory": dict_row},
            open=False,
        )
        self._opened = False

    @property
    def name(self) -> str:
        """The display name of the database."""
        return self.config.name

    async def open(self) -> None:
        """Initialize the connection pool if not already open."""
        if self._opened:
            return
        await self._pool.open()
        self._opened = True

    async def close(self) -> None:
        """Close the connection pool and release resources."""
        if not self._opened:
            return
        await self._pool.close()
        self._opened = False

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[AsyncConnection[Any]]:
        """Yield a connection with statement_timeout applied.

        This is the core safety mechanism of the app: every connection checked out
        of the pool immediately has a strict timeout applied before the caller
        can run their query.
        """
        await self.open()
        async with self._pool.connection() as conn:
            # Postgres' SET command is parsed in the backend and does NOT accept
            # parameter binding. The value is a Pydantic-validated int so direct
            # interpolation is safe.
            timeout = int(self._statement_timeout_ms)
            async with conn.cursor() as cur:
                await cur.execute(f"SET statement_timeout = {timeout}")
            yield conn

    async def fetch_all(
        self, sql: str, params: tuple[Any, ...] | dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Execute a query and return all rows as dictionaries."""
        async with self.connection() as conn, conn.cursor() as cur:
            await cur.execute(sql, params)
            return await cur.fetchall()

    async def fetch_one(
        self, sql: str, params: tuple[Any, ...] | dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """Execute a query and return a single row as a dictionary, or None."""
        async with self.connection() as conn, conn.cursor() as cur:
            await cur.execute(sql, params)
            return await cur.fetchone()

    async def fetch_scalar(
        self, sql: str, params: tuple[Any, ...] | dict[str, Any] | None = None
    ) -> Any:
        """Execute a query and return the first column of the first row."""
        row = await self.fetch_one(sql, params)
        if not row:
            return None
        return next(iter(row.values()))


class PoolManager:
    """Owns one ``DatabaseClient`` per configured database.

    This manager allows the TUI to seamlessly switch between multiple PostgreSQL
    targets without dropping connections or restarting the app.
    """

    def __init__(self, config: AppConfig) -> None:
        self._clients: dict[str, DatabaseClient] = {
            db.name: DatabaseClient(db, config.statement_timeout_ms) for db in config.databases
        }
        self._order: list[str] = [db.name for db in config.databases]

    def names(self) -> list[str]:
        """Return the ordered list of configured database names."""
        return list(self._order)

    def get(self, name: str) -> DatabaseClient:
        """Retrieve the client for a specific database by name."""
        try:
            return self._clients[name]
        except KeyError as e:
            raise KeyError(f"Unknown database: {name!r}") from e

    def first(self) -> DatabaseClient:
        """Retrieve the client for the first configured database."""
        return self._clients[self._order[0]]

    async def close_all(self) -> None:
        """Gracefully close all database connection pools."""
        for client in self._clients.values():
            try:
                await client.close()
            except Exception:
                logger.exception("Failed to close pool for %s", client.name)
