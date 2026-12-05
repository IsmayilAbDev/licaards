"""Create a consistent, read-only backup of the local SQLite database.

The original database is opened with SQLite's read-only URI mode. The backup is
created with SQLite's online backup API, so the source file is never modified.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "db.sqlite3"
DEFAULT_OUTPUT = ROOT / "backups" / f"db-{datetime.now().strftime('%Y%m%d-%H%M%S')}.sqlite3"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    source = args.source.resolve()
    output = args.output.resolve()

    if not source.exists():
        raise SystemExit(f"Source database not found: {source}")
    if source == output:
        raise SystemExit("Source and output must be different files.")

    output.parent.mkdir(parents=True, exist_ok=True)

    source_uri = f"file:{source.as_posix()}?mode=ro"
    source_conn = sqlite3.connect(source_uri, uri=True)
    destination_conn = sqlite3.connect(output)
    try:
        source_conn.backup(destination_conn)
        destination_conn.commit()
        integrity = destination_conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        destination_conn.close()
        source_conn.close()

    if integrity != "ok":
        raise SystemExit(f"Backup integrity check failed: {integrity}")

    summary = {
        "source": str(source),
        "backup": str(output),
        "source_bytes": source.stat().st_size,
        "backup_bytes": output.stat().st_size,
        "backup_sha256": sha256_file(output),
        "integrity_check": integrity,
        "created_utc": datetime.now(timezone.utc).isoformat(),
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
