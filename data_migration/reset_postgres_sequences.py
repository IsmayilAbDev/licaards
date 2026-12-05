"""Reset PostgreSQL identity/serial sequences after a PK-preserving loaddata import.

Run this only after `loaddata` has completed successfully. It does not change
any row data; it only advances each sequence past the imported maximum id.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.apps import apps  # noqa: E402
from django.db import connection  # noqa: E402
from django.db.models import AutoField, BigAutoField, SmallAutoField  # noqa: E402

AUTO_FIELDS = (AutoField, BigAutoField, SmallAutoField)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if connection.vendor != "postgresql":
        raise SystemExit(
            f"Sequence reset is only valid for PostgreSQL, not {connection.vendor}."
        )

    existing_tables = set(connection.introspection.table_names())
    results = []
    with connection.cursor() as cursor:
        for model in apps.get_models():
            auto_fields = [
                field for field in model._meta.concrete_fields
                if isinstance(field, AUTO_FIELDS) and field.primary_key
            ]
            if not auto_fields or model._meta.db_table not in existing_tables:
                continue
            field = auto_fields[0]
            table = model._meta.db_table
            quoted_table = connection.ops.quote_name(table)
            quoted_column = connection.ops.quote_name(field.column)

            cursor.execute(
                "SELECT pg_get_serial_sequence(%s, %s)",
                [table, field.column],
            )
            sequence = cursor.fetchone()[0]
            if not sequence:
                results.append({
                    "table": table,
                    "column": field.column,
                    "sequence": None,
                    "skipped": True,
                })
                continue

            cursor.execute(
                f"SELECT COALESCE(MAX({quoted_column}), 0) FROM {quoted_table}"
            )
            max_id = cursor.fetchone()[0]
            next_id = int(max_id) + 1

            if not args.dry_run:
                cursor.execute(
                    "SELECT setval(%s, %s, false)",
                    [sequence, next_id],
                )

            results.append({
                "table": table,
                "column": field.column,
                "max_id": int(max_id),
                "next_id": next_id,
                "sequence": sequence,
                "updated": not args.dry_run,
            })

    print(json.dumps({
        "status": "DRY_RUN" if args.dry_run else "PASS",
        "database_vendor": connection.vendor,
        "sequences": results,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
