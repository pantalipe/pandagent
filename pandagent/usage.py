"""Local, standard-library-only model usage accounting.

Only bounded call metadata and numeric token counters are persisted. Prompt and
response contents, credentials, and raw errors are deliberately out of scope.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any

_COUNTERS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)
_NAME_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,200}$")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_calls (
    id INTEGER PRIMARY KEY,
    recorded_at TEXT NOT NULL,
    project TEXT NOT NULL,
    task TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,
    input_tokens INTEGER,
    cached_input_tokens INTEGER,
    output_tokens INTEGER,
    reasoning_output_tokens INTEGER,
    elapsed_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_calls_recorded_at ON usage_calls(recorded_at);
CREATE INDEX IF NOT EXISTS usage_calls_project ON usage_calls(project);
"""


def _label(value: str, field: str) -> str:
    if not isinstance(value, str) or not _NAME_RE.fullmatch(value) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string of at most 200 characters")
    return value


def _counter(value: Any, key: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 2**63 - 1:
        raise ValueError(f"{key} must be a non-negative integer or None")
    return value


def _parse_since(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        try:
            parsed = datetime.combine(date.fromisoformat(value), datetime.min.time(), timezone.utc)
        except (TypeError, ValueError) as exc:
            raise ValueError("since must be an ISO date or datetime") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")


class UsageStore:
    """A process-safe SQLite store for aggregateable model-call metadata."""

    def __init__(self, path: str | Path | None = None):
        if path is None:
            path = os.environ.get("PANDAGENT_USAGE_DB")
        if path is not None:
            self.path = Path(path)
        elif os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            self.path = Path(os.environ["LOCALAPPDATA"]) / "Pandagent" / "usage.sqlite3"
        else:
            self.path = Path.home() / ".local" / "state" / "pandagent" / "usage.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(_SCHEMA)
        return conn

    def record(
        self, *, project: str, task: str, provider: str, model: str,
        status: str, usage: dict | None, elapsed_ms: int,
    ) -> None:
        labels = tuple(_label(val, name) for val, name in (
            (project, "project"), (task, "task"), (provider, "provider"),
            (model, "model"), (status, "status"),
        ))
        if isinstance(elapsed_ms, bool) or not isinstance(elapsed_ms, int) or not 0 <= elapsed_ms <= 2**63 - 1:
            raise ValueError("elapsed_ms must be a non-negative integer")
        if usage is not None and not isinstance(usage, dict):
            raise ValueError("usage must be a dict or None")
        usage = usage or {}
        unknown = set(usage) - set(_COUNTERS)
        if unknown:
            raise ValueError(f"unsupported usage counter(s): {', '.join(sorted(map(str, unknown)))}")
        counters = {key: _counter(usage.get(key), key) for key in _COUNTERS}
        inp, cached, out, reasoning = (counters[key] for key in _COUNTERS)
        if inp is not None and cached is not None and cached > inp:
            raise ValueError("cached_input_tokens cannot exceed input_tokens")
        if out is not None and reasoning is not None and reasoning > out:
            raise ValueError("reasoning_output_tokens cannot exceed output_tokens")

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """INSERT INTO usage_calls
                (recorded_at, project, task, provider, model, status,
                 input_tokens, cached_input_tokens, output_tokens,
                 reasoning_output_tokens, elapsed_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (datetime.now(timezone.utc).isoformat(timespec="microseconds"), *labels,
                 inp, cached, out, reasoning, elapsed_ms),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def summary(self, *, project: str | None = None, since: str | None = None) -> list[dict]:
        if project is not None:
            project = _label(project, "project")
        since_value = _parse_since(since)
        where: list[str] = []
        params: list[Any] = []
        if project is not None:
            where.append("project = ?")
            params.append(project)
        if since_value is not None:
            where.append("recorded_at >= ?")
            params.append(since_value)
        clause = " WHERE " + " AND ".join(where) if where else ""
        dimensions = "project, task, provider, model, status"
        aggregates = ", ".join(
            ["COUNT(*) AS calls", "SUM(CASE WHEN " + " OR ".join(f"{c} IS NOT NULL" for c in _COUNTERS) + " THEN 1 ELSE 0 END) AS calls_with_usage"]
            + [f"SUM({c}) AS {c}" for c in _COUNTERS]
            + ["SUM(elapsed_ms) AS elapsed_ms"]
        )
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT {dimensions}, {aggregates} FROM usage_calls{clause} GROUP BY {dimensions} ORDER BY {dimensions}",
                params,
            ).fetchall()
        finally:
            conn.close()
        keys = ["project", "task", "provider", "model", "status", "calls", "calls_with_usage", *_COUNTERS, "elapsed_ms"]
        return [dict(zip(keys, row)) for row in rows]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarize pandagent model usage")
    parser.add_argument("--project")
    parser.add_argument("--since", help="ISO date or datetime (UTC assumed when timezone is omitted)")
    parser.add_argument("--db", help="SQLite database path")
    args = parser.parse_args(argv)
    try:
        rows = UsageStore(args.db).summary(project=args.project, since=args.since)
    except (ValueError, sqlite3.Error, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(rows, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
