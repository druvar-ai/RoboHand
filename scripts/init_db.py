"""Initialize and verify the HandWrite Studio SQLite database and default machine profile."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.container import ServiceContainer


def main() -> int:
    container = ServiceContainer()
    print(f"Database initialized at: {container.config.db_path}")
    print(f"Schema version: v{container.schema_version}")
    machines = container.repo.list_machine_profiles()
    print(f"Machine profiles registered: {len(machines)}")
    for m in machines:
        print(f"  - [{m.id}] {m.name} (calibrated={m.is_calibrated})")
    container.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
