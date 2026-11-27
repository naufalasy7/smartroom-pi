#!/usr/bin/env bash
# =====================================================================
#  SmartRoom Database CLI Console
#  Menghubungkan langsung ke database PostgreSQL lokal (port 5433)
#  Pemakaian:
#      ./console.sh                     -> masuk ke prompt interaktif psql
#      ./console.sh -c "SELECT * FROM readings LIMIT 10;" -> eksekusi query
# =====================================================================
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ -f "$ROOT/config.env" ]]; then
  set -a
  # shellcheck source=/dev/null
  source "$ROOT/config.env"
  set +a
fi

DB_PORT="${DB_PORT:-5433}"
DB_USER="${DB_USER:-smartroom}"
DB_NAME="${DB_NAME:-smartroom}"
DB_PASSWORD="${DB_PASSWORD:-smartroom}"
PGBIN="$(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -1 || true)"
PSQL="${PGBIN:+$PGBIN/psql}"
PSQL="${PSQL:-psql}"

if ! ss -ltn "sport = :$DB_PORT" 2>/dev/null | grep -q LISTEN; then
  echo "[ERR] Database PostgreSQL (port $DB_PORT) belum aktif."
  echo "      Jalankan: $ROOT/run.sh start"
  exit 1
fi

echo "=========================================================="
echo "  SmartRoom PostgreSQL CLI - $DB_NAME@127.0.0.1:$DB_PORT"
echo "  Ketik '\dt' untuk daftar tabel, '\q' untuk keluar."
echo "=========================================================="

export PGPASSWORD="$DB_PASSWORD"

# Jika ada socket /tmp, gunakan socket lokal (tanpa auth password)
if [[ -S "/tmp/.s.PGSQL.$DB_PORT" ]]; then
  exec "$PSQL" -h /tmp -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" "$@"
else
  exec "$PSQL" -h 127.0.0.1 -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" "$@"
fi
