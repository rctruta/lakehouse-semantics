# lakehouse-semantics

[![CI](https://github.com/rctruta/lakehouse-semantics/actions/workflows/ci.yml/badge.svg)](https://github.com/rctruta/lakehouse-semantics/actions/workflows/ci.yml)
[![Security Posture](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/rctruta/lakehouse-semantics/badges/sec-posture.json)](https://github.com/rctruta/lakehouse-semantics/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-green.svg)](LICENSE)

Identical SQL, executed on every engine, results compared. **Not a performance
benchmark — a correctness one.**

```bash
uv sync --extra dev
export SEMANTICS_PG_DSN=postgresql://user:pw@localhost:5432/db   # optional
.venv/bin/python run_all.py --json /tmp/matrix.json
```

## Why correctness and not speed

Everyone benchmarks speed. The results are hardware-bound, cache-bound, and
contested — and they cannot be run credibly on shared serverless compute,
which is what a free tier gives you.

Semantics are **deterministic**. `SELECT 1/0` returns the same thing on a
2X-Small serverless warehouse as on dedicated hardware. So this study is valid
on infrastructure where a timing study would not be, and the finding survives
anyone re-running it.

It is also the more useful question. A query that is 20% slower costs money. A
query that silently returns a different number costs trust, and nobody finds
out until the number is in a board deck.

## What it found

24 probes (16 scalar + 8 stateful) over DuckDB, DuckDB+Delta, Apache DataFusion,
SQLite, PostgreSQL, and Databricks SQL. DuckDB, DataFusion, and SQLite run
in-process on every CI build with zero external credentials. Divergences are
recorded, not celebrated — several are documented vendor behaviour rather than
discoveries, and the table says which.

| probe | DuckDB | DataFusion | SQLite | PostgreSQL | Databricks |
|---|---|---|---|---|---|
| `SELECT 1/0` | `inf` | raises | `NULL` | raises | raises |
| `SELECT 7/2` | `3.5` | `3` | `3` | `3` | `3.5` |
| `SELECT '1' + 1` | raises | raises | `2` | `2` | `2` |
| `INSERT 3.7` into `INTEGER` | `4` | `3` | `3.7` | `4` | `3` |
| `NULL` ordering, `ORDER BY x ASC` | last | last | syntax err (`VALUES`) | last | **first** |
| duplicate `PRIMARY KEY` | rejected | accepted | rejected | rejected | accepted |
| `INSERT 'abcdef'` into `VARCHAR(3)` | accepted in full | accepted in full | accepted in full | rejected | rejected |

**What is NOT a finding, stated plainly:** Databricks not enforcing
`PRIMARY KEY` is [documented behaviour](https://docs.databricks.com/aws/en/tables/constraints)
— PK, FK and UNIQUE are informational only, kept for query optimisation. An
earlier version of this README presented that as a discovery. It is not.

**What the probes did establish**, verified on a confirmed Delta table
(`DESCRIBE DETAIL` reports `delta`): a `CHECK` constraint declared **inline in
`CREATE TABLE`** is accepted and not enforced, while the same constraint added
via **`ALTER TABLE ADD CONSTRAINT`** is enforced and raises
`DELTA_VIOLATE_CONSTRAINT_WITH_VALUES`. The two DDL paths are now separate
probes, because the first version tested only the inline form and concluded
"Databricks does not enforce CHECK" — which the vendor documentation
contradicts, and which was wrong.

Note the direction of strictness reverses by probe: Databricks is stricter than
DuckDB on `1/0` and on `VARCHAR` overflow, looser on constraints. There is no
"strict engine", which is the main reason a matrix beats an opinion.

**A confirmed non-finding:** `duckdb+delta` matches `duckdb` on all 24 probes.
Reading through the Delta layer changes no SQL semantics. That is the control
arm, and it is what makes the Databricks column interpretable.

## What this is and is not

It is a **reproducible portability harness**: point it at engines, get a
divergence matrix, re-run it after an upgrade. Useful as a migration checklist
and a regression check.

It is **not** a research discovery. The queries are deliberately trivial —
that is the method, since simple probes isolate semantics — and much of what it
surfaces is documented somewhere in a vendor manual. Its value is that it puts
the differences in one automated, re-runnable place, and that it distinguishes
`error` from `NULL` from `no rows` rather than flattening them.

## Two bugs this harness had, and what they cost

Recorded because the failure mode is the subject.

1. **The Postgres adapter never committed.** psycopg opens a transaction by
   default; without `autocommit`, every `CREATE TABLE` in a probe's setup was
   rolled back on connection close. Postgres then reported "relation does not
   exist" for a table it had just created.
2. **The renderer manufactured divergence.** `REJECTED (0)` and `REJECTED`
   described identical semantics but compared as different strings.

Together they reported **7 of 7 stateful probes diverging.** The real number is
1. A measurement instrument that fabricates its own findings is the thing this
project exists to catch, and it did it first to itself.

## Design rules

- **`error`, `NULL`, and `no rows` are three outcomes, never flattened.**
  "`1/0` raised" and "`1/0` returned NULL" are different semantics. An adapter
  that collapses them reports agreement that is not there.
- **Rendering is deliberately literal.** `2.0` and `2.0000000000000000` show as
  different, because a consumer will hit that difference.
- **An engine that errors is often correct.** Strictness is a design position.
  The study records which position each engine takes, not who "passed".
- **`expected_by_standard` is a reference, not a verdict.** Several probes are
  explicitly implementation-defined, and knowing *which* are undefined is half
  the value.

## Engines

| engine | status |
|---|---|
| DuckDB | live (in-process, CI) |
| DuckDB + Delta extension | live (control arm) |
| Apache DataFusion | live (in-process Rust engine via Python bindings, CI) |
| SQLite | live (stdlib in-memory baseline, CI) |
| PostgreSQL | live (needs `SEMANTICS_PG_DSN`) |
| Databricks SQL | adapter written; needs `DATABRICKS_SERVER_HOSTNAME`, `DATABRICKS_HTTP_PATH`, `DATABRICKS_TOKEN` |
| Malloy (semantic layer) | designed, not built — see below |

### Malloy is the most interesting engine here

Malloy is a **semantic layer**: it compiles to SQL and executes on an
underlying engine (DuckDB, via the Publisher's REST API in the sqlbenchdag
setup). That makes it the one engine that can answer a different question:

> Do semantic layers **normalise** engine semantics, or merely **inherit**
> them?

If Malloy-over-DuckDB returns `inf` for `1/0` while Malloy-over-Postgres
raises, then a semantic layer delivers *syntactic* portability without
*semantic* portability — the same model produces different numbers depending
on what it compiles to. That is a substantive claim about the entire category,
and it is testable with the probes already written.

**What it requires:** each probe re-authored in Malloy's expression language,
plus a deployed Publisher package. Not a config change. Deliberately not faked.

## Probes

- `probes/sql_semantics.yaml` — 16 scalar probes: three-valued logic,
  aggregates over emptiness, arithmetic, coercion, strings, grouping.
- `probes/table_semantics.yaml` — 8 stateful probes: inline vs. `ALTER TABLE`
  constraint enforcement, type overflow, identifier casing. Where
  schema-as-contract meets reality.

## Verification & Security Posture

- **Test suite (`tests/test_semantics.py`):** Verifies outcome rendering (`error`
  vs. `NULL` vs. `<no rows>`), guards against both documented harness bugs
  (Postgres `autocommit=True` and stateful observation rendering), and runs the
  full 24-probe matrix across DuckDB, DataFusion, and SQLite.
- **Level-4 Security Gate (`ai-sec-gate`):** Every PR and push runs 40-char
  SHA-pinned GitHub Actions CI with `ruff` Bandit SAST (`S`), `gitleaks`,
  `pip-audit` dependency auditing, and isolated red-team hook probes (`--prove`),
  publishing the live posture badge to the `badges` branch.

The stateful set is aimed at lakehouse engines specifically: most accept
`PRIMARY KEY` and `CHECK` syntax while enforcing nothing, treating constraints
as optimiser hints. A dimensional model that assumes uniqueness because the DDL
declares it is relying on a guarantee that was never made.

## License

Licensed under the [Apache License 2.0](LICENSE).

---

<sub>Workspace bootstrapped and hardened with <a href="https://github.com/rctruta/ai-agent-utils"><code>ai-agent-utils</code></a> (<a href="https://pypi.org/project/ai-agent-utils/">PyPI</a>).</sub>
