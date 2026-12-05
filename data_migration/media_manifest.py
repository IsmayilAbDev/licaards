"""Create a checksummed manifest of uploaded media and all model references."""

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
from django.db import connection  # noqa: E402
from django.db.models import FileField  # noqa: E402

DEFAULT_MEDIA_ROOT = ROOT / "media"
DEFAULT_OUTPUT = ROOT / "backups" / "media_manifest.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--media-root", type=Path, default=DEFAULT_MEDIA_ROOT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()

    media_root = args.media_root.resolve()
    output = args.output.resolve()
    if not media_root.exists():
        raise SystemExit(f"Media root not found: {media_root}")
    if output.exists() and not args.overwrite:
        raise SystemExit(f"Refusing to overwrite {output}. Pass --overwrite explicitly.")
    output.parent.mkdir(parents=True, exist_ok=True)

    references: dict[str, list[dict[str, object]]] = {}
    for model in apps.get_models():
        if not model._meta.managed:
            continue
        file_fields = [
            field
            for field in model._meta.concrete_fields
            if isinstance(field, FileField)
        ]
        if not file_fields:
            continue
        try:
            rows = model._default_manager.using(connection.alias).values_list(
                *[field.attname for field in file_fields], "pk"
            )
        except Exception as exc:  # pragma: no cover - diagnostic fallback
            print(f"WARNING: could not inspect {model._meta.label}: {exc}")
            continue
        for row in rows:
            *values, pk = row
            for field, value in zip(file_fields, values):
                if not value:
                    continue
                references.setdefault(str(value), []).append({
                    "model": model._meta.label,
                    "pk": pk,
                    "field": field.name,
                })

    all_files = sorted(
        path.relative_to(media_root).as_posix()
        for path in media_root.rglob("*")
        if path.is_file()
    )
    expected_files = {}
    for relative in all_files:
        path = media_root / relative
        expected_files[relative] = {
            "size": path.stat().st_size,
            "sha256": sha256_file(path),
        }

    missing_referenced = sorted(set(references) - set(all_files))
    unreferenced = sorted(set(all_files) - set(references))

    manifest = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "media_root": str(media_root),
        "file_count": len(all_files),
        "referenced_path_count": len(references),
        "missing_referenced_files": missing_referenced,
        "unreferenced_files": unreferenced,
        "references": dict(sorted(references.items())),
        "files": expected_files,
    }
    output.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print(json.dumps({
        "media_manifest": str(output),
        "media_root": str(media_root),
        "file_count": len(all_files),
        "referenced_path_count": len(references),
        "missing_referenced_files": missing_referenced,
        "unreferenced_files": unreferenced,
    }, indent=2))
    return 1 if missing_referenced else 0


if __name__ == "__main__":
    raise SystemExit(main())
