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
import math
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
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

# URL publik backend (mis. Cloudflare Tunnel / Tailscale Funnel). Dipakai oleh
# endpoint /api/config agar dashboard yang di-host di Vercel bisa menemukan
# backend Raspberry Pi tanpa mengisi URL manual. Kosong = pakai tunnel_url.txt
# yang ditulis otomatis oleh "./run.sh tunnel start".
PUBLIC_API_BASE = env("PUBLIC_API_BASE", "").strip().rstrip("/")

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
    {"esp": "t", "tipe": "float", "db": "readings.temperature", "keterangan": "Suhu °C (BME280)"},
    {"esp": "h", "tipe": "float", "db": "readings.humidity", "keterangan": "Kelembapan % (BME280)"},
    {"esp": "gas", "tipe": "int", "db": "readings.gas", "keterangan": "ADC MQ-135 (0-4095)"},
    {"esp": "ldr", "tipe": "int", "db": "readings.light", "keterangan": "Cahaya (0-4095)"},
    {"esp": "snd", "tipe": "0/1", "db": "readings.sound", "keterangan": "Status deteksi suara (ambang batas)"},
    {"esp": "snd_val", "tipe": "int", "db": "readings.sound_value", "keterangan": "Suara (0-4095)"},
    {"esp": "snd_db (opsional)", "tipe": "float (dB)", "db": "readings.sound_db",
     "keterangan": "Level suara relatif sensor suara: 20·log10(snd_val)+SOUND_DB_OFFSET; dihitung backend bila tidak dikirim"},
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
# Kalibrasi level suara (sensor suara analog tidak tersertifikasi SPL). Nilai dB dihitung
# dari ADC: dB = 20 * log10(ADC) + SOUND_DB_OFFSET. Ubah offset jika hasil
# pengukuran lapangan perlu digeser agar mendekati sound level meter.
SOUND_DB_OFFSET = float(env("SOUND_DB_OFFSET", "0") or 0)
OLLAMA_ENABLED = _bool("OLLAMA_ENABLED", True)
OLLAMA_URL = env("OLLAMA_URL", "http://127.0.0.1:11434").strip().rstrip("/")
OLLAMA_MODEL = env("OLLAMA_MODEL", "qwen2.5:1.5b").strip()
OLLAMA_INTERVAL = max(15.0, float(env("OLLAMA_INTERVAL", "30") or 30))
OLLAMA_TIMEOUT = max(5.0, float(env("OLLAMA_TIMEOUT", "25") or 25))
OLLAMA_MAX_TOKENS = max(80, int(env("OLLAMA_MAX_TOKENS", "180") or 180))
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

DEVICE_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")


def public_api_base() -> str:
    """URL publik backend untuk auto-konfigurasi dashboard (Vercel/tunnel)."""
    if PUBLIC_API_BASE:
        return PUBLIC_API_BASE
    try:
        tunnel_file = FRONTEND.parent / "logs" / "tunnel_url.txt"
        url = tunnel_file.read_text(encoding="utf-8").strip().rstrip("/")
        if url.startswith(("http://", "https://")):
            return url
    except Exception:
        pass
    return ""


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
  sound_db REAL,
  motor1 SMALLINT, motor2 SMALLINT, relay1 BOOLEAN, relay2 BOOLEAN,
  mode TEXT, dht_ok BOOLEAN, comfort SMALLINT
);
ALTER TABLE readings ADD COLUMN IF NOT EXISTS device_id TEXT;
ALTER TABLE readings ADD COLUMN IF NOT EXISTS sound_value INT;
ALTER TABLE readings ADD COLUMN IF NOT EXISTS sound_db REAL;
UPDATE readings
   SET sound_db = round(greatest(0, least(120,
        20 * log(greatest(sound_value, 1)::double precision) + {SOUND_DB_OFFSET}))::numeric, 1)
 WHERE sound_db IS NULL AND sound_value IS NOT NULL;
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


def adc_to_db(adc: Optional[float]) -> Optional[float]:
    """Estimasi level suara relatif (dB) dari ADC sensor suara.

    Modul sensor suara analog bukan mikrofon SPL terkalibrasi.
    Rumus 20*log10(ADC) + offset memberi angka dB yang bergerak proporsional
    terhadap intensitas suara. Untuk nilai SPL absolut, kalibrasi offset dengan
    sound level meter (isi SOUND_DB_OFFSET di config.env).
    """
    if adc is None:
        return None
    try:
        v = max(1.0, min(4095.0, float(adc)))
    except (TypeError, ValueError):
        return None
    db = 20.0 * math.log10(v) + SOUND_DB_OFFSET
    return round(max(0.0, min(120.0, db)), 1)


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
        self.saved_control: dict = {}
        self.loaded_control = False
        self.last_control_resync = 0.0
        self.analysis = None
        self.analysis_task = None
        self.analysis_last_attempt = 0.0


def default_recording_state() -> dict:
    return {
        "enabled": True,
        "mode": "continuous",  # continuous | timed | paused
        "interval_sec": max(0.5, float(STORE_INTERVAL or 2.0)),
        "duration_sec": 60.0,
        "device_id": "all",
        "after_finish": "pause",  # pause | continuous
        "session_id": None,
        "session_label": "",
        "started_at": None,
        "ends_at": None,
        "finished_at": None,
        "saved_count": 0,
        "updated_at": time.time(),
    }


class State:
    pool: Optional[asyncpg.Pool] = None
    loop: Optional[asyncio.AbstractEventLoop] = None
    session = None
    zenoh_ok = False
    devices: dict = {}
    clients: set = set()
    stop = threading.Event()
    recording: dict = default_recording_state()
    recording_lock: Optional[asyncio.Lock] = None


state = State()


def _get_rec_lock() -> asyncio.Lock:
    if state.recording_lock is None:
        state.recording_lock = asyncio.Lock()
    return state.recording_lock


def _format_dur_id(sec: Optional[float]) -> str:
    if sec is None:
        return "0 dtk"
    s = float(sec)
    if s < 60:
        return f"{int(s) if s.is_integer() else round(s, 1)} dtk"
    if s < 3600:
        m = int(s // 60)
        rem = s - m * 60
        if rem < 0.5:
            return f"{m} mnt"
        return f"{m} mnt {int(rem) if rem.is_integer() else round(rem, 1)} dtk"
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    return f"{h} jam" + (f" {m} mnt" if m else "")


def recording_snapshot() -> dict:
    now = time.time()
    rec = dict(state.recording or default_recording_state())
    mode = rec.get("mode") or "continuous"
    enabled = bool(rec.get("enabled", True))
    started_at = rec.get("started_at")
    ends_at = rec.get("ends_at")
    finished_at = rec.get("finished_at")
    dur = float(rec.get("duration_sec") or 0.0)
    if mode == "timed" and enabled and ends_at is not None:
        remaining_sec = max(0.0, float(ends_at) - now)
        elapsed_sec = max(0.0, min(dur, now - float(started_at or now))) if dur > 0 else max(0.0, now - float(started_at or now))
    else:
        remaining_sec = 0.0
        if started_at is not None and finished_at is not None:
            elapsed_sec = max(0.0, float(finished_at) - float(started_at))
        elif started_at is not None and enabled:
            elapsed_sec = max(0.0, now - float(started_at))
        else:
            elapsed_sec = 0.0
    rec["remaining_sec"] = round(remaining_sec, 2)
    rec["elapsed_sec"] = round(elapsed_sec, 2)
    rec["server_time"] = now
    rec["default_interval_sec"] = max(0.5, float(STORE_INTERVAL or 2.0))
    return rec


async def save_recording_settings():
    if not state.pool:
        raise RuntimeError("pool database belum siap; interval logging tidak tersimpan")
    try:
        await state.pool.execute(
            """INSERT INTO settings(key, value, updated_at)
               VALUES('recording', $1::jsonb, now())
               ON CONFLICT (key) DO UPDATE
               SET value = EXCLUDED.value, updated_at = now()""",
            json.dumps(state.recording),
        )
    except Exception as e:
        log.warning("gagal simpan pengaturan rekaman: %s", e)
        raise RuntimeError(f"pengaturan logging gagal disimpan ke database: {e}") from e

    # Pastikan UI hanya menerima sukses setelah nilai benar-benar tertulis.
    saved_interval = await state.pool.fetchval(
        "SELECT (value->>'interval_sec')::double precision FROM settings WHERE key='recording'"
    )
    if saved_interval is None or abs(float(saved_interval) - float(state.recording["interval_sec"])) > 0.001:
        raise RuntimeError("verifikasi simpan interval logging gagal")


async def _finalize_timed_recording(now: float) -> bool:
    """Selesaikan sesi rekaman berdurasi bila waktunya sudah habis (harus memegang recording_lock)."""
    rec = state.recording
    if rec.get("mode") != "timed" or not rec.get("enabled") or rec.get("ends_at") is None:
        return False
    if now < float(rec["ends_at"]):
        return False

    saved = int(rec.get("saved_count") or 0)
    dur = float(rec.get("duration_sec") or 0.0)
    iv = float(rec.get("interval_sec") or STORE_INTERVAL or 2.0)
    target = rec.get("device_id") or "all"
    after = rec.get("after_finish") or "pause"
    rec["finished_at"] = float(rec["ends_at"])
    rec["updated_at"] = now
    if after == "continuous":
        rec["mode"] = "continuous"
        rec["enabled"] = True
        rec["ends_at"] = None
    else:
        rec["mode"] = "paused"
        rec["enabled"] = False
    await save_recording_settings()

    ev_dev = target if target not in ("", "all") else DEFAULT_DEVICE_ID
    suffix = "kembali ke mode kontinu" if after == "continuous" else "rekaman dijeda"
    await add_event(
        ev_dev,
        "rekaman",
        f"Sesi rekaman {_format_dur_id(dur)} selesai (1 data/{_format_dur_id(iv)}): {saved} data tersimpan ({suffix})",
    )
    await broadcast({"type": "recording", "recording": recording_snapshot()})
    return True


async def load_recording_settings():
    base = default_recording_state()
    try:
        row = await state.pool.fetchrow("SELECT value FROM settings WHERE key='recording'")
    except Exception as e:
        log.warning("gagal muat pengaturan rekaman: %s", e)
        raise RuntimeError(f"pengaturan logging tidak dapat dimuat dari database: {e}") from e
    if row and row["value"] is not None:
        raw = row["value"]
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                raw = {}
        if isinstance(raw, dict):
            base.update(raw)
    base["interval_sec"] = max(0.5, min(86400.0, float(base.get("interval_sec") or STORE_INTERVAL or 2.0)))
    base["duration_sec"] = max(1.0, min(604800.0, float(base.get("duration_sec") or 60.0)))
    if base.get("mode") not in ("continuous", "timed", "paused"):
        base["mode"] = "continuous"
    if base.get("after_finish") not in ("pause", "continuous"):
        base["after_finish"] = "pause"
    state.recording = base
    now = time.time()
    async with _get_rec_lock():
        if state.recording.get("mode") == "timed" and state.recording.get("enabled") and state.recording.get("ends_at") is not None:
            if now >= float(state.recording["ends_at"]):
                await _finalize_timed_recording(now)


def get_device(device_id: str) -> DeviceState:
    ds = state.devices.get(device_id)
    if ds is None:
        ds = DeviceState(device_id)
        state.devices[device_id] = ds
    return ds


def _analysis_snapshot(device_id: str, rec: dict, cfg: dict) -> dict:
    return {
        "device_id": device_id,
        "temperature": rec.get("temperature"),
        "humidity": rec.get("humidity"),
        "gas": rec.get("gas"),
        "light": rec.get("light"),
        "sound": rec.get("sound"),
        "sound_value": rec.get("sound_value"),
        "sound_db": rec.get("sound_db"),
        "motor1": rec.get("motor1"),
        "motor2": rec.get("motor2"),
        "relay1": rec.get("relay1"),
        "relay2": rec.get("relay2"),
        "mode": rec.get("mode"),
        "comfort": rec.get("comfort"),
        "factors": rec.get("factors") or {},
        "cfg": cfg or {},
        "uptime": rec.get("uptime"),
        "rssi": rec.get("rssi"),
    }


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _rule_analysis(snapshot: dict) -> dict:
    """Analisis deterministik dari ambang batas sensor.

    Model lokal kecil (0.5B di Pi 4) sering salah membaca angka mentah dan
    berhalusinasi. Karena itu ringkasan, penilaian, prioritas, dan pesan
    keselamatan dihitung di sini; LLM lokal hanya dipakai untuk menyusun saran
    singkat berbahasa Indonesia.
    """
    cfg = snapshot.get("cfg") or {}
    temp, hum, gas, light = (_num(snapshot.get(k)) for k in ("temperature", "humidity", "gas", "light"))
    temp_lim, hum_lim, gas_lim, light_lim = (_num(cfg.get(k)) for k in ("temp", "hum", "gas", "ldr"))
    temp_high = temp is not None and temp_lim is not None and temp > temp_lim
    hum_high = hum is not None and hum_lim is not None and hum > hum_lim
    gas_high = gas is not None and gas_lim is not None and gas > gas_lim
    light_low = light is not None and light_lim is not None and light < light_lim
    sound_on = bool(snapshot.get("sound"))
    comfort = snapshot.get("comfort")

    parts = []
    if temp is not None:
        parts.append(f"suhu {temp:g} C {'melebihi batas' if temp_high else 'normal'}")
    if hum is not None:
        parts.append(f"kelembapan {hum:g} % {'melebihi batas' if hum_high else 'normal'}")
    if gas is not None:
        parts.append(f"gas MQ-135 {gas:g} ADC {'melebihi batas' if gas_high else 'normal'}")
    if light is not None:
        parts.append(f"cahaya {light:g} ADC {'redup' if light_low else 'terang'}")
    parts.append("suara terdeteksi" if sound_on else "suasana tenang")
    assessment = "Kondisi: " + ", ".join(parts) + "."

    if gas_high:
        priority = "darurat"
        summary = f"Bahaya gas: MQ-135 {gas:g} ADC melebihi batas {gas_lim:g}."
        safety = "Segera buka ventilasi, jauhi sumber gas, dan jangan menyalakan api atau listrik."
    elif temp_high or hum_high:
        priority = "perhatian"
        issues = []
        if temp_high:
            issues.append("suhu melebihi batas")
        if hum_high:
            issues.append("kelembapan melebihi batas")
        summary = "Ruangan perlu perhatian: " + " dan ".join(issues) + "."
        safety = "Pastikan ventilasi dan kipas berfungsi, lalu pantau sensor secara berkala."
    else:
        priority = "normal"
        if comfort is not None:
            summary = f"Ruangan nyaman dengan skor kenyamanan {comfort}/100."
        else:
            summary = "Ruangan dalam kondisi normal."
        safety = "Tidak ada bahaya signifikan; tetap pantau sensor secara berkala."

    fallback = []
    if gas_high:
        fallback = [
            "Buka ventilasi dan periksa sumber kebocoran gas.",
            "Aktifkan relay ventilasi lewat mode manual bila perlu.",
        ]
    else:
        if temp_high:
            fallback.append("Nyalakan kipas atau ventilasi untuk menurunkan suhu ruangan.")
        if hum_high:
            fallback.append("Gunakan kipas atau dehumidifier untuk menurunkan kelembapan.")
        if light_low:
            fallback.append("Nyalakan lampu agar pencahayaan ruangan cukup.")
        if sound_on:
            fallback.append("Kurangi kebisingan atau pantau sumber suara.")
        if not fallback:
            fallback.append("Pertahankan pengaturan saat ini dan pantau sensor secara berkala.")

    return {
        "summary": summary[:500],
        "assessment": assessment[:700],
        "priority": priority,
        "safety": safety[:400],
        "fallback_recommendations": fallback[:2],
    }


def _parse_recommendations(text: str) -> list:
    lines = []
    seen = set()
    action_re = re.compile(
        r"^(nyalakan|matikan|buka|tutup|atur|pastikan|gunakan|pertahankan|kurangi|"
        r"jaga|periksa|pantau|tingkatkan|aktifkan|nonaktifkan|hindari|bersihkan|"
        r"pindahkan|letakkan|tambahkan|sebaiknya|disarankan|pasang)\b",
        re.IGNORECASE,
    )
    for raw in (text or "").splitlines():
        line = raw.replace("**", "").replace("__", "").replace("`", "")
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line)
        line = re.sub(r"^\s*(?:saran|tips?|rekomendasi)\s*\d*\s*[:.)-]\s*", "", line, flags=re.IGNORECASE)
        line = line.strip().strip('"').strip()
        if len(line) < 8 or len(line) > 160 or ":" in line:
            continue
        low = line.lower()
        if low.startswith(("berikut", "tentu", "oke", "baik,", "tentu,")) or "batas" in low:
            continue
        # Model 0.5B sering menghasilkan judul/daftar data atau kalimat ngawur.
        # Tolak baris seperti itu agar backend memakai saran fallback yang benar.
        if len(line.split()) > 14 or not action_re.match(line):
            continue
        if re.search(r"\b(anda|kamu|saya|kita)\b", low):
            continue
        if low in seen:
            continue
        seen.add(low)
        lines.append(line[:240])
        if len(lines) >= 2:
            break
    return lines


def _ollama_generate(snapshot: dict) -> dict:
    base = _rule_analysis(snapshot)
    cfg = snapshot.get("cfg") or {}
    sound_state = "terdeteksi" if snapshot.get("sound") else "tenang"
    light = _num(snapshot.get("light"))
    light_lim = _num(cfg.get("ldr"))
    light_state = "redup" if (light is not None and light_lim is not None and light < light_lim) else "terang"
    prompt = (
        f"Data ruangan: suhu {snapshot.get('temperature')} C (batas {cfg.get('temp')}), "
        f"kelembapan {snapshot.get('humidity')} % (batas {cfg.get('hum')}), "
        f"gas MQ-135 {snapshot.get('gas')} ADC (batas {cfg.get('gas')}), "
        f"cahaya {snapshot.get('light')} ADC ({light_state}, batas {cfg.get('ldr')}), "
        f"suara {snapshot.get('sound_db')} dB ({sound_state}), "
        f"mode {snapshot.get('mode')}, skor kenyamanan {snapshot.get('comfort')}/100. "
        "Tulis 1 sampai 2 saran praktis singkat dalam bahasa Indonesia agar "
        "ruangan lebih nyaman. Tiap saran diawali kata kerja (Nyalakan, Buka, "
        "Atur, Pastikan, Kurangi), satu saran per baris, tanpa nomor, tanpa "
        "judul, tanpa titik dua, tanpa markdown, maksimal 10 kata per saran. "
        "Jangan mengubah aktuator langsung."
    )
    body = json.dumps({
        "model": OLLAMA_MODEL,
        "prompt": prompt,
        "stream": False,
        # Tetap muat model di RAM agar tidak reload dari SD card tiap siklus
        # (interval 180 dtk), tetapi lepaskan setelah 5 menit tanpa data.
        "keep_alive": "5m",
        "options": {
            "temperature": 0.2,
            "num_predict": OLLAMA_MAX_TOKENS,
            "num_ctx": 2048,
            "stop": ["\n\n"],
        },
    }).encode("utf-8")
    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/generate",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=OLLAMA_TIMEOUT) as response:
            response_body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:240]
        raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("LLM tidak dapat dihubungi") from exc
    recommendations = _parse_recommendations(response_body.get("response", ""))
    return {
        "summary": base["summary"],
        "assessment": base["assessment"],
        "recommendations": recommendations or base["fallback_recommendations"],
        "priority": base["priority"],
        "safety": base["safety"],
    }


# Serialisasi panggilan LLM antar perangkat agar antrean tidak menumpuk
# dan memicu timeout di Raspberry Pi 4 4GB.
_OLLAMA_LOCK = asyncio.Lock()


async def _run_analysis(ds: DeviceState, snapshot: dict):
    try:
        async with _OLLAMA_LOCK:
            result = await asyncio.to_thread(_ollama_generate, snapshot)
        result.update({
            "device_id": ds.device_id,
            "model": OLLAMA_MODEL,
            "generated_at": time.time(),
            "available": True,
        })
        ds.analysis = result
        await broadcast({"type": "analysis", "device_id": ds.device_id, "analysis": result})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning("analisis LLM untuk %s gagal: %s", ds.device_id, exc)
        result = {
            "device_id": ds.device_id,
            "model": OLLAMA_MODEL,
            "generated_at": time.time(),
            "available": False,
            "message": "LLM belum siap atau model belum diunduh.",
        }
        ds.analysis = result
        await broadcast({"type": "analysis", "device_id": ds.device_id, "analysis": result})
    finally:
        # Cooldown dihitung setelah analisis selesai agar LLM tidak
        # langsung dipanggil lagi terus-menerus saat prosesnya lambat.
        ds.analysis_last_attempt = time.monotonic()
        ds.analysis_task = None


def schedule_analysis(ds: DeviceState, rec: dict):
    if not OLLAMA_ENABLED or not OLLAMA_MODEL:
        return
    now = time.monotonic()
    if ds.analysis_task and not ds.analysis_task.done():
        return
    if now - ds.analysis_last_attempt < OLLAMA_INTERVAL:
        return
    ds.analysis_last_attempt = now
    snapshot = _analysis_snapshot(ds.device_id, rec, ds.saved_cfg or rec.get("cfg") or {})
    ds.analysis_task = asyncio.create_task(_run_analysis(ds, snapshot))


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
        (rec["relay1"], prev["relay1"], "Ventilasi gas", f" (MQ-135 {rec['gas']})"),
        (rec["relay2"], prev["relay2"], "Lampu", f" (Cahaya {rec['light']})"),
    ]
    for now, before, name, extra in checks:
        if now != before:
            await add_event(device_id, "aktuator", f"{name} {'menyala' if now else 'mati'}{extra}")
    if rec["sound"] and not prev["sound"]:
        sv_note = ""
        if rec.get("sound_value") is not None:
            sv_note = f" (sensor suara {rec['sound_value']} ADC"
            if rec.get("sound_db") is not None:
                sv_note += f" / {rec['sound_db']} dB"
            sv_note += ")"
        await add_event(device_id, "sensor", f"Suara terdeteksi{sv_note}")
    if rec["mode"] != prev["mode"]:
        await add_event(device_id, "mode", f"Mode kontrol: {rec['mode']}")


async def load_saved_cfg(device_id: str) -> dict:
    try:
        row = await state.pool.fetchrow(
            "SELECT value FROM device_settings WHERE device_id=$1 AND key='cfg'", device_id)
    except asyncpg.UndefinedTableError:
        return {}
    if not row:
        return {}
    try:
        return json.loads(row["value"])
    except Exception:
        return {}


async def load_saved_control(device_id: str) -> dict:
    try:
        row = await state.pool.fetchrow(
            "SELECT value FROM device_settings WHERE device_id=$1 AND key='control'", device_id)
    except asyncpg.UndefinedTableError:
        return {}
    if not row:
        return {}
    value = row["value"]
    return value if isinstance(value, dict) else {}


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
    if not ds.loaded_control:
        ds.saved_control = await load_saved_control(device_id)
        ds.loaded_control = True

    # Sensor suara: payload baru mengirim snd_val (ADC peak-to-peak) dan
    # opsional snd_db. Firmware lama mungkin hanya mengirim flag snd 0/1.
    raw_snd = d.get("snd") if "snd" in d else d.get("sound")
    snd_is_adc = (
        isinstance(raw_snd, (int, float)) and not isinstance(raw_snd, bool) and raw_snd > 1
    )
    raw_snd_val = None
    for k in ("snd_val", "sound_value", "max4466", "snd_adc", "sound_adc", "adc_sound", "mic"):
        v = d.get(k)
        if v is not None and not isinstance(v, bool):
            try:
                raw_snd_val = float(v)
                break
            except (TypeError, ValueError):
                pass
    if raw_snd_val is None and snd_is_adc:
        raw_snd_val = float(raw_snd)
    sound_value = int(_clamp(raw_snd_val, 0, 4095)) if raw_snd_val is not None else None

    raw_db = None
    for k in ("snd_db", "sound_db", "db"):
        v = d.get(k)
        if v is not None and not isinstance(v, bool):
            try:
                raw_db = float(v)
                break
            except (TypeError, ValueError):
                pass
    sound_db = (
        round(max(0.0, min(120.0, raw_db)), 1)
        if raw_db is not None else adc_to_db(sound_value)
    )

    cfg_map = d.get("cfg") if isinstance(d.get("cfg"), dict) else {}
    snd_thresh = int(cfg_map.get("snd", ds.saved_cfg.get("snd", 1800)) or 1800)
    if raw_snd is None or snd_is_adc:
        has_snd_flag = False
        snd_flag = False
    elif isinstance(raw_snd, str):
        has_snd_flag = True
        snd_flag = raw_snd.strip().lower() in ("1", "true", "yes", "ya", "on")
    else:
        has_snd_flag = True
        snd_flag = bool(raw_snd)
    if has_snd_flag:
        sound_detected = snd_flag
    elif sound_value is not None:
        sound_detected = sound_value > snd_thresh
    else:
        sound_detected = False

    rec = {
        "device_id": device_id,
        "ts": now,
        "temperature": d.get("t"), "humidity": d.get("h"),
        "gas": d.get("gas"), "light": d.get("ldr"),
        "sound": sound_detected, "sound_value": sound_value, "sound_db": sound_db,
        "motor1": int(d.get("m1", 0) or 0), "motor2": int(d.get("m2", 0) or 0),
        "relay1": bool(d.get("r1", 0)), "relay2": bool(d.get("r2", 0)),
        "mode": d.get("mode", "auto"), "dht_ok": d.get("t") is not None,
        "cfg": d.get("cfg"), "uptime": d.get("up"), "rssi": d.get("rssi"),
    }
    rec["comfort"], rec["factors"] = comfort(rec)
    prev = ds.latest
    ds.latest, ds.last_seen = rec, now
    schedule_analysis(ds, rec)

    desired = ds.saved_control
    if desired.get("mode") in ("auto", "manual") and rec["mode"] != desired["mode"] \
            and now - ds.last_control_resync >= 3:
        ds.last_control_resync = now
        try:
            await asyncio.to_thread(publish, device_id, desired)
            log.info("sinkron mode %s ke %s", desired["mode"], device_id)
        except Exception as e:
            log.warning("sinkron mode gagal ke %s: %s", device_id, e)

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

    record_allowed = False
    rec_interval = STORE_INTERVAL
    async with _get_rec_lock():
        rec_cfg = state.recording
        if rec_cfg.get("mode") == "timed" and rec_cfg.get("enabled") and rec_cfg.get("ends_at") is not None:
            if now >= float(rec_cfg["ends_at"]):
                await _finalize_timed_recording(now)
        if rec_cfg.get("enabled") and rec_cfg.get("mode") != "paused":
            target = rec_cfg.get("device_id") or "all"
            if target in ("all", "") or target == device_id:
                record_allowed = True
                rec_interval = max(0.5, float(rec_cfg.get("interval_sec") or STORE_INTERVAL or 2.0))

    if record_allowed and (now - ds.last_store >= rec_interval - 0.05):
        ds.last_store = now
        reading_cols = [
            "device_id", "temperature", "humidity", "gas", "light",
            "sound", "sound_value", "sound_db", "motor1", "motor2",
            "relay1", "relay2", "mode", "dht_ok", "comfort",
        ]
        reading_vals = {
            "device_id": device_id,
            "temperature": rec["temperature"],
            "humidity": rec["humidity"],
            "gas": rec["gas"],
            "light": rec["light"],
            "sound": rec["sound"],
            "sound_value": rec["sound_value"],
            "sound_db": rec["sound_db"],
            "motor1": rec["motor1"],
            "motor2": rec["motor2"],
            "relay1": rec["relay1"],
            "relay2": rec["relay2"],
            "mode": rec["mode"],
            "dht_ok": rec["dht_ok"],
            "comfort": rec["comfort"],
        }
        inserted = False
        try:
            ph = ", ".join(f"${i + 1}" for i in range(len(reading_cols)))
            await state.pool.execute(
                f"INSERT INTO readings({', '.join(reading_cols)}) VALUES({ph})",
                *[reading_vals[c] for c in reading_cols],
            )
            inserted = True
        except asyncpg.UndefinedColumnError:
            try:
                existing_cols = set(await _table_column_names("readings"))
                use_cols = [c for c in reading_cols if c in existing_cols]
                if use_cols:
                    ph = ", ".join(f"${i + 1}" for i in range(len(use_cols)))
                    await state.pool.execute(
                        f"INSERT INTO readings({', '.join(use_cols)}) VALUES({ph})",
                        *[reading_vals[c] for c in use_cols],
                    )
                    inserted = True
            except Exception as e2:
                log.warning("gagal simpan reading (dinamis): %s", e2)
        except asyncpg.UndefinedTableError:
            pass
        except Exception as e:
            log.warning("gagal simpan reading: %s", e)

        if inserted:
            snap = None
            async with _get_rec_lock():
                state.recording["saved_count"] = int(state.recording.get("saved_count") or 0) + 1
                state.recording["updated_at"] = now
                if state.recording.get("mode") == "timed":
                    snap = recording_snapshot()
            if snap is not None:
                await broadcast({"type": "recording", "recording": snap})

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


async def recording_watcher():
    while True:
        await asyncio.sleep(0.5)
        try:
            rec = state.recording
            if rec.get("mode") == "timed" and rec.get("enabled") and rec.get("ends_at") is not None:
                now = time.time()
                if now >= float(rec["ends_at"]):
                    async with _get_rec_lock():
                        await _finalize_timed_recording(now)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("recording_watcher: %s", e)


async def retention():
    while True:
        if RETENTION_DAYS > 0:
            try:
                await state.pool.execute(
                    "DELETE FROM readings WHERE ts < now() - make_interval(days => $1)", RETENTION_DAYS)
                await state.pool.execute(
                    "DELETE FROM events WHERE ts < now() - make_interval(days => $1)", RETENTION_DAYS)
            except asyncpg.UndefinedTableError:
                pass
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


async def _readings_cols() -> set[str]:
    return set(await _table_column_names("readings"))


async def _fetch_latest_reading_row(device_id: str) -> Optional[dict]:
    cols = await _readings_cols()
    if not cols or "device_id" not in cols or "ts" not in cols:
        return None
    parts = ["extract(epoch FROM ts) AS ts"]
    for cname in ("temperature", "humidity", "gas", "light", "sound", "sound_value",
                  "sound_db", "motor1", "motor2", "relay1", "relay2", "mode", "dht_ok", "comfort"):
        parts.append(cname if cname in cols else f"NULL AS {cname}")
    row = await state.pool.fetchrow(
        f"SELECT {', '.join(parts)} FROM readings WHERE device_id=$1 ORDER BY ts DESC LIMIT 1",
        device_id,
    )
    return dict(row) if row else None


async def device_summaries():
    try:
        rows = await state.pool.fetch(
            """SELECT device_id,name,location,enabled,last_seen,last_rssi,created_at,auth_token
               FROM devices ORDER BY device_id""")
    except (asyncpg.UndefinedTableError, asyncpg.UndefinedColumnError):
        return []
    out = []
    for r in rows:
        dev_id = r["device_id"]
        ds = state.devices.get(dev_id)
        latest_val = ds.latest if ds else None
        if not latest_val:
            try:
                last_row = await _fetch_latest_reading_row(dev_id)
            except (asyncpg.UndefinedTableError, asyncpg.UndefinedColumnError):
                last_row = None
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
                    "sound_db": float(last_row["sound_db"]) if last_row["sound_db"] is not None else adc_to_db(last_row["sound_value"]),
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
            "analysis": ds.analysis if ds else None,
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
    await load_recording_settings()

    threading.Thread(target=zenoh_worker, daemon=True, name="zenoh").start()
    tasks = [
        asyncio.create_task(watchdog()),
        asyncio.create_task(recording_watcher()),
        asyncio.create_task(retention()),
    ]
    yield
    state.stop.set()
    for ds in state.devices.values():
        if ds.analysis_task and not ds.analysis_task.done():
            ds.analysis_task.cancel()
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


class RecordingConfigReq(BaseModel):
    action: Literal["start", "update", "pause", "resume", "continuous"] = "start"
    mode: Optional[Literal["continuous", "timed", "paused"]] = None
    interval_sec: Optional[float] = Field(None, ge=0.5, le=86400)
    duration_sec: Optional[float] = Field(None, ge=1, le=604800)
    device_id: Optional[str] = None
    after_finish: Optional[Literal["pause", "continuous"]] = None
    session_label: Optional[str] = Field(None, max_length=80)


@app.get("/api/config")
async def api_config():
    """Auto-discovery backend untuk frontend statis (Vercel).

    Frontend di Vercel memanggil /api/config milik Vercel (serverless function)
    yang membaca environment variable SMARTROOM_API_BASE. Endpoint ini menjadi
    fallback saat frontend dibuka langsung dari Raspberry Pi / tunnel.
    """
    backend = public_api_base()
    return {
        "app": "smartroom-pi",
        "backend": backend,
        "api_base": backend,
        "configured": bool(backend),
        "default_device": DEFAULT_DEVICE_ID,
        "server_time": time.time(),
        "recording": recording_snapshot(),
        "features": {
            "room_edit": True,
            "websocket": True,
            "multi_device": True,
            "custom_recording": True,
            "ollama_analysis": OLLAMA_ENABLED,
            "ollama_model": OLLAMA_MODEL,
        },
    }


@app.get("/api/db/recording")
async def get_db_recording(
    action: Optional[Literal["start", "update", "pause", "resume", "continuous"]] = None,
    interval_sec: Optional[float] = Query(None, ge=0.5, le=86400),
    device_id: Optional[str] = None,
):
    """Ambil status rekaman; parameter action mendukung proxy yang hanya mengizinkan GET."""
    if action is not None:
        return await set_db_recording(RecordingConfigReq(
            action=action, interval_sec=interval_sec, device_id=device_id,
        ))
    return recording_snapshot()


@app.post("/api/db/recording")
@app.put("/api/db/recording")
async def set_db_recording(body: RecordingConfigReq):
    """Atur interval simpan (1 data per N detik) dan durasi rekaman database."""
    now = time.time()
    target_dev = None
    if body.device_id is not None:
        raw_dev = body.device_id.strip().lower()
        if raw_dev in ("", "all", "semua", "*"):
            target_dev = "all"
        else:
            target_dev = check_device_id(raw_dev)

    async with _get_rec_lock():
        rec = state.recording
        prev_interval = float(rec.get("interval_sec") or STORE_INTERVAL or 2.0)

        if body.interval_sec is not None:
            rec["interval_sec"] = round(max(0.5, min(86400.0, float(body.interval_sec))), 2)
        if body.duration_sec is not None:
            rec["duration_sec"] = round(max(1.0, min(604800.0, float(body.duration_sec))), 2)
        if target_dev is not None:
            rec["device_id"] = target_dev
        if body.after_finish is not None:
            rec["after_finish"] = body.after_finish
        if body.session_label is not None:
            rec["session_label"] = body.session_label.strip()

        action = body.action
        req_mode = body.mode

        if action == "pause" or req_mode == "paused":
            was_running = bool(rec.get("enabled")) and rec.get("mode") != "paused"
            rec["enabled"] = False
            rec["mode"] = "paused"
            rec["ends_at"] = None
            if was_running:
                rec["finished_at"] = now
            ev_msg = f"Rekaman database dijeda (tersimpan {int(rec.get('saved_count') or 0)} data)"
        elif action in ("continuous", "resume") or req_mode == "continuous":
            rec["enabled"] = True
            rec["mode"] = "continuous"
            rec["started_at"] = now
            rec["ends_at"] = None
            rec["finished_at"] = None
            rec["saved_count"] = 0
            rec["session_id"] = None
            for ds in state.devices.values():
                ds.last_store = 0.0
            tgt = rec.get("device_id") or "all"
            tgt_lbl = "semua perangkat" if tgt == "all" else tgt
            ev_msg = f"Rekaman kontinu aktif ({tgt_lbl}, 1 data/{_format_dur_id(rec['interval_sec'])})"
        elif action == "update":
            if abs(float(rec["interval_sec"]) - prev_interval) > 1e-6:
                for ds in state.devices.values():
                    ds.last_store = 0.0
            ev_msg = f"Interval rekaman diubah menjadi 1 data/{_format_dur_id(rec['interval_sec'])}"
        else:
            # action == "start" -> mulai sesi berdurasi (timed)
            dur = float(rec.get("duration_sec") or 60.0)
            rec["enabled"] = True
            rec["mode"] = "timed"
            rec["session_id"] = f"rec_{int(now * 1000)}"
            rec["started_at"] = now
            rec["ends_at"] = now + dur
            rec["finished_at"] = None
            rec["saved_count"] = 0
            for ds in state.devices.values():
                ds.last_store = 0.0
            tgt = rec.get("device_id") or "all"
            tgt_lbl = "semua perangkat" if tgt == "all" else tgt
            ev_msg = (
                f"Mulai rekaman {_format_dur_id(dur)} "
                f"({tgt_lbl}, 1 data/{_format_dur_id(rec['interval_sec'])})"
            )

        rec["updated_at"] = now
        await save_recording_settings()
        snap = recording_snapshot()

    ev_dev = (snap.get("device_id") or "all")
    await add_event(ev_dev if ev_dev != "all" else DEFAULT_DEVICE_ID, "rekaman", ev_msg)
    await broadcast({"type": "recording", "recording": snap})
    return snap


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
        "ollama": {
            "enabled": OLLAMA_ENABLED,
            "model": OLLAMA_MODEL,
            "available": bool(ds.analysis and ds.analysis.get("available")),
        },
        "server_time": time.time(),
        "devices_online": sum(1 for d in state.devices.values() if d.online),
    }


@app.get("/api/analysis")
async def ai_analysis(device_id: str = Query(DEFAULT_DEVICE_ID)):
    device_id = check_device_id(device_id)
    ds = get_device(device_id)
    if ds.analysis:
        return ds.analysis
    return {
        "device_id": device_id,
        "model": OLLAMA_MODEL,
        "enabled": OLLAMA_ENABLED,
        "available": False,
        "pending": bool(ds.latest or (ds.analysis_task and not ds.analysis_task.done())),
        "message": (
            "Menganalisis data sensor..." if ds.latest and OLLAMA_ENABLED
            else "Menunggu data sensor." if OLLAMA_ENABLED
            else "Analisis LLM dinonaktifkan di config.env."
        ),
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


CORE_TABLES = ("devices", "readings", "events", "device_settings", "settings")
SHEET_MAX_ROWS = 50000


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


async def _list_public_tables() -> tuple[list[dict], int]:
    """Ambil daftar seluruh tabel publik PostgreSQL beserta ukuran, kolom, dan jumlah baris."""
    table_rows = await state.pool.fetch(
        """SELECT c.relname AS name,
                  pg_total_relation_size(c.oid) AS size_bytes,
                  pg_size_pretty(pg_total_relation_size(c.oid)) AS size
           FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind = 'r'
           ORDER BY c.relname"""
    )
    column_rows = await state.pool.fetch(
        """SELECT table_name, column_name, data_type, is_nullable
           FROM information_schema.columns
           WHERE table_schema = 'public'
           ORDER BY table_name, ordinal_position"""
    )
    pk_rows = await state.pool.fetch(
        """SELECT c.relname AS table_name, a.attname AS column_name
           FROM pg_index i
           JOIN pg_class c ON c.oid = i.indrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
           WHERE n.nspname = 'public' AND i.indisprimary"""
    )
    pk_by_table: dict[str, set[str]] = {}
    for pk in pk_rows:
        pk_by_table.setdefault(pk["table_name"], set()).add(pk["column_name"])

    columns_by_table: dict[str, list[dict]] = {}
    for col in column_rows:
        tname = col["table_name"]
        cname = col["column_name"]
        columns_by_table.setdefault(tname, []).append({
            "name": cname,
            "type": col["data_type"],
            "is_pk": cname in pk_by_table.get(tname, set()),
            "nullable": col["is_nullable"] == "YES",
        })

    tables = []
    total_rows = 0
    for t in table_rows:
        name = t["name"]
        ident = _quote_ident(name)
        row_count = int(await state.pool.fetchval(f"SELECT count(*) FROM {ident}") or 0)
        total_rows += row_count
        tables.append({
            "name": name,
            "rows": row_count,
            "size": t["size"],
            "size_bytes": int(t["size_bytes"] or 0),
            "columns": columns_by_table.get(name, []),
            "is_core": name in CORE_TABLES,
        })
    return tables, total_rows


async def _ensure_public_table(table: str) -> str:
    """Pastikan tabel ada di schema public dan kembalikan nama pastinya."""
    name = (table or "").strip()
    if not name:
        raise HTTPException(400, "Nama tabel wajib diisi")
    found = await state.pool.fetchval(
        """SELECT c.relname
           FROM pg_class c
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname = $1""",
        name,
    )
    if not found:
        raise HTTPException(404, f"Tabel '{name}' tidak ditemukan")
    return found


async def _table_column_names(table: str) -> list[str]:
    rows = await state.pool.fetch(
        """SELECT column_name
           FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = $1
           ORDER BY ordinal_position""",
        table,
    )
    return [r["column_name"] for r in rows]


@app.get("/api/db/overview")
async def db_overview(limit: int = Query(25, ge=1, le=500),
                      device_id: Optional[str] = Query(None),
                      recording_action: Optional[Literal["start", "update", "pause", "resume", "continuous"]] = None,
                      interval_sec: Optional[float] = Query(None, ge=0.5, le=86400)):
    """Snapshot database untuk halaman Database (tabel, topik, payload, ESP)."""
    if recording_action is not None:
        await set_db_recording(RecordingConfigReq(
            action=recording_action, interval_sec=interval_sec, device_id="all",
        ))
    db_info = await state.pool.fetchrow(
        """SELECT current_database() AS name,
                  current_setting('server_version') AS version,
                  current_setting('TimeZone') AS timezone,
                  pg_size_pretty(pg_database_size(current_database())) AS size,
                  pg_database_size(current_database()) AS size_bytes""")

    tables, total_rows = await _list_public_tables()
    existing_tables = {t["name"] for t in tables}

    devices_list = await device_summaries() if "devices" in existing_tables else []
    reading_counts = {}
    if "readings" in existing_tables:
        reading_counts = {
            r["device_id"]: int(r["n"])
            for r in await state.pool.fetch(
                "SELECT device_id, count(*) AS n FROM readings GROUP BY device_id")
        }
    event_counts = {}
    if "events" in existing_tables:
        event_counts = {
            r["device_id"]: int(r["n"])
            for r in await state.pool.fetch(
                "SELECT device_id, count(*) AS n FROM events GROUP BY device_id")
        }
    for dev in devices_list:
        dev["readings_count"] = reading_counts.get(dev["device_id"], 0)
        dev["events_count"] = event_counts.get(dev["device_id"], 0)

    # Tabel "Pembacaan Terbaru" mengikuti ruangan/perangkat yang dipilih.
    # Kosong / all berarti semua perangkat (kompatibel dengan pemanggil lama).
    reading_device = (device_id or "").strip()
    if reading_device.lower() in ("", "all", "semua", "*"):
        reading_device = ""
    else:
        reading_device = check_device_id(reading_device)

    readings_out = []
    if "readings" in existing_tables:
        r_cols = set(await _table_column_names("readings"))
        reading_where = ""
        reading_args = [limit]
        if reading_device and "device_id" in r_cols:
            reading_args.append(reading_device)
            reading_where = "WHERE r.device_id = $2"

        sel_parts = [
            "r.id" if "id" in r_cols else "0 AS id",
            "extract(epoch FROM r.ts) AS ts" if "ts" in r_cols else "extract(epoch FROM now()) AS ts",
            "r.device_id" if "device_id" in r_cols else "'' AS device_id",
            ("COALESCE(d.name, r.device_id) AS device_name" if ("devices" in existing_tables and "device_id" in r_cols)
             else ("r.device_id AS device_name" if "device_id" in r_cols else "'' AS device_name")),
        ]
        for cname in ("temperature", "humidity", "gas", "light", "sound", "sound_value", "sound_db",
                      "motor1", "motor2", "relay1", "relay2", "mode", "comfort"):
            sel_parts.append(f"r.{cname}" if cname in r_cols else f"NULL AS {cname}")
        join_sql = "LEFT JOIN devices d ON d.device_id = r.device_id" if ("devices" in existing_tables and "device_id" in r_cols) else ""
        order_col = "r.ts DESC" if "ts" in r_cols else ("r.id DESC" if "id" in r_cols else "1")
        reading_sql = f"""SELECT {', '.join(sel_parts)}
                          FROM readings r
                          {join_sql}
                          {reading_where}
                          ORDER BY {order_col}
                          LIMIT $1"""
        reading_rows = await state.pool.fetch(reading_sql, *reading_args)
        readings_out = [{
            "id": int(x["id"] or 0),
            "ts": float(x["ts"]),
            "device_id": x["device_id"],
            "device_name": x["device_name"],
            "temperature": None if x["temperature"] is None else round(float(x["temperature"]), 1),
            "humidity": None if x["humidity"] is None else round(float(x["humidity"]), 1),
            "gas": x["gas"],
            "light": x["light"],
            "sound": bool(x["sound"]),
            "sound_value": x["sound_value"],
            "sound_db": float(x["sound_db"]) if x["sound_db"] is not None else adc_to_db(x["sound_value"]),
            "motor1": int(x["motor1"] or 0),
            "motor2": int(x["motor2"] or 0),
            "relay1": bool(x["relay1"]),
            "relay2": bool(x["relay2"]),
            "mode": x["mode"] or "auto",
            "comfort": None if x["comfort"] is None else int(x["comfort"]),
        } for x in reading_rows]

    events_out = []
    if "events" in existing_tables:
        e_cols = set(await _table_column_names("events"))
        e_parts = [
            "id" if "id" in e_cols else "0 AS id",
            "extract(epoch FROM ts) AS ts" if "ts" in e_cols else "extract(epoch FROM now()) AS ts",
            "device_id" if "device_id" in e_cols else "NULL AS device_id",
            "kind" if "kind" in e_cols else "'info' AS kind",
            "message" if "message" in e_cols else "'' AS message",
        ]
        e_order = "ts DESC" if "ts" in e_cols else ("id DESC" if "id" in e_cols else "1")
        event_rows = await state.pool.fetch(
            f"SELECT {', '.join(e_parts)} FROM events ORDER BY {e_order} LIMIT $1", limit)
        events_out = [{
            "id": int(x["id"] or 0),
            "ts": float(x["ts"]),
            "device_id": x["device_id"],
            "kind": x["kind"],
            "message": x["message"],
        } for x in event_rows]

    settings_out = []
    if "device_settings" in existing_tables:
        ds_cols = set(await _table_column_names("device_settings"))
        ds_parts = [
            "device_id" if "device_id" in ds_cols else "'' AS device_id",
            "key" if "key" in ds_cols else "'' AS key",
            "value::text AS value" if "value" in ds_cols else "'null' AS value",
            "extract(epoch FROM updated_at) AS updated_at" if "updated_at" in ds_cols else "NULL::double precision AS updated_at",
        ]
        ds_order = ", ".join(c for c in ("device_id", "key") if c in ds_cols) or "1"
        setting_rows = await state.pool.fetch(
            f"SELECT {', '.join(ds_parts)} FROM device_settings ORDER BY {ds_order}")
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

    missing_core_cols: list[str] = []
    for tname, req_cols in (
        ("readings", ("temperature", "humidity", "gas", "light", "sound", "sound_value", "sound_db", "motor1", "motor2", "relay1", "relay2", "mode", "dht_ok", "comfort")),
        ("events", ("device_id", "ts", "kind", "message")),
        ("devices", ("name", "location", "enabled", "auth_token", "last_rssi")),
    ):
        if tname in existing_tables:
            t_cols = {c["name"] for c in next((t["columns"] for t in tables if t["name"] == tname), [])}
            for rc in req_cols:
                if rc not in t_cols:
                    missing_core_cols.append(f"{tname}.{rc}")

    return {
        "generated_at": time.time(),
        "readings_device_id": reading_device or None,
        "retention_days": RETENTION_DAYS,
        "recording": recording_snapshot(),
        "core_tables": list(CORE_TABLES),
        "missing_core_tables": [t for t in CORE_TABLES if t not in existing_tables],
        "missing_core_columns": missing_core_cols,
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
            "public_api_base": public_api_base(),
            "zenoh_connected": state.zenoh_ok,
        },
        "payload": {
            "fields": PAYLOAD_FIELDS,
            "example_data": {
                "device_id": DEFAULT_DEVICE_ID,
                "key": "sr_tok_xxxxxxxxxxxxxxxx",
                "t": 26.4, "h": 61.7, "gas": 509, "ldr": 459, "snd": 0, "snd_val": 420, "snd_db": 52.5,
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
            {"key": "id", "db_col": "id", "label": "ID", "type": "int", "sql": "r.id", "editable": False},
            {"key": "ts_wib", "db_col": "ts", "label": "Waktu (WIB)", "type": "text", "sql": "r.ts", "editable": True},
            {"key": "device_id", "db_col": "device_id", "label": "ID Perangkat", "type": "text", "sql": "r.device_id", "editable": True},
            {"key": "device_name", "db_col": None, "label": "Nama Ruangan", "type": "text", "sql": "COALESCE(d.name, r.device_id)", "editable": False},
            {"key": "location", "db_col": None, "label": "Lokasi", "type": "text", "sql": "COALESCE(d.location, '-')", "editable": False},
            {"key": "temperature", "db_col": "temperature", "label": "Suhu (°C)", "type": "num", "sql": "r.temperature", "editable": True},
            {"key": "humidity", "db_col": "humidity", "label": "Kelembapan (%)", "type": "num", "sql": "r.humidity", "editable": True},
            {"key": "dht_ok", "db_col": "dht_ok", "label": "Status BME280", "type": "text", "sql": "r.dht_ok", "editable": True},
            {"key": "gas", "db_col": "gas", "label": "Gas MQ-135", "type": "int", "sql": "r.gas", "editable": True},
            {"key": "light", "db_col": "light", "label": "Cahaya", "type": "int", "sql": "r.light", "editable": True},
            {"key": "sound_value", "db_col": "sound_value", "label": "Suara", "type": "int", "sql": "r.sound_value", "editable": True},
            {"key": "sound_db", "db_col": "sound_db", "label": "Level Suara (dB relatif)", "type": "num", "sql": "r.sound_db", "editable": False},
            {"key": "sound", "db_col": "sound", "label": "Deteksi Suara", "type": "bool", "sql": "r.sound", "editable": True},
            {"key": "motor1", "db_col": "motor1", "label": "Motor 1 (PWM)", "type": "int", "sql": "r.motor1", "editable": True},
            {"key": "motor2", "db_col": "motor2", "label": "Motor 2 (PWM)", "type": "int", "sql": "r.motor2", "editable": True},
            {"key": "relay1", "db_col": "relay1", "label": "Relay 1", "type": "bool", "sql": "r.relay1", "editable": True},
            {"key": "relay2", "db_col": "relay2", "label": "Relay 2", "type": "bool", "sql": "r.relay2", "editable": True},
            {"key": "mode", "db_col": "mode", "label": "Mode", "type": "text", "sql": "r.mode", "editable": True},
            {"key": "comfort", "db_col": "comfort", "label": "Skor Kenyamanan", "type": "int", "sql": "r.comfort", "editable": True},
            {"key": "ts_iso", "db_col": "ts", "label": "Timestamp ISO", "type": "text", "sql": "r.ts", "editable": True},
        ],
        "default_sort": "ts_wib",
        "default_dir": "desc",
    },
    "events": {
        "pk_fields": ["id"],
        "columns": [
            {"key": "id", "db_col": "id", "label": "ID", "type": "int", "sql": "e.id", "editable": False},
            {"key": "ts_wib", "db_col": "ts", "label": "Waktu (WIB)", "type": "text", "sql": "e.ts", "editable": True},
            {"key": "device_id", "db_col": "device_id", "label": "ID Perangkat", "type": "text", "sql": "e.device_id", "editable": True},
            {"key": "device_name", "db_col": None, "label": "Nama Ruangan", "type": "text", "sql": "COALESCE(d.name, e.device_id)", "editable": False},
            {"key": "kind", "db_col": "kind", "label": "Jenis", "type": "text", "sql": "e.kind", "editable": True},
            {"key": "message", "db_col": "message", "label": "Pesan", "type": "text", "sql": "e.message", "editable": True},
            {"key": "ts_iso", "db_col": "ts", "label": "Timestamp ISO", "type": "text", "sql": "e.ts", "editable": True},
        ],
        "default_sort": "ts_wib",
        "default_dir": "desc",
    },
    "devices": {
        "pk_fields": ["device_id"],
        "columns": [
            {"key": "device_id", "db_col": "device_id", "label": "ID Perangkat", "type": "text", "sql": "device_id", "editable": False},
            {"key": "name", "db_col": "name", "label": "Nama Ruangan", "type": "text", "sql": "name", "editable": True},
            {"key": "location", "db_col": "location", "label": "Lokasi", "type": "text", "sql": "location", "editable": True},
            {"key": "enabled", "db_col": "enabled", "label": "Aktif", "type": "bool", "sql": "enabled", "editable": True},
            {"key": "auth_token", "db_col": "auth_token", "label": "Auth Token", "type": "text", "sql": "auth_token", "editable": True},
            {"key": "last_rssi", "db_col": "last_rssi", "label": "RSSI (dBm)", "type": "int", "sql": "last_rssi", "editable": True},
            {"key": "last_seen_wib", "db_col": "last_seen", "label": "Terakhir Terlihat", "type": "text", "sql": "last_seen", "editable": False},
            {"key": "readings_count", "db_col": None, "label": "Jumlah Readings", "type": "int", "sql": "readings_count", "editable": False},
            {"key": "created_at_wib", "db_col": "created_at", "label": "Dibuat", "type": "text", "sql": "created_at", "editable": False},
        ],
        "default_sort": "device_id",
        "default_dir": "asc",
    },
    "device_settings": {
        "pk_fields": ["device_id", "key"],
        "columns": [
            {"key": "device_id", "db_col": "device_id", "label": "ID Perangkat", "type": "text", "sql": "device_id", "editable": False},
            {"key": "key", "db_col": "key", "label": "Kunci", "type": "text", "sql": "key", "editable": False},
            {"key": "value", "db_col": "value", "label": "Nilai (JSONB)", "type": "text", "sql": "value::text", "editable": True},
            {"key": "updated_at_wib", "db_col": "updated_at", "label": "Diperbarui", "type": "text", "sql": "updated_at", "editable": False},
        ],
        "default_sort": "device_id",
        "default_dir": "asc",
    },
    "settings": {
        "pk_fields": ["key"],
        "columns": [
            {"key": "key", "db_col": "key", "label": "Kunci", "type": "text", "sql": "key", "editable": False},
            {"key": "value", "db_col": "value", "label": "Nilai (JSONB)", "type": "text", "sql": "value::text", "editable": True},
            {"key": "updated_at_wib", "db_col": "updated_at", "label": "Diperbarui", "type": "text", "sql": "updated_at", "editable": False},
        ],
        "default_sort": "key",
        "default_dir": "asc",
    },
}


def _fmt_dt(dt):
    if dt is None:
        return ("", "")
    local_dt = dt.astimezone()
    return (local_dt.strftime("%Y-%m-%d %H:%M:%S"), local_dt.isoformat(timespec="seconds"))


def _pg_col_kind(data_type: str, udt_name: str) -> str:
    dt = (data_type or "").lower()
    udt = (udt_name or "").lower()
    if dt in ("smallint", "integer", "bigint") or udt in ("int2", "int4", "int8"):
        return "int"
    if dt in ("real", "double precision", "numeric", "decimal") or udt in ("float4", "float8", "numeric"):
        return "num"
    if dt == "boolean" or udt == "bool":
        return "bool"
    if "timestamp" in dt or dt == "date":
        return "ts"
    if dt in ("json", "jsonb") or udt in ("json", "jsonb"):
        return "json"
    return "text"


async def _dynamic_table_meta(table: str) -> dict:
    """Bangun metadata kolom & primary key secara dinamis untuk tabel PostgreSQL apa pun."""
    col_rows = await state.pool.fetch(
        """SELECT column_name, data_type, udt_name
           FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = $1
           ORDER BY ordinal_position""",
        table,
    )
    pk_rows = await state.pool.fetch(
        """SELECT a.attname AS column_name
           FROM pg_index i
           JOIN pg_class c ON c.oid = i.indrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
           WHERE n.nspname = 'public' AND c.relname = $1 AND i.indisprimary
           ORDER BY array_position(i.indkey, a.attnum)""",
        table,
    )
    pk_cols = [r["column_name"] for r in pk_rows]
    pk_set = set(pk_cols)
    columns = []
    for c in col_rows:
        cname = c["column_name"]
        kind = _pg_col_kind(c["data_type"], c["udt_name"])
        ident = _quote_ident(cname)
        columns.append({
            "key": cname,
            "label": cname,
            "type": "int" if kind == "int" else ("num" if kind == "num" else ("bool" if kind == "bool" else "text")),
            "pg_kind": kind,
            "sql": f"{ident}::text" if kind == "json" else ident,
            "editable": cname not in pk_set,
        })
    uses_ctid = not pk_cols
    if uses_ctid:
        pk_fields = ["__ctid"]
        default_sort = "__ctid"
    else:
        pk_fields = pk_cols
        default_sort = pk_cols[0]
    col_names = {c["key"] for c in columns}
    date_col = next((c for c in ("ts", "created_at", "updated_at") if c in col_names), None)
    return {
        "pk_fields": pk_fields,
        "uses_ctid": uses_ctid,
        "columns": columns,
        "default_sort": default_sort,
        "default_dir": "desc" if date_col else "asc",
        "has_device_col": "device_id" in col_names,
        "date_col": date_col,
    }


def _build_core_where(
    table: str,
    existing_tables: set[str],
    dev_filter: str,
    dt_start: Optional[datetime.datetime],
    dt_end: Optional[datetime.datetime],
    search_q: str,
    actual_cols: Optional[set[str]] = None,
) -> tuple[str, list[Any]]:
    """Bangun klausa WHERE berparameter untuk filter tabel inti Mode Sheet."""
    clauses: list[str] = []
    params: list[Any] = []
    has_devices = "devices" in existing_tables
    cols = actual_cols

    def has_col(name: str) -> bool:
        return cols is None or name in cols

    if table == "readings":
        if dev_filter and has_col("device_id"):
            params.append(dev_filter)
            clauses.append(f"r.device_id = ${len(params)}")
        if dt_start is not None and has_col("ts"):
            params.append(dt_start)
            clauses.append(f"r.ts >= ${len(params)}")
        if dt_end is not None and has_col("ts"):
            params.append(dt_end)
            clauses.append(f"r.ts <= ${len(params)}")
        if search_q:
            params.append(f"%{search_q}%")
            p = f"${len(params)}"
            s_parts = []
            if has_col("device_id"):
                s_parts.append(f"r.device_id ILIKE {p}")
                if has_devices:
                    s_parts.append(f"COALESCE(d.name,'') ILIKE {p}")
                    s_parts.append(f"COALESCE(d.location,'') ILIKE {p}")
            for cname in ("mode", "id", "temperature", "humidity", "gas", "light", "sound_value", "sound_db", "comfort"):
                if has_col(cname):
                    s_parts.append(f"COALESCE(r.{cname}::text,'') ILIKE {p}")
            if s_parts:
                clauses.append("(" + " OR ".join(s_parts) + ")")
    elif table == "events":
        if dev_filter and has_col("device_id"):
            params.append(dev_filter)
            clauses.append(f"e.device_id = ${len(params)}")
        if dt_start is not None and has_col("ts"):
            params.append(dt_start)
            clauses.append(f"e.ts >= ${len(params)}")
        if dt_end is not None and has_col("ts"):
            params.append(dt_end)
            clauses.append(f"e.ts <= ${len(params)}")
        if search_q:
            params.append(f"%{search_q}%")
            p = f"${len(params)}"
            s_parts = []
            if has_col("device_id"):
                s_parts.append(f"COALESCE(e.device_id,'') ILIKE {p}")
                if has_devices:
                    s_parts.append(f"COALESCE(d.name,'') ILIKE {p}")
            for cname in ("kind", "message", "id"):
                if has_col(cname):
                    s_parts.append(f"COALESCE(e.{cname}::text,'') ILIKE {p}")
            if s_parts:
                clauses.append("(" + " OR ".join(s_parts) + ")")
    elif table == "devices":
        if dev_filter and has_col("device_id"):
            params.append(dev_filter)
            clauses.append(f"device_id = ${len(params)}")
        if search_q:
            params.append(f"%{search_q}%")
            p = f"${len(params)}"
            s_parts = [f"COALESCE({c}::text,'') ILIKE {p}" for c in ("device_id", "name", "location", "auth_token") if has_col(c)]
            if s_parts:
                clauses.append("(" + " OR ".join(s_parts) + ")")
    elif table == "device_settings":
        if dev_filter and has_col("device_id"):
            params.append(dev_filter)
            clauses.append(f"device_id = ${len(params)}")
        if search_q:
            params.append(f"%{search_q}%")
            p = f"${len(params)}"
            s_parts = [f"COALESCE({c}::text,'') ILIKE {p}" for c in ("device_id", "key", "value") if has_col(c)]
            if s_parts:
                clauses.append("(" + " OR ".join(s_parts) + ")")
    elif table == "settings":
        if search_q:
            params.append(f"%{search_q}%")
            p = f"${len(params)}"
            s_parts = [f"COALESCE({c}::text,'') ILIKE {p}" for c in ("key", "value") if has_col(c)]
            if s_parts:
                clauses.append("(" + " OR ".join(s_parts) + ")")

    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where_sql, params


def _build_dynamic_where(
    meta: dict,
    dev_filter: str,
    dt_start: Optional[datetime.datetime],
    dt_end: Optional[datetime.datetime],
    search_q: str,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if dev_filter and meta["has_device_col"]:
        params.append(dev_filter)
        clauses.append(f"device_id::text = ${len(params)}")
    if meta["date_col"]:
        d_ident = _quote_ident(meta["date_col"])
        if dt_start is not None:
            params.append(dt_start)
            clauses.append(f"{d_ident} >= ${len(params)}")
        if dt_end is not None:
            params.append(dt_end)
            clauses.append(f"{d_ident} <= ${len(params)}")
    if search_q and meta["columns"]:
        params.append(f"%{search_q}%")
        p = f"${len(params)}"
        parts = [f"COALESCE({_quote_ident(c['key'])}::text, '') ILIKE {p}" for c in meta["columns"]]
        clauses.append("(" + " OR ".join(parts) + ")")
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where_sql, params


async def _fetch_sheet_data(
    table: str,
    device_id: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
    q: Optional[str],
    sort_by: Optional[str],
    sort_dir: Literal["asc", "desc"],
    limit: Optional[int],
    offset: int,
):
    """Ambil data tabel apa saja untuk mode spreadsheet (paginasi kapasitas besar atau ekspor penuh)."""
    table = await _ensure_public_table(table)
    tables_meta, _ = await _list_public_tables()
    existing_tables = {t["name"] for t in tables_meta}
    table_counts = {t["name"]: t["rows"] for t in tables_meta}
    has_devices = "devices" in existing_tables
    has_readings = "readings" in existing_tables

    dev_filter = (device_id or "").strip()
    if dev_filter.lower() in ("", "all", "semua", "*"):
        dev_filter = ""
    else:
        dev_filter = check_device_id(dev_filter)

    dt_start = parse_date_param(start_date, is_end=False)
    dt_end = parse_date_param(end_date, is_end=True)
    search_q = (q or "").strip()

    # limit == 0 berarti tampilkan seluruh baris (dibatasi aman pada SHEET_MAX_ROWS).
    # limit is None dipakai oleh ekspor CSV penuh tanpa batas baris.
    effective_limit = SHEET_MAX_ROWS if limit == 0 else limit

    if table in SHEET_TABLES:
        spec = SHEET_TABLES[table]
        actual_cols = set(await _table_column_names(table))
        pk_set = set(spec["pk_fields"])
        active_cols = [
            c for c in spec["columns"]
            if (c["db_col"] is None and (table != "devices" or has_readings))
            or (c["db_col"] in actual_cols)
        ]
        if not active_cols:
            active_cols = spec["columns"]
        col_map = {c["key"]: c for c in active_cols}
        fallback_sort = spec["default_sort"] if spec["default_sort"] in col_map else active_cols[0]["key"]
        active_sort = sort_by if sort_by in col_map else fallback_sort
        active_dir = sort_dir if sort_by in col_map else (sort_dir or spec["default_dir"])
        if sort_by is None:
            active_dir = spec["default_dir"]

        sort_expr = col_map[active_sort]["sql"]
        if table in ("readings", "events") and not has_devices:
            if active_sort == "device_name":
                sort_expr = ("r.device_id" if table == "readings" else "e.device_id") if "device_id" in actual_cols else "1"
            elif active_sort == "location":
                sort_expr = "'-'"
        if table == "devices" and not has_readings and active_sort == "readings_count":
            sort_expr = "0"
        order_sql = f"{sort_expr} {'ASC' if active_dir == 'asc' else 'DESC'} NULLS LAST"

        where_sql, params = _build_core_where(
            table, existing_tables, dev_filter, dt_start, dt_end, search_q, actual_cols
        )
        has_device_col = table in ("readings", "events", "devices", "device_settings") and ("device_id" in actual_cols)
        has_date_col = table in ("readings", "events") and ("ts" in actual_cols)
        pk_fields = [k for k in spec["pk_fields"] if k in actual_cols]
        columns_out = [
            {
                "key": c["key"],
                "db_col": c["db_col"],
                "label": c["label"],
                "type": c["type"],
                "editable": bool(c.get("editable")),
                "clearable": bool(c["db_col"] and c["db_col"] not in pk_set),
                "droppable": bool(c["db_col"] and c["db_col"] not in pk_set),
            }
            for c in active_cols
        ]

        if table == "readings":
            join_sql = "LEFT JOIN devices d ON d.device_id = r.device_id" if (has_devices and "device_id" in actual_cols) else ""
            sel_name = "COALESCE(d.name, r.device_id) AS device_name" if (has_devices and "device_id" in actual_cols) else ("r.device_id AS device_name" if "device_id" in actual_cols else "'-' AS device_name")
            sel_loc = "COALESCE(d.location, '-') AS location" if (has_devices and "device_id" in actual_cols) else "'-' AS location"
            filtered_total = int(await state.pool.fetchval(
                f"SELECT count(*) FROM readings r {join_sql} {where_sql}", *params) or 0)
            fetch_params = list(params)
            limit_sql = ""
            if effective_limit is not None:
                fetch_params.extend([effective_limit, offset])
                limit_sql = f"LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
            r_sel = [
                "r.id" if "id" in actual_cols else "0 AS id",
                "r.ts" if "ts" in actual_cols else "NULL::timestamptz AS ts",
                "r.device_id" if "device_id" in actual_cols else "'-' AS device_id",
                sel_name,
                sel_loc,
            ] + [f"r.{cname}" if cname in actual_cols else f"NULL AS {cname}" for cname in (
                "temperature", "humidity", "dht_ok", "gas", "light", "sound",
                "sound_value", "sound_db", "motor1", "motor2", "relay1", "relay2", "mode", "comfort"
            )]
            tie_order = ", r.id DESC" if "id" in actual_cols else ""
            db_rows = await state.pool.fetch(
                f"""SELECT {', '.join(r_sel)}
                    FROM readings r
                    {join_sql}
                    {where_sql}
                    ORDER BY {order_sql}{tie_order}
                    {limit_sql}""",
                *fetch_params,
            )
            rows = []
            for x in db_rows:
                ts_wib, ts_iso = _fmt_dt(x["ts"])
                row_item = {
                    "id": int(x["id"] or 0),
                    "ts_wib": ts_wib,
                    "device_id": x["device_id"],
                    "device_name": x["device_name"],
                    "location": x["location"],
                    "temperature": None if x["temperature"] is None else round(float(x["temperature"]), 1),
                    "humidity": None if x["humidity"] is None else round(float(x["humidity"]), 1),
                    "dht_ok": None if x["dht_ok"] is None else ("Normal" if x["dht_ok"] else "Error"),
                    "gas": x["gas"],
                    "light": x["light"],
                    "sound_value": x["sound_value"],
                    "sound_db": (round(float(x["sound_db"]), 1) if x["sound_db"] is not None
                                 else adc_to_db(x["sound_value"])),
                    "sound": None if x["sound"] is None else ("Ya" if x["sound"] else "Tidak"),
                    "motor1": None if x["motor1"] is None else int(x["motor1"]),
                    "motor2": None if x["motor2"] is None else int(x["motor2"]),
                    "relay1": None if x["relay1"] is None else ("ON" if x["relay1"] else "OFF"),
                    "relay2": None if x["relay2"] is None else ("ON" if x["relay2"] else "OFF"),
                    "mode": None if x["mode"] is None else ("Otomatis" if x["mode"] == "auto" else "Manual"),
                    "comfort": x["comfort"],
                    "ts_iso": ts_iso,
                }
                rows.append({k: row_item[k] for k in col_map})

        elif table == "events":
            join_sql = "LEFT JOIN devices d ON d.device_id = e.device_id" if (has_devices and "device_id" in actual_cols) else ""
            sel_name = "COALESCE(d.name, e.device_id) AS device_name" if (has_devices and "device_id" in actual_cols) else ("e.device_id AS device_name" if "device_id" in actual_cols else "'-' AS device_name")
            filtered_total = int(await state.pool.fetchval(
                f"SELECT count(*) FROM events e {join_sql} {where_sql}", *params) or 0)
            fetch_params = list(params)
            limit_sql = ""
            if effective_limit is not None:
                fetch_params.extend([effective_limit, offset])
                limit_sql = f"LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
            e_sel = [
                "e.id" if "id" in actual_cols else "0 AS id",
                "e.ts" if "ts" in actual_cols else "NULL::timestamptz AS ts",
                "e.device_id" if "device_id" in actual_cols else "'-' AS device_id",
                sel_name,
                "e.kind" if "kind" in actual_cols else "NULL AS kind",
                "e.message" if "message" in actual_cols else "NULL AS message",
            ]
            tie_order = ", e.id DESC" if "id" in actual_cols else ""
            db_rows = await state.pool.fetch(
                f"""SELECT {', '.join(e_sel)}
                    FROM events e
                    {join_sql}
                    {where_sql}
                    ORDER BY {order_sql}{tie_order}
                    {limit_sql}""",
                *fetch_params,
            )
            rows = []
            for x in db_rows:
                ts_wib, ts_iso = _fmt_dt(x["ts"])
                row_item = {
                    "id": int(x["id"] or 0),
                    "ts_wib": ts_wib,
                    "device_id": x["device_id"] or "-",
                    "device_name": x["device_name"] or "-",
                    "kind": x["kind"] or "-",
                    "message": x["message"] or "",
                    "ts_iso": ts_iso,
                }
                rows.append({k: row_item[k] for k in col_map})

        elif table == "devices":
            filtered_total = int(await state.pool.fetchval(
                f"SELECT count(*) FROM devices {where_sql}", *params) or 0)
            fetch_params = list(params)
            limit_sql = ""
            if effective_limit is not None:
                fetch_params.extend([effective_limit, offset])
                limit_sql = f"LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
            rc_sql = "(SELECT count(*) FROM readings r WHERE r.device_id = d.device_id)" if (has_readings and "device_id" in actual_cols) else "0"
            d_sel = [
                "d.device_id" if "device_id" in actual_cols else "'-' AS device_id",
                "d.name" if "name" in actual_cols else "'-' AS name",
                "d.location" if "location" in actual_cols else "NULL AS location",
                "d.enabled" if "enabled" in actual_cols else "true AS enabled",
                "d.auth_token" if "auth_token" in actual_cols else "NULL AS auth_token",
                "d.last_rssi" if "last_rssi" in actual_cols else "NULL AS last_rssi",
                "d.last_seen" if "last_seen" in actual_cols else "NULL::timestamptz AS last_seen",
                "d.created_at" if "created_at" in actual_cols else "NULL::timestamptz AS created_at",
                f"{rc_sql} AS readings_count",
            ]
            db_rows = await state.pool.fetch(
                f"""SELECT * FROM (
                      SELECT {', '.join(d_sel)}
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
                row_item = {
                    "device_id": x["device_id"],
                    "name": x["name"],
                    "location": x["location"] or "-",
                    "enabled": None if x["enabled"] is None else ("Ya" if x["enabled"] else "Tidak"),
                    "auth_token": x["auth_token"] or "-",
                    "last_rssi": x["last_rssi"],
                    "last_seen_wib": ls_wib or "Belum pernah",
                    "readings_count": int(x["readings_count"] or 0),
                    "created_at_wib": ca_wib,
                }
                rows.append({k: row_item[k] for k in col_map})

        elif table == "device_settings":
            filtered_total = int(await state.pool.fetchval(
                f"SELECT count(*) FROM device_settings {where_sql}", *params) or 0)
            fetch_params = list(params)
            limit_sql = ""
            if effective_limit is not None:
                fetch_params.extend([effective_limit, offset])
                limit_sql = f"LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
            ds_sel = [
                "device_id" if "device_id" in actual_cols else "'-' AS device_id",
                "key" if "key" in actual_cols else "'-' AS key",
                "value::text AS value" if "value" in actual_cols else "NULL AS value",
                "updated_at" if "updated_at" in actual_cols else "NULL::timestamptz AS updated_at",
            ]
            db_rows = await state.pool.fetch(
                f"""SELECT {', '.join(ds_sel)}
                    FROM device_settings
                    {where_sql}
                    ORDER BY {order_sql}
                    {limit_sql}""",
                *fetch_params,
            )
            rows = []
            for x in db_rows:
                up_wib, _ = _fmt_dt(x["updated_at"])
                row_item = {
                    "device_id": x["device_id"],
                    "key": x["key"],
                    "value": x["value"],
                    "updated_at_wib": up_wib,
                }
                rows.append({k: row_item[k] for k in col_map})

        else:  # settings
            filtered_total = int(await state.pool.fetchval(
                f"SELECT count(*) FROM settings {where_sql}", *params) or 0)
            fetch_params = list(params)
            limit_sql = ""
            if effective_limit is not None:
                fetch_params.extend([effective_limit, offset])
                limit_sql = f"LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
            s_sel = [
                "key" if "key" in actual_cols else "'-' AS key",
                "value::text AS value" if "value" in actual_cols else "NULL AS value",
                "updated_at" if "updated_at" in actual_cols else "NULL::timestamptz AS updated_at",
            ]
            db_rows = await state.pool.fetch(
                f"""SELECT {', '.join(s_sel)}
                    FROM settings
                    {where_sql}
                    ORDER BY {order_sql}
                    {limit_sql}""",
                *fetch_params,
            )
            rows = []
            for x in db_rows:
                up_wib, _ = _fmt_dt(x["updated_at"])
                row_item = {
                    "key": x["key"],
                    "value": x["value"],
                    "updated_at_wib": up_wib,
                }
                rows.append({k: row_item[k] for k in col_map})

    else:
        meta = await _dynamic_table_meta(table)
        ident = _quote_ident(table)
        col_map = {c["key"]: c for c in meta["columns"]}
        pk_set = set(meta["pk_fields"])
        active_sort = sort_by if sort_by in col_map else meta["default_sort"]
        active_dir = sort_dir if sort_by in col_map else (sort_dir or meta["default_dir"])
        if sort_by is None:
            active_dir = meta["default_dir"]

        if active_sort == "__ctid":
            order_sql = f"ctid {'ASC' if active_dir == 'asc' else 'DESC'}"
        elif active_sort in col_map:
            order_sql = f"{_quote_ident(active_sort)} {'ASC' if active_dir == 'asc' else 'DESC'} NULLS LAST"
        else:
            order_sql = "ctid ASC"

        where_sql, params = _build_dynamic_where(meta, dev_filter, dt_start, dt_end, search_q)
        has_device_col = meta["has_device_col"]
        has_date_col = bool(meta["date_col"])
        pk_fields = meta["pk_fields"]
        columns_out = [
            {
                "key": c["key"],
                "db_col": c["key"],
                "label": c["label"],
                "type": c["type"],
                "editable": bool(c.get("editable")),
                "clearable": c["key"] not in pk_set,
                "droppable": c["key"] not in pk_set,
            }
            for c in meta["columns"]
        ]

        filtered_total = int(await state.pool.fetchval(
            f"SELECT count(*) FROM {ident} {where_sql}", *params) or 0)
        fetch_params = list(params)
        limit_sql = ""
        if effective_limit is not None:
            fetch_params.extend([effective_limit, offset])
            limit_sql = f"LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}"
        select_cols = ["ctid::text AS __ctid"] + [
            f"{_quote_ident(c['key'])}::text AS {_quote_ident(c['key'])}" if c["pg_kind"] == "json" else _quote_ident(c["key"])
            for c in meta["columns"]
        ]
        db_rows = await state.pool.fetch(
            f"SELECT {', '.join(select_cols)} FROM {ident} {where_sql} ORDER BY {order_sql} {limit_sql}",
            *fetch_params,
        )
        rows = []
        for x in db_rows:
            item: dict[str, Any] = {}
            if meta["uses_ctid"]:
                item["__ctid"] = x["__ctid"]
            for c in meta["columns"]:
                v = x[c["key"]]
                if v is None:
                    item[c["key"]] = None
                elif c["pg_kind"] == "ts" and hasattr(v, "astimezone"):
                    item[c["key"]] = _fmt_dt(v)[0]
                elif c["pg_kind"] == "bool":
                    item[c["key"]] = "Ya" if v else "Tidak"
                elif c["pg_kind"] == "num":
                    item[c["key"]] = round(float(v), 4)
                else:
                    item[c["key"]] = v if isinstance(v, (int, float, str)) else str(v)
            rows.append(item)

    truncated = bool(limit == 0 and filtered_total > len(rows))
    return {
        "table": table,
        "is_core": table in CORE_TABLES,
        "pk_fields": pk_fields,
        "total": table_counts.get(table, filtered_total),
        "filtered_total": filtered_total,
        "truncated": truncated,
        "max_rows": SHEET_MAX_ROWS,
        "has_device_col": has_device_col,
        "has_date_col": has_date_col,
        "table_counts": table_counts,
        "tables": [
            {"name": t["name"], "rows": t["rows"], "size": t["size"], "is_core": t["is_core"]}
            for t in tables_meta
        ],
        "limit": limit if limit is not None else filtered_total,
        "offset": offset,
        "sort_by": active_sort,
        "sort_dir": active_dir,
        "columns": columns_out,
        "rows": rows,
    }


@app.get("/api/db/sheet")
async def db_sheet(
    table: str = Query("readings"),
    device_id: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    sort_by: Optional[str] = Query(None),
    sort_dir: Literal["asc", "desc"] = Query("desc"),
    limit: int = Query(500, ge=0, le=SHEET_MAX_ROWS),
    offset: int = Query(0, ge=0),
):
    """Endpoint spreadsheet lengkap dengan filter, pencarian, sort, dan paginasi kapasitas besar."""
    return await _fetch_sheet_data(
        table, device_id, start_date, end_date, q, sort_by, sort_dir, limit, offset
    )


@app.get("/api/db/sheet.csv")
async def db_sheet_csv(
    table: str = Query("readings"),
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
    # Pakai titik koma agar Microsoft Excel berlocale Indonesia langsung
    # memecah setiap kolom menjadi sel terpisah (koma dianggap desimal).
    w = csv.writer(buf, delimiter=";")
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
    table: str
    pk: dict[str, Any]
    updates: dict[str, Any]


class SheetDeleteReq(BaseModel):
    table: str
    mode: Literal["pks", "filtered", "truncate"] = "pks"
    pks: Optional[list[dict[str, Any]]] = None
    device_id: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    q: Optional[str] = None
    reset_identity: bool = True


class SheetColumnDeleteReq(BaseModel):
    table: str
    column: str
    mode: Literal["clear", "drop"] = "clear"
    scope: Literal["all", "filtered", "pks"] = "all"
    pks: Optional[list[dict[str, Any]]] = None
    device_id: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    q: Optional[str] = None


class DbWipeReq(BaseModel):
    mode: Literal["truncate_all", "drop_all"] = "truncate_all"
    confirm: str = ""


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


def _coerce_dynamic_cell(val: Any, col: dict) -> tuple[Any, str]:
    """Konversi nilai sel ke tipe PostgreSQL kolom tabel dinamis."""
    kind = col.get("pg_kind", "text")
    field = col["key"]
    if kind == "int":
        return _parse_int_cell(val, field), ""
    if kind == "num":
        return _parse_float_cell(val, field), ""
    if kind == "bool":
        return (None if _is_blank_cell(val) else _parse_bool_cell(val, field)), ""
    if kind == "ts":
        return (None if _is_blank_cell(val) else _parse_ts_cell(val, field)), ""
    if kind == "json":
        if _is_blank_cell(val):
            return None, "::jsonb"
        if isinstance(val, str):
            try:
                parsed = json.loads(val)
            except Exception as exc:
                raise HTTPException(400, f"Nilai JSON tidak valid untuk '{field}': {exc}")
        else:
            parsed = val
        return json.dumps(parsed), "::jsonb"
    return (None if val is None else str(val)), ""


def _parse_pg_delete_count(res: str) -> int:
    try:
        return int(str(res).split()[-1])
    except Exception:
        return 0


@app.patch("/api/db/sheet/row")
async def update_sheet_row(body: SheetRowPatch):
    """Edit satu baris pada tabel database dari Mode Sheet (tabel inti maupun kustom)."""
    if not body.updates:
        raise HTTPException(400, "Tidak ada kolom yang diubah")

    table = await _ensure_public_table(body.table)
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

    if table == "device_settings":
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
            state.devices[dev_id].saved_cfg = parsed_json
        return {"ok": True, "table": table, "pk": {"device_id": dev_id, "key": s_key}}

    if table == "settings":
        s_key = str(pk.get("key") or "").strip()
        if not s_key:
            raise HTTPException(400, "Primary key 'key' wajib diisi")
        if "value" not in updates:
            raise HTTPException(400, "Kolom yang dapat diubah pada settings hanya 'value'")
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
        params.append(s_key)
        res = await state.pool.execute(
            f"UPDATE settings SET {', '.join(set_parts)} WHERE key = ${len(params)}",
            *params,
        )
        if res == "UPDATE 0":
            raise HTTPException(404, f"Setting '{s_key}' tidak ditemukan")
        return {"ok": True, "table": table, "pk": {"key": s_key}}

    # Tabel kustom / dinamis
    meta = await _dynamic_table_meta(table)
    col_map = {c["key"]: c for c in meta["columns"]}
    for k, v in updates.items():
        if k not in col_map or not col_map[k]["editable"]:
            continue
        coerced, cast = _coerce_dynamic_cell(v, col_map[k])
        add_set(_quote_ident(k), coerced, cast)
    if not set_parts:
        raise HTTPException(400, f"Tidak ada kolom yang dapat diubah pada tabel '{table}'")

    where_parts = []
    if meta["uses_ctid"]:
        ctid_val = str(pk.get("__ctid") or "").strip()
        if not ctid_val:
            raise HTTPException(400, "Identifier '__ctid' wajib diisi")
        params.append(ctid_val)
        where_parts.append(f"ctid = ${len(params)}::text::tid")
    else:
        for pk_col in meta["pk_fields"]:
            if pk_col not in pk or pk[pk_col] is None:
                raise HTTPException(400, f"Primary key '{pk_col}' wajib diisi")
            val, cast = _coerce_dynamic_cell(pk[pk_col], col_map[pk_col])
            params.append(val)
            where_parts.append(f"{_quote_ident(pk_col)} = ${len(params)}{cast}")

    ident = _quote_ident(table)
    res = await state.pool.execute(
        f"UPDATE {ident} SET {', '.join(set_parts)} WHERE {' AND '.join(where_parts)}",
        *params,
    )
    if res == "UPDATE 0":
        raise HTTPException(404, f"Baris pada tabel '{table}' tidak ditemukan")
    return {"ok": True, "table": table, "pk": pk}


async def _after_table_mutation(table: str):
    if table == "devices":
        existing = {
            r["device_id"]
            for r in await state.pool.fetch("SELECT device_id FROM devices")
        } if await state.pool.fetchval("SELECT to_regclass('public.devices')") else set()
        for dev_id in list(state.devices.keys()):
            if dev_id not in existing:
                del state.devices[dev_id]
        await broadcast({"type": "device", "device_id": "*"})
    elif table == "device_settings":
        for dev_id, ds in state.devices.items():
            ds.saved_cfg = await load_saved_cfg(dev_id)
            ds.loaded_cfg = True


@app.post("/api/db/sheet/delete")
@app.delete("/api/db/sheet/rows")
async def delete_sheet_rows(body: SheetDeleteReq):
    """Hapus baris terpilih, seluruh hasil filter, atau kosongkan isi tabel."""
    table = await _ensure_public_table(body.table)
    ident = _quote_ident(table)
    deleted = 0

    if body.mode == "truncate":
        try:
            if body.reset_identity:
                await state.pool.execute(f"TRUNCATE TABLE {ident} RESTART IDENTITY")
            else:
                await state.pool.execute(f"DELETE FROM {ident}")
        except asyncpg.FeatureNotSupportedError:
            await state.pool.execute(f"TRUNCATE TABLE {ident} RESTART IDENTITY CASCADE")
        except asyncpg.ForeignKeyViolationError:
            await state.pool.execute(f"TRUNCATE TABLE {ident} RESTART IDENTITY CASCADE")
        await _after_table_mutation(table)
        return {"ok": True, "table": table, "mode": "truncate", "deleted": None}

    if body.mode == "filtered":
        tables_meta, _ = await _list_public_tables()
        existing_tables = {t["name"] for t in tables_meta}
        dev_filter = (body.device_id or "").strip()
        if dev_filter.lower() in ("", "all", "semua", "*"):
            dev_filter = ""
        else:
            dev_filter = check_device_id(dev_filter)
        dt_start = parse_date_param(body.start_date, is_end=False)
        dt_end = parse_date_param(body.end_date, is_end=True)
        search_q = (body.q or "").strip()

        if table in SHEET_TABLES:
            actual_cols = set(await _table_column_names(table))
            where_sql, params = _build_core_where(
                table, existing_tables, dev_filter, dt_start, dt_end, search_q, actual_cols
            )
            if table == "readings":
                join_sql = "LEFT JOIN devices d ON d.device_id = r.device_id" if "devices" in existing_tables else ""
                sql = f"DELETE FROM readings WHERE id IN (SELECT r.id FROM readings r {join_sql} {where_sql})"
            elif table == "events":
                join_sql = "LEFT JOIN devices d ON d.device_id = e.device_id" if "devices" in existing_tables else ""
                sql = f"DELETE FROM events WHERE id IN (SELECT e.id FROM events e {join_sql} {where_sql})"
            else:
                sql = f"DELETE FROM {ident} {where_sql}"
        else:
            meta = await _dynamic_table_meta(table)
            where_sql, params = _build_dynamic_where(meta, dev_filter, dt_start, dt_end, search_q)
            sql = f"DELETE FROM {ident} {where_sql}"

        res = await state.pool.execute(sql, *params)
        deleted = _parse_pg_delete_count(res)
        await _after_table_mutation(table)
        return {"ok": True, "table": table, "mode": "filtered", "deleted": deleted}

    # mode == "pks"
    pks = body.pks or []
    if not pks:
        raise HTTPException(400, "Pilih minimal 1 baris untuk dihapus")

    if table in ("readings", "events"):
        ids = []
        for pk in pks:
            row_id = _parse_int_cell(pk.get("id"), "id", lo=1)
            if row_id is not None:
                ids.append(row_id)
        if not ids:
            raise HTTPException(400, "Primary key 'id' tidak valid")
        res = await state.pool.execute(f"DELETE FROM {ident} WHERE id = ANY($1::bigint[])", ids)
        deleted = _parse_pg_delete_count(res)

    elif table == "devices":
        dev_ids = [check_device_id(str(pk.get("device_id") or "")) for pk in pks]
        res = await state.pool.execute("DELETE FROM devices WHERE device_id = ANY($1::text[])", dev_ids)
        deleted = _parse_pg_delete_count(res)

    elif table == "device_settings":
        dev_ids = []
        keys = []
        for pk in pks:
            dev_ids.append(check_device_id(str(pk.get("device_id") or "")))
            s_key = str(pk.get("key") or "").strip()
            if not s_key:
                raise HTTPException(400, "Primary key 'key' wajib diisi")
            keys.append(s_key)
        res = await state.pool.execute(
            "DELETE FROM device_settings WHERE (device_id, key) IN (SELECT * FROM unnest($1::text[], $2::text[]))",
            dev_ids, keys,
        )
        deleted = _parse_pg_delete_count(res)

    elif table == "settings":
        keys = []
        for pk in pks:
            s_key = str(pk.get("key") or "").strip()
            if not s_key:
                raise HTTPException(400, "Primary key 'key' wajib diisi")
            keys.append(s_key)
        res = await state.pool.execute("DELETE FROM settings WHERE key = ANY($1::text[])", keys)
        deleted = _parse_pg_delete_count(res)

    else:
        meta = await _dynamic_table_meta(table)
        col_map = {c["key"]: c for c in meta["columns"]}
        async with state.pool.acquire() as conn, conn.transaction():
            for pk in pks:
                if meta["uses_ctid"]:
                    ctid_val = str(pk.get("__ctid") or "").strip()
                    if not ctid_val:
                        raise HTTPException(400, "Identifier '__ctid' wajib diisi")
                    res = await conn.execute(f"DELETE FROM {ident} WHERE ctid = $1::text::tid", ctid_val)
                else:
                    where_parts = []
                    params: list[Any] = []
                    for pk_col in meta["pk_fields"]:
                        if pk_col not in pk or pk[pk_col] is None:
                            raise HTTPException(400, f"Primary key '{pk_col}' wajib diisi")
                        val, cast = _coerce_dynamic_cell(pk[pk_col], col_map[pk_col])
                        params.append(val)
                        where_parts.append(f"{_quote_ident(pk_col)} = ${len(params)}{cast}")
                    res = await conn.execute(f"DELETE FROM {ident} WHERE {' AND '.join(where_parts)}", *params)
                deleted += _parse_pg_delete_count(res)

    await _after_table_mutation(table)
    return {"ok": True, "table": table, "mode": "pks", "deleted": deleted}


@app.delete("/api/db/tables/{table_name}")
async def drop_db_table(table_name: str):
    """Hapus (DROP TABLE) tabel PostgreSQL mana pun yang dipilih pengguna."""
    table = await _ensure_public_table(table_name)
    ident = _quote_ident(table)
    await state.pool.execute(f"DROP TABLE IF EXISTS {ident} CASCADE")
    if table == "devices":
        state.devices.clear()
        await broadcast({"type": "device", "device_id": "*"})
    elif table == "device_settings":
        for ds in state.devices.values():
            ds.saved_cfg = {}
            ds.loaded_cfg = True
    log.info("Tabel '%s' dihapus permanen (DROP TABLE)", table)
    return {"ok": True, "dropped": table}


async def _resolve_db_column(table: str, column_key: str) -> dict:
    """Cari nama kolom PostgreSQL asli, status PK, dan nullable untuk tabel inti atau kustom."""
    raw = (column_key or "").strip()
    if not raw:
        raise HTTPException(400, "Nama kolom wajib diisi")

    col_rows = await state.pool.fetch(
        """SELECT column_name, is_nullable
           FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = $1
           ORDER BY ordinal_position""",
        table,
    )
    actual_map = {r["column_name"]: (r["is_nullable"] == "YES") for r in col_rows}

    pk_rows = await state.pool.fetch(
        """SELECT a.attname AS column_name
           FROM pg_index i
           JOIN pg_class c ON c.oid = i.indrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
           WHERE n.nspname = 'public' AND c.relname = $1 AND i.indisprimary""",
        table,
    )
    pk_cols = {r["column_name"] for r in pk_rows}

    db_col = raw
    label = raw
    if table in SHEET_TABLES:
        spec = SHEET_TABLES[table]
        pk_cols |= set(spec["pk_fields"])
        match = next((c for c in spec["columns"] if c["key"] == raw or c["db_col"] == raw), None)
        if match:
            if not match["db_col"]:
                raise HTTPException(400, f"Kolom '{match['label']}' adalah kolom gabungan tampilan (bukan kolom tabel {table})")
            db_col = match["db_col"]
            label = match["label"]

    if db_col not in actual_map:
        raise HTTPException(404, f"Kolom '{db_col}' tidak ditemukan pada tabel '{table}'")
    return {
        "db_col": db_col,
        "label": label,
        "is_pk": db_col in pk_cols,
        "nullable": actual_map[db_col],
        "total_cols": len(actual_map),
    }


@app.post("/api/db/sheet/column/delete")
async def delete_sheet_column(body: SheetColumnDeleteReq):
    """Kosongkan nilai kolom (SET NULL) atau hapus kolom permanen (DROP COLUMN)."""
    table = await _ensure_public_table(body.table)
    info = await _resolve_db_column(table, body.column)
    db_col = info["db_col"]
    if info["is_pk"]:
        raise HTTPException(400, f"Kolom Primary Key '{db_col}' tidak boleh dihapus atau dikosongkan")

    ident = _quote_ident(table)
    col_ident = _quote_ident(db_col)

    if body.mode == "drop":
        if info["total_cols"] <= 1:
            raise HTTPException(400, f"Tabel '{table}' hanya memiliki 1 kolom; hapus tabel jika ingin menghapusnya")
        await state.pool.execute(f"ALTER TABLE {ident} DROP COLUMN IF EXISTS {col_ident} CASCADE")
        await _after_table_mutation(table)
        log.info("Kolom '%s.%s' dihapus permanen (DROP COLUMN)", table, db_col)
        return {"ok": True, "table": table, "column": db_col, "mode": "drop"}

    # mode == "clear": isi kolom menjadi NULL
    if not info["nullable"]:
        await state.pool.execute(f"ALTER TABLE {ident} ALTER COLUMN {col_ident} DROP NOT NULL")

    if body.scope == "all":
        res = await state.pool.execute(f"UPDATE {ident} SET {col_ident} = NULL WHERE {col_ident} IS NOT NULL")
        cleared = _parse_pg_delete_count(res)
        await _after_table_mutation(table)
        return {"ok": True, "table": table, "column": db_col, "mode": "clear", "scope": "all", "updated": cleared}

    if body.scope == "filtered":
        tables_meta, _ = await _list_public_tables()
        existing_tables = {t["name"] for t in tables_meta}
        dev_filter = (body.device_id or "").strip()
        if dev_filter.lower() in ("", "all", "semua", "*"):
            dev_filter = ""
        else:
            dev_filter = check_device_id(dev_filter)
        dt_start = parse_date_param(body.start_date, is_end=False)
        dt_end = parse_date_param(body.end_date, is_end=True)
        search_q = (body.q or "").strip()

        if table in SHEET_TABLES:
            actual_cols = set(await _table_column_names(table))
            where_sql, params = _build_core_where(
                table, existing_tables, dev_filter, dt_start, dt_end, search_q, actual_cols
            )
            if table == "readings":
                join_sql = "LEFT JOIN devices d ON d.device_id = r.device_id" if "devices" in existing_tables else ""
                sql = f"UPDATE readings SET {col_ident} = NULL WHERE id IN (SELECT r.id FROM readings r {join_sql} {where_sql})"
            elif table == "events":
                join_sql = "LEFT JOIN devices d ON d.device_id = e.device_id" if "devices" in existing_tables else ""
                sql = f"UPDATE events SET {col_ident} = NULL WHERE id IN (SELECT e.id FROM events e {join_sql} {where_sql})"
            else:
                sql = f"UPDATE {ident} SET {col_ident} = NULL {where_sql}"
        else:
            meta = await _dynamic_table_meta(table)
            where_sql, params = _build_dynamic_where(meta, dev_filter, dt_start, dt_end, search_q)
            sql = f"UPDATE {ident} SET {col_ident} = NULL {where_sql}"

        res = await state.pool.execute(sql, *params)
        cleared = _parse_pg_delete_count(res)
        await _after_table_mutation(table)
        return {"ok": True, "table": table, "column": db_col, "mode": "clear", "scope": "filtered", "updated": cleared}

    # scope == "pks"
    pks = body.pks or []
    if not pks:
        raise HTTPException(400, "Pilih minimal 1 baris untuk mengosongkan kolom")

    cleared = 0
    if table in ("readings", "events"):
        ids = [i for i in (_parse_int_cell(pk.get("id"), "id", lo=1) for pk in pks) if i is not None]
        if not ids:
            raise HTTPException(400, "Primary key 'id' tidak valid")
        res = await state.pool.execute(f"UPDATE {ident} SET {col_ident} = NULL WHERE id = ANY($1::bigint[])", ids)
        cleared = _parse_pg_delete_count(res)
    elif table == "devices":
        dev_ids = [check_device_id(str(pk.get("device_id") or "")) for pk in pks]
        res = await state.pool.execute(f"UPDATE devices SET {col_ident} = NULL WHERE device_id = ANY($1::text[])", dev_ids)
        cleared = _parse_pg_delete_count(res)
    elif table == "device_settings":
        dev_ids = [check_device_id(str(pk.get("device_id") or "")) for pk in pks]
        keys = [str(pk.get("key") or "").strip() for pk in pks]
        if any(not k for k in keys):
            raise HTTPException(400, "Primary key 'key' wajib diisi")
        res = await state.pool.execute(
            f"UPDATE device_settings SET {col_ident} = NULL WHERE (device_id, key) IN (SELECT * FROM unnest($1::text[], $2::text[]))",
            dev_ids, keys,
        )
        cleared = _parse_pg_delete_count(res)
    elif table == "settings":
        keys = [str(pk.get("key") or "").strip() for pk in pks]
        if any(not k for k in keys):
            raise HTTPException(400, "Primary key 'key' wajib diisi")
        res = await state.pool.execute(f"UPDATE settings SET {col_ident} = NULL WHERE key = ANY($1::text[])", keys)
        cleared = _parse_pg_delete_count(res)
    else:
        meta = await _dynamic_table_meta(table)
        col_map = {c["key"]: c for c in meta["columns"]}
        async with state.pool.acquire() as conn, conn.transaction():
            for pk in pks:
                if meta["uses_ctid"]:
                    ctid_val = str(pk.get("__ctid") or "").strip()
                    if not ctid_val:
                        raise HTTPException(400, "Identifier '__ctid' wajib diisi")
                    res = await conn.execute(f"UPDATE {ident} SET {col_ident} = NULL WHERE ctid = $1::text::tid", ctid_val)
                else:
                    where_parts = []
                    params: list[Any] = []
                    for pk_col in meta["pk_fields"]:
                        if pk_col not in pk or pk[pk_col] is None:
                            raise HTTPException(400, f"Primary key '{pk_col}' wajib diisi")
                        val, cast = _coerce_dynamic_cell(pk[pk_col], col_map[pk_col])
                        params.append(val)
                        where_parts.append(f"{_quote_ident(pk_col)} = ${len(params)}{cast}")
                    res = await conn.execute(f"UPDATE {ident} SET {col_ident} = NULL WHERE {' AND '.join(where_parts)}", *params)
                cleared += _parse_pg_delete_count(res)

    await _after_table_mutation(table)
    return {"ok": True, "table": table, "column": db_col, "mode": "clear", "scope": "pks", "updated": cleared}


@app.delete("/api/db/tables/{table_name}/columns/{column_name}")
async def drop_db_column(table_name: str, column_name: str):
    """Hapus kolom (DROP COLUMN) dari tabel PostgreSQL mana pun."""
    return await delete_sheet_column(SheetColumnDeleteReq(table=table_name, column=column_name, mode="drop"))


@app.post("/api/db/wipe")
async def wipe_database(body: DbWipeReq):
    """Kosongkan seluruh tabel atau hapus semua tabel di database (dengan konfirmasi)."""
    db_name = await state.pool.fetchval("SELECT current_database()")
    conf = (body.confirm or "").strip()
    if conf.upper() != "HAPUS SEMUA" and conf != db_name:
        raise HTTPException(400, f"Konfirmasi tidak cocok. Ketik 'HAPUS SEMUA' atau '{db_name}'")

    tables, _ = await _list_public_tables()
    names = [t["name"] for t in tables]
    if not names:
        return {"ok": True, "mode": body.mode, "affected": []}

    if body.mode == "drop_all":
        for name in names:
            await state.pool.execute(f"DROP TABLE IF EXISTS {_quote_ident(name)} CASCADE")
        state.devices.clear()
        await broadcast({"type": "device", "device_id": "*"})
        log.warning("Seluruh tabel database dihapus permanen (%d tabel): %s", len(names), ", ".join(names))
        return {"ok": True, "mode": "drop_all", "affected": names}

    # truncate_all
    joined = ", ".join(_quote_ident(n) for n in names)
    await state.pool.execute(f"TRUNCATE TABLE {joined} RESTART IDENTITY CASCADE")
    state.devices.clear()
    await broadcast({"type": "device", "device_id": "*"})
    log.warning("Seluruh isi database dikosongkan (%d tabel): %s", len(names), ", ".join(names))
    return {"ok": True, "mode": "truncate_all", "affected": names}


@app.post("/api/db/tables/restore-core")
async def restore_core_tables():
    """Buat ulang tabel inti sistem (dan kolom inti yang terhapus) tanpa menimpa data lain."""
    await state.pool.execute(SCHEMA)
    core_col_alterations = """
    ALTER TABLE devices ADD COLUMN IF NOT EXISTS name TEXT NOT NULL DEFAULT '';
    ALTER TABLE devices ADD COLUMN IF NOT EXISTS location TEXT;
    ALTER TABLE devices ADD COLUMN IF NOT EXISTS pairing_hash TEXT;
    ALTER TABLE devices ADD COLUMN IF NOT EXISTS auth_token TEXT;
    ALTER TABLE devices ADD COLUMN IF NOT EXISTS enabled BOOLEAN NOT NULL DEFAULT TRUE;
    ALTER TABLE devices ADD COLUMN IF NOT EXISTS firmware TEXT;
    ALTER TABLE devices ADD COLUMN IF NOT EXISTS last_seen TIMESTAMPTZ;
    ALTER TABLE devices ADD COLUMN IF NOT EXISTS last_rssi INT;
    ALTER TABLE devices ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT now();
    ALTER TABLE devices ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();

    ALTER TABLE readings ADD COLUMN IF NOT EXISTS device_id TEXT NOT NULL DEFAULT 'smartroom-01';
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS ts TIMESTAMPTZ NOT NULL DEFAULT now();
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS temperature REAL;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS humidity REAL;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS gas INT;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS light INT;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS sound BOOLEAN;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS sound_value INT;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS sound_db REAL;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS motor1 SMALLINT;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS motor2 SMALLINT;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS relay1 BOOLEAN;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS relay2 BOOLEAN;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS mode TEXT;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS dht_ok BOOLEAN;
    ALTER TABLE readings ADD COLUMN IF NOT EXISTS comfort SMALLINT;

    ALTER TABLE events ADD COLUMN IF NOT EXISTS device_id TEXT;
    ALTER TABLE events ADD COLUMN IF NOT EXISTS ts TIMESTAMPTZ NOT NULL DEFAULT now();
    ALTER TABLE events ADD COLUMN IF NOT EXISTS kind TEXT;
    ALTER TABLE events ADD COLUMN IF NOT EXISTS message TEXT;

    ALTER TABLE device_settings ADD COLUMN IF NOT EXISTS value JSONB NOT NULL DEFAULT '{}'::jsonb;
    ALTER TABLE device_settings ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT now();

    ALTER TABLE settings ADD COLUMN IF NOT EXISTS value JSONB NOT NULL DEFAULT '{}'::jsonb;
    ALTER TABLE settings ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT now();
    """
    await state.pool.execute(core_col_alterations)
    await ensure_default_device()
    await broadcast({"type": "device", "device_id": "*"})
    tables, _ = await _list_public_tables()
    return {"ok": True, "tables": [t["name"] for t in tables]}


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
    """Edit data ruangan/perangkat (nama, lokasi, status aktif, token).

    Endpoint ini dipakai modal "Edit Ruangan" di dashboard. Setiap perubahan
    disimpan ke PostgreSQL lalu di-broadcast lewat WebSocket sehingga dashboard
    lokal dan dashboard Vercel langsung sinkron tanpa reload.
    """
    device_id = check_device_id(device_id)
    row = await state.pool.fetchrow("SELECT * FROM devices WHERE device_id=$1", device_id)
    if not row:
        raise HTTPException(404, "Perangkat tidak ditemukan")

    base_name = p.name if p.name is not None else (row["name"] or device_id)
    name = base_name.strip() or device_id
    if len(name) > 80:
        raise HTTPException(400, "Nama ruangan maksimal 80 karakter")

    if p.location is not None:
        location = str(p.location).strip() or None
    else:
        location = row["location"]
    if location and len(location) > 120:
        raise HTTPException(400, "Lokasi maksimal 120 karakter")

    enabled = p.enabled if p.enabled is not None else row["enabled"]
    raw_tok = (p.new_token or p.new_key or "").strip()
    if raw_tok and len(raw_tok) < 8:
        raise HTTPException(400, "Auth token minimal 8 karakter")
    auth_token = raw_tok if raw_tok else row["auth_token"]
    pairing_hash = hash_key(auth_token) if auth_token else row["pairing_hash"]

    await state.pool.execute(
        """UPDATE devices SET name=$2, location=$3, enabled=$4, pairing_hash=$5, auth_token=$6, updated_at=now()
           WHERE device_id=$1""",
        device_id, name, location, enabled, pairing_hash, auth_token)

    changes = []
    if name != (row["name"] or ""):
        changes.append(f"nama ruangan '{row['name'] or device_id}' → '{name}'")
    if location != row["location"]:
        changes.append(f"lokasi '{row['location'] or '-'}' → '{location or '-'}'")
    if bool(enabled) != bool(row["enabled"]):
        changes.append("status perangkat " + ("diaktifkan" if enabled else "dinonaktifkan"))
    if raw_tok and raw_tok != (row["auth_token"] or ""):
        changes.append("auth token diperbarui")
    if changes:
        await add_event(device_id, "ruangan", "Data ruangan diperbarui: " + ", ".join(changes))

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
    last_row = await _fetch_latest_reading_row(device_id)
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
            "sound_db": float(last_row["sound_db"]) if last_row["sound_db"] is not None else adc_to_db(last_row["sound_value"]),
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
    if not ds.loaded_control:
        ds.saved_control = await load_saved_control(device_id)
        ds.loaded_control = True

    control = {key: payload[key] for key in ("mode", "m1", "m2", "r1", "r2") if key in payload}
    if control:
        ds.saved_control.update(control)
        await state.pool.execute(
            """INSERT INTO device_settings(device_id,key,value) VALUES($1,'control',$2::jsonb)
               ON CONFLICT (device_id,key) DO UPDATE
               SET value = EXCLUDED.value, updated_at = now()""",
            device_id, json.dumps(ds.saved_control))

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
    cols = await _readings_cols()
    if not cols or "device_id" not in cols or "ts" not in cols:
        return []
    bucket = float(max(2, int(minutes * 60 / 500)))
    sel = [
        "extract(epoch FROM date_bin(make_interval(secs => $1), ts, TIMESTAMPTZ '2000-01-01')) AS ts",
        "avg(temperature) AS t" if "temperature" in cols else "NULL::double precision AS t",
        "avg(humidity) AS h" if "humidity" in cols else "NULL::double precision AS h",
        "avg(gas) AS gas" if "gas" in cols else "NULL::double precision AS gas",
        "avg(light) AS ldr" if "light" in cols else "NULL::double precision AS ldr",
        "avg(sound_value) AS snd_val" if "sound_value" in cols else "NULL::double precision AS snd_val",
        "avg(sound_db) AS snd_db" if "sound_db" in cols else "NULL::double precision AS snd_db",
        "avg(comfort) AS comfort" if "comfort" in cols else "NULL::double precision AS comfort",
    ]
    rows = await state.pool.fetch(
        f"""SELECT {', '.join(sel)}
            FROM readings
            WHERE device_id = $3 AND ts > now() - make_interval(mins => $2)
            GROUP BY 1 ORDER BY 1""", bucket, minutes, device_id)
    r = lambda v, n=1: None if v is None else round(float(v), n)
    return [{"ts": float(x["ts"]), "t": r(x["t"]), "h": r(x["h"]), "gas": r(x["gas"], 0),
             "ldr": r(x["ldr"], 0), "snd": r(x["snd_val"], 0),
             "snd_db": r(x["snd_db"]) if x["snd_db"] is not None else adc_to_db(x["snd_val"]),
             "comfort": r(x["comfort"], 0)} for x in rows]


@app.get("/api/readings")
async def readings(limit: int = Query(100, ge=1, le=1000),
                   device_id: str = Query(DEFAULT_DEVICE_ID)):
    device_id = check_device_id(device_id)
    cols = await _readings_cols()
    if not cols or "device_id" not in cols or "ts" not in cols:
        return []
    parts = ["extract(epoch FROM ts) AS ts", "device_id"]
    for cname in ("temperature", "humidity", "gas", "light", "sound", "sound_value",
                  "sound_db", "motor1", "motor2", "relay1", "relay2", "mode", "comfort"):
        parts.append(cname if cname in cols else f"NULL AS {cname}")
    rows = await state.pool.fetch(
        f"SELECT {', '.join(parts)} FROM readings WHERE device_id = $2 ORDER BY ts DESC LIMIT $1",
        limit, device_id)
    r1 = lambda v: None if v is None else round(float(v), 1)
    return [{**dict(x), "ts": float(x["ts"]), "temperature": r1(x["temperature"]),
             "humidity": r1(x["humidity"]),
             "sound_db": r1(x["sound_db"]) if x["sound_db"] is not None else adc_to_db(x["sound_value"])}
            for x in rows]


@app.get("/api/events")
async def events(limit: int = Query(50, ge=1, le=500),
                 device_id: str = Query(DEFAULT_DEVICE_ID)):
    device_id = check_device_id(device_id)
    cols = set(await _table_column_names("events"))
    if not cols or "device_id" not in cols or "ts" not in cols:
        return []
    parts = [
        "extract(epoch FROM ts) AS ts",
        "device_id",
        "kind" if "kind" in cols else "NULL AS kind",
        "message" if "message" in cols else "NULL AS message",
    ]
    rows = await state.pool.fetch(
        f"SELECT {', '.join(parts)} FROM events WHERE device_id = $2 ORDER BY ts DESC LIMIT $1",
        limit, device_id)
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

    cols = await _readings_cols()
    has_devices = bool(await state.pool.fetchval("SELECT to_regclass('public.devices')"))
    if not cols or "ts" not in cols or "device_id" not in cols:
        rows = []
    else:
        join_sql = "LEFT JOIN devices d ON r.device_id = d.device_id" if has_devices else ""
        sel_name = "COALESCE(d.name, r.device_id) AS device_name" if has_devices else "r.device_id AS device_name"
        sel_loc = "COALESCE(d.location, '-') AS location" if has_devices else "'-' AS location"
        opt_cols = [
            f"r.{c}" if c in cols else f"NULL AS {c}"
            for c in ("temperature", "humidity", "dht_ok", "gas", "light", "sound",
                      "sound_value", "sound_db", "motor1", "motor2", "relay1", "relay2", "mode", "comfort")
        ]
        query = f"""
            SELECT r.id, r.ts, r.device_id, {sel_name}, {sel_loc}, {', '.join(opt_cols)}
            FROM readings r
            {join_sql}
            {where_sql}
            ORDER BY r.ts ASC
        """
        rows = await state.pool.fetch(query, *params)

    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM agar Microsoft Excel langsung membaca aksen & simbol (°C)
    # Pakai titik koma agar Microsoft Excel berlocale Indonesia langsung
    # memecah setiap kolom menjadi sel terpisah (koma dianggap desimal).
    w = csv.writer(buf, delimiter=";")

    # Header CSV lengkap
    w.writerow([
        "Waktu (WIB)",
        "Timestamp ISO",
        "ID Perangkat",
        "Nama Ruangan",
        "Lokasi",
        "Suhu (°C)",
        "Kelembapan (%)",
        "Status Sensor BME280",
        "Gas MQ-135",
        "Indikasi Gas",
        "Cahaya",
        "Indikasi Cahaya",
        "Suara",
        "Level Suara (dB relatif)",
        "Deteksi Suara",
        "PWM Kipas 1",
        "Status Kipas 1 (Suhu)",
        "PWM Kipas 2",
        "Status Kipas 2 (Lembap)",
        "Relay 1",
        "Relay 2",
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
        snd_db = x["sound_db"] if x["sound_db"] is not None else adc_to_db(x["sound_value"])
        snd_db = "" if snd_db is None else f"{float(snd_db):.1f}"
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
            snd_db,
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
            "recording": recording_snapshot(),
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
