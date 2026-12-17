#!/usr/bin/env python3
"""Zenoh Bridge & Traffic Monitor untuk Smart Room Comfort Mapping.

Alat CLI untuk memantau lalu lintas Zenoh dua arah secara real-time:
1. Memantau telemetri sensor dari ESP32 (smartroom/*/data).
2. Memantau perintah kontrol dari Web/API ke ESP32 (smartroom/*/cmd).
3. Mengirim perintah uji langsung dari CLI tanpa perlu buka browser.

Contoh pemakaian:
    .venv/bin/python zenoh_bridge.py --monitor
    .venv/bin/python zenoh_bridge.py --cmd --device smartroom-01 --mode manual --m1 255 --r1 1
    .venv/bin/python zenoh_bridge.py --cmd --device smartroom-01 --mode auto
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time

import zenoh

DEF_ENDPOINT = os.environ.get("ZENOH_ENDPOINT", f"tcp/127.0.0.1:{os.environ.get('ZENOH_PORT', '7447')}")
PREFIX = os.environ.get("TOPIC_PREFIX", "smartroom").strip("/")


def _payload_bytes(sample) -> bytes:
    p = sample.payload
    return p.to_bytes() if hasattr(p, "to_bytes") else bytes(p)


def on_data_sample(sample):
    ts = time.strftime("%H:%M:%S")
    topic = str(sample.key_expr)
    try:
        data = json.loads(_payload_bytes(sample))
        dev = data.get("device_id", topic)
        mode = data.get("mode", "auto")
        t = data.get("t", "-")
        h = data.get("h", "-")
        gas = data.get("gas", "-")
        ldr = data.get("ldr", "-")
        snd = data.get("snd", 0)
        snd_val = data.get("snd_val", "-")
        m1 = data.get("m1", 0)
        m2 = data.get("m2", 0)
        r1 = data.get("r1", 0)
        r2 = data.get("r2", 0)
        print(f"[{ts}] [TELEMETRI] {topic} -> Device: {dev} | Mode: {mode.upper()} | "
              f"Suhu: {t}°C Lembap: {h}% Gas: {gas} Cahaya: {ldr} Suara: {snd_val}({'YA' if snd else 'TDK'}) | "
              f"Motor: ({m1}, {m2}) Relay: ({r1}, {r2})", flush=True)
    except Exception as e:
        print(f"[{ts}] [TELEMETRI RAW] {topic}: {_payload_bytes(sample)} ({e})", flush=True)


def on_cmd_sample(sample):
    ts = time.strftime("%H:%M:%S")
    topic = str(sample.key_expr)
    try:
        data = json.loads(_payload_bytes(sample))
        dev = data.get("device_id", topic)
        print(f"[{ts}] [PERINTAH ] {topic} -> Target: {dev} | Payload: {json.dumps(data)}", flush=True)
    except Exception as e:
        print(f"[{ts}] [PERINTAH RAW] {topic}: {_payload_bytes(sample)} ({e})", flush=True)


def main():
    parser = argparse.ArgumentParser(description="SmartRoom Zenoh Bridge & CLI Monitor")
    parser.add_argument("--endpoint", default=DEF_ENDPOINT, help=f"Zenoh router locator (default: {DEF_ENDPOINT})")
    parser.add_argument("--monitor", action="store_true", help="Monitor lalu lintas telemetri & perintah")
    parser.add_argument("--cmd", action="store_true", help="Kirim perintah ke ESP32")
    parser.add_argument("--device", default="smartroom-01", help="Target Device ID")
    parser.add_argument("--mode", choices=["auto", "manual"], default=None, help="Ubah mode alat")
    parser.add_argument("--m1", type=int, default=None, help="PWM Motor 1 (0-255)")
    parser.add_argument("--m2", type=int, default=None, help="PWM Motor 2 (0-255)")
    parser.add_argument("--r1", type=int, choices=[0, 1], default=None, help="Relay 1 (0 atau 1)")
    parser.add_argument("--r2", type=int, choices=[0, 1], default=None, help="Relay 2 (0 atau 1)")

    args = parser.parse_args()

    conf = zenoh.Config()
    conf.insert_json5("mode", '"client"')
    conf.insert_json5("connect/endpoints", json.dumps([args.endpoint]))

    try:
        session = zenoh.open(conf)
    except Exception as e:
        print(f"[ERR] Gagal terhubung ke Zenoh router {args.endpoint}: {e}", file=sys.stderr)
        return 1

    print(f"[OK ] Zenoh Bridge terhubung ke {args.endpoint}")

    if args.cmd:
        payload = {"device_id": args.device}
        if args.mode: payload["mode"] = args.mode
        if args.m1 is not None: payload["m1"] = args.m1
        if args.m2 is not None: payload["m2"] = args.m2
        if args.r1 is not None: payload["r1"] = args.r1
        if args.r2 is not None: payload["r2"] = args.r2

        topic = f"{PREFIX}/{args.device}/cmd"
        body = json.dumps(payload)
        session.put(topic, body)
        print(f"[OK ] Perintah terkirim ke topik '{topic}': {body}")
        session.close()
        return 0

    # Default ke mode monitor
    sub_data = session.declare_subscriber(f"{PREFIX}/*/data", on_data_sample)
    sub_cmd = session.declare_subscriber(f"{PREFIX}/*/cmd", on_cmd_sample)

    print(f"[INFO] Mendengarkan telemetri '{PREFIX}/*/data' dan perintah '{PREFIX}/*/cmd'...")
    print("[INFO] Tekan Ctrl+C untuk berhenti.\n")

    stop = False
    def _sig_handler(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)

    try:
        while not stop:
            time.sleep(0.5)
    finally:
        sub_data.undeclare()
        sub_cmd.undeclare()
        session.close()
        print("\n[OK ] Zenoh Bridge dihentikan.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
