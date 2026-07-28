# lakehouse-semantics

Identical SQL, executed on every engine, results compared. **Not a performance
benchmark — a correctness one.**

```bash
uv venv && uv pip install -r requirements.txt
export SEMANTICS_PG_DSN=postgresql://user:pw@localhost:5432/db   # optional
python run_all.py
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

## What it found (DuckDB, DuckDB+Delta, PostgreSQL)

**5 divergences across 23 probes.** The two that matter most:

| probe | DuckDB | PostgreSQL |
|---|---|---|
| `SELECT 1/0` | `inf` | **raises** |
| `SELECT 7/2` | `3.5` | **`3`** |
| `SELECT '1' + 1` | **raises** | `2` |
| `INSERT 'abcdef'` into `VARCHAR(3)` | **accepted, stored in full** | rejected |

`1/0 → inf` is the sharpest: a loud failure becomes a quiet wrong number that
propagates through aggregates and lands in a dashboard looking plausible.
`7/2` is integer-vs-float division — a per-unit metric silently off by a
rounding on migration.

Note the direction reverses: DuckDB is stricter on string coercion, Postgres is
stricter on division and length. Neither is "the strict engine".

**A confirmed non-finding:** `duckdb+delta` matches `duckdb` on all 23 probes.
Reading through the Delta layer changes no SQL semantics — Delta is a storage
concern, not an evaluation one. Expected, now verified, and it is the control
arm that makes the Databricks column interpretable.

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
| DuckDB | live |
| DuckDB + Delta extension | live (control arm) |
| PostgreSQL | live |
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
- `probes/table_semantics.yaml` — 7 stateful probes: constraint enforcement,
  type overflow, identifier casing. Where schema-as-contract meets reality.

The stateful set is aimed at lakehouse engines specifically: most accept
`PRIMARY KEY` and `CHECK` syntax while enforcing nothing, treating constraints
as optimiser hints. A dimensional model that assumes uniqueness because the DDL
declares it is relying on a guarantee that was never made.
