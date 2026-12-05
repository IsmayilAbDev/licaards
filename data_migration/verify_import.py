"""Verify a SQLite -> PostgreSQL migration without changing either database."""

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
from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402
from django.db.models import AutoField, BigAutoField, SmallAutoField  # noqa: E402

from core.models import Card  # noqa: E402

AUTO_FIELDS = (AutoField, BigAutoField, SmallAutoField)
EXCLUDED_TABLES = {"django_session"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def qname(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def table_names() -> set[str]:
    return set(connection.introspection.table_names())


def count_table(table: str) -> int:
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(*) FROM {qname(table)}")
        return cursor.fetchone()[0]


def first_value(sql: str):
    with connection.cursor() as cursor:
        cursor.execute(sql)
        row = cursor.fetchone()
        return row[0] if row else None


def failing_rows(sql: str) -> list[dict[str, object]]:
    with connection.cursor() as cursor:
        cursor.execute(sql)
        columns = [column[0] for column in cursor.description]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--media-manifest", type=Path)
    parser.add_argument("--media-root", type=Path, default=Path(settings.MEDIA_ROOT))
    parser.add_argument("--skip-media-hashes", action="store_true")
    parser.add_argument("--allow-sqlite", action="store_true")
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args()

    if connection.vendor != "postgresql" and not args.allow_sqlite:
        raise SystemExit(
            f"Verification must target PostgreSQL, but Django is using {connection.vendor}."
        )

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    failures: list[str] = []
    actual_tables = table_names()
    expected_counts = manifest.get("table_counts", {})

    table_comparison = {}
    for table, expected in sorted(expected_counts.items()):
        if table in EXCLUDED_TABLES:
            table_comparison[table] = {
                "expected": expected,
                "actual": count_table(table) if table in actual_tables else None,
                "status": "excluded",
            }
            continue
        if table not in actual_tables:
            table_comparison[table] = {
                "expected": expected,
                "actual": None,
                "status": "MISSING TABLE",
            }
            failures.append(f"Missing target table: {table}")
            continue
        actual = count_table(table)
        status = "PASS" if actual == expected else "MISMATCH"
        table_comparison[table] = {
            "expected": expected,
            "actual": actual,
            "status": status,
        }
        if status != "PASS":
            failures.append(f"Table count mismatch: {table} expected={expected} actual={actual}")

    extra_tables = sorted(actual_tables - set(expected_counts))
    if extra_tables:
        table_comparison["_extra_tables"] = extra_tables

    derived = {
        "starred_cards": Card.objects.filter(is_starred=True).count(),
        "cards_with_images": Card.objects.exclude(image="").exclude(image__isnull=True).count(),
        "cards_with_custom_options": 0,
        "custom_option_values": 0,
        "image_side_counts": {},
    }
    for options, image_side in Card.objects.values_list("custom_options", "image_side"):
        if isinstance(options, list) and options:
            derived["cards_with_custom_options"] += 1
            derived["custom_option_values"] += len(options)
        key = image_side or ""
        derived["image_side_counts"][key] = derived["image_side_counts"].get(key, 0) + 1
    derived["image_side_counts"] = dict(sorted(derived["image_side_counts"].items()))

    expected_derived = manifest.get("derived_counts", {})
    for key, expected in expected_derived.items():
        actual = derived.get(key)
        if actual != expected:
            failures.append(f"Derived count mismatch: {key} expected={expected!r} actual={actual!r}")

    duplicate_checks = {
        "duplicate_usernames": (
            "SELECT username, COUNT(*) AS n FROM auth_user "
            "GROUP BY username HAVING COUNT(*) > 1"
        ),
        "duplicate_tag_names": (
            "SELECT name, COUNT(*) AS n FROM core_tag "
            "GROUP BY name HAVING COUNT(*) > 1"
        ),
        "duplicate_user_profiles": (
            "SELECT user_id, COUNT(*) AS n FROM core_userprofile "
            "GROUP BY user_id HAVING COUNT(*) > 1"
        ),
        "duplicate_progress": (
            "SELECT user_id, card_id, COUNT(*) AS n FROM core_cardprogress "
            "GROUP BY user_id, card_id HAVING COUNT(*) > 1"
        ),
        "duplicate_set_tags": (
            "SELECT set_id, tag_id, COUNT(*) AS n FROM core_set_tags "
            "GROUP BY set_id, tag_id HAVING COUNT(*) > 1"
        ),
        "duplicate_folder_sets": (
            "SELECT folder_id, set_id, COUNT(*) AS n FROM core_folder_sets "
            "GROUP BY folder_id, set_id HAVING COUNT(*) > 1"
        ),
    }
    duplicates = {}
    for label, sql in duplicate_checks.items():
        rows = failing_rows(sql)
        duplicates[label] = rows
        if rows:
            failures.append(f"Duplicate rows found: {label}")

    orphan_checks = {
        "orphan_sets": (
            "SELECT COUNT(*) FROM core_set s LEFT JOIN auth_user u ON u.id=s.user_id "
            "WHERE u.id IS NULL"
        ),
        "orphan_cards": (
            "SELECT COUNT(*) FROM core_card c LEFT JOIN core_set s ON s.id=c.set_id "
            "WHERE s.id IS NULL"
        ),
        "orphan_progress": (
            "SELECT COUNT(*) FROM core_cardprogress p "
            "LEFT JOIN auth_user u ON u.id=p.user_id "
            "LEFT JOIN core_card c ON c.id=p.card_id "
            "WHERE u.id IS NULL OR c.id IS NULL"
        ),
        "orphan_events": (
            "SELECT COUNT(*) FROM core_studyevent e "
            "LEFT JOIN auth_user u ON u.id=e.user_id "
            "LEFT JOIN core_set s ON s.id=e.set_id "
            "LEFT JOIN core_card c ON c.id=e.card_id "
            "WHERE u.id IS NULL OR s.id IS NULL OR c.id IS NULL"
        ),
        "orphan_folders": (
            "SELECT COUNT(*) FROM core_folder f LEFT JOIN auth_user u ON u.id=f.user_id "
            "WHERE u.id IS NULL"
        ),
        "orphan_set_tags": (
            "SELECT COUNT(*) FROM core_set_tags st "
            "LEFT JOIN core_set s ON s.id=st.set_id "
            "LEFT JOIN core_tag t ON t.id=st.tag_id "
            "WHERE s.id IS NULL OR t.id IS NULL"
        ),
        "orphan_folder_sets": (
            "SELECT COUNT(*) FROM core_folder_sets fs "
            "LEFT JOIN core_folder f ON f.id=fs.folder_id "
            "LEFT JOIN core_set s ON s.id=fs.set_id "
            "WHERE f.id IS NULL OR s.id IS NULL"
        ),
    }
    orphans = {}
    for label, sql in orphan_checks.items():
        value = first_value(sql)
        orphans[label] = value
        if value:
            failures.append(f"Foreign-key orphan found: {label}={value}")

    sequences = []
    if connection.vendor == "postgresql":
        sequence_tables = set(connection.introspection.table_names())
        with connection.cursor() as cursor:
            for model in apps.get_models():
                auto_fields = [
                    field for field in model._meta.concrete_fields
                    if isinstance(field, AUTO_FIELDS) and field.primary_key
                ]
                if not auto_fields or model._meta.db_table not in sequence_tables:
                    continue
                field = auto_fields[0]
                table = model._meta.db_table
                cursor.execute(
                    "SELECT pg_get_serial_sequence(%s, %s)",
                    [table, field.column],
                )
                sequence = cursor.fetchone()[0]
                if not sequence:
                    sequences.append({
                        "table": table,
                        "sequence": None,
                        "status": "SKIPPED",
                    })
                    continue
                cursor.execute(
                    f"SELECT COALESCE(MAX({qname(field.column)}), 0) FROM {qname(table)}"
                )
                max_id = int(cursor.fetchone()[0])
                cursor.execute(f"SELECT last_value, is_called FROM {sequence}")
                last_value, is_called = cursor.fetchone()
                next_value = int(last_value) + (1 if is_called else 0)
                ok = next_value > max_id
                sequences.append({
                    "table": table,
                    "max_id": max_id,
                    "sequence_last_value": int(last_value),
                    "sequence_is_called": bool(is_called),
                    "next_value": next_value,
                    "status": "PASS" if ok else "FAIL",
                })
                if not ok:
                    failures.append(
                        f"Sequence behind table: {table} max_id={max_id} next={next_value}"
                    )
    else:
        sequences.append({"status": "SKIPPED", "reason": "not PostgreSQL"})

    media_report = {"status": "SKIPPED"}
    if args.media_manifest:
        media_manifest = json.loads(args.media_manifest.read_text(encoding="utf-8"))
        media_root = args.media_root.resolve()
        files = media_manifest.get("files", {})
        missing = []
        changed = []
        for relative, expected in files.items():
            path = media_root / relative
            if not path.exists():
                missing.append(relative)
                continue
            if path.stat().st_size != expected.get("size"):
                changed.append({"path": relative, "reason": "size"})
                continue
            if not args.skip_media_hashes and sha256_file(path) != expected.get("sha256"):
                changed.append({"path": relative, "reason": "sha256"})
        media_report = {
            "status": "PASS" if not missing and not changed else "FAIL",
            "media_root": str(media_root),
            "expected_files": len(files),
            "missing_files": missing,
            "changed_files": changed,
            "missing_referenced_files": media_manifest.get("missing_referenced_files", []),
        }
        if missing or changed:
            failures.append("Media verification failed.")
        if media_manifest.get("missing_referenced_files"):
            failures.append("Media manifest already had missing referenced files.")

    report = {
        "status": "PASS" if not failures else "FAIL",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "database_vendor": connection.vendor,
        "table_comparison": table_comparison,
        "derived_counts": derived,
        "duplicates": duplicates,
        "foreign_key_orphans": orphans,
        "sequences": sequences,
        "media": media_report,
        "failures": failures,
    }

    if args.json_out:
        args.json_out.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
