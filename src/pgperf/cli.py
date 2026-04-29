"""Command-line entrypoint."""

from __future__ import annotations

import asyncio
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from textwrap import dedent

import click
from rich.console import Console

from pgperf import __version__
from pgperf.config import AppConfig, ConfigError, discover_config_path, load_config
from pgperf.db import DatabaseClient, PoolManager
from pgperf.ui import PgPerfApp

console = Console(stderr=True)

DOCTOR_SQL = """
SELECT
    current_setting('server_version') AS server_version,
    current_setting('server_version_num')::int AS server_version_num,
    pg_is_in_recovery() AS in_recovery,
    current_setting('track_functions') AS track_functions,
    EXISTS (
        SELECT 1
        FROM pg_extension
        WHERE extname = 'pg_stat_statements'
    ) AS has_pg_stat_statements,
    to_regclass('pg_catalog.pg_stat_io') IS NOT NULL AS has_pg_stat_io
"""


@dataclass(frozen=True)
class _DoctorSnapshot:
    server_version: str
    server_version_num: int
    in_recovery: bool
    track_functions: str
    has_pg_stat_statements: bool
    has_pg_stat_io: bool


def _setup_logging(verbose: bool) -> None:
    # Textual takes over stdout/stderr. We log into Textual's own log file
    # (.textual.log via TEXTUAL_LOG=info) when verbose is enabled.
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )


@click.group(invoke_without_command=True, context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="pgperf")
@click.option(
    "-c", "--config", "config_path", type=click.Path(path_type=Path), help="Path to config TOML."
)
@click.option("-v", "--verbose", is_flag=True, help="Verbose logging.")
@click.pass_context
def main(ctx: click.Context, config_path: Path | None, verbose: bool) -> None:
    """pgperf — terminal UI for live PostgreSQL performance analysis.

    Run with no subcommand to launch the TUI.
    """
    _setup_logging(verbose)
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config_path

    if ctx.invoked_subcommand is None:
        ctx.invoke(run)


@main.command()
@click.pass_context
def run(ctx: click.Context) -> None:
    """Launch the TUI."""
    try:
        cfg = load_config(ctx.obj.get("config_path"))
    except ConfigError as e:
        console.print(f"[bold red]config error:[/] {e}")
        sys.exit(2)

    app = PgPerfApp(cfg)
    app.run()


@main.command()
@click.option(
    "-o",
    "--output",
    type=click.Path(path_type=Path),
    default=Path("pgperf.toml"),
    help="Where to write the example config.",
)
@click.option("--force", is_flag=True, help="Overwrite if the file exists.")
def init(output: Path, force: bool) -> None:
    """Write an annotated example config to the current directory."""
    if output.exists() and not force:
        console.print(f"[yellow]{output} already exists[/] — pass --force to overwrite.")
        sys.exit(1)

    example = dedent(
        """\
        # pgperf configuration.
        # See the project README for setup details and config resolution order.

        refresh_interval = 2.0
        statement_timeout_ms = 3000
        graceful_missing_extensions = true

        [[databases]]
        name = "local"
        uri = "postgresql://postgres:postgres@localhost:5432/postgres"

        # [[databases]]
        # name = "staging-replica"
        # uri = "postgresql://readonly:readonly@db-staging.internal:5432/app"
        # role = "replica"

        [ai]
        provider = "none"
        """
    )
    output.write_text(example, encoding="utf-8")
    console.print(f"[green]wrote[/] {output}")


@main.command()
@click.pass_context
def doctor(ctx: click.Context) -> None:
    """Check config, connectivity, and feature availability per database."""
    try:
        path = discover_config_path(ctx.obj.get("config_path"))
        console.print(f"[dim]config:[/] {path}")
        cfg = load_config(path)
    except ConfigError as e:
        console.print(f"[bold red]config error:[/] {e}")
        sys.exit(2)

    asyncio.run(_run_doctor(cfg))


def _pg_major(version_num: int) -> int:
    return version_num // 10_000


def _doctor_feature_lines(snapshot: _DoctorSnapshot) -> list[str]:
    lines = [
        "     core tabs: [green]ready[/] (Dashboard, Activity, Locks, Indexes, Memory, Explain)"
    ]
    next_steps: list[str] = []

    if snapshot.has_pg_stat_statements:
        lines.append("     slow queries: [green]ready[/] (pg_stat_statements installed)")
    else:
        lines.append("     slow queries: [yellow]degraded[/] (the Slow tab will stay empty)")
        next_steps.append(
            "enable pg_stat_statements: add it to shared_preload_libraries, restart, then "
            "CREATE EXTENSION pg_stat_statements;"
        )

    if snapshot.track_functions == "none":
        lines.append(
            "     functions: [yellow]degraded[/] (definitions only; call counts and timings "
            "are hidden)"
        )
        next_steps.append(
            "set track_functions = 'pl' or 'all' and reload to populate function timings"
        )
    else:
        lines.append(
            f"     functions: [green]ready[/] (track_functions = '{snapshot.track_functions}')"
        )

    if snapshot.has_pg_stat_io:
        lines.append("     pg_stat_io: [green]available[/] for future I/O-focused views")
    else:
        reason = (
            "requires PostgreSQL 16+"
            if _pg_major(snapshot.server_version_num) < 16
            else ("not exposed on this server")
        )
        lines.append(f"     pg_stat_io: [dim]not available[/] ({reason})")

    if next_steps:
        lines.append("     next steps:")
        lines.extend(f"       - {step}" for step in next_steps)
    else:
        lines.append("     next steps: [green]nothing to enable for the current v0.1 surfaces[/]")

    return lines


async def _load_doctor_snapshot(client: DatabaseClient) -> _DoctorSnapshot:
    row = await client.fetch_one(DOCTOR_SQL)
    if row is None:
        raise RuntimeError("doctor query returned no rows")
    return _DoctorSnapshot(
        server_version=str(row["server_version"]),
        server_version_num=int(row["server_version_num"]),
        in_recovery=bool(row["in_recovery"]),
        track_functions=str(row["track_functions"] or "none"),
        has_pg_stat_statements=bool(row["has_pg_stat_statements"]),
        has_pg_stat_io=bool(row["has_pg_stat_io"]),
    )


async def _run_doctor(cfg: AppConfig) -> None:
    pools = PoolManager(cfg)
    failures = 0
    try:
        for name in pools.names():
            client = pools.get(name)
            try:
                snapshot = await _load_doctor_snapshot(client)
                role = "replica" if snapshot.in_recovery else "primary"
                console.print(
                    f"  [green]✓[/] {name}: PostgreSQL {snapshot.server_version} ({role})"
                )
                for line in _doctor_feature_lines(snapshot):
                    console.print(line)
            except Exception as e:  # noqa: BLE001
                failures += 1
                console.print(f"  [red]✗[/] {name}: {type(e).__name__}: {e}")
                console.print(f"     [dim]attempted connection:[/] {client.config.safe_uri}")
    finally:
        await pools.close_all()
    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
