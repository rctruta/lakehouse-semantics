"""Engine adapters. Each runs identical SQL and reports what came back.

Design rule, inherited from the harness work this builds on: an adapter must
distinguish three outcomes and never conflate them.

    ok(value)   the engine answered
    error(msg)  the engine refused -- which for probes like 1/0 is the
                CORRECT behaviour, not a failure of the probe
    skipped()   the engine is not available in this environment

Collapsing "raised an error" into "returned nothing" is what makes a semantics
study report agreement that is not there. `1/0` returning NULL and `1/0`
raising are different findings and must stay different.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class Result:
    status: str          # 'ok' | 'error' | 'skipped'
    value: str | None = None
    error: str | None = None

    def render(self) -> str:
        if self.status == "skipped":
            return "—"
        if self.status == "error":
            # Engines phrase errors very differently; the class of error is
            # what matters for comparison, not the vendor's wording.
            return f"ERROR: {(self.error or '')[:60]}"
        return "NULL" if self.value is None else str(self.value)


def _first_line(exc: Exception) -> str:
    """First NON-EMPTY line of an exception message.

    Databricks errors begin with a blank line, so splitlines()[0] returned an
    empty string and the report rendered "SETUP FAILED:" with no reason —
    an instrument that fails without saying why. Found on the first real run
    against a Databricks warehouse.
    """
    for line in str(exc).splitlines():
        if line.strip():
            return line.strip()
    return exc.__class__.__name__


def _fmt(rows) -> str | None:
    """Normalise a result set to a comparable string.

    Deliberately not clever: no rounding, no type coercion, no sorting. Two
    engines that render the same value differently (1 vs 1.0, true vs True)
    SHOULD show as different, because that difference is real and a consumer
    will hit it.
    """
    if rows is None:
        return None
    rows = [tuple(r) for r in rows]
    if not rows:
        return "<no rows>"
    if len(rows) == 1 and len(rows[0]) == 1:
        v = rows[0][0]
        return None if v is None else str(v)
    return "; ".join(
        "(" + ", ".join("NULL" if c is None else str(c) for c in r) + ")"
        for r in rows
    )


class Engine:
    name = "abstract"

    def available(self) -> bool:
        raise NotImplementedError

    def run(self, sql: str) -> Result:
        raise NotImplementedError


class DuckDB(Engine):
    name = "duckdb"

    def __init__(self):
        self._con = None

    def available(self) -> bool:
        try:
            import duckdb  # noqa: F401
            return True
        except ImportError:
            return False

    def run(self, sql: str) -> Result:
        import duckdb
        if self._con is None:
            self._con = duckdb.connect()
        try:
            return Result("ok", _fmt(self._con.execute(sql).fetchall()))
        except Exception as e:
            return Result("error", error=_first_line(e))


class DuckDBDelta(DuckDB):
    """DuckDB with the Delta extension loaded.

    Included because it answers a question the others cannot: does reading
    through the Delta layer change any SQL semantics, or is Delta purely a
    storage concern? The expected answer is 'no change' -- and an expected
    answer is worth confirming rather than assuming.
    """
    name = "duckdb+delta"

    def run(self, sql: str) -> Result:
        import duckdb
        if self._con is None:
            self._con = duckdb.connect()
            try:
                self._con.execute("INSTALL delta; LOAD delta;")
            except Exception as e:
                return Result("skipped", error=str(e)[:80])
        return super().run(sql)


class Postgres(Engine):
    name = "postgres"

    def __init__(self, dsn: str | None = None):
        self.dsn = dsn or os.environ.get("SEMANTICS_PG_DSN")
        self._con = None

    def available(self) -> bool:
        if not self.dsn:
            return False
        try:
            import psycopg  # noqa: F401
            return True
        except ImportError:
            try:
                import psycopg2  # noqa: F401
                return True
            except ImportError:
                return False

    def run(self, sql: str) -> Result:
        # autocommit is REQUIRED, not a preference. Without it psycopg opens a
        # transaction, and every CREATE TABLE / INSERT in a probe's setup is
        # rolled back when the connection closes. The first version of this
        # adapter omitted it, so Postgres reported "relation does not exist"
        # on probes whose setup had apparently succeeded, and the stateful
        # suite showed 7 of 7 divergences -- all fabricated.
        try:
            import psycopg
            conn = psycopg.connect(self.dsn, autocommit=True)
        except ImportError:
            import psycopg2
            conn = psycopg2.connect(self.dsn)
            conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchall() if cur.description else []
            return Result("ok", _fmt(rows))
        except Exception as e:
            # Postgres aborts the transaction on error; the connection is
            # discarded rather than reused so the next probe starts clean.
            return Result("error", error=_first_line(e))
        finally:
            conn.close()


class DatabricksSQL(Engine):
    """Databricks SQL warehouse.

    Needs DATABRICKS_SERVER_HOSTNAME, DATABRICKS_HTTP_PATH and
    DATABRICKS_TOKEN. Free Edition provides one 2X-Small warehouse, which is
    ample here: these probes are deterministic, so shared serverless compute
    does not affect the result. It would invalidate a TIMING study, which is
    precisely why this one measures semantics instead.
    """
    name = "databricks"

    def __init__(self):
        self.host = os.environ.get("DATABRICKS_SERVER_HOSTNAME")
        self.path = os.environ.get("DATABRICKS_HTTP_PATH")
        self.token = os.environ.get("DATABRICKS_TOKEN")
        self._con = None

    def available(self) -> bool:
        # Token is optional: without one we fall back to OAuth U2M, which
        # opens a browser to authenticate. Some workspaces have personal
        # access tokens disabled entirely, so requiring a token here would
        # report "not configured" for a perfectly usable workspace.
        if not all((self.host, self.path)):
            return False
        try:
            import databricks.sql  # noqa: F401
            return True
        except ImportError:
            return False

    def run(self, sql: str) -> Result:
        from databricks import sql as dbsql
        if self._con is None:
            kwargs = {"server_hostname": self.host, "http_path": self.path}
            if self.token:
                kwargs["access_token"] = self.token
            else:
                # User-to-machine OAuth: opens a browser once, then caches.
                kwargs["auth_type"] = "databricks-oauth"
            try:
                self._con = dbsql.connect(**kwargs)
            except Exception as e:
                return Result("error", error=f"connect failed: {str(e).splitlines()[0]}")
        try:
            with self._con.cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchall()
            return Result("ok", _fmt(rows))
        except Exception as e:
            return Result("error", error=_first_line(e))


class DataFusion(Engine):
    """Apache DataFusion in-process SQL engine (Rust core via Python bindings).

    Zero external infrastructure and fully deterministic, making it ideal as a
    CI-reproducible analytical engine alongside DuckDB.
    """
    name = "datafusion"

    def __init__(self):
        self._ctx = None

    def available(self) -> bool:
        try:
            import datafusion  # noqa: F401
            return True
        except ImportError:
            return False

    def run(self, sql: str) -> Result:
        import datafusion
        if self._ctx is None:
            self._ctx = datafusion.SessionContext()
        try:
            batches = self._ctx.sql(sql).collect()
            rows = []
            for batch in batches:
                cols = [col.to_pylist() for col in batch.columns]
                rows.extend(zip(*cols, strict=True))
            return Result("ok", _fmt(rows))
        except Exception as e:
            return Result("error", error=_first_line(e))


class SQLite(Engine):
    """Stdlib SQLite in-memory engine (zero dependencies, always available).

    Provides an accessible baseline with dynamic typing and NULLS FIRST
    ordering, ensuring multi-engine divergence is observable even in minimal
    environments without remote warehouses.
    """
    name = "sqlite"

    def __init__(self):
        self._con = None

    def available(self) -> bool:
        return True

    def run(self, sql: str) -> Result:
        import sqlite3
        if self._con is None:
            self._con = sqlite3.connect(":memory:", isolation_level=None)
        try:
            cur = self._con.execute(sql)
            rows = cur.fetchall() if cur.description else []
            return Result("ok", _fmt(rows))
        except Exception as e:
            return Result("error", error=_first_line(e))


def all_engines() -> list[Engine]:
    return [DuckDB(), DuckDBDelta(), DataFusion(), SQLite(), Postgres(), DatabricksSQL()]
