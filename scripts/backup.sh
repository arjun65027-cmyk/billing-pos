#!/bin/sh
# Usage: DATABASE_URL=... sh scripts/backup.sh   (needs PostgreSQL client tools)
set -eu
umask 077
mkdir -p backups
out="backups/pos-$(date +%Y%m%d-%H%M%S).dump"
pg_dump --format=custom --no-owner --file="$out" "$DATABASE_URL"
pg_restore --list "$out" >/dev/null
echo "Saved $out"
