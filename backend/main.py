"""Smart Room Comfort Mapping - backend multi-perangkat.

ESP32 (zenoh-pico) --> Zenoh router (Raspberry Pi) --> backend ini --> PostgreSQL + WebSocket + REST
Browser --> /api/cmd?device_id=... --> backend --> Zenoh --> ESP32

Setiap alat punya ``device_id`` unik dan ``key`` (pairing key). Topik Zenoh:

    smartroom/<device_id>/data   (alat -> server)
    smartroom/<device_id>/cmd    (server -> alat)

Topik lama ``smartroom/data`` dan ``smartroom/cmd`` tetap didukung agar firmware
versi lama tidak langsung rusak. Data lama otomatis masuk ke perangkat default.
"""
import asyncio
import csv
import datetime
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal, Optional

import asyncpg
import zenoh
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("smartroom")
env = os.environ.get


def _bool(name: str, default: bool) -> bool:
    return env(name, "true" if default else "false").strip().lower() in ("1", "true", "yes", "on")


DB = dict(
    host=env("DB_HOST", "127.0.0.1"),
    port=int(env("DB_PORT", "5433")),
    user=env("DB_USER", "smartroom"),
    password=env("DB_PASSWORD", "smartroom"),
    database=env("DB_NAME", "smartroom"),
)

# --------------------------------------------------------------------------- konfigurasi
DEFAULT_DEVICE_ID = env("DEVICE_ID", "smartroom-01").strip().lower()
DEFAULT_DEVICE_NAME = env("DEVICE_NAME", "Ruang Utama")
DEFAULT_DEVICE_LOCATION = env("DEVICE_LOCATION", "")

DEVICE_KEY = env("DEVICE_KEY", "")
PAIRING_KEY = env("PAIRING_KEY", DEVICE_KEY)
ALLOW_AUTO_REGISTER = _bool("ALLOW_AUTO_REGISTER", True)
REQUIRE_DEVICE_KEY = _bool("REQUIRE_DEVICE_KEY", True)
ALLOW_LEGACY = _bool("ALLOW_LEGACY", True)

TOPIC_PREFIX = env("TOPIC_PREFIX", "smartroom").strip("/")
TOPIC_DATA = env("TOPIC_DATA", f"{TOPIC_PREFIX}/data")                       # legacy
TOPIC_CMD = env("TOPIC_CMD", f"{TOPIC_PREFIX}/cmd")                          # legacy
# Zenoh memakai '*' (satu segmen), bukan '+' seperti MQTT/ROS. Normalisasi
# config lama yang masih memakai '+' supaya data tidak diam-diam tidak masuk.
TOPIC_DATA_PATTERN = env(
    "TOPIC_DATA_PATTERN", f"{TOPIC_PREFIX}/*/data").replace("+", "*")
TOPIC_DATA_TEMPLATE = env("TOPIC_DATA_TEMPLATE", f"{TOPIC_PREFIX}/{{device_id}}/data")
TOPIC_CMD_TEMPLATE = env("TOPIC_CMD_TEMPLATE", f"{TOPIC_PREFIX}/{{device_id}}/cmd")

# Pemetaan field payload ESP32 -> kolom database. Dipakai halaman Database di web
# dan menjadi acuan saat menyesuaikan firmware/src/config.h serta main.cpp.
PAYLOAD_FIELDS = [
    {"esp": "device_id", "tipe": "string", "db": "devices.device_id / readings.device_id",
     "keterangan": "ID unik alat (huruf kecil, angka, tanda hubung)"},
    {"esp": "key / token", "tipe": "string", "db": "devices.auth_token (hash: pairing_hash)",
     "keterangan": "Auth Token unik perangkat, divalidasi saat data masuk"},
    {"esp": "t", "tipe": "float", "db": "readings.temperature", "keterangan": "Suhu °C (DHT)"},
    {"esp": "h", "tipe": "float", "db": "readings.humidity", "keterangan": "Kelembapan % (DHT)"},
    {"esp": "gas", "tipe": "int", "db": "readings.gas", "keterangan": "ADC MQ-2 (0-4095)"},
    {"esp": "ldr", "tipe": "int", "db": "readings.light", "keterangan": "ADC LDR (0-4095)"},
    {"esp": "snd", "tipe": "0/1", "db": "readings.sound", "keterangan": "Status deteksi suara CZN-15E (ambang batas)"},
    {"esp": "snd_val", "tipe": "int", "db": "readings.sound_value", "keterangan": "Nilai ADC sensor suara CZN-15E (0-4095)"},
    {"esp": "m1", "tipe": "0-255", "db": "readings.motor1", "keterangan": "PWM kipas suhu"},
    {"esp": "m2", "tipe": "0-255", "db": "readings.motor2", "keterangan": "PWM kipas kelembapan"},
    {"esp": "r1", "tipe": "0/1", "db": "readings.relay1", "keterangan": "Relay ventilasi gas"},
    {"esp": "r2", "tipe": "0/1", "db": "readings.relay2", "keterangan": "Relay lampu"},
    {"esp": "mode", "tipe": "auto|manual", "db": "readings.mode", "keterangan": "Mode kontrol aktif"},
    {"esp": "cfg", "tipe": "object", "db": "device_settings.value (key='cfg')",
     "keterangan": "Ambang batas aktif alat; disimpan saat diubah lewat kontrol"},
    {"esp": "up", "tipe": "int", "db": "— (runtime)", "keterangan": "Uptime alat, tidak disimpan"},
    {"esp": "rssi", "tipe": "int", "db": "devices.last_rssi", "keterangan": "Kekuatan sinyal Wi-Fi"},
]

ZENOH_ENDPOINT = f"tcp/127.0.0.1:{env('ZENOH_PORT', '7447')}"
STORE_INTERVAL = float(env("STORE_INTERVAL", "2"))
RETENTION_DAYS = int(env("RETENTION_DAYS", "30"))
OFFLINE_AFTER = 8.0  # detik tanpa data -> alat dianggap offline
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

DEVICE_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")


def valid_device_id(value: str) -> bool:
    """device_id: huruf kecil, angka, tanda hubung; 1-32 karakter."""
    return bool(value) and bool(DEVICE_RE.match(value))


def check_device_id(value: str) -> str:
    value = (value or "").strip().lower()
    if not valid_device_id(value):
        raise HTTPException(400, "device_id tidak valid (pakai huruf kecil, angka, tanda hubung)")
    return value


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


if not valid_device_id(DEFAULT_DEVICE_ID):
    raise RuntimeError(
        f"DEVICE_ID '{DEFAULT_DEVICE_ID}' tidak valid. Pakai huruf kecil, angka, tanda hubung.")


SCHEMA = f"""
CREATE TABLE IF NOT EXISTS devices (
  device_id TEXT PRIMARY KEY,
  name TEXT NOT NULL DEFAULT '',
  location TEXT,
  pairing_hash TEXT,
  auth_token TEXT,
  enabled BOOLEAN NOT NULL DEFAULT TRUE,
  firmware TEXT,
  last_seen TIMESTAMPTZ,
  last_rssi INT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE devices ADD COLUMN IF NOT EXISTS auth_token TEXT;

CREATE TABLE IF NOT EXISTS readings (
  id BIGSERIAL PRIMARY KEY,
  device_id TEXT NOT NULL DEFAULT '{DEFAULT_DEVICE_ID}',
  ts TIMESTAMPTZ NOT NULL DEFAULT now(),
  temperature REAL, humidity REAL, gas INT, light INT, sound BOOLEAN, sound_value INT,
  motor1 SMALLINT, motor2 SMALLINT, relay1 BOOLEAN, relay2 BOOLEAN,
  mode TEXT, dht_ok BOOLEAN, comfort SMALLINT
);
ALTER TABLE readings ADD COLUMN IF NOT EXISTS device_id TEXT;
ALTER TABLE readings ADD COLUMN IF NOT EXISTS sound_value INT;
UPDATE readings SET device_id = '{DEFAULT_DEVICE_ID}' WHERE device_id IS NULL;
ALTER TABLE readings ALTER COLUMN device_id SET DEFAULT '{DEFAULT_DEVICE_ID}';
CREATE INDEX IF NOT EXISTS readings_ts_idx ON readings (ts DESC);
CREATE INDEX IF NOT EXISTS readings_device_ts_idx ON readings (device_id, ts DESC);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY, value JSONB NOT NULL, updated_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE IF NOT EXISTS device_settings (
  device_id TEXT NOT NULL,
  key TEXT NOT NULL,
  value JSONB NOT NULL,
  updated_at TIMESTAMPTZ DEFAULT now(),
  PRIMARY KEY (device_id, key)
);

CREATE TABLE IF NOT EXISTS events (
  id BIGSERIAL PRIMARY KEY,
  device_id TEXT,
  ts TIMESTAMPTZ NOT NULL DEFAULT now(), kind TEXT, message TEXT
);
ALTER TABLE events ADD COLUMN IF NOT EXISTS device_id TEXT;
UPDATE events SET device_id = '{DEFAULT_DEVICE_ID}' WHERE device_id IS NULL;
CREATE INDEX IF NOT EXISTS events_ts_idx ON events (ts DESC);
CREATE INDEX IF NOT EXISTS events_device_ts_idx ON events (device_id, ts DESC);
"""


# --------------------------------------------------------------------------- comfort
def _dist(v, lo, hi):
    return 0 if lo <= v <= hi else (lo - v if v < lo else v - hi)


def _clamp(v, lo=0, hi=100):
    return max(lo, min(hi, v))


def comfort(r):
    """Skor kenyamanan 0-100 + skor per faktor. Atur bobot/rentang di sini."""
    f = {}
    if r.get("temperature") is not None:
        f["temp"] = _clamp(100 - 14 * _dist(r["temperature"], 23, 27))
    if r.get("humidity") is not None:
        f["hum"] = _clamp(100 - 3 * _dist(r["humidity"], 40, 60))
    if r.get("gas") is not None:
        f["gas"] = _clamp(100 * (3000 - r["gas"]) / 2000)
    if r.get("light") is not None:
        f["ldr"] = _clamp(100 * r["light"] / 1500)
    sv = r.get("sound_value")
    if sv is not None:
        f["snd"] = _clamp(100 * (3200 - sv) / 2400)
        if r.get("sound"):
            f["snd"] = min(f["snd"], 50)
    else:
        f["snd"] = 30 if r.get("sound") else 100
    weights = {"temp": .35, "hum": .25, "gas": .25, "ldr": .10, "snd": .05}
    tw = sum(weights[k] for k in f)
    score = sum(weights[k] * v for k, v in f.items()) / tw
    return round(score), {k: round(v) for k, v in f.items()}


# --------------------------------------------------------------------------- state
class DeviceState:
    def __init__(self, device_id: str):
        self.device_id = device_id
        self.latest = None
        self.last_seen = 0.0
        self.last_db_seen = 0.0
        self.last_store = 0.0
        self.online = False
        self.saved_cfg: dict = {}
        self.loaded_cfg = False
        self.last_resync = 0.0


class State:
    pool: Optional[asyncpg.Pool] = None
    loop: Optional[asyncio.AbstractEventLoop] = None
    session = None
    zenoh_ok = False
    devices: dict = {}
    clients: set = set()
    stop = threading.Event()


state = State()


def get_device(device_id: str) -> DeviceState:
    ds = state.devices.get(device_id)
    if ds is None:
        ds = DeviceState(device_id)
        state.devices[device_id] = ds
    return ds


async def broadcast(msg):
    text = json.dumps(msg)
    dead = []
    for ws in list(state.clients):
        try:
            await ws.send_text(text)
        except Exception:
            dead.append(ws)
    for ws in dead:
        state.clients.discard(ws)


async def add_event(device_id: str, kind: str, message: str):
    log.info("event [%s/%s] %s", device_id, kind, message)
    try:
        await state.pool.execute(
            "INSERT INTO events(device_id,kind,message) VALUES($1,$2,$3)",
            device_id, kind, message)
    except Exception as e:
        log.warning("gagal simpan event: %s", e)
    await broadcast({"type": "event", "device_id": device_id,
                     "data": {"ts": time.time(), "kind": kind, "message": message}})


def publish(device_id: str, payload: dict):
    if not state.session or not state.zenoh_ok:
        raise RuntimeError("Zenoh belum terhubung")
    topic = TOPIC_CMD_TEMPLATE.format(device_id=device_id)
    body = json.dumps({**payload, "device_id": device_id})
    state.session.put(topic, body)
    # Firmware lama hanya mendengarkan smartroom/cmd. Kirim juga ke topik itu
    # untuk perangkat default selama ALLOW_LEGACY=true.
    if ALLOW_LEGACY and device_id == DEFAULT_DEVICE_ID and TOPIC_CMD and TOPIC_CMD != topic:
        try:
            state.session.put(TOPIC_CMD, body)
        except Exception as e:
            log.warning("gagal kirim ke topik legacy %s: %s", TOPIC_CMD, e)


# --------------------------------------------------------------------------- pairing
async def authorize_device(device_id: str, key: Optional[str], legacy: bool) -> tuple[bool, str]:
    """Cek/pasangkan perangkat. Return (boleh, alasan). Setiap perangkat punya token unik sendiri."""
    row = await state.pool.fetchrow(
        "SELECT device_id, enabled, pairing_hash, auth_token FROM devices WHERE device_id=$1", device_id)

    # Firmware lama (topik smartroom/data tanpa device_id/key) hanya boleh
    # masuk sebagai perangkat default selama ALLOW_LEGACY=true.
    if legacy and ALLOW_LEGACY and device_id == DEFAULT_DEVICE_ID:
        if row and not row["enabled"]:
            return False, "perangkat dinonaktifkan"
        return True, ""

    if row:
        if not row["enabled"]:
            return False, "perangkat dinonaktifkan"
        stored_hash = row["pairing_hash"]
        stored_tok = row["auth_token"]

        # Validasi token unik perangkat ini
        if stored_hash or stored_tok:
            if not key:
                if REQUIRE_DEVICE_KEY:
                    return False, f"kunci pairing / auth token untuk '{device_id}' tidak dikirim"
            else:
                valid = False
                if stored_hash and hmac.compare_digest(hash_key(key), stored_hash):
                    valid = True
                elif stored_tok and hmac.compare_digest(key, stored_tok):
                    valid = True
                if not valid:
                    return False, f"auth token tidak cocok untuk perangkat '{device_id}' (setiap perangkat memiliki token unik)"
        elif key:
            # trust on first use untuk perangkat yang didaftarkan tanpa kunci
            await state.pool.execute(
                "UPDATE devices SET pairing_hash=$2, auth_token=$3, updated_at=now() WHERE device_id=$1",
                device_id, hash_key(key), key)
        return True, ""

    if legacy and ALLOW_LEGACY:
        return True, ""

    if not ALLOW_AUTO_REGISTER:
        return False, "perangkat belum terdaftar (ALLOW_AUTO_REGISTER=false)"

    if REQUIRE_DEVICE_KEY:
        if not PAIRING_KEY:
            return False, "PAIRING_KEY server belum diisi"
        if not key or not hmac.compare_digest(key, PAIRING_KEY):
            return False, "kunci pairing salah"

    # Perangkat baru otomatis dapat token unik sendiri
    new_token = key if key else f"sr_tok_{secrets.token_hex(8)}"
    inserted = await state.pool.fetchval(
        """INSERT INTO devices(device_id,name,pairing_hash,auth_token)
           VALUES($1,$2,$3,$4) ON CONFLICT (device_id) DO NOTHING RETURNING device_id""",
        device_id, device_id, hash_key(new_token), new_token)
    if inserted:
        log.info("perangkat baru dipasangkan: %s (token: %s)", device_id, new_token)
        await add_event(device_id, "pairing", f"Perangkat baru dipasangkan: {device_id} (token unik: {new_token})")
        await broadcast({"type": "device", "device_id": device_id})
    return True, ""


# --------------------------------------------------------------------------- ingest
async def detect_events(device_id: str, prev, rec):
    if not prev:
        return
    t = f" (suhu {rec['temperature']:.1f} °C)" if rec["temperature"] is not None else ""
    h = f" (lembap {rec['humidity']:.0f}%)" if rec["humidity"] is not None else ""
    checks = [
        ((rec["motor1"] or 0) > 0, (prev["motor1"] or 0) > 0, "Kipas suhu", t),
        ((rec["motor2"] or 0) > 0, (prev["motor2"] or 0) > 0, "Kipas kelembapan", h),
        (rec["relay1"], prev["relay1"], "Ventilasi gas", f" (MQ-2 {rec['gas']})"),
        (rec["relay2"], prev["relay2"], "Lampu", f" (LDR {rec['light']})"),
    ]
    for now, before, name, extra in checks:
        if now != before:
            await add_event(device_id, "aktuator", f"{name} {'menyala' if now else 'mati'}{extra}")
    if rec["sound"] and not prev["sound"]:
        sv_note = f" (CZN-15E {rec['sound_value']})" if rec.get("sound_value") is not None else ""
        await add_event(device_id, "sensor", f"Suara terdeteksi{sv_note}")
    if rec["mode"] != prev["mode"]:
        await add_event(device_id, "mode", f"Mode kontrol: {rec['mode']}")


async def load_saved_cfg(device_id: str) -> dict:
    row = await state.pool.fetchrow(
        "SELECT value FROM device_settings WHERE device_id=$1 AND key='cfg'", device_id)
    if not row:
        return {}
    try:
        return json.loads(row["value"])
    except Exception:
        return {}


async def handle_data(device_id: str, d: dict, legacy: bool = False):
    now = time.time()
    key = d.get("key") or d.get("token") or d.get("auth_token") or d.get("pair")
    allowed, reason = await authorize_device(device_id, key, legacy)
    if not allowed:
        log.warning("data ditolak dari %s: %s", device_id, reason)
        return

    ds = get_device(device_id)
    if not ds.loaded_cfg:
        ds.saved_cfg = await load_saved_cfg(device_id)
        ds.loaded_cfg = True

    raw_snd = d.get("snd", 0)
    raw_snd_val = d.get("snd_val")
    if raw_snd_val is not None:
        sound_value = int(raw_snd_val)
    elif isinstance(raw_snd, (int, float)) and not isinstance(raw_snd, bool) and raw_snd > 1:
        sound_value = int(raw_snd)
    else:
        sound_value = None

    cfg_map = d.get("cfg") if isinstance(d.get("cfg"), dict) else {}
    snd_thresh = int(cfg_map.get("snd", ds.saved_cfg.get("snd", 1800)) or 1800)
    if raw_snd_val is not None:
        sound_detected = bool(raw_snd)
    elif sound_value is not None:
        sound_detected = sound_value > snd_thresh
    else:
        sound_detected = bool(raw_snd)

    rec = {
        "device_id": device_id,
        "ts": now,
        "temperature": d.get("t"), "humidity": d.get("h"),
        "gas": d.get("gas"), "light": d.get("ldr"),
        "sound": sound_detected, "sound_value": sound_value,
        "motor1": int(d.get("m1", 0) or 0), "motor2": int(d.get("m2", 0) or 0),
        "relay1": bool(d.get("r1", 0)), "relay2": bool(d.get("r2", 0)),
        "mode": d.get("mode", "auto"), "dht_ok": d.get("t") is not None,
        "cfg": d.get("cfg"), "uptime": d.get("up"), "rssi": d.get("rssi"),
    }
    rec["comfort"], rec["factors"] = comfort(rec)
    prev = ds.latest
    ds.latest, ds.last_seen = rec, now

    if not ds.online:
        ds.online = True
        await add_event(device_id, "koneksi", f"{device_id} terhubung")
        await broadcast({"type": "presence", "device_id": device_id, "online": True})
    await broadcast({"type": "data", "device_id": device_id, "data": rec})
    await detect_events(device_id, prev, rec)

    # sinkron ulang ambang batas (mis. setelah ESP32 reboot)
    cur = rec.get("cfg") or {}
    diff = {k: v for k, v in ds.saved_cfg.items()
            if cur.get(k) is None or abs(float(cur[k]) - float(v)) > 1e-6}
    if diff and now - ds.last_resync > 10:
        ds.last_resync = now
        try:
            await asyncio.to_thread(publish, device_id, {"cfg": diff})
            log.info("sinkron cfg ke %s: %s", device_id, diff)
        except Exception as e:
            log.warning("sinkron cfg gagal: %s", e)

    if now - ds.last_store >= STORE_INTERVAL - 0.05:
        ds.last_store = now
        try:
            await state.pool.execute(
                """INSERT INTO readings(device_id,temperature,humidity,gas,light,sound,sound_value,
                   motor1,motor2,relay1,relay2,mode,dht_ok,comfort)
                   VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)""",
                device_id, rec["temperature"], rec["humidity"], rec["gas"], rec["light"],
                rec["sound"], rec["sound_value"], rec["motor1"], rec["motor2"], rec["relay1"],
                rec["relay2"], rec["mode"], rec["dht_ok"], rec["comfort"])
        except Exception as e:
            log.warning("gagal simpan reading: %s", e)

    if now - ds.last_db_seen >= 10:
        ds.last_db_seen = now
        try:
            await state.pool.execute(
                "UPDATE devices SET last_seen=now(), last_rssi=$2, updated_at=now() WHERE device_id=$1",
                device_id, rec["rssi"])
        except Exception as e:
            log.warning("gagal update last_seen: %s", e)


def _payload_bytes(sample) -> bytes:
    p = sample.payload
    return p.to_bytes() if hasattr(p, "to_bytes") else bytes(p)


def on_sample(sample):
    try:
        key_expr = str(sample.key_expr)
        data = json.loads(_payload_bytes(sample))
        if not isinstance(data, dict):
            return
    except Exception as e:
        log.warning("payload tidak valid: %s", e)
        return

    device_id = str(data.get("device_id") or "").strip().lower()
    legacy = False
    if not device_id:
        parts = key_expr.split("/")
        if len(parts) >= 3 and parts[-1] == "data" and parts[-2] not in ("+", "*", "**"):
            device_id = parts[-2].strip().lower()
        else:
            device_id = DEFAULT_DEVICE_ID
            legacy = True
    if not valid_device_id(device_id):
        log.warning("device_id tidak valid: %r (topik %s)", device_id, key_expr)
        return
    if state.loop is None:
        return
    asyncio.run_coroutine_threadsafe(handle_data(device_id, data, legacy), state.loop)


def zenoh_worker():
    while not state.stop.is_set():
        session = None
        subs = []
        try:
            conf = zenoh.Config()
            conf.insert_json5("mode", '"client"')
            conf.insert_json5("connect/endpoints", json.dumps([ZENOH_ENDPOINT]))
            session = zenoh.open(conf)
            subs.append(session.declare_subscriber(TOPIC_DATA_PATTERN, on_sample))
            if TOPIC_DATA and TOPIC_DATA != TOPIC_DATA_PATTERN:
                subs.append(session.declare_subscriber(TOPIC_DATA, on_sample))
            state.session, state.zenoh_ok = session, True
            log.info("Zenoh terhubung ke %s, subscribe '%s' + '%s'",
                     ZENOH_ENDPOINT, TOPIC_DATA_PATTERN, TOPIC_DATA)
            while not state.stop.is_set():
                time.sleep(1)
        except Exception as e:
            log.warning("Zenoh error: %s (coba lagi 3 dtk)", e)
            time.sleep(3)
        finally:
            state.zenoh_ok, state.session = False, None
            for sub in subs:
                try:
                    sub.undeclare()
                except Exception:
                    pass
            try:
                if session:
                    session.close()
            except Exception:
                pass


async def watchdog():
    while True:
        await asyncio.sleep(3)
        now = time.time()
        for ds in list(state.devices.values()):
            if ds.online and now - ds.last_seen > OFFLINE_AFTER:
                ds.online = False
                await add_event(ds.device_id, "koneksi", f"{ds.device_id} terputus")
                await broadcast({"type": "presence", "device_id": ds.device_id, "online": False})


async def retention():
    while True:
        try:
            await state.pool.execute(
                "DELETE FROM readings WHERE ts < now() - make_interval(days => $1)", RETENTION_DAYS)
            await state.pool.execute(
                "DELETE FROM events WHERE ts < now() - make_interval(days => $1)", RETENTION_DAYS)
        except Exception as e:
            log.warning("retention: %s", e)
        await asyncio.sleep(3600)


async def ensure_default_device():
    row = await state.pool.fetchrow(
        "SELECT device_id, name, location, pairing_hash, auth_token FROM devices WHERE device_id=$1", DEFAULT_DEVICE_ID)
    if row and row["auth_token"]:
        tok = row["auth_token"]
        ph = row["pairing_hash"] or hash_key(tok)
    else:
        if DEVICE_KEY and DEVICE_KEY != "ganti_pairing_key_2026":
            tok = DEVICE_KEY
        else:
            tok = f"sr_tok_{secrets.token_hex(8)}"
        ph = hash_key(tok)

    await state.pool.execute(
        """INSERT INTO devices(device_id,name,location,pairing_hash,auth_token)
           VALUES($1,$2,$3,$4,$5)
           ON CONFLICT (device_id) DO UPDATE SET
             name = CASE WHEN devices.name IS NULL OR devices.name = ''
                         THEN EXCLUDED.name ELSE devices.name END,
             location = COALESCE(devices.location, EXCLUDED.location),
             pairing_hash = COALESCE(devices.pairing_hash, EXCLUDED.pairing_hash),
             auth_token = COALESCE(devices.auth_token, EXCLUDED.auth_token),
             updated_at = now()""",
        DEFAULT_DEVICE_ID, DEFAULT_DEVICE_NAME, DEFAULT_DEVICE_LOCATION or None, ph, tok)


async def device_summaries():
    rows = await state.pool.fetch(
        """SELECT device_id,name,location,enabled,last_seen,last_rssi,created_at,auth_token
           FROM devices ORDER BY device_id""")
    out = []
    for r in rows:
        dev_id = r["device_id"]
        ds = state.devices.get(dev_id)
        latest_val = ds.latest if ds else None
        if not latest_val:
            last_row = await state.pool.fetchrow(
                """SELECT extract(epoch FROM ts) as ts, temperature, humidity, gas, light, sound, sound_value,
                          motor1, motor2, relay1, relay2, mode, dht_ok, comfort
                   FROM readings WHERE device_id=$1 ORDER BY ts DESC LIMIT 1""", dev_id)
            if last_row:
                latest_val = {
                    "device_id": dev_id,
                    "ts": float(last_row["ts"]),
                    "temperature": round(float(last_row["temperature"]), 1) if last_row["temperature"] is not None else None,
                    "humidity": round(float(last_row["humidity"]), 1) if last_row["humidity"] is not None else None,
                    "gas": last_row["gas"],
                    "light": last_row["light"],
                    "sound": bool(last_row["sound"]),
                    "sound_value": last_row["sound_value"],
                    "motor1": int(last_row["motor1"] or 0),
                    "motor2": int(last_row["motor2"] or 0),
                    "relay1": bool(last_row["relay1"]),
                    "relay2": bool(last_row["relay2"]),
                    "mode": last_row["mode"] or "auto",
                    "comfort": int(last_row["comfort"] or 0),
                    "factors": {},
                }
        if ds and ds.last_seen:
            last_seen = ds.last_seen
        elif r["last_seen"]:
            last_seen = r["last_seen"].timestamp()
        elif latest_val and latest_val.get("ts"):
            last_seen = latest_val["ts"]
        else:
            last_seen = 0
        tok = r["auth_token"] or ""
        out.append({
            "device_id": dev_id,
            "name": r["name"] or dev_id,
            "location": r["location"],
            "auth_token": tok,
            "device_key": tok,
            "enabled": r["enabled"],
            "online": bool(ds and ds.online),
            "last_seen": last_seen,
            "last_rssi": r["last_rssi"],
            "latest": latest_val,
            "topic_data": TOPIC_DATA_TEMPLATE.format(device_id=dev_id),
            "topic_cmd": TOPIC_CMD_TEMPLATE.format(device_id=dev_id),
        })
    return out


@asynccontextmanager
async def lifespan(app: FastAPI):
    state.loop = asyncio.get_running_loop()
    for i in range(15):
        try:
            state.pool = await asyncpg.create_pool(**DB, min_size=1, max_size=5)
            break
        except Exception as e:
            log.warning("menunggu PostgreSQL (%s) %s", i + 1, e)
            await asyncio.sleep(2)
    else:
        raise RuntimeError("PostgreSQL tidak bisa dihubungi")
    await state.pool.execute(SCHEMA)
    await state.pool.execute("ALTER TABLE devices ADD COLUMN IF NOT EXISTS auth_token TEXT")
    await ensure_default_device()

    # Pastikan setiap perangkat memiliki Auth Token unik sendiri (ala Blynk Auth Token)
    all_devs = await state.pool.fetch("SELECT device_id, auth_token FROM devices ORDER BY created_at")
    used_tokens = set()
    for d_row in all_devs:
        d_id = d_row["device_id"]
        d_tok = d_row["auth_token"]
        if not d_tok or d_tok in used_tokens or d_tok == "ganti_pairing_key_2026":
            new_tok = f"sr_tok_{secrets.token_hex(8)}"
            while new_tok in used_tokens:
                new_tok = f"sr_tok_{secrets.token_hex(8)}"
            used_tokens.add(new_tok)
            await state.pool.execute(
                "UPDATE devices SET auth_token=$1, pairing_hash=$2, updated_at=now() WHERE device_id=$3",
                new_tok, hash_key(new_tok), d_id)
            log.info("Token unik dibuat untuk %s: %s", d_id, new_tok)
        else:
            used_tokens.add(d_tok)

    # migrasi pengaturan lama (tabel settings) ke perangkat default
    row = await state.pool.fetchrow("SELECT value FROM settings WHERE key='cfg'")
    if row:
        await state.pool.execute(
            """INSERT INTO device_settings(device_id,key,value) VALUES($1,'cfg',$2::jsonb)
               ON CONFLICT (device_id,key) DO NOTHING""",
            DEFAULT_DEVICE_ID, row["value"])

    ds = get_device(DEFAULT_DEVICE_ID)
    ds.saved_cfg = await load_saved_cfg(DEFAULT_DEVICE_ID)
    ds.loaded_cfg = True

    threading.Thread(target=zenoh_worker, daemon=True, name="zenoh").start()
    tasks = [asyncio.create_task(watchdog()), asyncio.create_task(retention())]
    yield
    state.stop.set()
    for t in tasks:
        t.cancel()
    await state.pool.close()


app = FastAPI(title="Smart Room Comfort Mapping", lifespan=lifespan)


@app.middleware("http")
async def add_no_cache_header(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --------------------------------------------------------------------------- REST
class Cfg(BaseModel):
    temp: Optional[float] = Field(None, ge=10, le=60)
    hum: Optional[float] = Field(None, ge=10, le=100)
    gas: Optional[int] = Field(None, ge=0, le=4095)
    ldr: Optional[int] = Field(None, ge=0, le=4095)
    snd: Optional[int] = Field(None, ge=0, le=4095)
    sp1: Optional[int] = Field(None, ge=0, le=255)
    sp2: Optional[int] = Field(None, ge=0, le=255)


class Cmd(BaseModel):
    mode: Optional[Literal["auto", "manual"]] = None
    m1: Optional[int] = Field(None, ge=0, le=255)
    m2: Optional[int] = Field(None, ge=0, le=255)
    r1: Optional[int] = Field(None, ge=0, le=1)
    r2: Optional[int] = Field(None, ge=0, le=1)
    cfg: Optional[Cfg] = None


class DeviceIn(BaseModel):
    device_id: str
    name: Optional[str] = None
    location: Optional[str] = None
    key: Optional[str] = None
    token: Optional[str] = None


class DevicePatch(BaseModel):
    name: Optional[str] = None
    location: Optional[str] = None
    enabled: Optional[bool] = None
    new_key: Optional[str] = None
    new_token: Optional[str] = None


@app.get("/api/status")
async def status(device_id: str = Query(DEFAULT_DEVICE_ID)):
    device_id = check_device_id(device_id)
    ds = get_device(device_id)
    return {
        "device_id": device_id,
        "online": ds.online,
        "zenoh": state.zenoh_ok,
        "last_seen": ds.last_seen,
        "endpoint": ZENOH_ENDPOINT,
        "topic_pattern": TOPIC_DATA_PATTERN,
        "topic_data": TOPIC_DATA_TEMPLATE.format(device_id=device_id),
        "topic_cmd": TOPIC_CMD_TEMPLATE.format(device_id=device_id),
        "server_time": time.time(),
        "devices_online": sum(1 for d in state.devices.values() if d.online),
    }


def get_network_ips() -> dict:
    local_ip = env("LOCAL_IP", "10.219.1.244")
    tailscale_ip = ""
    try:
        import subprocess
        res = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=1)
        ips = [ip for ip in res.stdout.split() if ":" not in ip]

        # 1. Tailscale: selalu berawalan 100. (Carrier-Grade NAT 100.64.0.0/10)
        ts_ips = [ip for ip in ips if ip.startswith("100.")]
        if ts_ips:
            tailscale_ip = ts_ips[0]

        # 2. Wi-Fi Lokal LAN: utamakan IP yang berawalan 10. (jaringan LAN lokal)
        lan_10 = [ip for ip in ips if ip.startswith("10.")]
        lan_other = [ip for ip in ips if not ip.startswith("100.") and not ip.startswith("127.")]
        if lan_10:
            local_ip = lan_10[0]
        elif lan_other:
            local_ip = lan_other[0]
    except Exception:
        pass
    try:
        import subprocess
        res = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=1)
        tip = res.stdout.strip()
        if tip:
            tailscale_ip = tip
    except Exception:
        pass
    return {"local_ip": local_ip, "tailscale_ip": tailscale_ip, "zenoh_port": int(env("ZENOH_PORT", "7447"))}


@app.get("/api/network")
async def network_info():
    return get_network_ips()


@app.get("/api/db/overview")
async def db_overview(limit: int = Query(15, ge=1, le=100)):
    """Snapshot database untuk halaman Database (tabel, topik, payload, ESP)."""
    db_info = await state.pool.fetchrow(
        """SELECT current_database() AS name,
                  current_setting('server_version') AS version,
                  current_setting('TimeZone') AS timezone,
                  pg_size_pretty(pg_database_size(current_database())) AS size,
                  pg_database_size(current_database()) AS size_bytes""")

    table_rows = await state.pool.fetch(
        """SELECT c.relname AS name,
                  pg_total_relation_size(c.oid) AS size_bytes,
                  pg_size_pretty(pg_total_relation_size(c.oid)) AS size
           FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind = 'r'
           ORDER BY c.relname""")
    column_rows = await state.pool.fetch(
        """SELECT table_name, column_name, data_type
           FROM information_schema.columns
           WHERE table_schema = 'public'
           ORDER BY table_name, ordinal_position""")
    columns_by_table: dict = {}
    for col in column_rows:
        columns_by_table.setdefault(col["table_name"], []).append(
            {"name": col["column_name"], "type": col["data_type"]})

    tables = []
    total_rows = 0
    for t in table_rows:
        name = t["name"]
        ident = '"' + name.replace('"', '""') + '"'
        row_count = int(await state.pool.fetchval(f"SELECT count(*) FROM {ident}") or 0)
        total_rows += row_count
        tables.append({
            "name": name,
            "rows": row_count,
            "size": t["size"],
            "size_bytes": int(t["size_bytes"] or 0),
            "columns": columns_by_table.get(name, []),
        })

    devices_list = await device_summaries()
    reading_counts = {
        r["device_id"]: int(r["n"])
        for r in await state.pool.fetch(
            "SELECT device_id, count(*) AS n FROM readings GROUP BY device_id")
    }
    event_counts = {
        r["device_id"]: int(r["n"])
        for r in await state.pool.fetch(
            "SELECT device_id, count(*) AS n FROM events GROUP BY device_id")
    }
    for dev in devices_list:
        dev["readings_count"] = reading_counts.get(dev["device_id"], 0)
        dev["events_count"] = event_counts.get(dev["device_id"], 0)

    reading_rows = await state.pool.fetch(
        """SELECT r.id, extract(epoch FROM r.ts) AS ts, r.device_id,
                  COALESCE(d.name, r.device_id) AS device_name,
                  r.temperature, r.humidity, r.gas, r.light, r.sound, r.sound_value,
                  r.motor1, r.motor2, r.relay1, r.relay2, r.mode, r.comfort
           FROM readings r
           LEFT JOIN devices d ON d.device_id = r.device_id
           ORDER BY r.ts DESC
           LIMIT $1""", limit)
    readings_out = [{
        "id": int(x["id"]),
        "ts": float(x["ts"]),
        "device_id": x["device_id"],
        "device_name": x["device_name"],
        "temperature": None if x["temperature"] is None else round(float(x["temperature"]), 1),
        "humidity": None if x["humidity"] is None else round(float(x["humidity"]), 1),
        "gas": x["gas"],
        "light": x["light"],
        "sound": bool(x["sound"]),
        "sound_value": x["sound_value"],
        "motor1": int(x["motor1"] or 0),
        "motor2": int(x["motor2"] or 0),
        "relay1": bool(x["relay1"]),
        "relay2": bool(x["relay2"]),
        "mode": x["mode"] or "auto",
        "comfort": None if x["comfort"] is None else int(x["comfort"]),
    } for x in reading_rows]

    event_rows = await state.pool.fetch(
        """SELECT id, extract(epoch FROM ts) AS ts, device_id, kind, message
           FROM events ORDER BY ts DESC LIMIT $1""", limit)
    events_out = [{
        "id": int(x["id"]),
        "ts": float(x["ts"]),
        "device_id": x["device_id"],
        "kind": x["kind"],
        "message": x["message"],
    } for x in event_rows]

    setting_rows = await state.pool.fetch(
        """SELECT device_id, key, value::text AS value, extract(epoch FROM updated_at) AS updated_at
           FROM device_settings ORDER BY device_id, key""")
    settings_out = []
    for x in setting_rows:
        try:
            value = json.loads(x["value"])
        except Exception:
            value = x["value"]
        settings_out.append({
            "device_id": x["device_id"],
            "key": x["key"],
            "value": value,
            "updated_at": None if x["updated_at"] is None else float(x["updated_at"]),
        })

    table_rows_map = {t["name"]: t["rows"] for t in tables}
    net = get_network_ips()
    locator_local = f"tcp/{net['local_ip']}:{net['zenoh_port']}"
    locator_tailscale = f"tcp/{net['tailscale_ip']}:{net['zenoh_port']}" \
        if net["tailscale_ip"] else None

    return {
        "generated_at": time.time(),
        "db": {
            "name": db_info["name"],
            "host": DB["host"],
            "port": DB["port"],
            "version": db_info["version"],
            "timezone": db_info["timezone"],
            "size": db_info["size"],
            "size_bytes": int(db_info["size_bytes"]),
        },
        "counts": {
            "tables": len(tables),
            "rows_total": total_rows,
            "devices": len(devices_list),
            "devices_online": sum(1 for d in devices_list if d["online"]),
            "readings": table_rows_map.get("readings", 0),
            "events": table_rows_map.get("events", 0),
            "device_settings": table_rows_map.get("device_settings", 0),
        },
        "tables": tables,
        "devices": devices_list,
        "readings": readings_out,
        "events": events_out,
        "settings": settings_out,
        "topics": {
            "prefix": TOPIC_PREFIX,
            "data_pattern": TOPIC_DATA_PATTERN,
            "data_template": TOPIC_DATA_TEMPLATE,
            "cmd_template": TOPIC_CMD_TEMPLATE,
            "legacy_data": TOPIC_DATA,
            "legacy_cmd": TOPIC_CMD,
            "backend_endpoint": ZENOH_ENDPOINT,
            "locator_local": locator_local,
            "locator_tailscale": locator_tailscale,
            "zenoh_connected": state.zenoh_ok,
        },
        "payload": {
            "fields": PAYLOAD_FIELDS,
            "example_data": {
                "device_id": DEFAULT_DEVICE_ID,
                "key": "sr_tok_xxxxxxxxxxxxxxxx",
                "t": 26.4, "h": 61.7, "gas": 509, "ldr": 459, "snd": 0, "snd_val": 420,
                "m1": 0, "m2": 0, "r1": 0, "r2": 1, "mode": "auto",
                "cfg": {"temp": 30, "hum": 75, "gas": 1800, "ldr": 1500, "snd": 1800, "sp1": 180, "sp2": 180},
                "up": 652, "rssi": -63,
            },
            "example_cmd": {
                "device_id": DEFAULT_DEVICE_ID,
                "mode": "manual", "m1": 120, "m2": 0, "r1": 1, "r2": 0,
            },
        },
    }


SHEET_TABLES = {
    "readings": {
        "pk_fields": ["id"],
        "columns": [
            {"key": "id", "label": "ID", "type": "int", "sql": "r.id", "editable": False},
            {"key": "ts_wib", "label": "Waktu (WIB)", "type": "text", "sql": "r.ts", "editable": True},
            {"key": "device_id", "label": "ID Perangkat", "type": "text", "sql": "r.device_id", "editable": True},
            {"key": "device_name", "label": "Nama Ruangan", "type": "text", "sql": "COALESCE(d.name, r.device_id)", "editable": False},
            {"key": "location", "label": "Lokasi", "type": "text", "sql": "COALESCE(d.location, '-')", "editable": False},
            {"key": "temperature", "label": "Suhu (°C)", "type": "num", "sql": "r.temperature", "editable": True},
            {"key": "humidity", "label": "Kelembapan (%)", "type": "num", "sql": "r.humidity", "editable": True},
            {"key": "dht_ok", "label": "Status DHT", "type": "text", "sql": "r.dht_ok", "editable": True},
            {"key": "gas", "label": "Gas MQ-2 (ADC)", "type": "int", "sql": "r.gas", "editable": True},
            {"key": "light", "label": "Cahaya LDR (ADC)", "type": "int", "sql": "r.light", "editable": True},
            {"key": "sound_value", "label": "Suara CZN-15E (ADC)", "type": "int", "sql": "r.sound_value", "editable": True},
            {"key": "sound", "label": "Deteksi Suara", "type": "bool", "sql": "r.sound", "editable": True},
            {"key": "motor1", "label": "Motor 1 (PWM)", "type": "int", "sql": "r.motor1", "editable": True},
            {"key": "motor2", "label": "Motor 2 (PWM)", "type": "int", "sql": "r.motor2", "editable": True},
            {"key": "relay1", "label": "Relay 1 (Gas)", "type": "bool", "sql": "r.relay1", "editable": True},
            {"key": "relay2", "label": "Relay 2 (Lampu)", "type": "bool", "sql": "r.relay2", "editable": True},
            {"key": "mode", "label": "Mode", "type": "text", "sql": "r.mode", "editable": True},
            {"key": "comfort", "label": "Skor Kenyamanan", "type": "int", "sql": "r.comfort", "editable": True},
            {"key": "ts_iso", "label": "Timestamp ISO", "type": "text", "sql": "r.ts", "editable": True},
        ],
        "default_sort": "ts_wib",
        "default_dir": "desc",
    },
    "events": {
        "pk_fields": ["id"],
        "columns": [
            {"key": "id", "label": "ID", "type": "int", "sql": "e.id", "editable": False},
            {"key": "ts_wib", "label": "Waktu (WIB)", "type": "text", "sql": "e.ts", "editable": True},
            {"key": "device_id", "label": "ID Perangkat", "type": "text", "sql": "e.device_id", "editable": True},
            {"key": "device_name", "label": "Nama Ruangan", "type": "text", "sql": "COALESCE(d.name, e.device_id)", "editable": False},
            {"key": "kind", "label": "Jenis", "type": "text", "sql": "e.kind", "editable": True},
            {"key": "message", "label": "Pesan", "type": "text", "sql": "e.message", "editable": True},
            {"key": "ts_iso", "label": "Timestamp ISO", "type": "text", "sql": "e.ts", "editable": True},
        ],
        "default_sort": "ts_wib",
        "default_dir": "desc",
    },
    "devices": {
        "pk_fields": ["device_id"],
        "columns": [
            {"key": "device_id", "label": "ID Perangkat", "type": "text", "sql": "device_id", "editable": False},
            {"key": "name", "label": "Nama Ruangan", "type": "text", "sql": "name", "editable": True},
            {"key": "location", "label": "Lokasi", "type": "text", "sql": "location", "editable": True},
            {"key": "enabled", "label": "Aktif", "type": "bool", "sql": "enabled", "editable": True},
            {"key": "auth_token", "label": "Auth Token", "type": "text", "sql": "auth_token", "editable": True},
            {"key": "last_rssi", "label": "RSSI (dBm)", "type": "int", "sql": "last_rssi", "editable": True},
            {"key": "last_seen_wib", "label": "Terakhir Terlihat", "type": "text", "sql": "last_seen", "editable": False},
            {"key": "readings_count", "label": "Jumlah Readings", "type": "int", "sql": "readings_count", "editable": False},
            {"key": "created_at_wib", "label": "Dibuat", "type": "text", "sql": "created_at", "editable": False},
        ],
        "default_sort": "device_id",
        "default_dir": "asc",
    },
    "device_settings": {
        "pk_fields": ["device_id", "key"],
        "columns": [
            {"key": "device_id", "label": "ID Perangkat", "type": "text", "sql": "device_id", "editable": False},
            {"key": "key", "label": "Kunci", "type": "text", "sql": "key", "editable": False},
            {"key": "value", "label": "Nilai (JSONB)", "type": "text", "sql": "value::text", "editable": True},
            {"key": "updated_at_wib", "label": "Diperbarui", "type": "text", "sql": "updated_at", "editable": False},
        ],
        "default_sort": "device_id",
        "default_dir": "asc",
    },
}


def _fmt_dt(dt):
    if dt is None:
        return ("", "")
    local_dt = dt.astimezone()
    return (local_dt.strftime("%Y-%m-%d %H:%M:%S"), local_dt.isoformat(timespec="seconds"))


async def _fetch_sheet_data(
    table: Literal["readings", "events", "devices", "device_settings"],
    device_id: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
    q: Optional[str],
    sort_by: Optional[str],
    sort_dir: Literal["asc", "desc"],
    limit: Optional[int],
    offset: int,
):
    """Ambil data tabel untuk mode spreadsheet (paginasi atau ekspor penuh)."""
    spec = SHEET_TABLES[table]
    col_map = {c["key"]: c for c in spec["columns"]}
    active_sort = sort_by if sort_by in col_map else spec["default_sort"]
    active_dir = sort_dir if sort_by in col_map else (sort_dir or spec["default_dir"])
    if sort_by is None:
        active_dir = spec["default_dir"]
    order_sql = f"{col_map[active_sort]['sql']} {'ASC' if active_dir == 'asc' else 'DESC'} NULLS LAST"

    table_counts = {
        "readings": int(await state.pool.fetchval("SELECT count(*) FROM readings") or 0),
        "events": int(await state.pool.fetchval("SELECT count(*) FROM events") or 0),
        "devices": int(await state.pool.fetchval("SELECT count(*) FROM devices") or 0),
        "device_settings": int(await state.pool.fetchval("SELECT count(*) FROM device_settings") or 0),
    }

    dev_filter = (device_id or "").strip()
    if dev_filter.lower() in ("", "all", "semua", "*"):
        dev_filter = ""
    else:
        dev_filter = check_device_id(dev_filter)

    dt_start = parse_date_param(start_date, is_end=False)
    dt_end = parse_date_param(end_date, is_end=True)
    search_q = (q or "").strip()

    clauses = []
    params = []

    if table == "readings":
        if dev_filter:
            params.append(dev_filter)
            clauses.append(f"r.device_id = ${len(params)}")
        if dt_start is not None:
            params.append(dt_start)
            clauses.append(f"r.ts >= ${len(params)}")
        if dt_end is not None:
            params.append(dt_end)
            clauses.append(f"r.ts <= ${len(params)}")
        if search_q:
            params.append(f"%{search_q}%")
            p = f"${len(params)}"
            clauses.append(
                f"(r.device_id ILIKE {p} OR COALESCE(d.name,'') ILIKE {p} OR COALESCE(d.location,'') ILIKE {p} "
                f"OR COALESCE(r.mode,'') ILIKE {p} OR r.id::text ILIKE {p} OR COALESCE(r.temperature::text,'') ILIKE {p} "
                f"OR COALESCE(r.gas::text,'') ILIKE {p} OR COALESCE(r.sound_value::text,'') ILIKE {p})"
            )
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        filtered_total = int(await state.pool.fetchval(
            f"SELECT count(*) FROM readings r LEFT JOIN devices d ON d.device_id = r.device_id {where_sql}",
            *params,
        ) or 0)
        limit_sql = ""
        fetch_params = list(params)
        if limit is not None:
            fetch_params.extend([limit, offset])
            limit_sql = f"LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
        db_rows = await state.pool.fetch(
            f"""SELECT r.id, r.ts, r.device_id, COALESCE(d.name, r.device_id) AS device_name,
                       COALESCE(d.location, '-') AS location,
                       r.temperature, r.humidity, r.dht_ok, r.gas, r.light, r.sound, r.sound_value,
                       r.motor1, r.motor2, r.relay1, r.relay2, r.mode, r.comfort
                FROM readings r
                LEFT JOIN devices d ON d.device_id = r.device_id
                {where_sql}
                ORDER BY {order_sql}, r.id DESC
                {limit_sql}""",
            *fetch_params,
        )
        rows = []
        for x in db_rows:
            ts_wib, ts_iso = _fmt_dt(x["ts"])
            rows.append({
                "id": int(x["id"]),
                "ts_wib": ts_wib,
                "device_id": x["device_id"],
                "device_name": x["device_name"],
                "location": x["location"],
                "temperature": None if x["temperature"] is None else round(float(x["temperature"]), 1),
                "humidity": None if x["humidity"] is None else round(float(x["humidity"]), 1),
                "dht_ok": "Normal" if x["dht_ok"] else "Error",
                "gas": x["gas"],
                "light": x["light"],
                "sound_value": x["sound_value"],
                "sound": "Ya" if x["sound"] else "Tidak",
                "motor1": int(x["motor1"] or 0),
                "motor2": int(x["motor2"] or 0),
                "relay1": "ON" if x["relay1"] else "OFF",
                "relay2": "ON" if x["relay2"] else "OFF",
                "mode": "Otomatis" if x["mode"] == "auto" else "Manual",
                "comfort": x["comfort"],
                "ts_iso": ts_iso,
            })

    elif table == "events":
        if dev_filter:
            params.append(dev_filter)
            clauses.append(f"e.device_id = ${len(params)}")
        if dt_start is not None:
            params.append(dt_start)
            clauses.append(f"e.ts >= ${len(params)}")
        if dt_end is not None:
            params.append(dt_end)
            clauses.append(f"e.ts <= ${len(params)}")
        if search_q:
            params.append(f"%{search_q}%")
            p = f"${len(params)}"
            clauses.append(
                f"(COALESCE(e.device_id,'') ILIKE {p} OR COALESCE(d.name,'') ILIKE {p} "
                f"OR COALESCE(e.kind,'') ILIKE {p} OR COALESCE(e.message,'') ILIKE {p} OR e.id::text ILIKE {p})"
            )
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        filtered_total = int(await state.pool.fetchval(
            f"SELECT count(*) FROM events e LEFT JOIN devices d ON d.device_id = e.device_id {where_sql}",
            *params,
        ) or 0)
        limit_sql = ""
        fetch_params = list(params)
        if limit is not None:
            fetch_params.extend([limit, offset])
            limit_sql = f"LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
        db_rows = await state.pool.fetch(
            f"""SELECT e.id, e.ts, e.device_id, COALESCE(d.name, e.device_id) AS device_name, e.kind, e.message
                FROM events e
                LEFT JOIN devices d ON d.device_id = e.device_id
                {where_sql}
                ORDER BY {order_sql}, e.id DESC
                {limit_sql}""",
            *fetch_params,
        )
        rows = []
        for x in db_rows:
            ts_wib, ts_iso = _fmt_dt(x["ts"])
            rows.append({
                "id": int(x["id"]),
                "ts_wib": ts_wib,
                "device_id": x["device_id"] or "-",
                "device_name": x["device_name"] or "-",
                "kind": x["kind"] or "-",
                "message": x["message"] or "",
                "ts_iso": ts_iso,
            })

    elif table == "devices":
        if dev_filter:
            params.append(dev_filter)
            clauses.append(f"device_id = ${len(params)}")
        if search_q:
            params.append(f"%{search_q}%")
            p = f"${len(params)}"
            clauses.append(
                f"(device_id ILIKE {p} OR COALESCE(name,'') ILIKE {p} OR COALESCE(location,'') ILIKE {p} OR COALESCE(auth_token,'') ILIKE {p})"
            )
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        filtered_total = int(await state.pool.fetchval(
            f"SELECT count(*) FROM devices {where_sql}", *params) or 0)
        limit_sql = ""
        fetch_params = list(params)
        if limit is not None:
            fetch_params.extend([limit, offset])
            limit_sql = f"LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
        db_rows = await state.pool.fetch(
            f"""SELECT * FROM (
                  SELECT d.device_id, d.name, d.location, d.enabled, d.auth_token, d.last_rssi,
                         d.last_seen, d.created_at,
                         (SELECT count(*) FROM readings r WHERE r.device_id = d.device_id) AS readings_count
                  FROM devices d
                ) sub
                {where_sql}
                ORDER BY {order_sql}
                {limit_sql}""",
            *fetch_params,
        )
        rows = []
        for x in db_rows:
            ls_wib, _ = _fmt_dt(x["last_seen"])
            ca_wib, _ = _fmt_dt(x["created_at"])
            rows.append({
                "device_id": x["device_id"],
                "name": x["name"],
                "location": x["location"] or "-",
                "enabled": "Ya" if x["enabled"] else "Tidak",
                "auth_token": x["auth_token"] or "-",
                "last_rssi": x["last_rssi"],
                "last_seen_wib": ls_wib or "Belum pernah",
                "readings_count": int(x["readings_count"] or 0),
                "created_at_wib": ca_wib,
            })

    else:  # device_settings
        if dev_filter:
            params.append(dev_filter)
            clauses.append(f"device_id = ${len(params)}")
        if search_q:
            params.append(f"%{search_q}%")
            p = f"${len(params)}"
            clauses.append(f"(device_id ILIKE {p} OR key ILIKE {p} OR value::text ILIKE {p})")
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        filtered_total = int(await state.pool.fetchval(
            f"SELECT count(*) FROM device_settings {where_sql}", *params) or 0)
        limit_sql = ""
        fetch_params = list(params)
        if limit is not None:
            fetch_params.extend([limit, offset])
            limit_sql = f"LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
        db_rows = await state.pool.fetch(
            f"""SELECT device_id, key, value::text AS value, updated_at
                FROM device_settings
                {where_sql}
                ORDER BY {order_sql}
                {limit_sql}""",
            *fetch_params,
        )
        rows = []
        for x in db_rows:
            up_wib, _ = _fmt_dt(x["updated_at"])
            rows.append({
                "device_id": x["device_id"],
                "key": x["key"],
                "value": x["value"],
                "updated_at_wib": up_wib,
            })

    return {
        "table": table,
        "pk_fields": spec["pk_fields"],
        "total": table_counts[table],
        "filtered_total": filtered_total,
        "table_counts": table_counts,
        "limit": limit if limit is not None else filtered_total,
        "offset": offset,
        "sort_by": active_sort,
        "sort_dir": active_dir,
        "columns": [
            {"key": c["key"], "label": c["label"], "type": c["type"], "editable": bool(c.get("editable"))}
            for c in spec["columns"]
        ],
        "rows": rows,
    }


@app.get("/api/db/sheet")
async def db_sheet(
    table: Literal["readings", "events", "devices", "device_settings"] = Query("readings"),
    device_id: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    sort_by: Optional[str] = Query(None),
    sort_dir: Literal["asc", "desc"] = Query("desc"),
    limit: int = Query(250, ge=1, le=2000),
    offset: int = Query(0, ge=0),
):
    """Endpoint spreadsheet lengkap dengan filter, pencarian, sort, dan paginasi."""
    return await _fetch_sheet_data(
        table, device_id, start_date, end_date, q, sort_by, sort_dir, limit, offset
    )


@app.get("/api/db/sheet.csv")
async def db_sheet_csv(
    table: Literal["readings", "events", "devices", "device_settings"] = Query("readings"),
    device_id: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    sort_by: Optional[str] = Query(None),
    sort_dir: Literal["asc", "desc"] = Query("desc"),
):
    """Ekspor CSV penuh untuk tabel aktif di Mode Sheet sesuai filter & urutan."""
    data = await _fetch_sheet_data(
        table, device_id, start_date, end_date, q, sort_by, sort_dir, None, 0
    )
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf)
    cols = data["columns"]
    w.writerow([c["label"] for c in cols])
    for row in data["rows"]:
        w.writerow(["" if row.get(c["key"]) is None else row.get(c["key"]) for c in cols])
    stamp = datetime.datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
    fname = f"smartroom_{table}_{stamp}.csv"
    return Response(
        content=buf.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


class SheetRowPatch(BaseModel):
    table: Literal["readings", "events", "devices", "device_settings"]
    pk: dict[str, Any]
    updates: dict[str, Any]


def _is_blank_cell(val: Any) -> bool:
    return val is None or (isinstance(val, str) and val.strip() in ("", "-", "–", "null", "NULL"))


def _parse_bool_cell(val: Any, field: str) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and val in (0, 1):
        return bool(val)
    s = str(val or "").strip().lower()
    if s in ("1", "true", "ya", "yes", "on", "normal", "aktif"):
        return True
    if s in ("0", "false", "tidak", "no", "off", "error", "nonaktif"):
        return False
    raise HTTPException(400, f"Nilai boolean tidak valid untuk '{field}': {val}")


def _parse_int_cell(val: Any, field: str, lo: Optional[int] = None, hi: Optional[int] = None) -> Optional[int]:
    if _is_blank_cell(val):
        return None
    try:
        n = int(round(float(str(val).strip().replace(",", "."))))
    except Exception:
        raise HTTPException(400, f"Nilai bilangan bulat tidak valid untuk '{field}': {val}")
    if lo is not None and n < lo:
        raise HTTPException(400, f"Nilai '{field}' minimal {lo}")
    if hi is not None and n > hi:
        raise HTTPException(400, f"Nilai '{field}' maksimal {hi}")
    return n


def _parse_float_cell(val: Any, field: str, lo: Optional[float] = None, hi: Optional[float] = None) -> Optional[float]:
    if _is_blank_cell(val):
        return None
    try:
        n = float(str(val).strip().replace(",", "."))
    except Exception:
        raise HTTPException(400, f"Nilai angka tidak valid untuk '{field}': {val}")
    if lo is not None and n < lo:
        raise HTTPException(400, f"Nilai '{field}' minimal {lo}")
    if hi is not None and n > hi:
        raise HTTPException(400, f"Nilai '{field}' maksimal {hi}")
    return n


def _parse_ts_cell(val: Any, field: str) -> datetime.datetime:
    s = str(val or "").strip()
    if not s:
        raise HTTPException(400, f"Timestamp '{field}' tidak boleh kosong")
    local_tz = datetime.datetime.now().astimezone().tzinfo
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=local_tz)
        return dt
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=local_tz)
        except Exception:
            continue
    raise HTTPException(400, f"Format tanggal/waktu tidak valid untuk '{field}': {val}")


def _parse_mode_cell(val: Any) -> str:
    s = str(val or "").strip().lower()
    if s in ("auto", "otomatis"):
        return "auto"
    if s in ("manual",):
        return "manual"
    raise HTTPException(400, f"Mode harus 'auto' (Otomatis) atau 'manual': {val}")


@app.patch("/api/db/sheet/row")
async def update_sheet_row(body: SheetRowPatch):
    """Edit satu baris pada tabel database dari Mode Sheet."""
    if not body.updates:
        raise HTTPException(400, "Tidak ada kolom yang diubah")

    table = body.table
    pk = body.pk or {}
    updates = body.updates
    set_parts: list[str] = []
    params: list[Any] = []

    def add_set(col_sql: str, val: Any, cast: str = ""):
        params.append(val)
        set_parts.append(f"{col_sql} = ${len(params)}{cast}")

    if table == "readings":
        row_id = _parse_int_cell(pk.get("id"), "id", lo=1)
        if row_id is None:
            raise HTTPException(400, "Primary key 'id' wajib diisi")
        ts_val = updates.get("ts_iso") if "ts_iso" in updates else updates.get("ts_wib")
        if "ts_iso" in updates or "ts_wib" in updates:
            add_set("ts", _parse_ts_cell(ts_val, "ts"))
        if "device_id" in updates:
            add_set("device_id", check_device_id(str(updates["device_id"])))
        if "temperature" in updates:
            add_set("temperature", _parse_float_cell(updates["temperature"], "temperature", -50, 150))
        if "humidity" in updates:
            add_set("humidity", _parse_float_cell(updates["humidity"], "humidity", 0, 100))
        if "dht_ok" in updates:
            add_set("dht_ok", _parse_bool_cell(updates["dht_ok"], "dht_ok"))
        if "gas" in updates:
            add_set("gas", _parse_int_cell(updates["gas"], "gas", 0, 10000))
        if "light" in updates:
            add_set("light", _parse_int_cell(updates["light"], "light", 0, 10000))
        if "sound_value" in updates:
            add_set("sound_value", _parse_int_cell(updates["sound_value"], "sound_value", 0, 10000))
        if "sound" in updates:
            add_set("sound", _parse_bool_cell(updates["sound"], "sound"))
        if "motor1" in updates:
            add_set("motor1", _parse_int_cell(updates["motor1"], "motor1", 0, 255) or 0)
        if "motor2" in updates:
            add_set("motor2", _parse_int_cell(updates["motor2"], "motor2", 0, 255) or 0)
        if "relay1" in updates:
            add_set("relay1", _parse_bool_cell(updates["relay1"], "relay1"))
        if "relay2" in updates:
            add_set("relay2", _parse_bool_cell(updates["relay2"], "relay2"))
        if "mode" in updates:
            add_set("mode", _parse_mode_cell(updates["mode"]))
        if "comfort" in updates:
            add_set("comfort", _parse_int_cell(updates["comfort"], "comfort", 0, 100))
        if not set_parts:
            raise HTTPException(400, "Tidak ada kolom valid yang dapat diubah pada tabel readings")
        params.append(row_id)
        res = await state.pool.execute(
            f"UPDATE readings SET {', '.join(set_parts)} WHERE id = ${len(params)}", *params
        )
        if res == "UPDATE 0":
            raise HTTPException(404, f"Baris readings id={row_id} tidak ditemukan")
        return {"ok": True, "table": table, "pk": {"id": row_id}}

    if table == "events":
        row_id = _parse_int_cell(pk.get("id"), "id", lo=1)
        if row_id is None:
            raise HTTPException(400, "Primary key 'id' wajib diisi")
        ts_val = updates.get("ts_iso") if "ts_iso" in updates else updates.get("ts_wib")
        if "ts_iso" in updates or "ts_wib" in updates:
            add_set("ts", _parse_ts_cell(ts_val, "ts"))
        if "device_id" in updates:
            add_set("device_id", check_device_id(str(updates["device_id"])))
        if "kind" in updates:
            add_set("kind", str(updates["kind"] or "").strip() or "info")
        if "message" in updates:
            add_set("message", str(updates["message"] or ""))
        if not set_parts:
            raise HTTPException(400, "Tidak ada kolom valid yang dapat diubah pada tabel events")
        params.append(row_id)
        res = await state.pool.execute(
            f"UPDATE events SET {', '.join(set_parts)} WHERE id = ${len(params)}", *params
        )
        if res == "UPDATE 0":
            raise HTTPException(404, f"Baris events id={row_id} tidak ditemukan")
        return {"ok": True, "table": table, "pk": {"id": row_id}}

    if table == "devices":
        dev_id = check_device_id(str(pk.get("device_id") or ""))
        if "name" in updates:
            add_set("name", str(updates["name"] or "").strip() or dev_id)
        if "location" in updates:
            loc_raw = updates["location"]
            loc = None if _is_blank_cell(loc_raw) else str(loc_raw).strip()
            add_set("location", loc)
        if "enabled" in updates:
            add_set("enabled", _parse_bool_cell(updates["enabled"], "enabled"))
        if "auth_token" in updates:
            tok_raw = updates["auth_token"]
            tok = None if _is_blank_cell(tok_raw) else str(tok_raw).strip()
            add_set("auth_token", tok)
            add_set("pairing_hash", hash_key(tok) if tok else None)
        if "last_rssi" in updates:
            add_set("last_rssi", _parse_int_cell(updates["last_rssi"], "last_rssi", -150, 20))
        if not set_parts:
            raise HTTPException(400, "Tidak ada kolom valid yang dapat diubah pada tabel devices")
        set_parts.append("updated_at = now()")
        params.append(dev_id)
        res = await state.pool.execute(
            f"UPDATE devices SET {', '.join(set_parts)} WHERE device_id = ${len(params)}", *params
        )
        if res == "UPDATE 0":
            raise HTTPException(404, f"Perangkat '{dev_id}' tidak ditemukan")
        await broadcast({"type": "device", "device_id": dev_id})
        return {"ok": True, "table": table, "pk": {"device_id": dev_id}}

    # device_settings
    dev_id = check_device_id(str(pk.get("device_id") or ""))
    s_key = str(pk.get("key") or "").strip()
    if not s_key:
        raise HTTPException(400, "Primary key 'key' wajib diisi")
    if "value" not in updates:
        raise HTTPException(400, "Kolom yang dapat diubah pada device_settings hanya 'value'")
    raw_val = updates["value"]
    if isinstance(raw_val, str):
        try:
            parsed_json = json.loads(raw_val)
        except Exception as exc:
            raise HTTPException(400, f"Nilai JSONB tidak valid: {exc}")
    else:
        parsed_json = raw_val
    add_set("value", json.dumps(parsed_json), "::jsonb")
    set_parts.append("updated_at = now()")
    params.extend([dev_id, s_key])
    res = await state.pool.execute(
        f"UPDATE device_settings SET {', '.join(set_parts)} WHERE device_id = ${len(params) - 1} AND key = ${len(params)}",
        *params,
    )
    if res == "UPDATE 0":
        raise HTTPException(404, f"Setting ({dev_id}, {s_key}) tidak ditemukan")
    if s_key == "cfg" and isinstance(parsed_json, dict) and dev_id in state.devices:
        state.devices[dev_id].cfg = parsed_json
    return {"ok": True, "table": table, "pk": {"device_id": dev_id, "key": s_key}}


@app.get("/api/devices")
async def devices():
    return await device_summaries()


@app.get("/api/devices/{device_id}")
async def device_detail(device_id: str):
    device_id = check_device_id(device_id)
    for item in await device_summaries():
        if item["device_id"] == device_id:
            return item
    raise HTTPException(404, "Perangkat tidak ditemukan")


@app.post("/api/devices", status_code=201)
async def create_device(d: DeviceIn):
    device_id = check_device_id(d.device_id)
    provided_key = (d.token or d.key or "").strip()
    key = provided_key if provided_key else f"sr_tok_{secrets.token_hex(8)}"
    await state.pool.execute(
        """INSERT INTO devices(device_id,name,location,pairing_hash,auth_token,enabled)
           VALUES($1,$2,$3,$4,$5,true)
           ON CONFLICT (device_id) DO UPDATE SET
             name = EXCLUDED.name,
             location = EXCLUDED.location,
             pairing_hash = EXCLUDED.pairing_hash,
             auth_token = EXCLUDED.auth_token,
             enabled = true,
             updated_at = now()""",
        device_id, d.name or device_id, d.location, hash_key(key), key)
    await broadcast({"type": "device", "device_id": device_id})
    net = get_network_ips()
    return {
        "device_id": device_id,
        "name": d.name or device_id,
        "location": d.location,
        "auth_token": key,
        "device_key": key,
        "topic_data": TOPIC_DATA_TEMPLATE.format(device_id=device_id),
        "topic_cmd": TOPIC_CMD_TEMPLATE.format(device_id=device_id),
        "local_locator": f"tcp/{net['local_ip']}:{net['zenoh_port']}",
        "tailscale_locator": f"tcp/{net['tailscale_ip']}:{net['zenoh_port']}" if net['tailscale_ip'] else None,
        "catatan": "Salin auth_token ini dan tempel di firmware ESP32 (config.h) ala Blynk Auth Token.",
    }


@app.patch("/api/devices/{device_id}")
async def update_device(device_id: str, p: DevicePatch):
    device_id = check_device_id(device_id)
    row = await state.pool.fetchrow("SELECT * FROM devices WHERE device_id=$1", device_id)
    if not row:
        raise HTTPException(404, "Perangkat tidak ditemukan")
    name = p.name if p.name is not None else row["name"]
    location = p.location if p.location is not None else row["location"]
    enabled = p.enabled if p.enabled is not None else row["enabled"]
    raw_tok = (p.new_token or p.new_key or "").strip()
    auth_token = raw_tok if raw_tok else row["auth_token"]
    pairing_hash = hash_key(auth_token) if auth_token else row["pairing_hash"]
    await state.pool.execute(
        """UPDATE devices SET name=$2, location=$3, enabled=$4, pairing_hash=$5, auth_token=$6, updated_at=now()
           WHERE device_id=$1""",
        device_id, name, location, enabled, pairing_hash, auth_token)
    result = {
        "device_id": device_id,
        "name": name,
        "location": location,
        "enabled": enabled,
        "auth_token": auth_token,
        "device_key": auth_token
    }
    await broadcast({"type": "device", "device_id": device_id})
    return result


@app.delete("/api/devices/{device_id}")
async def delete_device(device_id: str, purge: bool = Query(True)):
    device_id = check_device_id(device_id)
    if purge:
        await state.pool.execute("DELETE FROM readings WHERE device_id=$1", device_id)
        await state.pool.execute("DELETE FROM events WHERE device_id=$1", device_id)
        await state.pool.execute("DELETE FROM device_settings WHERE device_id=$1", device_id)
        await state.pool.execute("DELETE FROM devices WHERE device_id=$1", device_id)
        if device_id in state.devices:
            del state.devices[device_id]
        await broadcast({"type": "device", "device_id": device_id})
        return {"device_id": device_id, "deleted": True}
    else:
        result = await state.pool.execute(
            "UPDATE devices SET enabled=false, updated_at=now() WHERE device_id=$1", device_id)
        if result == "UPDATE 0":
            raise HTTPException(404, "Perangkat tidak ditemukan")
        await broadcast({"type": "device", "device_id": device_id})
        return {"device_id": device_id, "enabled": False}


@app.get("/api/latest")
async def latest(device_id: str = Query(DEFAULT_DEVICE_ID)):
    device_id = check_device_id(device_id)
    ds = get_device(device_id)
    if ds.latest:
        return ds.latest
    last_row = await state.pool.fetchrow(
        """SELECT extract(epoch FROM ts) as ts, temperature, humidity, gas, light, sound, sound_value,
                  motor1, motor2, relay1, relay2, mode, dht_ok, comfort
           FROM readings WHERE device_id=$1 ORDER BY ts DESC LIMIT 1""", device_id)
    if last_row:
        return {
            "device_id": device_id,
            "ts": float(last_row["ts"]),
            "temperature": round(float(last_row["temperature"]), 1) if last_row["temperature"] is not None else None,
            "humidity": round(float(last_row["humidity"]), 1) if last_row["humidity"] is not None else None,
            "gas": last_row["gas"],
            "light": last_row["light"],
            "sound": bool(last_row["sound"]),
            "sound_value": last_row["sound_value"],
            "motor1": int(last_row["motor1"] or 0),
            "motor2": int(last_row["motor2"] or 0),
            "relay1": bool(last_row["relay1"]),
            "relay2": bool(last_row["relay2"]),
            "mode": last_row["mode"] or "auto",
            "comfort": int(last_row["comfort"] or 0),
            "factors": {},
        }
    return None


@app.post("/api/cmd")
async def send_cmd(cmd: Cmd, device_id: str = Query(DEFAULT_DEVICE_ID)):
    device_id = check_device_id(device_id)
    exists = await state.pool.fetchval(
        "SELECT 1 FROM devices WHERE device_id=$1 AND enabled", device_id)
    if not exists:
        raise HTTPException(404, "Perangkat tidak ditemukan atau nonaktif")
    payload = cmd.model_dump(exclude_none=True)
    if not payload:
        raise HTTPException(400, "Perintah kosong")
    if not state.zenoh_ok or not state.session:
        raise HTTPException(503, "Zenoh router belum terhubung")

    ds = get_device(device_id)
    if not ds.loaded_cfg:
        ds.saved_cfg = await load_saved_cfg(device_id)
        ds.loaded_cfg = True

    if cmd.cfg:
        cfg = cmd.cfg.model_dump(exclude_none=True)
        ds.saved_cfg.update(cfg)
        await state.pool.execute(
            """INSERT INTO device_settings(device_id,key,value) VALUES($1,'cfg',$2::jsonb)
               ON CONFLICT (device_id,key) DO UPDATE
               SET value = device_settings.value || EXCLUDED.value, updated_at = now()""",
            device_id, json.dumps(cfg))
        await add_event(device_id, "pengaturan",
                        "Ambang batas diubah: " + ", ".join(f"{k}={v}" for k, v in cfg.items()))
    try:
        await asyncio.to_thread(publish, device_id, payload)
    except Exception as e:
        log.error("gagal publish ke Zenoh: %s", e)
        raise HTTPException(503, f"Gagal mengirim perintah via Zenoh: {e}")
    return {"sent": True, "device_id": device_id, "online": ds.online, "payload": payload}


@app.get("/api/history")
async def history(minutes: int = Query(60, ge=1, le=60 * 24 * 30),
                  device_id: str = Query(DEFAULT_DEVICE_ID)):
    device_id = check_device_id(device_id)
    bucket = float(max(2, int(minutes * 60 / 500)))
    rows = await state.pool.fetch(
        """SELECT extract(epoch FROM date_bin(make_interval(secs => $1), ts, TIMESTAMPTZ '2000-01-01')) AS ts,
                  avg(temperature) AS t, avg(humidity) AS h, avg(gas) AS gas, avg(light) AS ldr,
                  avg(sound_value) AS snd_val, avg(comfort) AS comfort
           FROM readings
           WHERE device_id = $3 AND ts > now() - make_interval(mins => $2)
           GROUP BY 1 ORDER BY 1""", bucket, minutes, device_id)
    r = lambda v, n=1: None if v is None else round(float(v), n)
    return [{"ts": float(x["ts"]), "t": r(x["t"]), "h": r(x["h"]), "gas": r(x["gas"], 0),
             "ldr": r(x["ldr"], 0), "snd": r(x["snd_val"], 0), "comfort": r(x["comfort"], 0)} for x in rows]


@app.get("/api/readings")
async def readings(limit: int = Query(100, ge=1, le=1000),
                   device_id: str = Query(DEFAULT_DEVICE_ID)):
    device_id = check_device_id(device_id)
    rows = await state.pool.fetch(
        """SELECT extract(epoch FROM ts) AS ts, device_id, temperature, humidity, gas, light, sound, sound_value,
                  motor1, motor2, relay1, relay2, mode, comfort
           FROM readings WHERE device_id = $2 ORDER BY ts DESC LIMIT $1""", limit, device_id)
    r1 = lambda v: None if v is None else round(float(v), 1)
    return [{**dict(x), "ts": float(x["ts"]), "temperature": r1(x["temperature"]),
             "humidity": r1(x["humidity"])} for x in rows]


@app.get("/api/events")
async def events(limit: int = Query(50, ge=1, le=500),
                 device_id: str = Query(DEFAULT_DEVICE_ID)):
    device_id = check_device_id(device_id)
    rows = await state.pool.fetch(
        """SELECT extract(epoch FROM ts) AS ts, device_id, kind, message
           FROM events WHERE device_id = $2 ORDER BY ts DESC LIMIT $1""", limit, device_id)
    return [{"ts": float(x["ts"]), "device_id": x["device_id"],
             "kind": x["kind"], "message": x["message"]} for x in rows]


def parse_date_param(val: Optional[str], is_end: bool = False) -> Optional[datetime.datetime]:
    if not val or not val.strip():
        return None
    val = val.strip()
    try:
        if len(val) == 10 and val[4] == '-' and val[7] == '-':
            d = datetime.date.fromisoformat(val)
            t = datetime.time.max if is_end else datetime.time.min
            return datetime.datetime.combine(d, t).astimezone()
        dt = datetime.datetime.fromisoformat(val.replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt
    except Exception:
        return None


@app.get("/api/export.csv")
async def export_csv(
    device_id: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    hours: Optional[int] = Query(None, ge=0, le=8760),
):
    dt_start = parse_date_param(start_date, is_end=False)
    dt_end = parse_date_param(end_date, is_end=True)

    # Fallback jika start/end date tidak diisi
    if dt_start is None and dt_end is None:
        if hours is None:
            dt_start = datetime.datetime.now().astimezone() - datetime.timedelta(hours=24)
        elif hours > 0:
            dt_start = datetime.datetime.now().astimezone() - datetime.timedelta(hours=hours)
        # Jika hours == 0, biarkan dt_start = None (ekspor seluruh riwayat data)

    clauses = []
    params = []

    # Filter Device ID jika bukan 'all' / '*' / kosong
    dev_filter = (device_id or "").strip()
    target_name = "semua_perangkat"
    if dev_filter and dev_filter.lower() not in ("all", "semua", "*"):
        dev_filter = check_device_id(dev_filter)
        params.append(dev_filter)
        clauses.append(f"r.device_id = ${len(params)}")
        target_name = dev_filter

    if dt_start is not None:
        params.append(dt_start)
        clauses.append(f"r.ts >= ${len(params)}")

    if dt_end is not None:
        params.append(dt_end)
        clauses.append(f"r.ts <= ${len(params)}")

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    query = f"""
        SELECT r.id, r.ts, r.device_id,
               COALESCE(d.name, r.device_id) AS device_name,
               COALESCE(d.location, '-') AS location,
               r.temperature, r.humidity, r.dht_ok,
               r.gas, r.light, r.sound, r.sound_value,
               r.motor1, r.motor2, r.relay1, r.relay2,
               r.mode, r.comfort
        FROM readings r
        LEFT JOIN devices d ON r.device_id = d.device_id
        {where_sql}
        ORDER BY r.ts ASC
    """
    rows = await state.pool.fetch(query, *params)

    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM agar Microsoft Excel langsung membaca aksen & simbol (°C)
    w = csv.writer(buf)

    # Header CSV lengkap
    w.writerow([
        "Waktu (WIB)",
        "Timestamp ISO",
        "ID Perangkat",
        "Nama Ruangan",
        "Lokasi",
        "Suhu (°C)",
        "Kelembapan (%)",
        "Status Sensor DHT",
        "Gas MQ-2 (ADC)",
        "Indikasi Gas",
        "Cahaya LDR (ADC)",
        "Indikasi Cahaya",
        "Suara CZN-15E (ADC)",
        "Deteksi Suara",
        "PWM Kipas 1",
        "Status Kipas 1 (Suhu)",
        "PWM Kipas 2",
        "Status Kipas 2 (Lembap)",
        "Relay 1 (Ventilasi Gas)",
        "Relay 2 (Lampu)",
        "Mode Kontrol",
        "Skor Kenyamanan",
        "Kategori Kenyamanan"
    ])

    for x in rows:
        ts = x["ts"]
        ts_wib = ts.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        ts_iso = ts.isoformat(timespec="seconds")

        temp_val = "" if x["temperature"] is None else f"{x['temperature']:.1f}"
        hum_val = "" if x["humidity"] is None else f"{x['humidity']:.1f}"
        dht_status = "Normal" if x["dht_ok"] else "Error"

        gas_val = x["gas"] if x["gas"] is not None else ""
        if x["gas"] is not None:
            gas_ind = "Aman (<1800)" if x["gas"] < 1800 else "Peringatan Gas Tinggi"
        else:
            gas_ind = "-"

        ldr_val = x["light"] if x["light"] is not None else ""
        if x["light"] is not None:
            ldr_ind = "Terang" if x["light"] >= 1500 else "Redup/Gelap"
        else:
            ldr_ind = "-"

        snd_val = x["sound_value"] if x["sound_value"] is not None else ""
        snd_ind = "Suara Terdeteksi" if x["sound"] else "Hening"

        m1 = int(x["motor1"] or 0)
        m1_status = "Mati" if m1 <= 0 else f"Aktif ({round(m1 / 255 * 100)}%)"

        m2 = int(x["motor2"] or 0)
        m2_status = "Mati" if m2 <= 0 else f"Aktif ({round(m2 / 255 * 100)}%)"

        r1_status = "Aktif (ON)" if x["relay1"] else "Mati (OFF)"
        r2_status = "Aktif (ON)" if x["relay2"] else "Mati (OFF)"

        mode_val = "Otomatis" if x["mode"] == "auto" else "Manual"

        cmf = x["comfort"]
        if cmf is not None:
            if cmf >= 85:
                cmf_cat = "Sangat Nyaman"
            elif cmf >= 70:
                cmf_cat = "Nyaman"
            elif cmf >= 50:
                cmf_cat = "Cukup Nyaman"
            else:
                cmf_cat = "Kurang Nyaman"
        else:
            cmf_cat = "-"

        w.writerow([
            ts_wib,
            ts_iso,
            x["device_id"],
            x["device_name"],
            x["location"],
            temp_val,
            hum_val,
            dht_status,
            gas_val,
            gas_ind,
            ldr_val,
            ldr_ind,
            snd_val,
            snd_ind,
            m1,
            m1_status,
            m2,
            m2_status,
            r1_status,
            r2_status,
            mode_val,
            cmf if cmf is not None else "",
            cmf_cat
        ])

    # Bentuk nama file yang deskriptif
    if dt_start and dt_end:
        d1 = dt_start.strftime("%Y%m%d")
        d2 = dt_end.strftime("%Y%m%d")
        tag = f"{d1}_sd_{d2}" if d1 != d2 else d1
    elif dt_start:
        tag = f"sejak_{dt_start.strftime('%Y%m%d')}"
    elif dt_end:
        tag = f"sampai_{dt_end.strftime('%Y%m%d')}"
    else:
        tag = "semua_waktu"

    filename = f"laporan_sensor_{target_name}_{tag}.csv"

    return Response(
        buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache, no-store, must-revalidate",
        }
    )


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    state.clients.add(ws)
    try:
        await ws.send_text(json.dumps({
            "type": "hello",
            "default_device": DEFAULT_DEVICE_ID,
            "devices": await device_summaries(),
        }))
        while True:
            text = await ws.receive_text()
            try:
                msg = json.loads(text)
                if isinstance(msg, dict) and msg.get("type") == "cmd":
                    dev_id = check_device_id(msg.get("device_id") or DEFAULT_DEVICE_ID)
                    payload = msg.get("payload") or msg.get("data") or {}
                    if payload and state.zenoh_ok and state.session:
                        await asyncio.to_thread(publish, dev_id, payload)
            except Exception:
                pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        state.clients.discard(ws)


app.mount("/", StaticFiles(directory=str(FRONTEND), html=True), name="ui")
