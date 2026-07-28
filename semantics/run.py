"""Run every probe on every available engine and report divergences."""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

from semantics.engines import Engine, Result, all_engines

PROBES = Path(__file__).resolve().parent.parent / "probes" / "sql_semantics.yaml"


def run_probes(engines: list[Engine] | None = None, path: Path = PROBES) -> dict:
    engines = engines if engines is not None else all_engines()
    live = [e for e in engines if e.available()]
    probes = yaml.safe_load(path.read_text())["probes"]

    results: dict[str, dict[str, Result]] = {}
    for p in probes:
        row = {}
        for e in engines:
            row[e.name] = e.run(p["sql"]) if e in live else Result("skipped")
        results[p["id"]] = row
    return {"probes": probes, "results": results,
            "live": [e.name for e in live],
            "all": [e.name for e in engines]}


def divergent(row: dict[str, Result]) -> bool:
    """True when the engines that ANSWERED did not agree.

    Skipped engines are excluded -- an absent engine is not a disagreement.
    An error and a value ARE a disagreement: '1/0 raises' and '1/0 is NULL'
    are different semantics, and flattening them would hide the finding.
    """
    seen = {r.render() for r in row.values() if r.status != "skipped"}
    return len(seen) > 1


def main() -> int:
    out = run_probes()
    probes, results = out["probes"], out["results"]
    live, allnames = out["live"], out["all"]

    print(f"engines live: {', '.join(live)}")
    missing = [n for n in allnames if n not in live]
    if missing:
        print(f"not configured: {', '.join(missing)}")
    print(f"probes: {len(probes)}\n")

    width = max(len(p["id"]) for p in probes) + 2
    colw = 26
    print("probe".ljust(width) + "".join(n.ljust(colw) for n in live))
    print("-" * (width + colw * len(live)))

    diverged = []
    for p in probes:
        row = results[p["id"]]
        mark = "*" if divergent(row) else " "
        if divergent(row):
            diverged.append(p)
        line = (mark + p["id"]).ljust(width)
        line += "".join(row[n].render()[:colw - 2].ljust(colw) for n in live)
        print(line)

    print(f"\n{len(diverged)} of {len(probes)} probes diverged between engines"
          f" (marked *)")
    if len(live) < 2:
        print("NOTE: fewer than 2 engines live — divergence cannot be observed.")
    for p in diverged:
        print(f"\n  {p['id']} [{p['group']}]")
        print(f"    standard: {p['expected_by_standard']}")
        for n in live:
            print(f"    {n:>14}: {results[p['id']][n].render()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())


# --- stateful probes ---------------------------------------------------

TABLE_PROBES = Path(__file__).resolve().parent.parent / "probes" / "table_semantics.yaml"


def run_stateful(engines, path: Path = TABLE_PROBES) -> dict:
    """Run DDL/DML probes.

    Each probe reports the ACTION's outcome and the resulting state, kept
    separate on purpose: 'the insert raised' and 'the insert succeeded but
    wrote nothing' are different semantics and must not render alike.

    Setup failures are surfaced rather than swallowed. If CREATE TABLE with a
    CHECK constraint is rejected outright, that IS the finding for that engine,
    and silently proceeding would report a misleading action result.
    """
    probes = yaml.safe_load(path.read_text())["probes"]
    results: dict[str, dict[str, dict]] = {}

    for p in probes:
        row = {}
        for e in engines:
            if not e.available():
                row[e.name] = {"setup": Result("skipped"),
                               "action": Result("skipped"),
                               "observe": Result("skipped")}
                continue

            setup_err = None
            for stmt in p.get("setup", []):
                r = e.run(stmt)
                if r.status == "error":
                    setup_err = r
                    break

            if setup_err is not None:
                row[e.name] = {"setup": setup_err,
                               "action": Result("skipped"),
                               "observe": Result("skipped")}
            else:
                action = e.run(p["action"])
                observe = e.run(p["observe"]) if p.get("observe") else Result("skipped")
                row[e.name] = {"setup": Result("ok"), "action": action,
                               "observe": observe}

            for stmt in p.get("teardown", []):
                e.run(stmt)

        results[p["id"]] = row
    return {"probes": probes, "results": results}


def summarise_stateful(row: dict) -> dict[str, str]:
    """One comparable string per engine: what the action did, and what remains.

    The comparison key is the ACTION outcome plus the observed state. An
    earlier version appended the observed count only when observation
    succeeded, so an engine that rejected-and-could-not-observe rendered
    "REJECTED" while one that rejected-and-saw-zero-rows rendered
    "REJECTED (0)". Identical semantics, different strings, counted as a
    divergence. Every stateful probe reported a false difference.

    Observation failure is now marked distinctly (?) rather than silently
    changing the shape of the string it is compared on.
    """
    out = {}
    for name, phases in row.items():
        if phases["setup"].status == "skipped":
            out[name] = "—"
            continue
        if phases["setup"].status == "error":
            out[name] = f"SETUP FAILED: {(phases['setup'].error or '')[:40]}"
            continue
        verdict = "REJECTED" if phases["action"].status == "error" else "ACCEPTED"
        state = (phases["observe"].render()
                 if phases["observe"].status == "ok" else "?")
        out[name] = f"{verdict} -> {state}"
    return out
