# AGENTS.md — Smart Room Comfort Mapping (Multi-Perangkat)

Panduan singkat untuk Agen AI (OpenCode, Codex, Antigravity, Claude, dll.) saat mengerjakan project ini.
> **PENTING**: Baca file `PROGRESS_LOG.md` untuk riwayat perbaikan terbaru, status kestabilan port Zenoh, dan panduan komunikasi 2-arah.

## Runtime

- Target: Raspberry Pi OS Bookworm 64-bit (arm64), Python 3.11.
- **Jangan jalankan `run.sh` dengan sudo/root.** PostgreSQL menolak jalan sebagai root.
- Project root: folder yang berisi `run.sh`, `config.env`, dan `backend/`.
- Service default:
  - PostgreSQL project: `127.0.0.1:5433` (cluster bawaan sistem tetap di 5432).
  - Zenoh router: `0.0.0.0:7447`.
  - Backend + website: `0.0.0.0:8080`.
- Data PostgreSQL: `database/data/` di dalam project (terisolasi dan mudah dikelola/dibackup).
- Virtualenv: `.venv/` (dibuat otomatis oleh `run.sh`).

## Perintah Penting

```bash
./run.sh start                 # PostgreSQL + Zenoh + backend/website
./run.sh status                # cek semua service + simulator
./run.sh simulate              # simulator untuk DEVICE_ID default
./run.sh simulate smartroom-02 # simulator untuk ID tertentu
./run.sh simulate-all          # simulator untuk semua ID di SIM_DEVICES
./run.sh stop-sim              # hentikan semua simulator
./run.sh devices               # daftar perangkat (JSON)
./run.sh database              # monitor tabel + topik + payload realtime (alias rundatabase.sh)
./run.sh pair <id> [nama] [lokasi]  # daftarkan alat baru, dapat device_key
./run.sh logs                  # tail log backend, zenohd, postgres, simulator
./run.sh stop                  # hentikan semua

./rundatabase.sh               # monitor DB realtime (Ctrl+C berhenti)
./rundatabase.sh --once -n 20  # snapshot 20 baris readings/events lalu keluar
```

Cek cepat API (selalu sertakan `device_id` untuk endpoint data):

```bash
curl -s http://127.0.0.1:8080/api/devices
curl -s 'http://127.0.0.1:8080/api/status?device_id=smartroom-01'
curl -s 'http://127.0.0.1:8080/api/latest?device_id=smartroom-01'
curl -s 'http://127.0.0.1:8080/api/history?minutes=60&device_id=smartroom-01'
```

## Arsitektur

```
ESP32 #1 (smartroom-01) --\
ESP32 #2 (smartroom-02) ---> zenohd :7447 ---> backend FastAPI ---> PostgreSQL
ESP32 #3 (smartroom-03) --/                       |                    |
                                                  +--> WebSocket /ws  |
                                                  +--> REST /api/*    |
                                                                       |
browser --> pilih perangkat --> http://IP-RASPI:8080 -----------------+
```

- `backend/main.py`: subscribe Zenoh `smartroom/*/data` (+ topik legacy), pairing,
  simpan ke PostgreSQL per `device_id`, hitung skor kenyamanan, REST API,
  WebSocket, dan kirim perintah ke `smartroom/<device_id>/cmd`.
- `frontend/`: HTML/CSS/JS vanilla + Chart.js yang sudah dibundel. Tidak perlu build.
  Selector perangkat ada di header; semua data mengikuti perangkat yang dipilih.
  Tab **Database** menampilkan tabel PostgreSQL, topik Zenoh, pemetaan payload,
  dan snippet `config.h` per perangkat secara realtime (polling `/api/db/overview`).
- `simulator.py`: pengganti ESP32 multi-perangkat. Mengirim payload yang sama
  dengan firmware (termasuk `device_id` dan `key`) dan mendengarkan topik perintah
  per alat.
- `firmware/`: PlatformIO ESP32. Kontrol kipas/relay tetap lokal di ESP32.
  ID/key bisa di-provision lewat Serial (`id`, `key`, `show`, `reset`) dan
  disimpan di NVS; `DEVICE_ID "auto"` memakai MAC. Topik dibentuk runtime dari
  `TOPIC_PREFIX` + device ID, bukan macro tetap.

## Skema Payload

Payload data (wajib):

```json
{"device_id":"smartroom-01","key":"...","t":26.4,"h":61.7,"gas":509,"ldr":459,
 "snd":0,"m1":0,"m2":0,"r1":0,"r2":1,"mode":"auto","cfg":{...},"up":652,"rssi":-63}
```

Payload perintah:

```json
{"device_id":"smartroom-01","mode":"manual","m1":120,"r1":1}
```

## Database & Toolkit

- `devices(device_id PK, name, location, pairing_hash, auth_token, enabled, firmware, last_seen, last_rssi, created_at, updated_at)`
- `readings(..., device_id, ts, ...)` — index `(device_id, ts DESC)`
- `events(..., device_id, ts, kind, message)` — index `(device_id, ts DESC)`
- `device_settings(device_id, key, value JSONB)` — PK `(device_id, key)`
- `settings` — tabel legacy, dimigrasikan ke `device_settings` untuk `DEVICE_ID` default.
- Folder data PostgreSQL: `database/data/` (terisolasi pada port `5433`).
- Toolkit CLI:
  - `./run.sh db` atau `database/console.sh` : buka prompt psql interaktif.
  - `database/export.sh` & `database/import.sh` : backup dan restore database.

## Model Autentikasi (Blynk Auth Token)

- Setiap perangkat memiliki **Auth Token unik sendiri** berformat `sr_tok_xxxxxxxxxxxxxxxx`.
- Token disimpan di kolom `devices.auth_token` dan hash SHA-256 di `devices.pairing_hash`.
- Di firmware ESP32 (`config.h`): `#define AUTH_TOKEN "..."` (dan alias `#define DEVICE_KEY AUTH_TOKEN`).
- Validasi ketat di `backend/main.py` (`authorize_device`):
  Setiap payload data wajib memiliki token yang cocok dengan ID perangkat tersebut. Perangkat tidak boleh menggunakan token milik perangkat lain.
- Serial Monitor ESP32 (115200): mendukung perintah `token <auth_token>` atau `key <auth_token>` serta `id <device_id>`.

## Konvensi

- Pertahankan komentar dan teks UI berbahasa Indonesia.
- `device_id`: huruf kecil, angka, tanda hubung; 1–32 karakter; unik.
- Jangan mengubah skema payload (`device_id`, `token`/`key`, `t`, `h`, `gas`, `ldr`, `snd`,
  `m1`, `m2`, `r1`, `r2`, `mode`, `cfg`, `up`, `rssi`) tanpa memperbarui:
  - `backend/main.py` (`handle_data`),
  - `simulator.py`,
  - `firmware/src/main.cpp` + `firmware/src/config.h`,
  - `frontend/app.js`.
- Topik per alat: `smartroom/<device_id>/data` dan `smartroom/<device_id>/cmd`.
  Topik lama `smartroom/data` / `smartroom/cmd` hanya untuk kompatibilitas.
- `config.env` di-source oleh `run.sh`; jangan menaruh spasi di sekitar `=` untuk
  nilai yang dipakai shell.
- Jangan commit/hapus: `.venv/`, `logs/`, `run/`, `__pycache__/`, data PostgreSQL.
- Perubahan database harus kompatibel dengan `CREATE TABLE IF NOT EXISTS` /
  `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` di `backend/main.py` atau disertai
  migrasi manual.

## Verifikasi Setelah Perubahan

1. `bash -n run.sh` — cek sintaks shell.
2. `.venv/bin/python -m compileall backend simulator.py` — cek sintaks Python.
3. `./run.sh restart` lalu `./run.sh status`.
4. `./run.sh simulate-all`, tunggu beberapa detik, cek:
   - `curl -s http://127.0.0.1:8080/api/devices`
   - `curl -s 'http://127.0.0.1:8080/api/latest?device_id=smartroom-01'`
   - `curl -s 'http://127.0.0.1:8080/api/history?minutes=60&device_id=smartroom-01'`
   - `curl -s 'http://127.0.0.1:8080/api/db/overview'` (tabel, topik, payload, konfigurasi ESP)
   - `./rundatabase.sh --once` (monitor database di terminal)
5. Buka `http://<IP-Raspi>:8080` dari perangkat lain, ganti-ganti selector perangkat,
   pastikan grafik/tabel/kontrol ikut berpindah.
6. Uji pairing:
   - auto: alat/simulator dengan `DEVICE_KEY = PAIRING_KEY` muncul di `/api/devices`;
   - strict: `./run.sh pair smartroom-04 "Test" "Lab"` lalu gunakan `device_key` hasilnya.
