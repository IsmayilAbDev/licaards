# LI SQLite -> Railway PostgreSQL Migration

This guide is intentionally conservative. The original `db.sqlite3` is never
modified. Do not run the production import until the pre-import check passes and
you have a PostgreSQL backup.

## Current database analysis

Source: `db.sqlite3` (SQLite), verified read-only.

| Table | Records |
|---|---:|
| `auth_user` | 3 |
| `core_set` | 7 |
| `core_card` | 276 |
| `core_cardprogress` | 20 |
| `core_studyevent` | 22 |
| `core_folder` | 5 |
| `core_folder_sets` | 5 |
| `core_tag` | 1 |
| `core_set_tags` | 2 |
| `core_userprofile` | 1 |
| `django_session` | 10 |
| `django_migrations` | 24 |

Derived data:

- Starred cards: **81**
- Cards with custom wrong options: **79**
- Custom option values: **232**
- Cards with images: **20**
- Card images referenced by the database: **20**
- Media files on disk: **22**
- Missing referenced media files: **0**
- Unreferenced media files: **2**

Relationships checked with zero orphans:

```text
User -> UserProfile
User -> Set -> Card
User -> Folder -> Set (M2M)
Set <-> Tag (M2M)
User + Card -> CardProgress
User + Set + Card -> StudyEvent
```

SQLite `integrity_check` and `foreign_key_check` both passed.

Note: 3 users exist but only 1 `UserProfile` exists. This is existing data and is
preserved exactly. The app uses `get_or_create()` when a profile is needed.

## What is exported and what is not

Exported with primary keys and foreign-key ids:

- `auth.User` — including password hashes
- `core.UserProfile`
- `core.Tag`
- `core.Set`
- `core.Set.tags`
- `core.Card`
- `core.Folder`
- `core.Folder.sets`
- `core.CardProgress`
- `core.StudyEvent`

Not exported:

- `django_migrations` — target schema is created by `manage.py migrate`
- `django_content_type` / `auth_permission` — recreated by Django migrations
- `auth_group`, group permissions, user permissions — currently **zero records**
- `django_admin_log` — currently **zero records**
- `django_session` — intentionally excluded; users sign in again

The export script **aborts** if it finds auth groups, user permissions, group
permissions, or admin logs, so those can never be silently dropped.

The `UserProfile` post-save signal ignores `raw=True` fixture loads. Without that
guard, `loaddata` would create profiles for imported users and then collide with
the original `core_userprofile` rows during import.

## 1. Local backup and export

Run this from the project root:

```powershell
.\data_migration\prepare_backup.ps1
```

It creates:

```text
backups\<timestamp>\
  db.sqlite3
  li_core_data.json
  migration_manifest.json
  media_manifest.json
  media.zip
  checksums.sha256.txt
```

The database backup uses SQLite's backup API with the source opened read-only.
The original `db.sqlite3` is not changed.

Manual equivalent:

```powershell
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$dir = "backups\$stamp"
New-Item -ItemType Directory -Force $dir | Out-Null

venv\Scripts\python.exe data_migration\backup_sqlite.py `
  --source db.sqlite3 --output "$dir\db.sqlite3"

venv\Scripts\python.exe data_migration\export_sqlite_data.py `
  --output "$dir\li_core_data.json" `
  --manifest "$dir\migration_manifest.json"

venv\Scripts\python.exe data_migration\media_manifest.py `
  --media-root media --output "$dir\media_manifest.json"

Compress-Archive -Path .\media\* -DestinationPath "$dir\media.zip"
```

Keep the entire backup directory somewhere safe. Do not commit it to Git; it
contains user data and password hashes.

## 2. Railway setup

1. Deploy this updated project first so the `data_migration/` scripts exist at
   `/app/data_migration/` inside the Railway container.
2. Add a PostgreSQL service to the Railway project.
3. Attach it to the Django service so `DATABASE_URL` is injected.
4. Set these variables on the Django service:

```text
SECRET_KEY=<long random value>
DJANGO_DEBUG=False
```

5. Add a persistent volume mounted at:

```text
/app/media
```

Or set `DJANGO_MEDIA_ROOT` to your chosen mount path.

Do **not** create a new superuser before importing. Existing users, including
the existing administrator account, are imported with their password hashes.

## 3. Create the target schema

Run the Django migrations on Railway before importing data:

```powershell
railway ssh -- python manage.py migrate
```

The schema must exist first. Do not run `loaddata` before this finishes.

Optionally take a PostgreSQL baseline backup now (before import) using Railway's
dashboard backup feature, or `pg_dump` with a `DATABASE_PUBLIC_URL` that you keep
outside the repository.

## 4. Upload JSON and manifests

Use `scp`. Replace `<service-domain>` with the Railway service domain, or use
the service instance ID if the service has no public domain.

```powershell
$stamp = "<your-backup-folder-name>"

scp ".\backups\$stamp\li_core_data.json" `
  <service-domain>@ssh.railway.com:/tmp/li_core_data.json

scp ".\backups\$stamp\migration_manifest.json" `
  <service-domain>@ssh.railway.com:/tmp/migration_manifest.json

scp ".\backups\$stamp\media_manifest.json" `
  <service-domain>@ssh.railway.com:/tmp/media_manifest.json
```

Do not put secrets into Git, issue trackers, chat, or screenshots.

## 5. Pre-import check

This must pass before any data is loaded. It verifies migrations, PostgreSQL, and
that all import target tables are empty.

```powershell
railway ssh -- python data_migration/pre_import_check.py `
  --expected-manifest /tmp/migration_manifest.json
```

If it reports any non-empty table, stop. Do not use `loaddata` until you know why
the target is not empty.

## 6. Import application data

Only after the pre-import check passes:

```powershell
railway ssh -- python manage.py loaddata /tmp/li_core_data.json
```

This preserves primary keys, foreign keys, timestamps, password hashes, JSON
custom options, and M2M rows.

## 7. Fix PostgreSQL sequences

`loaddata` inserts explicit primary keys but does not advance PostgreSQL
sequences. Run this immediately after import:

```powershell
railway ssh -- python data_migration/reset_postgres_sequences.py
```

Dry-run is available if desired:

```powershell
railway ssh -- python data_migration/reset_postgres_sequences.py --dry-run
```

## 8. Upload media files

The volume must be mounted at `/app/media` (or adjust `DJANGO_MEDIA_ROOT`).

Primary method using the Railway CLI volume file API:

```powershell
railway volume list
.\data_migration\upload_media_to_railway.ps1 -Volume <volume-name> -DryRun
.\data_migration\upload_media_to_railway.ps1 -Volume <volume-name>
```

The script uploads the contents of `media\` into the volume root, preserving:

```text
media\cards\2026\11\...  ->  /app/media/cards/2026/11/...
```

Alternative: use `scp` to the running service container. Prefer the volume CLI
when available because it targets the mounted volume directly.

## 9. Verify everything

Run the verification script against the Railway service:

```powershell
railway ssh -- python data_migration/verify_import.py `
  --manifest /tmp/migration_manifest.json `
  --media-manifest /tmp/media_manifest.json `
  --media-root /app/media `
  --json-out /tmp/li_verify_report.json
```

It checks:

- Record count for every source table
- User, set, card, progress, event, folder, tag, profile counts
- Starred card count
- Custom option cards and option-value count
- Image-side counts
- Duplicate usernames/profiles/progress/M2M rows
- Orphan foreign keys
- PostgreSQL sequence positions
- Every media file's existence, size, and SHA-256
- Missing referenced media

Print the report from the container:

```powershell
railway ssh -- cat /tmp/li_verify_report.json
```

Do not treat the migration as complete until it prints `"status": "PASS"`.

## 10. Final smoke tests

1. Open `https://licaards.com`.
2. Log in with an existing account and its original password.
3. Open a deck with a card image and verify the image loads.
4. Check starred cards, custom wrong options, progress/mastery, folders, and tags.
5. Create one test card and verify it persists after a redeploy.
6. Run a Railway redeploy and confirm media still exists on the volume.

## Backups and rollback

### Local SQLite backup

The original database is untouched. The generated backup is:

```text
backups\<timestamp>\db.sqlite3
```

To restore locally only if necessary:

```powershell
Copy-Item .\backups\<timestamp>\db.sqlite3 .\db.sqlite3 -Force
```

### Local media backup

```powershell
Expand-Archive .\backups\<timestamp>\media.zip -DestinationPath .\media -Force
```

### PostgreSQL backup

Use Railway's PostgreSQL backup feature when available. For a manual dump, use a
`DATABASE_PUBLIC_URL` obtained from Railway and keep it in an environment
variable, not in a file:

```powershell
$env:LI_PG_URL = "<Railway PostgreSQL public URL>"
pg_dump --no-owner --no-privileges --format=custom `
  --file=".\backups\postgres-after-import.dump" $env:LI_PG_URL
```

Restore only with explicit approval and after stopping writes:

```powershell
pg_restore --clean --if-exists --no-owner --no-privileges `
  --dbname=$env:LI_PG_URL ".\backups\postgres-after-import.dump"
```

`pg_restore --clean` can remove database objects. Do not run it on production
without reviewing the backup and confirming the target database.

## Important rules

- Never run the production import automatically.
- Never use `flush`, `dropdb`, `migrate zero`, or `loaddata` on a non-empty
  target without a reviewed recovery plan.
- Never paste `DATABASE_URL`, `DATABASE_PUBLIC_URL`, `SECRET_KEY`, SMTP
  passwords, or backup contents into chat or Git.
- Keep the original `db.sqlite3` and `media\` untouched until verification is
  complete.
- Sessions are intentionally not migrated; users will sign in again.
