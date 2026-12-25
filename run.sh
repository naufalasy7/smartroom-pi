#!/usr/bin/env bash
# Smart Room Comfort Mapping - launcher untuk Raspberry Pi OS (Debian Bookworm)
# Pemakaian: ./run.sh [start|stop|restart|status|db|database|bridge|tunnel|simulate|simulate-all|stop-sim|devices|topics|pair|logs|autostart|no-autostart]
# Tunnel: ./run.sh tunnel [start|stop|restart|status|url|env|logs]
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ROOT
cd "$ROOT"
set -a
# shellcheck disable=SC1091
source "$ROOT/config.env"
set +a

# Default supaya run.sh tetap jalan dengan config.env versi lama.
: "${DEVICE_ID:=smartroom-01}"
: "${DEVICE_NAME:=Ruang Utama}"
: "${DEVICE_LOCATION:=}"
: "${PAIRING_KEY:=}"
: "${DEVICE_KEY:=${PAIRING_KEY}}"
: "${SIM_DEVICES:=$DEVICE_ID}"
: "${TOPIC_PREFIX:=smartroom}"
: "${TOPIC_DATA_PATTERN:=${TOPIC_PREFIX}/*/data}"
: "${TOPIC_DATA:=${TOPIC_PREFIX}/data}"
: "${TOPIC_CMD:=${TOPIC_PREFIX}/cmd}"

RUN="$ROOT/run"; LOG="$ROOT/logs"; VENV="$ROOT/.venv"
mkdir -p "$RUN" "$LOG"

ok()   { printf '\033[32m[OK ]\033[0m %s\n' "$*"; }
info() { printf '\033[36m[...]\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[!! ]\033[0m %s\n' "$*"; }
err()  { printf '\033[31m[ERR]\033[0m %s\n' "$*" >&2; }

if [[ $EUID -eq 0 ]]; then
  err "Jangan jalankan dengan sudo/root (PostgreSQL menolak jalan sebagai root). Cukup: ./run.sh"
  exit 1
fi

pg_bin()  { ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -1 || true; }
alive()   { [[ -f "$RUN/$1.pid" ]] && kill -0 "$(cat "$RUN/$1.pid")" 2>/dev/null; }
port_busy() { ss -ltn "sport = :$1" 2>/dev/null | grep -q LISTEN; }
my_ip() {
  local ip
  # Prioritaskan IP LAN berawalan 10.
  ip="$(hostname -I 2>/dev/null | tr ' ' '\n' | grep '^10\.' | grep -v ':' | head -n1 || true)"
  if [[ -z "$ip" ]]; then
    # Fallback ke IP LAN non-Tailscale lainnya
    ip="$(hostname -I 2>/dev/null | tr ' ' '\n' | grep -v '^100\.' | grep -v '^127\.' | grep -v ':' | grep -v '^$' | head -n1 || true)"
  fi
  if [[ -n "$ip" ]]; then
    echo "$ip"
  elif [[ -n "${LOCAL_IP:-}" ]]; then
    echo "$LOCAL_IP"
  else
    echo "10.219.1.244"
  fi
}
tailscale_ip() {
  local tip
  # Tailscale selalu berawalan 100.
  tip="$(hostname -I 2>/dev/null | tr ' ' '\n' | grep '^100\.' | head -n1 || true)"
  if [[ -z "$tip" ]]; then
    tip="$(tailscale ip -4 2>/dev/null || true)"
  fi
  echo "$tip"
}

wait_apt() {
  while pgrep -x 'apt|apt-get|dpkg|aptitude' >/dev/null 2>&1; do
    warn "Ada proses apt/dpkg lain yang sedang jalan (mis. upgrade). Menunggu selesai..."
    sleep 10
  done
}

# ---------------------------------------------------------------- setup (sekali)
setup_packages() {
  local arch need=()
  arch="$(dpkg --print-architecture)"
  if [[ "$arch" != "arm64" && "$arch" != "amd64" ]]; then
    err "Arsitektur $arch tidak didukung paket Zenoh resmi. Pakai Raspberry Pi OS 64-bit (arm64)."
    exit 1
  fi
  command -v zenohd >/dev/null || need+=(zenoh)
  [[ -n "$(pg_bin)" ]] || need+=(postgresql)
  python3 -c 'import ensurepip, venv' 2>/dev/null || need+=(python3-venv)
  command -v curl >/dev/null || need+=(curl)
  command -v ss   >/dev/null || need+=(iproute2)
  [[ ${#need[@]} -eq 0 ]] && return 0

  info "Menginstall paket: ${need[*]} (butuh internet + sudo)"
  if [[ " ${need[*]} " == *" zenoh "* ]] && [[ ! -f /etc/apt/sources.list.d/zenoh.list ]]; then
    echo "deb [trusted=yes] https://download.eclipse.org/zenoh/debian-repo/ /" \
      | sudo tee /etc/apt/sources.list.d/zenoh.list >/dev/null
  fi
  wait_apt
  sudo apt-get update
  wait_apt
  sudo DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=900 install -y "${need[@]}"
  # paket zenoh memasang service sendiri; kita jalankan router sendiri lewat run.sh
  sudo systemctl disable --now zenohd 2>/dev/null || true
  ok "Paket terpasang"
}

setup_venv() {
  [[ -x "$VENV/bin/python" ]] || { info "Membuat virtualenv Python"; python3 -m venv "$VENV"; }
  local h; h="$(md5sum "$ROOT/requirements.txt" | cut -d' ' -f1)"
  if [[ ! -f "$VENV/.req_hash" || "$(cat "$VENV/.req_hash")" != "$h" ]]; then
    info "Install dependensi Python (pertama kali bisa beberapa menit)"
    "$VENV/bin/pip" install --upgrade pip -q
    "$VENV/bin/pip" install -r "$ROOT/requirements.txt" -q
    echo "$h" > "$VENV/.req_hash"
  fi
}

# ---------------------------------------------------------------- PostgreSQL
start_db() {
  local PGBIN; PGBIN="$(pg_bin)"
  [[ -n "$PGBIN" ]] || { err "PostgreSQL belum terpasang"; exit 1; }
  mkdir -p "$PGDATA_DIR"

  if [[ ! -f "$PGDATA_DIR/PG_VERSION" ]]; then
    if [[ -n "$(ls -A "$PGDATA_DIR")" ]]; then
      err "Folder $PGDATA_DIR tidak kosong dan bukan data PostgreSQL. Kosongkan atau ubah PGDATA_DIR di config.env"
      exit 1
    fi
    info "Inisialisasi database baru di $PGDATA_DIR"
    chmod 700 "$PGDATA_DIR"
    local pw; pw="$(mktemp)"; printf '%s' "$DB_PASSWORD" > "$pw"
    "$PGBIN/initdb" -D "$PGDATA_DIR" -U postgres --auth-local=trust --auth-host=scram-sha-256 \
      --encoding=UTF8 --locale=C.UTF-8 --pwfile="$pw" >> "$LOG/initdb.log" 2>&1
    rm -f "$pw"
    cat >> "$PGDATA_DIR/postgresql.conf" <<EOF

# --- Smart Room (ditambahkan run.sh) ---
listen_addresses = '*'
port = $DB_PORT
unix_socket_directories = '/tmp'
synchronous_commit = off      # data sensor: kurangi tulis ke SD card/SSD
shared_buffers = 64MB
max_connections = 30
EOF
  fi
  chmod 700 "$PGDATA_DIR" 2>/dev/null || true

  # Pastikan listen_addresses = '*' dan akses remote diizinkan di pg_hba.conf
  if [[ -f "$PGDATA_DIR/pg_hba.conf" ]] && ! grep -q "0.0.0.0/0" "$PGDATA_DIR/pg_hba.conf" 2>/dev/null; then
    echo "host all all 0.0.0.0/0 scram-sha-256" >> "$PGDATA_DIR/pg_hba.conf"
  fi
  if [[ -f "$PGDATA_DIR/postgresql.conf" ]] && ! grep -q "^listen_addresses = '\*'" "$PGDATA_DIR/postgresql.conf" 2>/dev/null; then
    echo "listen_addresses = '*'" >> "$PGDATA_DIR/postgresql.conf"
  fi

  if ! "$PGBIN/pg_ctl" -D "$PGDATA_DIR" status >/dev/null 2>&1; then
    if port_busy "$DB_PORT"; then err "Port $DB_PORT sudah dipakai proses lain (ubah DB_PORT di config.env)"; exit 1; fi
    info "Menyalakan PostgreSQL"
    "$PGBIN/pg_ctl" -D "$PGDATA_DIR" -l "$LOG/postgres.log" -w -t 60 -o "-p $DB_PORT" start >/dev/null
  fi

  local PSQL=("$PGBIN/psql" -h /tmp -p "$DB_PORT" -U postgres -d postgres -v ON_ERROR_STOP=1 -qAt)
  "${PSQL[@]}" >/dev/null <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$DB_USER') THEN
    CREATE ROLE $DB_USER LOGIN PASSWORD '$DB_PASSWORD';
  ELSE
    ALTER ROLE $DB_USER PASSWORD '$DB_PASSWORD';
  END IF;
END \$\$;
SQL
  if [[ "$("${PSQL[@]}" -c "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'")" != "1" ]]; then
    "${PSQL[@]}" -c "CREATE DATABASE $DB_NAME OWNER $DB_USER" >/dev/null
  fi
  ok "PostgreSQL aktif (port $DB_PORT) - data: $PGDATA_DIR"
}

stop_db() {
  local PGBIN; PGBIN="$(pg_bin)"
  [[ -n "$PGBIN" && -f "$PGDATA_DIR/PG_VERSION" ]] || return 0
  if "$PGBIN/pg_ctl" -D "$PGDATA_DIR" status >/dev/null 2>&1; then
    "$PGBIN/pg_ctl" -D "$PGDATA_DIR" -m fast -w stop >/dev/null && ok "PostgreSQL berhenti"
  fi
}

# ---------------------------------------------------------------- Zenoh router
start_zenoh() {
  if alive zenoh; then ok "Zenoh router sudah jalan"; return; fi
  if port_busy "$ZENOH_PORT"; then
    # 1. Hentikan service zenohd bawaan jika aktif
    if systemctl is-active --quiet zenohd 2>/dev/null; then
      warn "Service zenohd bawaan aktif; menghentikan agar port $ZENOH_PORT bebas"
      sudo systemctl disable --now zenohd 2>/dev/null || true
      sleep 1
    fi
    # 2. Periksa apakah ada proses zenohd lama milik user yang masih berjalan
    local pids
    pids="$(pgrep -u "$USER" -x zenohd 2>/dev/null || true)"
    if [[ -n "$pids" ]]; then
      warn "Menghentikan proses zenohd lama (PID: $pids)..."
      kill $pids 2>/dev/null || true
      sleep 1
      pids="$(pgrep -u "$USER" -x zenohd 2>/dev/null || true)"
      if [[ -n "$pids" ]]; then
        kill -9 $pids 2>/dev/null || true
        sleep 0.5
      fi
    fi
    # 3. Jika fuser tersedia dan port masih dipakai user ini, matikan prosesnya
    if port_busy "$ZENOH_PORT" && command -v fuser >/dev/null 2>&1; then
      local busy_pid
      busy_pid="$(fuser "$ZENOH_PORT/tcp" 2>/dev/null || true)"
      if [[ -n "$busy_pid" ]]; then
        warn "Port $ZENOH_PORT dipegang oleh PID $busy_pid. Menghentikan..."
        fuser -k -9 "$ZENOH_PORT/tcp" 2>/dev/null || true
        sleep 1
      fi
    fi
  fi
  if port_busy "$ZENOH_PORT"; then
    err "Port $ZENOH_PORT sudah dipakai proses lain (ubah ZENOH_PORT di config.env atau jalankan: sudo systemctl disable --now zenohd)"
    exit 1
  fi
  info "Menyalakan Zenoh router"
  setsid nohup zenohd -c "$ROOT/zenoh/router.json5" -l "tcp/0.0.0.0:$ZENOH_PORT" \
    >> "$LOG/zenohd.log" 2>&1 < /dev/null &
  echo $! > "$RUN/zenoh.pid"
  for _ in $(seq 1 30); do port_busy "$ZENOH_PORT" && break; sleep 0.5; done
  port_busy "$ZENOH_PORT" || { err "Zenoh router gagal start. Lihat $LOG/zenohd.log"; exit 1; }
  ok "Zenoh router aktif (tcp/$(my_ip):$ZENOH_PORT)"
}

# ---------------------------------------------------------------- backend + website
start_backend() {
  if alive backend; then ok "Backend sudah jalan"; return; fi
  if port_busy "$HTTP_PORT"; then
    local pids
    pids="$(pgrep -u "$USER" -f "uvicorn main:app" 2>/dev/null || true)"
    if [[ -n "$pids" ]]; then
      warn "Menghentikan proses backend lama (PID: $pids)..."
      kill $pids 2>/dev/null || true
      sleep 1
    fi
  fi
  if port_busy "$HTTP_PORT"; then err "Port $HTTP_PORT sudah dipakai (ubah HTTP_PORT di config.env)"; exit 1; fi
  info "Menyalakan backend + website"
  cd "$ROOT/backend"
  setsid nohup "$VENV/bin/uvicorn" main:app --host 0.0.0.0 --port "$HTTP_PORT" \
    >> "$LOG/backend.log" 2>&1 < /dev/null &
  echo $! > "$RUN/backend.pid"
  cd "$ROOT"
  for _ in $(seq 1 40); do
    curl -fs "http://127.0.0.1:$HTTP_PORT/api/status" >/dev/null 2>&1 && break
    alive backend || break
    sleep 0.5
  done
  if curl -fs "http://127.0.0.1:$HTTP_PORT/api/status" >/dev/null 2>&1; then
    ok "Website aktif"
  else
    err "Backend gagal start. Lihat $LOG/backend.log"; tail -n 15 "$LOG/backend.log" >&2 || true; exit 1
  fi
}

# ---------------------------------------------------------------- simulator ESP32
sim_name() { echo "simulator-$(printf '%s' "$1" | tr -c 'a-z0-9-' '_')"; }

start_simulator() {
  local dev="${1:-$DEVICE_ID}" key="${2:-${DEVICE_KEY:-$PAIRING_KEY}}"
  local name; name="$(sim_name "$dev")"
  if alive "$name"; then ok "Simulator $dev sudah jalan"; return; fi
  [[ -f "$ROOT/simulator.py" ]] || { err "simulator.py tidak ditemukan"; exit 1; }
  info "Menyalakan simulator $dev (pengganti ESP32)"
  setsid nohup "$VENV/bin/python" "$ROOT/simulator.py" \
    --device-id "$dev" --device-key "$key" --interval "${SIM_INTERVAL:-2}" \
    >> "$LOG/$name.log" 2>&1 < /dev/null &
  echo $! > "$RUN/$name.pid"
  sleep 1
  if alive "$name"; then
    ok "Simulator $dev aktif - topik $TOPIC_PREFIX/$dev/data"
  else
    err "Simulator $dev gagal start. Lihat $LOG/$name.log"
    tail -n 15 "$LOG/$name.log" >&2 || true
    exit 1
  fi
}

stop_pid() {
  if alive "$1"; then
    kill "$(cat "$RUN/$1.pid")" 2>/dev/null || true
    for _ in $(seq 1 20); do alive "$1" || break; sleep 0.25; done
    alive "$1" && kill -9 "$(cat "$RUN/$1.pid")" 2>/dev/null || true
    ok "$1 berhenti"
  fi
  rm -f "$RUN/$1.pid"
}

# ---------------------------------------------------------------- perintah
cmd_start() {
  setup_packages
  setup_venv
  start_db
  start_zenoh
  start_backend
  local ip; ip="$(my_ip)"
  local ts_ip; ts_ip="$(tailscale_ip)"
  echo
  echo "  Website (LAN)       : http://${ip:-localhost}:$HTTP_PORT   (atau http://$(hostname).local:$HTTP_PORT)"
  if [[ -n "$ts_ip" ]]; then
    echo "  Website (Tailscale) : http://${ts_ip}:$HTTP_PORT   (atau http://$(hostname):$HTTP_PORT)"
  fi
  echo "  Perangkat           : $DEVICE_ID ($DEVICE_NAME)"
  echo "  Zenoh router (LAN)  : tcp/${ip:-IP_RASPI}:$ZENOH_PORT   <- isi di firmware/src/config.h"
  if [[ -n "$ts_ip" ]]; then
    echo "  Zenoh (Tailscale)   : tcp/${ts_ip}:$ZENOH_PORT"
  fi
  echo "  Topic        : $TOPIC_PREFIX/<device_id>/data dan $TOPIC_PREFIX/<device_id>/cmd"
  echo "  Subscribe    : $TOPIC_DATA_PATTERN   (semua perangkat, satu database)"
  echo "  Monitor DB   : ./run.sh database   (tabel + topik + payload realtime)"
  echo "  Log          : $LOG   |  Berhenti: ./run.sh stop"
}

cmd_stop_sim() {
  local f found=0
  for f in "$RUN"/simulator*.pid; do
    [[ -e "$f" ]] || continue
    stop_pid "$(basename "$f" .pid)"
    found=1
  done
  [[ $found -eq 1 ]] || info "Tidak ada simulator yang berjalan"
}

cmd_stop() {
  cmd_stop_sim
  stop_pid backend
  pkill -u "$USER" -f "uvicorn main:app" 2>/dev/null || true
  stop_pid zenoh
  pkill -u "$USER" -x zenohd 2>/dev/null || true
  stop_db
}

cmd_status() {
  alive zenoh     && ok "Zenoh router : jalan" || warn "Zenoh router : mati"
  alive backend   && ok "Backend/web  : jalan" || warn "Backend/web  : mati"
  local f n sims=0
  for f in "$RUN"/simulator*.pid; do
    [[ -e "$f" ]] || continue
    n="$(basename "$f" .pid)"
    if alive "$n"; then ok "Simulator    : $n jalan"; sims=$((sims + 1)); fi
  done
  [[ $sims -gt 0 ]] || warn "Simulator    : mati"
  local PGBIN; PGBIN="$(pg_bin)"
  if [[ -n "$PGBIN" && -f "$PGDATA_DIR/PG_VERSION" ]] && "$PGBIN/pg_ctl" -D "$PGDATA_DIR" status >/dev/null 2>&1; then
    ok "PostgreSQL   : jalan ($PGDATA_DIR)"
  else
    warn "PostgreSQL   : mati"
  fi
  curl -fs "http://127.0.0.1:$HTTP_PORT/api/status" 2>/dev/null && echo || true
}

cmd_simulate() {
  local dev="${1:-$DEVICE_ID}" key="${2:-${DEVICE_KEY:-$PAIRING_KEY}}"
  if ! curl -fs "http://127.0.0.1:$HTTP_PORT/api/status" >/dev/null 2>&1; then
    info "Backend belum jalan, menyalakan semua service dulu"
    cmd_start
  fi
  start_simulator "$dev" "$key"
  echo
  echo "  Simulasi $dev aktif - buka website dan pilih perangkat $dev."
  echo "  Berhenti: ./run.sh stop-sim   (semua service: ./run.sh stop)"
}

cmd_simulate_all() {
  if ! curl -fs "http://127.0.0.1:$HTTP_PORT/api/status" >/dev/null 2>&1; then
    info "Backend belum jalan, menyalakan semua service dulu"
    cmd_start
  fi
  local dev
  for dev in $SIM_DEVICES; do
    start_simulator "$dev" "${DEVICE_KEY:-$PAIRING_KEY}"
  done
  echo
  echo "  Simulator multi-perangkat aktif: $SIM_DEVICES"
  echo "  Berhenti: ./run.sh stop-sim"
}

cmd_devices() {
  curl -fs "http://127.0.0.1:$HTTP_PORT/api/devices" | python3 -m json.tool
}

cmd_topics() {
  echo "  Zenoh router    : tcp/$(my_ip):$ZENOH_PORT"
  echo "  Data per alat   : $TOPIC_PREFIX/<device_id>/data"
  echo "  Perintah per alat: $TOPIC_PREFIX/<device_id>/cmd"
  echo "  Subscribe backend: $TOPIC_DATA_PATTERN"
  echo "  Legacy data      : $TOPIC_DATA"
  echo "  Legacy cmd       : $TOPIC_CMD (backend tetap mengirim ke topic per alat)"
  echo
  echo "  Contoh firmware (config.h):"
  echo "    #define DEVICE_ID     \"smartroom-01\""
  echo "    #define AUTH_TOKEN    \"sr_tok_...\"   // Token unik khusus alat ini"
  echo "    #define ZENOH_LOCATOR \"tcp/$(my_ip):$ZENOH_PORT\""
  echo "    #define TOPIC_PREFIX  \"$TOPIC_PREFIX\""
  echo
  echo "  Provisioning lewat Serial Monitor (115200):"
  echo "    id smartroom-02"
  echo "    token <auth_token dari Web Perangkat / ./run.sh pair>"
  echo "    show"
}

cmd_pair() {
  local id="${1:-}" name="${2:-}" loc="${3:-}" resp
  [[ -n "$id" ]] || { err "Pemakaian: ./run.sh pair <device-id> [nama] [lokasi]"; exit 1; }
  resp="$(curl -fs -X POST "http://127.0.0.1:$HTTP_PORT/api/devices" \
    -H 'Content-Type: application/json' \
    -d "{\"device_id\":\"$id\",\"name\":\"${name:-$id}\",\"location\":\"$loc\"}")" || return 1
  echo "$resp" | python3 -m json.tool
  echo "$resp" | python3 -c '
import json, sys
d = json.load(sys.stdin)
tok = d.get("auth_token") or d.get("device_key", "")
print()
print("  Provisioning alat (Serial Monitor 115200):")
print("    id " + d["device_id"])
print("    token " + tok)
print()
print("  Atau tulis di firmware/src/config.h:")
print("    #define DEVICE_ID  \"" + d["device_id"] + "\"")
print("    #define AUTH_TOKEN \"" + tok + "\"")
print()
print("  Auth Token unik berhasil didaftarkan di server.")
'
}

cmd_logs() {
  local files=("$LOG/backend.log" "$LOG/zenohd.log" "$LOG/postgres.log") f
  for f in "$LOG"/simulator*.log; do [[ -e "$f" ]] && files+=("$f"); done
  [[ -e "$LOG/tunnel.log" ]] && files+=("$LOG/tunnel.log")
  tail -n 40 -F "${files[@]}"
}

# ---------------------------------------------------------------- Cloudflare Tunnel
tunnel_url() {
  if [[ -f "$LOG/tunnel_url.txt" ]]; then
    tr -d '[:space:]' < "$LOG/tunnel_url.txt"
  elif [[ -f "$LOG/tunnel.log" ]]; then
    grep -oE 'https://[a-zA-Z0-9.-]+\.trycloudflare\.com' "$LOG/tunnel.log" | head -n 1 || true
  fi
}

start_tunnel() {
  if alive tunnel; then
    local url; url="$(tunnel_url)"
    ok "Cloudflare Tunnel sudah jalan${url:+ ($url)}"
    return 0
  fi
  command -v cloudflared >/dev/null 2>&1 || {
    err "cloudflared belum terpasang di PATH."
    exit 1
  }
  if ! curl -fs "http://127.0.0.1:$HTTP_PORT/api/status" >/dev/null 2>&1; then
    info "Backend belum jalan, menyalakan semua service dulu"
    cmd_start
  fi
  info "Menyalakan Cloudflare Tunnel ke http://127.0.0.1:$HTTP_PORT..."
  : > "$LOG/tunnel.log"
  rm -f "$LOG/tunnel_url.txt"
  setsid nohup cloudflared tunnel --url "http://127.0.0.1:$HTTP_PORT" \
    --logfile "$LOG/tunnel.log" >/dev/null 2>&1 < /dev/null &
  local pid=$!
  echo "$pid" > "$RUN/tunnel.pid"
  local url=""
  for _ in $(seq 1 30); do
    if ! kill -0 "$pid" 2>/dev/null; then
      err "Cloudflare Tunnel berhenti mendadak. Cek $LOG/tunnel.log"
      rm -f "$RUN/tunnel.pid"
      exit 1
    fi
    url="$(grep -oE 'https://[a-zA-Z0-9.-]+\.trycloudflare\.com' "$LOG/tunnel.log" | head -n 1 || true)"
    [[ -n "$url" ]] && break
    sleep 1
  done
  if [[ -n "$url" ]]; then
    echo "$url" > "$LOG/tunnel_url.txt"
    # Sinkronkan URL publik ke fallback statis frontend agar dashboard yang
    # disajikan dari hosting statis selalu menunjuk ke tunnel aktif.
    cat > "$ROOT/frontend/backend-config.js" <<EOF
/**
 * Konfigurasi backend statis (otomatis diperbarui oleh ./run.sh tunnel start).
 * URL quick tunnel Cloudflare berubah setiap tunnel di-restart.
 */
window.SMARTROOM_API_BASE = '$url';
EOF
    ok "Cloudflare Tunnel aktif: $url"
    echo "  Forward ke : http://127.0.0.1:$HTTP_PORT"
    echo "  Log        : $LOG/tunnel.log"
    echo "  Backend    : $url/api/status"
    echo "  Vercel ENV : SMARTROOM_API_BASE=$url (Settings > Environment Variables, lalu Redeploy)"
  else
    warn "Tunnel berjalan (PID $pid), namun URL belum muncul di $LOG/tunnel.log"
  fi
}

stop_tunnel() {
  if alive tunnel; then
    stop_pid tunnel
  else
    rm -f "$RUN/tunnel.pid"
    info "Cloudflare Tunnel tidak sedang berjalan"
  fi
  rm -f "$LOG/tunnel_url.txt"
}

status_tunnel() {
  if alive tunnel; then
    local url; url="$(tunnel_url)"
    ok "Cloudflare Tunnel : jalan (PID $(cat "$RUN/tunnel.pid"))${url:+ -> $url}"
  else
    warn "Cloudflare Tunnel : mati"
  fi
}

cmd_tunnel() {
  local sub="${1:-status}"
  case "$sub" in
    start)   start_tunnel ;;
    stop)    stop_tunnel ;;
    restart) stop_tunnel; start_tunnel ;;
    status)  status_tunnel ;;
    url)     tunnel_url; echo ;;
    env)
      local url; url="$(tunnel_url)"
      if [[ -z "$url" ]]; then
        err "Tunnel belum aktif. Jalankan dulu: ./run.sh tunnel start"
        exit 1
      fi
      echo "SMARTROOM_API_BASE=$url"
      ;;
    logs)    tail -n 40 -F "$LOG/tunnel.log" ;;
    *) err "Pemakaian: ./run.sh tunnel [start|stop|restart|status|url|env|logs]"; exit 1 ;;
  esac
}

cmd_autostart() {
  local unit=/etc/systemd/system/smartroom.service
  local tun=/etc/systemd/system/smartroom-tunnel.service
  sudo tee "$unit" >/dev/null <<EOF
[Unit]
Description=Smart Room Comfort Mapping (PostgreSQL + Zenoh + Web)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
User=$USER
WorkingDirectory=$ROOT
ExecStart=$ROOT/run.sh start
ExecStop=$ROOT/run.sh stop
TimeoutStartSec=600

[Install]
WantedBy=multi-user.target
EOF
  sudo tee "$tun" >/dev/null <<EOF
[Unit]
Description=Smart Room Cloudflare Tunnel (quick tunnel ke port $HTTP_PORT)
After=network-online.target smartroom.service
Wants=network-online.target smartroom.service

[Service]
Type=oneshot
RemainAfterExit=yes
User=$USER
WorkingDirectory=$ROOT
ExecStart=$ROOT/run.sh tunnel start
ExecStop=$ROOT/run.sh tunnel stop
TimeoutStartSec=120

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable smartroom.service smartroom-tunnel.service
  ok "Autostart aktif: Smart Room + Cloudflare Tunnel jalan otomatis saat Raspi boot"
}

case "${1:-start}" in
  start)          cmd_start ;;
  stop)           cmd_stop ;;
  restart)        cmd_stop; cmd_start ;;
  status)         cmd_status ;;
  simulate|sim)   cmd_simulate "${2:-}" "${3:-}" ;;
  simulate-all)   cmd_simulate_all ;;
  stop-sim)       cmd_stop_sim ;;
  devices)        cmd_devices ;;
  topics)         cmd_topics ;;
  pair)           cmd_pair "${2:-}" "${3:-}" "${4:-}" ;;
  logs)           cmd_logs ;;
  tunnel)         shift; cmd_tunnel "${1:-status}" ;;
  tunnel-start)   start_tunnel ;;
  tunnel-stop)    stop_tunnel ;;
  tunnel-status)  status_tunnel ;;
  tunnel-url)     tunnel_url; echo ;;
  bridge|zenoh-bridge) shift; exec "$VENV/bin/python" "$ROOT/zenoh_bridge.py" "$@" ;;
  db|psql|console) shift; exec "$ROOT/database/console.sh" "$@" ;;
  database|dbwatch|rundatabase) shift; exec "$ROOT/rundatabase.sh" "$@" ;;
  autostart)      cmd_autostart ;;
  no-autostart)   sudo systemctl disable smartroom.service smartroom-tunnel.service && ok "Autostart dimatikan" ;;
  *) echo "Pemakaian: ./run.sh [start|stop|restart|status|db|database|bridge|tunnel [start|stop|restart|status|url|env|logs]|simulate [device-id]|simulate-all|stop-sim|devices|topics|pair <device-id> [nama] [lokasi]|logs|autostart|no-autostart]"; exit 1 ;;
esac
