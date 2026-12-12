"""CLI entry point: run both probe suites and print the divergence matrices."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from semantics.engines import all_engines
from semantics.run import run_probes, run_stateful, summarise_stateful


def _load_dotenv() -> None:
    # Load .env before engines read os.environ. Without this the Databricks
    # adapter reports "not configured" even with a correct .env sitting next to it.
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass


def table(title, rows, live, width, colw=30):
    print(f"\n{'='*(width+colw*len(live))}\n{title}\n{'='*(width+colw*len(live))}")
    print("probe".ljust(width) + "".join(n.ljust(colw) for n in live))
    print("-" * (width + colw * len(live)))
    n_div = 0
    for pid, cells in rows:
        vals = {v for k, v in cells.items() if v != "—"}
        mark = "*" if len(vals) > 1 else " "
        n_div += len(vals) > 1
        print((mark + pid).ljust(width)
              + "".join(str(cells[n])[:colw-2].ljust(colw) for n in live))
    print(f"\n{n_div} of {len(rows)} diverged")
    return n_div


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    parser = argparse.ArgumentParser(description="Run SQL correctness probes across available engines.")
    parser.add_argument("--json", dest="json_out", type=Path, help="Optional path to write machine-readable matrix JSON.")
    args = parser.parse_args(argv)

    engines = all_engines()
    live = [e.name for e in engines if e.available()]
    if len(live) < 2:
        print(f"only {live} available — divergence needs 2+ engines", file=sys.stderr)

    scalar = run_probes(engines)
    rows = [(p["id"], {n: scalar["results"][p["id"]][n].render() for n in live})
            for p in scalar["probes"]]
    w = max(len(p["id"]) for p in scalar["probes"]) + 2
    d1 = table("SCALAR SEMANTICS — expression evaluation", rows, live, w)

    stateful = run_stateful(engines)
    rows2 = [(p["id"], {n: v for n, v in summarise_stateful(stateful["results"][p["id"]]).items()})
             for p in stateful["probes"]]
    w2 = max(len(p["id"]) for p in stateful["probes"]) + 2
    d2 = table("TABLE SEMANTICS — schema as contract", rows2, live, w2)

    if args.json_out:
        payload = {
            "engines": live,
            "scalar": {pid: cells for pid, cells in rows},
            "stateful": {pid: cells for pid, cells in rows2},
            "divergences": {"scalar": d1, "stateful": d2, "total": d1 + d2},
        }
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    print(f"\nengines: {', '.join(live)}")
    print(f"total divergences: {d1 + d2}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
