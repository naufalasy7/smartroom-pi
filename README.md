# Smart Room · Comfort Mapping (Multi-Perangkat)

Sistem monitoring dan kontrol ruangan berbasis **ESP32 + zenoh-pico → Zenoh router di Raspberry Pi → backend FastAPI → PostgreSQL + website realtime**.

Versi ini mendukung **banyak alat sekaligus**. Setiap alat punya `device_id` unik dan `device_key` untuk pairing. Data sensor, riwayat, event, pengaturan ambang batas, dan perintah kontrol dipisahkan per perangkat.

```
ESP32 #1 (smartroom-01) --\
ESP32 #2 (smartroom-02) ---> Zenoh router :7447 ---> backend FastAPI ---> PostgreSQL
ESP32 #3 (smartroom-03) --/                              |                    |
                                                         +--> WebSocket /ws  |
                                                         +--> REST /api/*    |
                                                                              |
browser/HP ---> http://IP-RASPI:8080 ---> pilih perangkat di header <--------+
```

---

## 1. Fitur

- **Multi-perangkat**: satu server Raspberry Pi melayani beberapa ESP32.
- **Pairing**: alat baru mendaftar otomatis dengan `PAIRING_KEY`, atau didaftarkan dulu lewat CLI/API.
- **Database per perangkat**: tabel `devices`, `readings.device_id`, `events.device_id`, `device_settings`.
- **Topik Zenoh per alat**: `smartroom/<device_id>/data` dan `smartroom/<device_id>/cmd`.
- **Website**: selector perangkat di header; grafik, tabel, event, export CSV, dan kontrol mengikuti perangkat yang dipilih.
- **Edit ruangan**: tombol **✏️ Edit** pada kartu perangkat / tabel / header untuk mengubah nama ruangan, lokasi, dan status aktif. Perubahan langsung disimpan ke PostgreSQL dan disinkronkan ke semua dashboard (lokal & Vercel) lewat WebSocket.
- **Vercel auto-connect**: frontend statis di Vercel menemukan backend Raspberry Pi otomatis dari environment variable `SMARTROOM_API_BASE` (`/api/config`), sehingga dashboard Vercel dan Raspberry Pi memakai data yang sama.
- **Simulator multi-alat**: `./run.sh simulate-all` menjalankan beberapa alat palsu sekaligus.
- **Analisis dibantu LLM (Large Language Model)**: model bahasa lokal `qwen2.5:0.5b` membaca seluruh snapshot sensor otomatis dan menampilkan saran perilaku di Dashboard tanpa input manual.
- **Kompatibel dengan data lama**: data tanpa `device_id` otomatis masuk ke `DEVICE_ID` default (`smartroom-01`).

Dokumen operasional:

- `DEPLOY_LOCAL.txt` — langkah deploy lokal, URL LAN/Tailscale, dan autostart.
- `README_TOPICS.txt` — kontrak topic Zenoh, payload, pairing, dan contoh uji IoT.
- `README_IOT_CONNECT.txt` — setup PostgreSQL, pairing token, konfigurasi ESP32, upload firmware, dan verifikasi data.

---

## 2. Persyaratan

- Raspberry Pi OS **Bookworm 64-bit (arm64)**. Zenoh resmi tidak menyediakan paket untuk armhf/32-bit.
- Python 3.11 (bawaan Bookworm).
- Internet pada run pertama (untuk install `zenoh`, `postgresql`, `python3-venv`, dependensi Python).
- **Jangan jalankan `run.sh` dengan sudo/root.** PostgreSQL menolak berjalan sebagai root.
- Port default:
  - Website/API: `8080`
  - Zenoh router: `7447`
  - PostgreSQL project: `5433` (cluster PostgreSQL bawaan sistem tetap di `5432`)

---

## 3. Instalasi Cepat

```bash
cd ~/smartroom-pi
chmod +x run.sh
./run.sh
```

Pertama kali `run.sh` otomatis:

1. Install paket `zenoh`, `postgresql`, `python3-venv`, `curl`, `iproute2` bila belum ada.
2. Membuat virtualenv `.venv/` dan menginstall `requirements.txt`.
3. `initdb` PostgreSQL project di `PGDATA_DIR` (`~/.local/share/smartroom-pi/postgres`).
4. Membuat user/database dari `config.env`.
5. Menjalankan Zenoh router di port `7447`.
6. Menjalankan backend + website di port `8080`.
7. Menjalankan simulator? Tidak otomatis — jalankan `./run.sh simulate` atau `./run.sh simulate-all`.

Buka:

```text
http://<IP-RASPI>:8080
```

Atau lewat Tailscale:

```text
http://<IP-TAILSCALE-RASPI>:8080
```

---

## 4. Konfigurasi Lengkap (`config.env`)

Semua pengaturan ada di `config.env`. File ini di-*source* oleh `run.sh`; **jangan memakai spasi di sekitar `=`**.

### 4.1 Identitas perangkat default

| Variabel | Contoh | Keterangan |
|---|---|---|
| `DEVICE_ID` | `smartroom-01` | ID perangkat default. Dipakai simulator default dan untuk data lama tanpa `device_id`. Huruf kecil, angka, tanda hubung; 1–32 karakter. |
| `DEVICE_NAME` | `"Ruang Utama"` | Nama tampilan di website. |
| `DEVICE_LOCATION` | `"Lantai 1"` | Lokasi tampilan di website. |

### 4.2 Pairing

| Variabel | Default | Keterangan |
|---|---|---|
| `PAIRING_KEY` | `ganti_pairing_key_2026` | Kunci rahasia server. Alat baru harus mengirim kunci ini saat auto-register. **Ganti sebelum dipakai.** |
| `DEVICE_KEY` | sama dengan `PAIRING_KEY` | Kunci perangkat default/simulator. Untuk alat lain, isi `DEVICE_KEY` di firmware sama dengan `PAIRING_KEY`, atau pakai kunci hasil `./run.sh pair`. |
| `ALLOW_AUTO_REGISTER` | `true` | `true`: alat dengan `PAIRING_KEY` benar otomatis masuk tabel `devices`. `false`: hanya alat yang sudah didaftarkan yang boleh masuk. |
| `REQUIRE_DEVICE_KEY` | `true` | `true`: setiap data wajib menyertakan key yang cocok dengan hash di database. |
| `ALLOW_LEGACY` | `true` | `true`: firmware lama tanpa `device_id`/`key` masih diterima sebagai `DEVICE_ID` default. Matikan setelah semua alat diperbarui. |

### 4.3 Topik Zenoh

| Variabel | Default | Keterangan |
|---|---|---|
| `TOPIC_PREFIX` | `smartroom` | Prefix topik. |
| `TOPIC_DATA_PATTERN` | `smartroom/*/data` | Wildcard satu segmen yang di-subscribe backend. Zenoh memakai `*`, bukan `+`. |
| `TOPIC_DATA_TEMPLATE` | `smartroom/{device_id}/data` | Topik data per alat. |
| `TOPIC_CMD_TEMPLATE` | `smartroom/{device_id}/cmd` | Topik perintah per alat. |
| `TOPIC_DATA` | `smartroom/data` | Topik lama (kompatibilitas firmware lama). |
| `TOPIC_CMD` | `smartroom/cmd` | Topik lama; backend juga mengirim ke sini untuk perangkat default selama `ALLOW_LEGACY=true`. |

### 4.4 Port dan database

| Variabel | Default | Keterangan |
|---|---|---|
| `HTTP_PORT` | `8080` | Website + API. |
| `ZENOH_PORT` | `7447` | Zenoh router. ESP32 connect ke port ini. |
| `DB_PORT` | `5433` | PostgreSQL project ini. |
| `PGDATA_DIR` | `$HOME/.local/share/smartroom-pi/postgres` | Folder data PostgreSQL. Jangan arahkan ke folder kode. |
| `DB_HOST` | `127.0.0.1` | PostgreSQL hanya listen lokal. |
| `DB_NAME` | `smartroom` | Nama database. |
| `DB_USER` | `smartroom` | User database. |
| `DB_PASSWORD` | `ganti_password_ini_2026` | Password database. **Ganti.** |

### 4.5 Penyimpanan dan simulator

| Variabel | Default | Keterangan |
|---|---|---|
| `STORE_INTERVAL` | `2` | Simpan 1 data tiap N detik **per perangkat**. |
| `RETENTION_DAYS` | `30` | Data lebih lama dihapus otomatis. |
| `SIM_INTERVAL` | `2` | Interval data simulator (detik). |
| `SIM_DEVICES` | `"smartroom-01 smartroom-02 smartroom-03"` | Daftar ID untuk `./run.sh simulate-all`. |

### 4.6 Contoh config untuk 3 alat

```bash
DEVICE_ID=smartroom-01
DEVICE_NAME="Ruang Utama"
DEVICE_LOCATION="Lantai 1"

PAIRING_KEY=ganti_pairing_key_2026
DEVICE_KEY=ganti_pairing_key_2026
ALLOW_AUTO_REGISTER=true
REQUIRE_DEVICE_KEY=true
ALLOW_LEGACY=true

SIM_DEVICES="smartroom-01 smartroom-02 smartroom-03"
```

Contoh tabel alat:

| `device_id` | Nama | Lokasi | `DEVICE_KEY` di firmware |
|---|---|---|---|
| `smartroom-01` | Ruang Utama | Lantai 1 | `ganti_pairing_key_2026` |
| `smartroom-02` | Kamar | Lantai 2 | `ganti_pairing_key_2026` |
| `smartroom-03` | Dapur | Lantai 1 | `ganti_pairing_key_2026` |

> Untuk produksi, gunakan kunci berbeda per alat dengan mode strict (lihat bagian 5.2).

---

## 5. ID dan Pairing Perangkat

### 5.1 Aturan `device_id`

- Unik untuk setiap alat.
- Hanya huruf kecil `a-z`, angka `0-9`, dan tanda hubung `-`.
- 1–32 karakter, tidak diawali/diakhiri tanda hubung.
- Contoh valid: `smartroom-01`, `kamar-02`, `dapur`.
- Contoh tidak valid: `Smart Room`, `ruang_1`, `-kamar`.

`device_id` yang sama harus dipakai di:

1. `firmware/src/config.h` → `DEVICE_ID`, atau hasil provisioning Serial (`id ...`, disimpan di NVS)
2. Tabel `devices.device_id` di PostgreSQL (dibuat otomatis saat pairing)
3. Topik Zenoh: `smartroom/<device_id>/data` dan `smartroom/<device_id>/cmd` (dibentuk firmware)
4. Payload data: field `device_id`

### 5.2 Mode auto-register (paling mudah)

1. Server: isi `PAIRING_KEY` di `config.env`, set `ALLOW_AUTO_REGISTER=true`.
2. Beri ID unik ke alat, pilih salah satu:
   - set `#define DEVICE_ID "auto"` (ID dari MAC, satu firmware untuk banyak alat), atau
   - set `#define DEVICE_ID "smartroom-02"`, atau
   - setelah flash, buka Serial Monitor 115200 dan ketik `id smartroom-02`.
3. Samakan kunci:
   ```c
   #define DEVICE_KEY "ganti_pairing_key_2026"   // sama dengan PAIRING_KEY server
   ```
   Bisa juga lewat Serial: `key ganti_pairing_key_2026`.
4. Flash dan nyalakan alat.
5. Saat data pertama masuk, backend otomatis menambahkan baris ke tabel `devices` dan mencatat event `Perangkat baru dipasangkan`.
6. Cek:
   ```bash
   ./run.sh devices
   ```

### 5.3 Mode strict (disarankan untuk produksi)

1. Server: set `ALLOW_AUTO_REGISTER=false`, `REQUIRE_DEVICE_KEY=true`.
2. Daftarkan alat lebih dulu:
   ```bash
   ./run.sh pair smartroom-02 "Kamar" "Lantai 2"
   ```
   Output berisi `device_key`. **Simpan nilai ini** — server hanya menyimpan hash-nya dan tidak bisa menampilkannya lagi.
3. Masukkan `device_id` dan `device_key` itu ke firmware, salah satu cara:
   ```c
   #define DEVICE_ID   "smartroom-02"
   #define DEVICE_KEY  "hasil_dari_run_sh_pair"
   ```
   atau lewat Serial Monitor setelah flash:
   ```text
   id smartroom-02
   key hasil_dari_run_sh_pair
   ```
4. Backend akan memverifikasi hash key pada setiap data.

Kalau kunci hilang, rotasi lewat API:

```bash
curl -X PATCH http://127.0.0.1:8080/api/devices/smartroom-02 \
  -H 'Content-Type: application/json' \
  -d '{"new_key":"kunci_baru_smartroom_02"}'
```

### 5.4 Menonaktifkan alat

```bash
curl -X DELETE http://127.0.0.1:8080/api/devices/smartroom-02
```

Alat tidak dihapus dari database, hanya `enabled=false`. Data historis tetap ada. Untuk mengaktifkan lagi:

```bash
curl -X PATCH http://127.0.0.1:8080/api/devices/smartroom-02 \
  -H 'Content-Type: application/json' -d '{"enabled":true}'
```

---

## 6. Perintah `run.sh`

| Perintah | Fungsi |
|---|---|
| `./run.sh` / `./run.sh start` | Jalankan PostgreSQL + Zenoh + backend/website. |
| `./run.sh stop` | Hentikan semua service + semua simulator. |
| `./run.sh restart` | Stop lalu start ulang. |
| `./run.sh status` | Cek status service dan simulator. |
| `./run.sh logs` | Tail log backend, zenohd, postgres, dan semua simulator. |
| `./run.sh simulate` | Jalankan simulator untuk `DEVICE_ID` default. |
| `./run.sh simulate smartroom-02` | Jalankan simulator untuk ID tertentu. |
| `./run.sh simulate-all` | Jalankan simulator untuk semua ID di `SIM_DEVICES`. |
| `./run.sh stop-sim` | Hentikan semua simulator. |
| `./run.sh devices` | Tampilkan daftar perangkat (JSON). |
| `./run.sh database` | Monitor tabel, topik, payload, dan konfigurasi ESP realtime di terminal. |
| `./run.sh topics` | Tampilkan peta topik publish/subscribe + contoh provisioning. |
| `./run.sh pair <id> [nama] [lokasi]` | Daftarkan alat baru; mengembalikan `device_key`. |
| `./run.sh autostart` | Aktifkan systemd `smartroom.service` agar semua service jalan saat boot. |
| `./run.sh no-autostart` | Matikan autostart. |

Contoh:

```bash
./run.sh start
./run.sh simulate-all
./run.sh status
./run.sh devices
./run.sh database
./run.sh logs
```

---

## 7. Simulator Multi-Perangkat

Tanpa hardware ESP32:

```bash
./run.sh start
./run.sh simulate-all
```

`simulate-all` menjalankan satu proses simulator per ID di `SIM_DEVICES`. Setiap simulator:

- publish ke `smartroom/<device_id>/data`
- subscribe ke `smartroom/<device_id>/cmd`
- mengirim payload yang sama dengan firmware, termasuk `device_id` dan `key`

Buka website, lalu pilih perangkat di selector header. Grafik dan tabel akan berganti sesuai perangkat.

Simulator tunggal dengan opsi manual:

```bash
.venv/bin/python simulator.py \
  --device-id smartroom-02 \
  --device-key ganti_pairing_key_2026 \
  --interval 1
```

Opsi lain:

```bash
.venv/bin/python simulator.py --count 20
.venv/bin/python simulator.py --seed 42
```

---

## 8. Skema Database

Database: PostgreSQL project di `127.0.0.1:5433`, nama `smartroom`.

### `devices`

| Kolom | Tipe | Keterangan |
|---|---|---|
| `device_id` | `TEXT PRIMARY KEY` | ID unik alat. |
| `name` | `TEXT` | Nama tampilan. |
| `location` | `TEXT` | Lokasi. |
| `pairing_hash` | `TEXT` | SHA-256 dari `device_key`. Bukan key mentah. |
| `enabled` | `BOOLEAN` | `false` = alat dinonaktifkan. |
| `firmware` | `TEXT` | Cadangan info firmware. |
| `last_seen` | `TIMESTAMPTZ` | Terakhir menerima data. |
| `last_rssi` | `INT` | RSSI WiFi terakhir. |
| `created_at` | `TIMESTAMPTZ` | Waktu pairing. |
| `updated_at` | `TIMESTAMPTZ` | Waktu update terakhir. |

### `readings`

Menyimpan data sensor. Kolom baru:

| Kolom | Tipe | Keterangan |
|---|---|---|
| `device_id` | `TEXT` | ID alat. Index: `(device_id, ts DESC)`. |
| `ts` | `TIMESTAMPTZ` | Waktu data. |
| `temperature`, `humidity` | `REAL` | Suhu (°C), kelembapan (%). |
| `gas`, `light` | `INT` | ADC MQ-135, Cahaya (0–4095). |
| `sound` | `BOOLEAN` | Suara terdeteksi (sensor suara, ambang batas). |
| `sound_value` | `INT` | Suara peak-to-peak MAX4466 (0–4095). |
| `sound_db` | `REAL` | Level suara relatif: `20·log10(sound_value) + SOUND_DB_OFFSET`. |
| `motor1`, `motor2` | `SMALLINT` | PWM kipas. |
| `relay1`, `relay2` | `BOOLEAN` | Status relay. |
| `mode` | `TEXT` | `auto` / `manual`. |
| `dht_ok` | `BOOLEAN` | Status sensor BME280 (nama kolom legacy). |
| `comfort` | `SMALLINT` | Skor kenyamanan 0–100. |

### `events`

| Kolom | Tipe | Keterangan |
|---|---|---|
| `device_id` | `TEXT` | ID alat. Index: `(device_id, ts DESC)`. |
| `ts` | `TIMESTAMPTZ` | Waktu kejadian. |
| `kind` | `TEXT` | `koneksi`, `sensor`, `aktuator`, `mode`, `pengaturan`, `pairing`. |
| `message` | `TEXT` | Deskripsi kejadian. |

### `device_settings`

Menyimpan ambang batas per alat.

| Kolom | Tipe | Keterangan |
|---|---|---|
| `device_id` | `TEXT` | ID alat. |
| `key` | `TEXT` | Nama setting, saat ini `cfg`. |
| `value` | `JSONB` | Nilai ambang batas. |
| `updated_at` | `TIMESTAMPTZ` | Waktu update. |

Primary key: `(device_id, key)`.

### `settings` (legacy)

Tabel lama untuk kompatibilitas. Saat startup, nilai `cfg` lama dimigrasikan ke `device_settings` untuk `DEVICE_ID` default.

Migrasi kolom `device_id` dan tabel baru dilakukan otomatis oleh backend saat start (`CREATE TABLE IF NOT EXISTS` + `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`).

---

## 9. Topik Zenoh (model publish/subscribe seperti ROS)

Setiap alat hanya perlu **publish data sensor** dan **subscribe perintah** ke
topik miliknya. Tidak perlu koneksi langsung ke database: backend yang
menyimpan semuanya ke satu database PostgreSQL.

```
ESP32 / simulator                         Backend
publish  smartroom/<device_id>/data  -->  subscribe smartroom/*/data
subscribe smartroom/<device_id>/cmd  <--  publish  smartroom/<device_id>/cmd
```

`<device_id>` adalah namespace per alat. Karena backend memakai wildcard `*`
(satu segmen), semua alat otomatis masuk ke database yang sama dan dipisahkan
oleh kolom `device_id`.

### Per perangkat (utama)

| Topik | Arah | Isi |
|---|---|---|
| `smartroom/<device_id>/data` | alat → server | JSON sensor + `device_id` + `key` |
| `smartroom/<device_id>/cmd` | server → alat | JSON perintah + `device_id` |

Contoh payload data:

```json
{
  "device_id": "smartroom-02",
  "key": "ganti_pairing_key_2026",
  "t": 26.4,
  "h": 61.7,
  "gas": 509,
  "ldr": 459,
  "snd": 0,
  "snd_val": 420,
  "snd_db": 52.5,
  "m1": 0,
  "m2": 0,
  "r1": 0,
  "r2": 1,
  "mode": "auto",
  "cfg": {"temp": 30.0, "hum": 75.0, "gas": 1800, "ldr": 1500, "snd": 1800, "sp1": 180, "sp2": 180},
  "up": 652,
  "rssi": -63
}
```

Contoh payload perintah:

```json
{"device_id": "smartroom-02", "mode": "manual", "m1": 120, "r1": 1}
```

### Topik lama (kompatibilitas)

| Topik | Keterangan |
|---|---|
| `smartroom/data` | Hanya untuk firmware lama. Data masuk sebagai `DEVICE_ID` default. |
| `smartroom/cmd` | Hanya untuk firmware lama. Backend tetap mengirim ke topik per alat; topik ini juga dikirimi untuk perangkat default selama `ALLOW_LEGACY=true`. |

Set `ALLOW_LEGACY=false` setelah semua alat memakai firmware baru.

---

## 10. REST API dan WebSocket

Semua endpoint data menerima query `device_id`. Kalau tidak diisi, dipakai `DEVICE_ID` default.

| Method | Endpoint | Keterangan |
|---|---|---|
| `GET` | `/api/config` | Auto-discovery backend untuk frontend Vercel (URL publik dari `PUBLIC_API_BASE` / `logs/tunnel_url.txt`). |
| `GET` | `/api/status?device_id=` | Status online, Zenoh, topik, jumlah alat online. |
| `GET` | `/api/devices` | Daftar semua alat + status + data terakhir. |
| `GET` | `/api/devices/{device_id}` | Detail satu alat. |
| `POST` | `/api/devices` | Daftarkan alat baru. Body: `{"device_id":"smartroom-04","name":"Garasi","location":"Lantai 1","key":"opsional"}`. Mengembalikan `device_key`. |
| `PATCH` | `/api/devices/{device_id}` | Edit ruangan/perangkat: `name`, `location`, `enabled`, atau `new_key`. Perubahan di-broadcast ke semua dashboard. |
| `DELETE` | `/api/devices/{device_id}` | Nonaktifkan alat (`enabled=false`). |
| `GET` | `/api/latest?device_id=` | Data terakhir satu alat. |
| `GET` | `/api/history?minutes=60&device_id=` | Riwayat teragregasi untuk grafik. |
| `GET` | `/api/readings?limit=100&device_id=` | Pembacaan mentah terbaru. |
| `GET` | `/api/events?limit=50&device_id=` | Event terbaru. |
| `GET` | `/api/export.csv?hours=24&device_id=` | Export CSV per alat atau semua alat (`device_id=all`, `start_date`, `end_date`). |
| `GET` | `/api/db/overview?limit=15` | Ringkasan database PostgreSQL, daftar tabel, topik Zenoh, dan kontrak payload. |
| `GET` | `/api/db/sheet?table=readings` | Data lengkap bergaya spreadsheet dengan filter perangkat/tanggal, pencarian, sort kolom, dan paginasi (`readings`, `events`, `devices`, `device_settings`). |
| `PATCH` | `/api/db/sheet/row` | Edit isi baris pada tabel database (`readings`, `events`, `devices`, `device_settings`) langsung dari Mode Sheet. |
| `GET` | `/api/db/sheet.csv?table=events` | Ekspor CSV penuh sesuai filter dan urutan aktif pada Mode Sheet. |
| `POST` | `/api/cmd?device_id=` | Kirim perintah ke alat. Body: `{"mode":"auto"}`, `{"m1":120}`, `{"r1":1}`, `{"cfg":{"temp":28.5}}`. |
| `WS` | `/ws` | WebSocket realtime. Pesan `hello`, `data`, `presence`, `event`, `device` semuanya membawa `device_id`. |

Contoh:

```bash
curl -s http://127.0.0.1:8080/api/devices | python3 -m json.tool
curl -s 'http://127.0.0.1:8080/api/latest?device_id=smartroom-02'
curl -s 'http://127.0.0.1:8080/api/history?minutes=60&device_id=smartroom-02'
curl -s -X POST 'http://127.0.0.1:8080/api/cmd?device_id=smartroom-02' \
  -H 'Content-Type: application/json' -d '{"mode":"auto"}'
```

---

## 11. Website

- Selector perangkat ada di header (kanan atas). Pilihan disimpan di `localStorage`.
- Semua grafik, tile sensor, aktuator, tabel riwayat, event, dan export CSV mengikuti perangkat yang dipilih.
- Tombol kontrol mengirim perintah ke `device_id` yang sedang dipilih.
- `deviceMeta` di kartu kenyamanan menampilkan `device_id · lokasi`.
- **✏️ Edit ruangan** tersedia di header (perangkat terpilih), kartu perangkat, dan tabel Perangkat. Modal edit mengubah nama ruangan, lokasi, dan status aktif; hasilnya langsung terlihat di dashboard lain (lokal/Vercel) karena backend mengirim pesan WebSocket `device` dan `event`.
- Kalau alat baru mendaftar saat halaman terbuka, selector otomatis diperbarui lewat pesan WebSocket `device`.
- Tab **Database** menampilkan isi tabel PostgreSQL, topik Zenoh, pemetaan payload ESP32 → database, dan snippet `config.h` per perangkat dengan auto-refresh.
- Tombol **📊 Tampilkan Data Lengkap** (dan **📊 Lihat Semua Riwayat (Mode Sheet)** atau klik baris tabel) membuka tampilan spreadsheet bergaya Google Sheets / Excel untuk seluruh riwayat `readings`, `events`, `devices`, dan `device_settings` lengkap dengan huruf kolom (`A`, `B`, `C`, ...), nomor baris sticky, formula bar (`fx`) + salin sel, **edit sel langsung via formula bar (`Enter` / 💾 Simpan Sel) maupun edit satu baris penuh via tombol `✏️` / klik ganda sel**, navigasi panah keyboard, sort multi-kolom, filter perangkat & rentang tanggal, pencarian instan, paginasi hingga 2.000 baris/halaman, dan ekspor CSV penuh.
- Tanpa browser, jalankan `./rundatabase.sh` (atau `./run.sh database`) untuk monitor database realtime di terminal.

---

## 12. Firmware ESP32

Edit `firmware/src/config.h`:

```c
#pragma once

// "auto" = ID unik dari MAC ESP32 (satu firmware untuk banyak alat).
// Bisa juga ID tetap, mis. "smartroom-01".
#define DEVICE_ID   "auto"
#define DEVICE_NAME "Kamar"
#define DEVICE_KEY  "ganti_pairing_key_2026"   // = PAIRING_KEY server

#define WIFI_SSID "ISI_NAMA_WIFI"
#define WIFI_PASS "ISI_PASSWORD_WIFI"

#define ZENOH_LOCATOR "tcp/192.168.1.10:7447"  // IP Raspberry Pi

// Harus sama dengan TOPIC_PREFIX di config.env server.
#define TOPIC_PREFIX "smartroom"
```

Topik **tidak perlu ditulis manual**; firmware membentuknya dari ID:

```text
smartroom/<DEVICE_ID>/data   (publish sensor)
smartroom/<DEVICE_ID>/cmd    (subscribe perintah)
```

### 12.1 Satu firmware untuk beberapa alat

Ada dua cara memberi ID unik:

1. **Otomatis dari MAC** — set `DEVICE_ID "auto"` di `config.h`, flash firmware
   yang sama ke semua ESP32. Setiap alat mendapat ID seperti
   `smartroom-a1b2c3` dan otomatis terdaftar di database.
2. **Provisioning lewat Serial Monitor** — flash firmware, buka Serial Monitor
   115200, lalu ketik satu per satu (tunggu alat restart setelah `id`/`key`):
   ```text
   id smartroom-02
   # tunggu restart, lalu:
   key ganti_pairing_key_2026
   # tunggu restart, lalu cek:
   show
   ```
   ID/key disimpan di NVS ESP32 dan dipakai setelah restart. Perintah `reset`
   menghapusnya dan kembali ke nilai di `config.h`.

Semua alat memakai satu database. Backend menyimpan baris dengan `device_id`
berbeda di tabel `devices`, `readings`, `events`, dan `device_settings`.
Di website, pilih alat lewat selector di header.

Catatan:

- `DEVICE_KEY` harus sama dengan `PAIRING_KEY` server (mode auto), atau kunci hasil `./run.sh pair` (mode strict).
- `ZENOH_LOCATOR` harus memakai IP Raspberry Pi yang tetap (DHCP reservation).
- `TOPIC_PREFIX` di firmware harus sama dengan `TOPIC_PREFIX` di `config.env`.
- Serial Monitor menampilkan ID dan topik aktif saat boot.
- Build dengan PlatformIO:
  ```bash
  cd firmware
  pio run -t upload
  pio device monitor
  ```

Firmware mengirim `device_id` dan `key` di setiap payload, lalu publish ke topik per alat. Perintah dari website masuk ke topik per alat sehingga alat lain tidak ikut merespons.

---

## 13. Troubleshooting

### Alat tidak muncul di selector

```bash
./run.sh devices
./run.sh logs
```

Cek:

- `device_id` di firmware valid dan unik.
- `DEVICE_KEY` sama dengan `PAIRING_KEY` (mode auto) atau kunci hasil pairing (mode strict).
- `ZENOH_LOCATOR` mengarah ke IP Raspi dan port `7447`.
- Port `7447` tidak diblokir firewall.

### Log: `data ditolak dari ...: kunci pairing salah`

`DEVICE_KEY` di firmware tidak cocok dengan hash di database. Perbaiki firmware, atau rotasi kunci:

```bash
curl -X PATCH http://127.0.0.1:8080/api/devices/<device_id> \
  -H 'Content-Type: application/json' -d '{"new_key":"kunci_baru"}'
```

### Log: `perangkat belum terdaftar (ALLOW_AUTO_REGISTER=false)`

Daftarkan dulu:

```bash
./run.sh pair <device_id> "<nama>" "<lokasi>"
```

lalu masukkan `device_key` hasilnya ke firmware.

### Data lama tidak muncul di perangkat baru

Data lama otomatis masuk ke `DEVICE_ID` default (`smartroom-01`). Pilih `smartroom-01` di selector, atau ubah `DEVICE_ID` default sebelum migrasi.

### Website tidak terbuka

```bash
./run.sh status
./run.sh logs
ss -ltnp | grep -E ':(8080|7447|5433)'
```

### Port bentrok

Ubah `HTTP_PORT`, `ZENOH_PORT`, atau `DB_PORT` di `config.env`, lalu:

```bash
./run.sh restart
```

### Folder database tidak kosong

`run.sh` menolak menimpa folder yang bukan data PostgreSQL. Arahkan `PGDATA_DIR` ke folder khusus database, jangan ke folder kode.

### Simulator tidak bisa connect

Pastikan backend/Zenoh sudah jalan:

```bash
./run.sh start
./run.sh simulate-all
```

---

## 14. Keamanan

- Ganti `DB_PASSWORD` dan `PAIRING_KEY` sebelum dipakai.
- Untuk produksi, set `ALLOW_AUTO_REGISTER=false` dan daftarkan alat satu per satu.
- Set `ALLOW_LEGACY=false` setelah semua firmware diperbarui.
- PostgreSQL hanya listen di `127.0.0.1`; jangan ubah ke `0.0.0.0` tanpa firewall.
- Zenoh router listen di `0.0.0.0:7447` agar ESP32 bisa connect. Batasi port ini ke LAN/Tailscale dengan firewall (mis. UFW).
- Jangan mengekspos port `22`, `5433`, `7447`, atau `8080` langsung ke internet. Gunakan Tailscale/VPN.
- `pairing_hash` disimpan sebagai SHA-256; key mentah tidak disimpan di database.

Contoh UFW (sesuaikan subnet):

```bash
sudo ufw allow from 192.168.1.0/24 to any port 7447 proto tcp
sudo ufw allow from 100.64.0.0/10 to any port 7447 proto tcp
sudo ufw allow from 192.168.1.0/24 to any port 8080 proto tcp
sudo ufw enable
```

---

## 15. Deploy Frontend ke Vercel & Cloudflare Tunnel

Untuk mengakses dashboard dari internet tanpa membuka port router:

### A. Cloudflare Tunnel (Backend Raspberry Pi)

Jalankan quick tunnel Cloudflare menuju port backend (`8080`):

```bash
./run.sh tunnel start    # nyalakan cloudflared (URL dicatat di logs/tunnel_url.txt)
./run.sh tunnel status   # cek PID dan URL publik aktif
./run.sh tunnel url      # cetak URL https://*.trycloudflare.com aktif
./run.sh tunnel env      # cetak SMARTROOM_API_BASE=https://... untuk Vercel
./run.sh tunnel stop     # hentikan tunnel smartroom-pi (tidak mengganggu service lain)
```

### B. Deploy Frontend ke Vercel + Auto-Connect

Root repositori sudah menyertakan:

- `vercel.json` (`outputDirectory: "frontend"`) untuk website statis.
- `api/config.js` (serverless function) untuk memberi tahu frontend URL backend Raspberry Pi.
- `frontend/backend-config.js` sebagai fallback konfigurasi statis (opsional).

Langkah deploy:

1. Import repo `naufalasy7/smartroom-pi` di [vercel.com](https://vercel.com) dan klik **Deploy** (tanpa build command).
2. Di **Project → Settings → Environment Variables**, tambahkan:
   ```text
   SMARTROOM_API_BASE=https://xxxx.trycloudflare.com
   ```
   Gunakan hasil `./run.sh tunnel env` (atau `./run.sh tunnel url`). Jika memakai Tailscale Funnel / domain tetap, isi URL tetap tersebut.
3. Klik **Redeploy** agar serverless function membaca environment variable baru.
4. Buka situs Vercel. Frontend otomatis memanggil `/api/config`, menemukan backend Raspberry Pi, lalu membuka `wss://`/`/api/*` ke server yang sama. Tombol **🌐 Server Backend** menampilkan sumber URL (environment Vercel, browser, atau manual).

Dengan cara ini dashboard Vercel, dashboard lokal Raspberry Pi, dan HP/tablet memakai **satu backend dan satu PostgreSQL**. Edit ruangan/perangkat dari mana pun langsung tersinkron lewat WebSocket.

Alternatif tanpa environment variable:

- Isi `window.SMARTROOM_API_BASE = "https://xxxx.trycloudflare.com"` di `frontend/backend-config.js`, lalu deploy ulang; atau
- Buka `https://<situs-vercel>/?api=https://xxxx.trycloudflare.com` (tersimpan di `localStorage` browser tersebut); atau
- Klik **🌐 Server Backend**, masukkan URL tunnel, lalu **Uji & Simpan**.

> **Penting untuk quick tunnel**: URL `trycloudflare.com` berubah setiap `./run.sh tunnel restart`. Setelah restart, perbarui `SMARTROOM_API_BASE` di Vercel lalu Redeploy (atau isi URL baru lewat modal Server Backend). Untuk URL permanen, gunakan Cloudflare Named Tunnel atau Tailscale Funnel.

> **Troubleshooting `Unexpected token 'T'` saat mendaftarkan perangkat**  
> Pesan ini muncul jika halaman dibuka dari Vercel tetapi URL backend belum diatur. `POST /api/devices` lalu dikirim ke Vercel dan dibalas teks `The page could not be found` (bukan JSON). Klik **🌐 Server Backend** dan isi URL `./run.sh tunnel url`, atau buka `https://<situs-vercel>/?api=https://xxxx.trycloudflare.com`, atau set `SMARTROOM_API_BASE` seperti di atas.

---

## 16. Struktur Project

```
run.sh                  launcher service + simulator + pairing + cloudflared tunnel CLI
vercel.json             konfigurasi static deploy frontend ke Vercel
api/config.js           serverless Vercel: auto-discovery URL backend (SMARTROOM_API_BASE)
config.env              konfigurasi lengkap (multi-perangkat)
requirements.txt        dependensi Python
simulator.py            simulator ESP32 multi-perangkat
backend/main.py         Zenoh ↔ PostgreSQL ↔ REST/WebSocket, pairing, multi-device
frontend/               website (Chart.js & font dibundel, jalan offline maupun Vercel)
frontend/backend-config.js  fallback URL backend statis untuk Vercel (opsional)
firmware/               PlatformIO ESP32 (zenoh-pico)
zenoh/router.json5      konfigurasi Zenoh router
logs/                   log runtime (termasuk tunnel.log & tunnel_url.txt)
run/                    PID file runtime
```

---

## 17. Skor Kenyamanan

Skor 0–100 dihitung di `backend/main.py` fungsi `comfort()`:

- Suhu ideal 23–27 °C
- Kelembapan ideal 40–60 %
- Gas rendah
- Cahaya cukup
- Tanpa suara

Bobot: suhu 35 %, kelembapan 25 %, gas 25 %, cahaya 10 %, suara 5 %. Ubah bobot/rentang di fungsi tersebut jika perlu.

---

## 18. Referensi

- [Tailscale Installation](https://tailscale.com/kb/1017/install)
- [Eclipse Zenoh Installation](https://zenoh.io/docs/getting-started/installation/)
- [PostgreSQL Debian Installation](https://www.postgresql.org/download/linux/debian/)
