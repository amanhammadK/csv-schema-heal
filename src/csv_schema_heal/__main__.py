"""Allow invocation via ``python -m csv_schema_heal``."""

from csv_schema_heal.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
