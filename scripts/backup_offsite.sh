#!/bin/sh
# Copy only complete backup sets; never prune the only recovery copy.
set -eu
umask 077
ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
cd "$ROOT"
sh scripts/backup.sh
backup_root="${BACKUP_LOCAL_DIR:-$ROOT/backups}"
latest=$(find "$backup_root" -mindepth 1 -maxdepth 1 -type d -name 'backup-*' | sort | tail -n 1)
test -n "$latest" && test -s "$latest/manifest.json"
if [ -z "${BACKUP_OFFSITE_DIR:-}" ]; then
    echo "backup_local_only offsite_not_configured"
    exit 0
fi
mkdir -p "$BACKUP_OFFSITE_DIR"
chmod 700 "$BACKUP_OFFSITE_DIR"
if [ -n "${BACKUP_GPG_RECIPIENT:-}" ]; then
    target="$BACKUP_OFFSITE_DIR/$(basename "$latest").tar.gz.gpg"
    temporary="$target.partial"
    trap 'rm -f -- "$temporary" "$temporary.input.tar.gz"' EXIT HUP INT TERM
    tar -C "$backup_root" -czf "$temporary.input.tar.gz" "$(basename "$latest")"
    gpg --batch --yes -e -r "$BACKUP_GPG_RECIPIENT" -o "$temporary" "$temporary.input.tar.gz"
    rm -f -- "$temporary.input.tar.gz"
    test -s "$temporary"
    mv -- "$temporary" "$target"
    trap - EXIT HUP INT TERM
else
    temporary=$(mktemp -d "$BACKUP_OFFSITE_DIR/.partial-XXXXXX")
    trap 'rm -rf -- "$temporary"' EXIT HUP INT TERM
    cp -a "$latest/." "$temporary/"
    python3 scripts/verify_backup.py "$temporary"
    mv -- "$temporary" "$BACKUP_OFFSITE_DIR/$(basename "$latest")"
    trap - EXIT HUP INT TERM
fi
echo "backup_offsite_copy_complete"
