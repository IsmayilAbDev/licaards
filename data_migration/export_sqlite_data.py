"""Export the application's SQLite data to a portable Django JSON fixture.

Safety rules:
- Reads the configured SQLite database only.
- Refuses to export if it would silently lose auth groups/permissions or admin logs.
- Preserves primary keys and foreign-key ids.
- Excludes framework tables that the target PostgreSQL schema recreates:
  django_migrations, django_content_type, auth.permission, sessions and admin logs.
- Writes a manifest with source table counts for later verification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.apps import apps  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db import connection  # noqa: E402
from django.db.migrations.executor import MigrationExecutor  # noqa: E402

from core.models import Card  # noqa: E402

DEFAULT_OUTPUT = ROOT / "backups" / "li_core_data.json"
DEFAULT_MANIFEST = ROOT / "backups" / "migration_manifest.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def table_names() -> list[str]:
    return [
        name
        for name in connection.introspection.table_names()
        if not name.startswith("sqlite_")
    ]


def table_count(table: str) -> int:
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(*) FROM {quote_identifier(table)}")
        return cursor.fetchone()[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()

    if connection.vendor != "sqlite":
        raise SystemExit(
            f"This export must target SQLite, but Django is using {connection.vendor}."
        )

    output = args.output.resolve()
    manifest_path = args.manifest.resolve()
    for path in (output, manifest_path):
        if path.exists() and not args.overwrite:
            raise SystemExit(f"Refusing to overwrite {path}. Pass --overwrite explicitly.")
        path.parent.mkdir(parents=True, exist_ok=True)

    tables = table_names()
    counts = {table: table_count(table) for table in tables}

    blocking = {
        "auth_group": "auth groups",
        "auth_group_permissions": "group permissions",
        "auth_user_groups": "user group memberships",
        "auth_user_user_permissions": "user permissions",
        "django_admin_log": "admin log entries",
    }
    blocking_found = {
        table: counts.get(table, 0)
        for table in blocking
        if counts.get(table, 0)
    }
    if blocking_found:
        details = ", ".join(f"{key}={value}" for key, value in blocking_found.items())
        raise SystemExit(
            "Export stopped to avoid silent data loss. The source contains "
            f"auth/admin records that this fixture intentionally excludes: {details}. "
            "Review auth groups/permissions/admin logs before exporting."
        )

    executor = MigrationExecutor(connection)
    pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if pending:
        raise SystemExit(
            "Source database has unapplied migrations. Apply them locally before exporting."
        )
    applied_migrations = sorted(
        (app, name) for app, name in executor.loader.applied_migrations
    )

    model_labels = ["auth.user", "core"]
    # Passing an explicit UTF-8 stream is required on Windows; dumpdata's
    # --output file path otherwise uses the system code page (cp1252).
    with output.open("w", encoding="utf-8") as handle:
        call_command(
            "dumpdata",
            *model_labels,
            format="json",
            indent=2,
            stdout=handle,
        )

    with output.open("r", encoding="utf-8") as handle:
        objects = json.load(handle)

    allowed_models = {
        "auth.user",
        *{
            model._meta.label_lower
            for model in apps.get_app_config("core").get_models()
        },
    }
    exported_models: dict[str, int] = {}
    password_count = 0
    for obj in objects:
        label = obj.get("model", "")
        if label not in allowed_models:
            raise SystemExit(f"Unexpected model in export: {label!r}")
        if obj.get("pk") is None:
            raise SystemExit(f"Object without primary key in export: {label!r}")
        exported_models[label] = exported_models.get(label, 0) + 1
        if label == "auth.user":
            password = (obj.get("fields") or {}).get("password")
            if not password:
                raise SystemExit("A user without a password hash was found in the export.")
            password_count += 1

    expected_user_count = counts.get("auth_user", 0)
    if password_count != expected_user_count:
        raise SystemExit(
            f"User count mismatch in export: users={expected_user_count}, "
            f"password hashes={password_count}."
        )

    custom_option_values = 0
    cards_with_custom_options = 0
    image_side_counts: dict[str, int] = {}
    for options, image_side in Card.objects.values_list("custom_options", "image_side"):
        if isinstance(options, list) and options:
            custom_option_values += len(options)
            cards_with_custom_options += 1
        image_side_counts[image_side or ""] = image_side_counts.get(image_side or "", 0) + 1

    manifest = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "source_db": str(connection.settings_dict.get("NAME", "")),
        "source_db_sha256": sha256_file(Path(connection.settings_dict["NAME"])),
        "export_file": str(output),
        "export_sha256": sha256_file(output),
        "export_size_bytes": output.stat().st_size,
        "exported_models": dict(sorted(exported_models.items())),
        "table_counts": dict(sorted(counts.items())),
        "derived_counts": {
            "starred_cards": Card.objects.filter(is_starred=True).count(),
            "cards_with_images": Card.objects.exclude(image="").exclude(image__isnull=True).count(),
            "cards_with_custom_options": cards_with_custom_options,
            "custom_option_values": custom_option_values,
            "image_side_counts": dict(sorted(image_side_counts.items())),
        },
        "applied_migrations": [
            {"app": app, "name": name} for app, name in applied_migrations
        ],
        "excluded_tables": [
            "django_migrations",
            "django_content_type",
            "auth_permission",
            "auth_group",
            "auth_group_permissions",
            "auth_user_groups",
            "auth_user_user_permissions",
            "django_admin_log",
            "django_session",
        ],
        "notes": [
            "Primary keys are preserved.",
            "auth.User password hashes are preserved.",
            "Sessions are intentionally excluded; users will sign in again.",
            "auth permissions/content types are recreated by Django migrations on PostgreSQL.",
        ],
    }
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print(json.dumps({
        "export_file": str(output),
        "manifest_file": str(manifest_path),
        "sha256": manifest["export_sha256"],
        "users": expected_user_count,
        "exported_models": manifest["exported_models"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
