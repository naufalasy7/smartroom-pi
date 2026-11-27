#!/usr/bin/env bash
# =====================================================================
#  Export / Backup Database SmartRoom ke file .sql
#  Pemakaian: ./export.sh [nama_file_tujuan.sql]
# =====================================================================
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ -f "$ROOT/config.env" ]]; then
  set -a
  source "$ROOT/config.env"
  set +a
fi

DB_PORT="${DB_PORT:-5433}"
DB_USER="${DB_USER:-smartroom}"
DB_NAME="${DB_NAME:-smartroom}"
TIMESTAMP="$(date +'%Y%m%d_%H%M%S')"
OUT_FILE="${1:-$SCRIPT_DIR/backup_${TIMESTAMP}.sql}"

PGBIN="$(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -1 || true)"
PGDUMP="${PGBIN:+$PGBIN/pg_dump}"
PGDUMP="${PGDUMP:-pg_dump}"

echo "[...] Mengekspor database '$DB_NAME' ke: $OUT_FILE"
"$PGDUMP" -h /tmp -p "$DB_PORT" -U postgres "$DB_NAME" > "$OUT_FILE"
echo "[OK ] Backup selesai! Ukuran file: $(du -h "$OUT_FILE" | cut -f1)"
