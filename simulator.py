#!/usr/bin/env python3
"""Simulator ESP32 untuk Smart Room Comfort Mapping (multi-perangkat).

Mengirim data sensor palsu ke topic Zenoh ``smartroom/<device_id>/data`` supaya
website, grafik, dan penyimpanan PostgreSQL bisa dicoba tanpa hardware ESP32.
Setiap simulator memakai ``device_id`` dan ``device_key`` sendiri, persis
seperti firmware ESP32.

Contoh:
    .venv/bin/python simulator.py
    .venv/bin/python simulator.py --device-id smartroom-02
    .venv/bin/python simulator.py --count 5
    .venv/bin/python simulator.py --interval 1

Simulator juga mendengarkan ``smartroom/<device_id>/cmd`` sehingga tombol
kontrol di website tetap berpengaruh (mode manual, PWM kipas, relay, ambang).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import queue
import random
import signal
import sys
import threading
import time

import zenoh

DEF_CFG = {
    "temp": 30.0,   # kipas 1 ON jika suhu > temp
    "hum": 75.0,    # kipas 2 ON jika kelembapan > hum
    "gas": 1800,    # relay 1 ON jika gas > gas
    "ldr": 1500,    # relay 2 ON jika cahaya < ldr
    "snd": 1800,    # deteksi suara ON jika ADC suara > snd
    "sp1": 180,     # PWM motor 1
    "sp2": 180,     # PWM motor 2
}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _payload_bytes(sample) -> bytes:
    payload = sample.payload
    return payload.to_bytes() if hasattr(payload, "to_bytes") else bytes(payload)


class Simulator:
    """Model sensor + kontrol otomatis sederhana, meniru firmware ESP32."""

    def __init__(self, interval: float, seed: int | None = None,
                 device_id: str = "smartroom-01", device_key: str = ""):
        self.interval = interval
        self.rng = random.Random(seed)
        self.tick = 0
        self.uptime = 0
        self.device_id = device_id
        self.device_key = device_key

        # Nilai awal dibuat di sekitar zona nyaman agar grafik langsung terisi.
        self.temp = 29.2
        self.hum = 69.0
        self.gas = 720
        self.ldr = 1750
        self.snd_val = 420
        self.snd_spike = 0
        self.snd = 0
        self.gas_spike = 0

        self.mode = "auto"
        self.manual = {"m1": 0, "m2": 0, "r1": False, "r2": False}
        self.auto = {"m1": 0, "m2": 0, "r1": False, "r2": False}
        self.cfg = dict(DEF_CFG)
        self.cmd_queue: queue.Queue = queue.Queue()
        self.cmd_event = threading.Event()

    # ------------------------------------------------------------- perintah web
    def on_cmd(self, sample) -> None:
        try:
            msg = json.loads(_payload_bytes(sample))
        except Exception:
            return
        if isinstance(msg, dict):
            print(f"[sim] perintah diterima dari web: {msg}", flush=True)
            self.cmd_queue.put(msg)
            self.cmd_event.set()

    def apply_cmds(self) -> None:
        while True:
            try:
                msg = self.cmd_queue.get_nowait()
            except queue.Empty:
                return
            if msg.get("mode") in ("auto", "manual"):
                self.mode = msg["mode"]
            for key in ("m1", "m2"):
                if key in msg:
                    self.manual[key] = max(0, min(255, int(msg[key])))
            for key in ("r1", "r2"):
                if key in msg:
                    self.manual[key] = bool(msg[key])
            cfg = msg.get("cfg")
            if isinstance(cfg, dict):
                for key, value in cfg.items():
                    if key in self.cfg:
                        self.cfg[key] = type(self.cfg[key])(value)
                        print(f"[sim] ambang {key} = {self.cfg[key]}", flush=True)

    # ------------------------------------------------------------- dinamika data
    def _sensors(self) -> None:
        phase = self.tick / 30.0

        target_t = 29.0 + 2.2 * math.sin(phase) + 0.45 * math.sin(phase * 0.37 + 1.1)
        self.temp += (target_t - self.temp) * 0.22 + self.rng.uniform(-0.07, 0.07)

        target_h = 70.0 + 9.0 * math.sin(phase * 0.8 + 2.0)
        self.hum += (target_h - self.hum) * 0.18 + self.rng.uniform(-0.35, 0.35)
        self.hum = max(25.0, min(95.0, self.hum))

        if self.gas_spike > 0:
            target_gas = 2250 + self.rng.randint(-180, 220)
            self.gas_spike -= 1
        else:
            target_gas = 720 + 280 * math.sin(phase * 0.5)
            if self.rng.random() < 0.015:
                self.gas_spike = self.rng.randint(3, 8)
        self.gas += int((target_gas - self.gas) * 0.35) + self.rng.randint(-25, 25)
        self.gas = max(80, min(4095, self.gas))

        target_ldr = 1500 + 1150 * math.sin(phase * 0.35 + 0.5)
        self.ldr += int((target_ldr - self.ldr) * 0.20) + self.rng.randint(-30, 30)
        self.ldr = max(0, min(4095, self.ldr))

        if self.snd_spike > 0:
            target_snd = 2250 + self.rng.randint(-250, 450)
            self.snd_spike -= 1
        else:
            target_snd = 420 + 180 * math.sin(phase * 0.9 + 1.3)
            if self.rng.random() < 0.05:
                self.snd_spike = self.rng.randint(2, 5)
        self.snd_val += int((target_snd - self.snd_val) * 0.45) + self.rng.randint(-45, 45)
        self.snd_val = max(0, min(4095, self.snd_val))
        self.snd = 1 if self.snd_val > self.cfg["snd"] else 0

    def _auto_outputs(self) -> dict:
        """Histeresis seperti firmware supaya relay tidak berkedip di ambang."""
        fan1 = self.auto["m1"] > 0
        fan2 = self.auto["m2"] > 0
        relay1 = bool(self.auto["r1"])
        relay2 = bool(self.auto["r2"])

        # Histeresis: nyala di atas ambang, mati setelah turun sedikit di bawahnya.
        if not fan1 and self.temp > self.cfg["temp"]:
            fan1 = True
        elif fan1 and self.temp < self.cfg["temp"] - 0.5:
            fan1 = False

        if not fan2 and self.hum > self.cfg["hum"]:
            fan2 = True
        elif fan2 and self.hum < self.cfg["hum"] - 2.0:
            fan2 = False

        if not relay1 and self.gas > self.cfg["gas"]:
            relay1 = True
        elif relay1 and self.gas < self.cfg["gas"] - 100:
            relay1 = False

        if not relay2 and self.ldr < self.cfg["ldr"]:
            relay2 = True
        elif relay2 and self.ldr > self.cfg["ldr"] + 100:
            relay2 = False

        self.auto = {
            "m1": self.cfg["sp1"] if fan1 else 0,
            "m2": self.cfg["sp2"] if fan2 else 0,
            "r1": relay1,
            "r2": relay2,
        }
        return dict(self.auto)

    def reading(self) -> dict:
        self.apply_cmds()
        self.tick += 1
        self.uptime += int(self.interval)
        self._sensors()

        outputs = self._auto_outputs()
        if self.mode == "manual":
            outputs = dict(self.manual)

        snd_db = round(20 * math.log10(max(1, int(self.snd_val))), 1)
        return {
            "device_id": self.device_id,
            "token": self.device_key,
            "key": self.device_key,
            "auth_token": self.device_key,
            "t": round(self.temp, 1),
            "h": round(self.hum, 1),
            "gas": int(self.gas),
            "ldr": int(self.ldr),
            "snd": self.snd,
            "snd_val": int(self.snd_val),
            "snd_db": max(0.0, min(120.0, snd_db)),
            "m1": int(outputs["m1"]),
            "m2": int(outputs["m2"]),
            "r1": int(bool(outputs["r1"])),
            "r2": int(bool(outputs["r2"])),
            "mode": self.mode,
            "cfg": dict(self.cfg),
            "up": self.uptime,
            "rssi": self.rng.randint(-68, -48),
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Publish data sensor simulasi ke Zenoh")
    parser.add_argument("--endpoint", default=os.environ.get(
        "SIM_ZENOH_ENDPOINT", f"tcp/127.0.0.1:{os.environ.get('ZENOH_PORT', '7447')}"))
    parser.add_argument("--device-id", default=os.environ.get("SIM_DEVICE_ID")
                        or os.environ.get("DEVICE_ID") or "smartroom-01",
                        help="ID unik perangkat (default: smartroom-01)")
    parser.add_argument("--device-key", default=os.environ.get("SIM_DEVICE_KEY")
                        or os.environ.get("DEVICE_KEY") or os.environ.get("PAIRING_KEY") or "",
                        help="kunci pairing; samakan dengan PAIRING_KEY di server")
    parser.add_argument("--prefix", default=os.environ.get("TOPIC_PREFIX", "smartroom"),
                        help="prefix topik Zenoh (default: smartroom)")
    parser.add_argument("--topic", default=None,
                        help="override topik data (default: <prefix>/<device-id>/data)")
    parser.add_argument("--cmd-topic", default=None,
                        help="override topik perintah (default: <prefix>/<device-id>/cmd)")
    parser.add_argument("--interval", type=float,
                        default=_env_float("SIM_INTERVAL", 2.0),
                        help="jeda antar data dalam detik (default: 2)")
    parser.add_argument("--count", type=int, default=0,
                        help="jumlah data lalu berhenti (0 = terus-menerus)")
    parser.add_argument("--seed", type=int, default=None, help="seed acak untuk hasil repeatable")
    args = parser.parse_args()

    if args.interval <= 0:
        parser.error("--interval harus lebih dari 0")

    device_id = args.device_id.strip().lower()
    if not device_id or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in device_id):
        parser.error("--device-id hanya boleh huruf kecil, angka, dan tanda hubung")
    topic = args.topic or f"{args.prefix.strip('/')}/{device_id}/data"
    cmd_topic = args.cmd_topic or f"{args.prefix.strip('/')}/{device_id}/cmd"

    conf = zenoh.Config()
    conf.insert_json5("mode", '"client"')
    conf.insert_json5("connect/endpoints", json.dumps([args.endpoint]))
    try:
        session = zenoh.open(conf)
    except Exception as exc:
        print(f"[sim] gagal terhubung ke Zenoh {args.endpoint}: {exc}", file=sys.stderr)
        print("[sim] pastikan './run.sh start' sudah dijalankan.", file=sys.stderr)
        return 1

    device_key = args.device_key
    if not device_key or device_key == "ganti_pairing_key_2026":
        try:
            import urllib.request
            http_port = os.environ.get("HTTP_PORT", "8080")
            url = f"http://127.0.0.1:{http_port}/api/devices/{device_id}"
            req = urllib.request.Request(url, headers={"User-Agent": "Smartroom-Sim"})
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                if resp.status == 200:
                    d = json.loads(resp.read().decode())
                    found_tok = d.get("auth_token") or d.get("device_key")
                    if found_tok:
                        device_key = found_tok
        except Exception:
            pass

    sim = Simulator(args.interval, args.seed, device_id, device_key)
    subscriber = session.declare_subscriber(cmd_topic, sim.on_cmd)
    stop = threading.Event()

    def _stop(*_args) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    print(f"[sim] perangkat '{device_id}' terhubung ke {args.endpoint}; "
          f"publish '{topic}' tiap {args.interval:g} dtk", flush=True)
    print(f"[sim] mendengarkan perintah di '{cmd_topic}'", flush=True)

    sent = 0
    try:
        while not stop.is_set():
            data = sim.reading()
            session.put(topic, json.dumps(data))
            sent += 1
            if sent == 1 or sent % 10 == 0:
                print(
                    f"[sim] {device_id} #{sent} t={data['t']:.1f}C h={data['h']:.1f}% "
                    f"gas={data['gas']} ldr={data['ldr']} snd={data['snd_val']}({data['snd']}) mode={data['mode']} "
                    f"m1={data['m1']} m2={data['m2']} r1={data['r1']} r2={data['r2']}",
                    flush=True,
                )
            if args.count and sent >= args.count:
                break
            # Tunggu interval reguler atau bangun seketika saat ada perintah masuk
            deadline = time.time() + args.interval
            while not stop.is_set():
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                if sim.cmd_event.wait(timeout=min(0.2, remaining)):
                    sim.cmd_event.clear()
                    break
    finally:
        try:
            subscriber.undeclare()
        except Exception:
            pass
        session.close()

    print(f"[sim] selesai, {sent} data terkirim", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
