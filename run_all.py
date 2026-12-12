"""Run both probe suites and print the divergence matrices."""
import sys

from semantics.cli import main, table

__all__ = ["main", "table"]

if __name__ == "__main__":
    sys.exit(main())
