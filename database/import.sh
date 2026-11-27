#!/usr/bin/env bash
# =====================================================================
#  Import / Restore Database SmartRoom dari file .sql
#  Pemakaian: ./import.sh <nama_file.sql>
# =====================================================================
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ -f "$ROOT/config.env" ]]; then
  set -a
  source "$ROOT/config.env"
  set +a
fi

if [[ $# -lt 1 || ! -f "$1" ]]; then
  echo "Pemakaian: ./import.sh <file_backup.sql>"
  exit 1
fi

IN_FILE="$1"
DB_PORT="${DB_PORT:-5433}"
DB_NAME="${DB_NAME:-smartroom}"

PGBIN="$(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -1 || true)"
PSQL="${PGBIN:+$PGBIN/psql}"
PSQL="${PSQL:-psql}"

read -r -p "PERINGATAN: Mengimpor file ini akan menimpa data yang cocok di database '$DB_NAME'. Lanjutkan? (y/N) " confirm
if [[ ! "$confirm" =~ ^[yY]$ ]]; then
  echo "Dibatalkan."
  exit 0
fi

echo "[...] Mengimpor $IN_FILE ke database '$DB_NAME'..."
"$PSQL" -h /tmp -p "$DB_PORT" -U postgres -d "$DB_NAME" < "$IN_FILE"
echo "[OK ] Import selesai!"
