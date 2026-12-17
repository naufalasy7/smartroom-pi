#!/usr/bin/env bash
# =====================================================================
#  SmartRoom Database Live Monitor
#  Menampilkan tabel PostgreSQL, perangkat, topik Zenoh, dan pemetaan
#  payload ESP32 secara realtime (refresh berulang).
#
#  Pemakaian:
#      ./rundatabase.sh                 -> refresh tiap 2 detik
#      ./rundatabase.sh -i 1            -> refresh tiap 1 detik
#      ./rundatabase.sh -n 20           -> tampilkan 20 baris terbaru
#      ./rundatabase.sh --once          -> tampilkan sekali lalu keluar
#      ./rundatabase.sh --no-clear      -> tambahkan output tanpa hapus layar
#      ./rundatabase.sh --no-color      -> tanpa warna ANSI
#      ./rundatabase.sh --help
# =====================================================================
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$SCRIPT_DIR"
cd "$ROOT"

if [[ -f "$ROOT/config.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/config.env"
  set +a
fi

DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-5433}"
DB_NAME="${DB_NAME:-smartroom}"
DB_USER="${DB_USER:-smartroom}"
DB_PASSWORD="${DB_PASSWORD:-smartroom}"
TOPIC_PREFIX="${TOPIC_PREFIX:-smartroom}"
LOCAL_IP="${LOCAL_IP:-10.219.1.244}"
ZENOH_PORT="${ZENOH_PORT:-7447}"

INTERVAL=2
ROWS=10
ONCE=0
CLEAR=1
COLOR=1

usage() {
  cat <<EOF
Pemakaian: ./rundatabase.sh [opsi]

Opsi:
  -i, --interval <detik>  Jeda refresh (default: 2)
  -n, --rows <jumlah>     Jumlah baris readings/events terbaru (default: 10)
  -1, --once              Tampilkan sekali lalu keluar
      --no-clear          Jangan hapus layar setiap refresh (mode beruntun)
      --no-color          Nonaktifkan warna ANSI
  -h, --help              Tampilkan bantuan ini

Contoh:
  ./rundatabase.sh
  ./rundatabase.sh -i 1 -n 15
  ./rundatabase.sh --once --no-color > laporan_db.txt

Data koneksi diambil dari config.env (DB_PORT, DB_NAME, DB_USER, DB_PASSWORD).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -i|--interval) INTERVAL="${2:-}"; shift 2 ;;
    -n|--rows)     ROWS="${2:-}"; shift 2 ;;
    -1|--once)     ONCE=1; shift ;;
    --no-clear)    CLEAR=0; shift ;;
    --no-color)    COLOR=0; shift ;;
    -h|--help)     usage; exit 0 ;;
    *) echo "Opsi tidak dikenal: $1" >&2; usage >&2; exit 1 ;;
  esac
done

if ! [[ "$INTERVAL" =~ ^[0-9]+([.][0-9]+)?$ ]] || [[ "$INTERVAL" == "0" ]]; then
  echo "[ERR] --interval harus angka lebih dari 0 (contoh: 2 atau 0.5)" >&2
  exit 1
fi
if ! [[ "$ROWS" =~ ^[0-9]+$ ]] || [[ "$ROWS" -lt 1 ]]; then
  echo "[ERR] --rows harus angka bulat minimal 1" >&2
  exit 1
fi
if [[ "$ROWS" -gt 200 ]]; then
  ROWS=200
fi

if [[ "$COLOR" -eq 1 && -t 1 ]]; then
  C_RESET=$'\033[0m'; C_RED=$'\033[31m'; C_GREEN=$'\033[32m'
  C_YELLOW=$'\033[33m'; C_CYAN=$'\033[36m'; C_BOLD=$'\033[1m'; C_DIM=$'\033[2m'
else
  C_RESET=""; C_RED=""; C_GREEN=""; C_YELLOW=""; C_CYAN=""; C_BOLD=""; C_DIM=""
fi

err() { printf '%s[ERR]%s %s\n' "$C_RED" "$C_RESET" "$*" >&2; }
info() { printf '%s[...]%s %s\n' "$C_CYAN" "$C_RESET" "$*"; }

PGBIN="$(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -1 || true)"
PSQL_BIN="${PGBIN:+$PGBIN/psql}"
PSQL_BIN="${PSQL_BIN:-psql}"
command -v "$PSQL_BIN" >/dev/null 2>&1 || { err "psql tidak ditemukan. Install PostgreSQL client."; exit 1; }

if ! ss -ltn "sport = :$DB_PORT" 2>/dev/null | grep -q LISTEN; then
  err "PostgreSQL port $DB_PORT belum aktif. Jalankan: ./run.sh start"
  exit 1
fi

if [[ -S "/tmp/.s.PGSQL.$DB_PORT" ]]; then
  DB_CONN_HOST="/tmp"
else
  DB_CONN_HOST="$DB_HOST"
fi

export PGPASSWORD="$DB_PASSWORD"

PSQL=(
  "$PSQL_BIN" -X -q
  -h "$DB_CONN_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME"
  -v ON_ERROR_STOP=1
  -v prefix="$TOPIC_PREFIX"
  -v rows="$ROWS"
)

if ! "${PSQL[@]}" -c "SELECT 1" >/dev/null 2>&1; then
  err "Gagal terhubung ke database $DB_NAME@$DB_CONN_HOST:$DB_PORT sebagai $DB_USER."
  err "Cek DB_USER/DB_PASSWORD di config.env atau jalankan ./run.sh start."
  exit 1
fi

TABLE_COUNT="$("${PSQL[@]}" -tAc \
  "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")"
if [[ "${TABLE_COUNT:-0}" -eq 0 ]]; then
  err "Database belum memiliki tabel. Jalankan ./run.sh start agar backend membuat skema."
  exit 1
fi

read -r -d '' SQL_BODY <<'SQL' || true
\pset pager off
\pset footer off
\pset null '·'
\pset border 1
\pset format aligned

\echo '📊 RINGKASAN TABEL'
SELECT c.relname AS "tabel",
       (xpath('/row/c/text()',
              query_to_xml(format('SELECT count(*) AS c FROM %I.%I', n.nspname, c.relname),
                           false, true, '')))[1]::text::bigint AS "baris",
       pg_size_pretty(pg_total_relation_size(c.oid)) AS "ukuran",
       (SELECT count(*) FROM information_schema.columns col
         WHERE col.table_schema = n.nspname
           AND col.table_name = c.relname) AS "kolom"
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind = 'r'
ORDER BY c.relname;

\echo ''
\echo '🛰️  PERANGKAT, AUTH TOKEN & TOPIK ZENOH'
\x on
SELECT d.device_id AS "perangkat",
       d.name AS "nama",
       CASE WHEN d.enabled THEN 'aktif' ELSE 'nonaktif' END AS "status",
       COALESCE(to_char(d.last_seen, 'DD/MM HH24:MI:SS'), 'belum pernah') AS "terakhir",
       d.last_rssi AS "rssi",
       (SELECT count(*) FROM readings r WHERE r.device_id = d.device_id) AS "baris_readings",
       d.auth_token AS "auth_token",
       :'prefix' || '/' || d.device_id || '/data' AS "topic_data",
       :'prefix' || '/' || d.device_id || '/cmd' AS "topic_cmd"
FROM devices d
ORDER BY d.device_id;
\x off

\echo ''
\echo '🌡️  READINGS TERBARU (semua perangkat)'
SELECT to_char(ts, 'DD/MM HH24:MI:SS') AS "waktu",
       device_id AS "alat",
       round(temperature::numeric, 1) AS "suhu",
       round(humidity::numeric, 0) AS "lembap",
       gas, light AS "cahaya",
       COALESCE(sound_value::text, '-') || CASE WHEN sound THEN ' (YA)' ELSE '' END AS "suara",
       motor1 AS "m1", motor2 AS "m2",
       CASE WHEN relay1 THEN 'ON' ELSE 'OFF' END AS "r1",
       CASE WHEN relay2 THEN 'ON' ELSE 'OFF' END AS "r2",
       mode, comfort AS "skor"
FROM readings
ORDER BY ts DESC
LIMIT :rows;

\echo ''
\echo '🔔 EVENTS TERBARU'
SELECT to_char(ts, 'DD/MM HH24:MI:SS') AS "waktu",
       device_id AS "alat",
       kind AS "jenis",
       left(coalesce(message, ''), 90) AS "pesan"
FROM events
ORDER BY ts DESC
LIMIT :rows;

\echo ''
\echo '⚙️  DEVICE_SETTINGS (cfg tersimpan)'
SELECT device_id AS "alat",
       key AS "kunci",
       value::text AS "value",
       to_char(updated_at, 'DD/MM HH24:MI:SS') AS "diperbarui"
FROM device_settings
ORDER BY device_id, key;
SQL

print_header() {
  local now; now="$(date '+%Y-%m-%d %H:%M:%S %Z')"
  printf '%s' "$C_BOLD"
  printf '╔══════════════════════════════════════════════════════════════════╗\n'
  printf '║  SMARTROOM DATABASE • LIVE MONITOR                              ║\n'
  printf '╚══════════════════════════════════════════════════════════════════╝\n'
  printf '%s' "$C_RESET"
  printf '  %sDB%s       : %s@%s:%s\n' "$C_CYAN" "$C_RESET" "$DB_NAME" "$DB_HOST" "$DB_PORT"
  printf '  %sRefresh%s  : tiap %s dtk   %s(tampilan %s baris terbaru)%s\n' \
    "$C_CYAN" "$C_RESET" "$INTERVAL" "$C_DIM" "$ROWS" "$C_RESET"
  printf '  %sWaktu%s    : %s\n' "$C_CYAN" "$C_RESET" "$now"
  printf '  %sTopik%s    : %s/<device_id>/data  •  %s/<device_id>/cmd\n' \
    "$C_CYAN" "$C_RESET" "$TOPIC_PREFIX" "$TOPIC_PREFIX"
  printf '  %sZenoh%s    : tcp/%s:%s\n' "$C_CYAN" "$C_RESET" "$LOCAL_IP" "$ZENOH_PORT"
  printf '  %sStop%s     : Ctrl+C\n\n' "$C_CYAN" "$C_RESET"
}

print_footer() {
  printf '\n%s%s── Pemetaan payload ESP32 → PostgreSQL %s\n' "$C_DIM" "$C_BOLD" "$C_RESET"
  printf '  data  : device_id, key/token, t, h, gas, ldr, snd, snd_val, m1, m2, r1, r2, mode, cfg, up, rssi\n'
  printf '  DB    : t→readings.temperature  h→readings.humidity  gas→readings.gas  ldr→readings.light\n'
  printf '          snd→readings.sound  snd_val→readings.sound_value  m1→readings.motor1  m2→readings.motor2\n'
  printf '          r1/r2→readings.relay1/2  mode→readings.mode  rssi→devices.last_rssi\n'
  printf '          cfg→dipakai sinkron ambang batas; tersimpan di device_settings saat diubah via kontrol\n'
  printf '  cmd   : {"device_id":"<id>","mode":"auto|manual","m1":0-255,"m2":0-255,"r1":0|1,"r2":0|1,"cfg":{...}}\n'
  printf '  ESP   : #define DEVICE_ID "<id>" / AUTH_TOKEN "sr_tok_..." / ZENOH_LOCATOR "tcp/%s:%s"\n' \
    "$LOCAL_IP" "$ZENOH_PORT"
}

render_once() {
  local out status=0
  out="$("${PSQL[@]}" <<<"$SQL_BODY" 2>&1)" || status=$?
  print_header
  if [[ $status -ne 0 ]]; then
    printf '%sGagal membaca database:%s\n%s\n' "$C_RED" "$C_RESET" "$out"
    return 1
  fi
  printf '%s\n' "$out"
  print_footer
}

if [[ "$ONCE" -eq 1 ]]; then
  CLEAR=0
fi

if [[ "$CLEAR" -eq 1 && -t 1 ]]; then
  trap 'printf "\033[?25h\n"' EXIT
  trap 'exit 0' INT TERM
  printf '\033[?25l'
fi

if [[ "$ONCE" -eq 1 ]]; then
  render_once
  exit 0
fi

info "Memantau database realtime. Tekan Ctrl+C untuk berhenti."
while true; do
  if [[ "$CLEAR" -eq 1 && -t 1 ]]; then
    printf '\033[H\033[2J'
  elif [[ -t 1 ]]; then
    printf '\n%s──────────────────────────────────────────────────────────────────%s\n' "$C_DIM" "$C_RESET"
  fi
  render_once || true
  sleep "$INTERVAL"
done
