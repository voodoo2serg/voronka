#!/bin/sh
# Online backups. No stop/start and no automatic removal of recovery history.
set -eu
umask 077
ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
cd "$ROOT"
BACKUP_ROOT="${BACKUP_LOCAL_DIR:-$ROOT/backups}"
mkdir -p "$BACKUP_ROOT"
chmod 700 "$BACKUP_ROOT"
exec 9>"$BACKUP_ROOT/.backup.lock"
flock -n 9 || { echo "backup_busy" >&2; exit 75; }
stamp=$(date -u +%Y%m%dT%H%M%SZ)
stage=$(mktemp -d "$BACKUP_ROOT/.partial-$stamp-XXXXXX")
cleanup() { if [ -n "$stage" ]; then rm -rf -- "$stage"; fi; }
trap cleanup EXIT HUP INT TERM
started=$(date -u +%Y-%m-%dT%H:%M:%SZ)
docker compose exec -T db sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$stage/database.dump"
test -s "$stage/database.dump"
# Read every dump block, not just the table of contents. Never connect to a restore target.
docker compose exec -T db pg_restore --file=/dev/null < "$stage/database.dump"
docker compose exec -T api tar -C /data/media -czf - . > "$stage/media.tar.gz"
docker compose exec -T api python scripts/backup_payload.py > "$stage/vault.tar.gz"
gzip -t "$stage/media.tar.gz" "$stage/vault.tar.gz"
python3 - "$stage" "$started" <<'PY'
import hashlib,json,pathlib,sys,datetime
root=pathlib.Path(sys.argv[1])
files={}
for name in ("database.dump","media.tar.gz","vault.tar.gz"):
    p=root/name
    h=hashlib.sha256()
    with p.open("rb") as handle:
        for block in iter(lambda:handle.read(1024*1024),b""):h.update(block)
    files[name]={"bytes":p.stat().st_size,"sha256":h.hexdigest()}
manifest={"schema":"solo-pr-backup/1","started_at":sys.argv[2],
    "completed_at":datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "mode":"full","online":True,"database_verified":"pg_restore_full_decode",
    "media_consistency":"online_file_copy; restore drill required",
    "includes":["database","media","payment_vault","connection_vault","fernet_key"],
    "files":files}
(root/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
PY
complete="$BACKUP_ROOT/backup-$stamp-${stage##*-}"
mv -- "$stage" "$complete"
stage=""
trap - EXIT HUP INT TERM
echo "backup_ok $complete"
