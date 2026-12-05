"""Fail-safe check to run against the target Railway PostgreSQL database before import."""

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
from django.contrib.auth import get_user_model  # noqa: E402
from django.db import connection  # noqa: E402
from django.db.migrations.executor import MigrationExecutor  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--expected-manifest",
        type=Path,
        help="Optional migration manifest to compare applied migrations against.",
    )
    parser.add_argument(
        "--allow-sqlite",
        action="store_true",
        help="Allow a local SQLite target for a rehearsal only.",
    )
    args = parser.parse_args()

    if connection.vendor != "postgresql" and not args.allow_sqlite:
        raise SystemExit(
            f"Target must be PostgreSQL, but Django is using {connection.vendor}."
        )

    executor = MigrationExecutor(connection)
    pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if pending:
        names = [f"{migration.app_label}.{migration.name}" for migration, backwards in pending]
        raise SystemExit(
            "Target schema is not fully migrated. Run `python manage.py migrate` first. "
            f"Pending: {', '.join(names)}"
        )

    applied = {(app, name) for app, name in executor.loader.applied_migrations}
    if args.expected_manifest:
        manifest = json.loads(args.expected_manifest.read_text(encoding="utf-8"))
        source_applied = {
            (item["app"], item["name"])
            for item in manifest.get("applied_migrations", [])
        }
        missing = sorted(source_applied - applied)
        if missing:
            raise SystemExit(
                "Target is missing migrations that existed in the source database: "
                + ", ".join(f"{app}.{name}" for app, name in missing)
            )

    count_models = []
    for model in apps.get_app_config("core").get_models():
        count_models.append(model)
    count_models.append(get_user_model())

    for model in count_models:
        for field in model._meta.many_to_many:
            count_models.append(field.remote_field.through)

    seen = set()
    counts = {}
    nonempty = {}
    for model in count_models:
        key = model._meta.db_table
        if key in seen:
            continue
        seen.add(key)
        count = model._default_manager.using(connection.alias).count()
        counts[key] = count
        if count:
            nonempty[key] = count

    if nonempty:
        raise SystemExit(
            "Target already contains data. Import stopped to prevent overwriting or "
            f"duplicating records: {json.dumps(nonempty, sort_keys=True)}"
        )

    print(json.dumps({
        "status": "PASS",
        "database_vendor": connection.vendor,
        "migrations_applied": len(applied),
        "checked_tables": counts,
        "nonempty_tables": nonempty,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
