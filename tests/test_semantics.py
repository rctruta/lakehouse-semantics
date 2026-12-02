"""Tests for lakehouse-semantics probe harness, adapters, and regression guards."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import run_all
from semantics.engines import DataFusion, DuckDB, Postgres, Result, SQLite, _first_line, _fmt
from semantics.run import divergent, run_probes, run_stateful, summarise_stateful


def test_result_render_distinguishes_error_null_skipped_and_no_rows() -> None:
    assert Result("ok", None).render() == "NULL"
    assert Result("ok", "<no rows>").render() == "<no rows>"
    assert Result("error", error="division by zero").render() == "ERROR: division by zero"
    assert Result("skipped").render() == "—"
    assert _fmt([]) == "<no rows>"
    assert _fmt([(None,)]) is None
    assert _fmt([(1,)]) == "1"
    assert _fmt([(1.0,)]) == "1.0"
    assert _fmt([(1,)]) != _fmt([(1.0,)])


def test_first_line_skips_leading_blank_lines() -> None:
    exc = RuntimeError("\n\n  DELTA_VIOLATE_CONSTRAINT_WITH_VALUES  \nstack trace")
    assert _first_line(exc) == "DELTA_VIOLATE_CONSTRAINT_WITH_VALUES"


def test_divergent_excludes_skipped_and_flags_error_vs_value() -> None:
    assert not divergent({"a": Result("ok", "1"), "b": Result("skipped")})
    assert divergent({"a": Result("ok", "inf"), "b": Result("error", error="div0")})
    assert not divergent({"a": Result("ok", "NULL"), "b": Result("ok", "NULL")})


def test_summarise_stateful_preserves_observation_failure_distinctly() -> None:
    """Regression guard for README bug #2 (observation failure vs observed zero rows)."""
    row = {
        "observed_zero": {
            "setup": Result("ok"),
            "action": Result("error", error="constraint"),
            "observe": Result("ok", "0"),
        },
        "observe_failed": {
            "setup": Result("ok"),
            "action": Result("error", error="constraint"),
            "observe": Result("error", error="relation missing"),
        },
        "skipped_engine": {
            "setup": Result("skipped"),
            "action": Result("skipped"),
            "observe": Result("skipped"),
        },
    }
    summary = summarise_stateful(row)
    assert summary["observed_zero"] == "REJECTED -> 0"
    assert summary["observe_failed"] == "REJECTED -> ?"
    assert summary["skipped_engine"] == "—"


def test_postgres_adapter_enforces_autocommit() -> None:
    """Regression guard for README bug #1 (missing autocommit rolled back CREATE TABLE)."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.description = [("x",)]
    mock_cursor.fetchall.return_value = [(42,)]
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    fake_psycopg = MagicMock()
    fake_psycopg.connect.return_value = mock_conn

    with patch.dict("sys.modules", {"psycopg": fake_psycopg}):
        pg = Postgres(dsn="postgresql://user:pw@localhost:5432/db")
        res = pg.run("SELECT 42")

    fake_psycopg.connect.assert_called_once_with(
        "postgresql://user:pw@localhost:5432/db", autocommit=True
    )
    assert res == Result("ok", "42")
    mock_conn.close.assert_called_once()


def test_in_process_engines_run_full_scalar_and_stateful_suites() -> None:
    engines = [DuckDB(), DataFusion(), SQLite()]
    assert all(e.available() for e in engines)

    scalar = run_probes(engines)
    assert len(scalar["probes"]) == 16
    assert set(scalar["live"]) == {"duckdb", "datafusion", "sqlite"}
    # DuckDB returns inf for 1/0, DataFusion errors, SQLite returns NULL -> guaranteed divergence
    div_zero = scalar["results"]["division_by_zero"]
    assert divergent(div_zero)

    stateful = run_stateful(engines)
    assert len(stateful["probes"]) == 8
    for p in stateful["probes"]:
        summary = summarise_stateful(stateful["results"][p["id"]])
        assert set(summary.keys()) == {"duckdb", "datafusion", "sqlite"}


def test_run_all_writes_valid_json_matrix(tmp_path: Path) -> None:
    out_json = tmp_path / "matrix.json"
    rc = run_all.main(["--json", str(out_json)])
    assert rc == 0
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert "duckdb" in data["engines"]
    assert "datafusion" in data["engines"]
    assert "sqlite" in data["engines"]
    assert len(data["scalar"]) == 16
    assert len(data["stateful"]) == 8
    assert data["divergences"]["total"] > 0
