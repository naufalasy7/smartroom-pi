# DOKUMENTASI PROSES & LOG PROGRES SISTEM (CHECKPOINT STABIL)
**Smart Room Comfort Mapping — Raspberry Pi & ESP32 (Multi-Perangkat & Komunikasi 2-Arah)**  
*Terakhir Diperbarui: 17 Desember 2026*

---

## 1. Ringkasan Eksekutif & Identitas Proyek

Dokumen ini ditujukan sebagai **panduan transfer pengetahuan (handover)** komprehensif bagi developer dan Agen AI selanjutnya agar dapat langsung memahami arsitektur, riwayat perbaikan, status terkini, dan melanjutkan pengembangan tanpa risiko regresi.

- **Lokasi Project**: `~/Documents/Database/tubes_semester5/smartroom-pi/smartroom-pi`
- **Sistem Operasi Host**: Raspberry Pi OS Bookworm 64-bit (`arm64`), Python 3.11
- **Platform Microcontroller**: ESP32 Dev Module (Framework Arduino-ESP32 Core 3.x, PlatformIO)
- **Protokol Middleware**: Eclipse Zenoh 1.10.2 (Router `zenohd` + Client `zenoh-python` & `zenoh-pico`)
- **Basis Data**: PostgreSQL 15/16 (Cluster terisolasi port `5433`, data di `~/.local/share/smartroom-pi/postgres`)
- **Web & API Backend**: FastAPI + Uvicorn (Port `8080`, WebSocket `/ws`, REST `/api/*`)
- **Frontend Dashboard**: Vanilla HTML5/CSS3/JavaScript (Bundled Chart.js, No Build Tool needed)
- **Pairing & Keamanan**: Mode Plug & Play (`ALLOW_AUTO_REGISTER=true`, `REQUIRE_DEVICE_KEY=false`, `ALLOW_LEGACY=true`). Cukup samakan `DEVICE_ID` dan sambungkan ke Wi-Fi yang sama, alat langsung terhubung otomatis (auto pub/sub).
- **Zenoh Bridge CLI**: Tersedia tool mandiri `zenoh_bridge.py` (`./run.sh bridge`) untuk memantau data telemetri dan perintah secara langsung via terminal.
- **Panduan Cepat**: Tersedia `SETUP_README.md` untuk setup cepat tanpa ribet.

---

## 2. Arsitektur Komunikasi 2-Arah (Monitoring + Kontrol Manual)

Sistem dirancang dengan arsitektur dua arah penuh (**Full Bidirectional Telemetry & Control**):

```
+---------------------------------------------------------------------------------------+
|                                    ALUR MONITORING                                    |
| [ESP32 / Simulator]                                                                   |
|        |                                                                              |
|        +--> Publish JSON --> Topik: smartroom/<device_id>/data                        |
|                                       |                                               |
|                              [Zenoh Router :7447]                                     |
|                                       |                                               |
|                              [FastAPI Backend :8080]                                  |
|                                       |                                               |
|              +------------------------+-----------------------+                       |
|              |                                                |                       |
|       (Simpan Tiap 2s)                               (Real-time Push)                 |
|              v                                                v                       |
|   [PostgreSQL (readings)]                            [WebSocket /ws]                  |
|                                                               |                       |
|                                                               v                       |
|                                                    [Browser Dashboard Web]            |
+---------------------------------------------------------------------------------------+

+---------------------------------------------------------------------------------------+
|                                  ALUR KONTROL MANUAL                                  |
| [Browser Dashboard Web] (Slider PWM, Toggle Relay, Tombol Mode Otomatis/Manual, Ambang)|
|        |                                                                              |
|        +--> POST /api/cmd?device_id=... (atau pesan ws {type:"cmd"})                  |
|                                       |                                               |
|                              [FastAPI Backend]                                        |
|                                       |                                               |
|        +--> Publish JSON --> Topik: smartroom/<device_id>/cmd                         |
|                                       |                                               |
|                              [Zenoh Router :7447]                                     |
|                                       |                                               |
|                        [ESP32 Firmware / Simulator]                                   |
|                                       |                                               |
|        +--> Eksekusi Aktuator (PWM Motor 1/2, Relay 1/2, State Mode)                  |
|        +--> SEKETIKA Kirim Balik State Baru ke smartroom/<device_id>/data (<20ms)      |
|                                       |                                               |
|        v                                                                              |
| [Konfirmasi UI di Browser Berubah Secara Instan / Zero-Lag Feedback]                 |
+---------------------------------------------------------------------------------------+
```

### Topik Zenoh Resmi:
1. **Telemetri / Data Sensor**: `smartroom/<device_id>/data`
2. **Perintah Kontrol**: `smartroom/<device_id>/cmd`
3. **Pola Langganan Backend**: `smartroom/*/data` (menangkap seluruh perangkat secara dinamis)
4. **Topik Legacy**: `smartroom/data` dan `smartroom/cmd` (tetap aktif jika `ALLOW_LEGACY=true`)

---

## 3. Log Riwayat Masalah & Solusi Teknis (Bugfix History)

### Masalah 1: Konflik Port 7447 (`zenohd`) Saat Auto Deploy / Restart
- **Gejala**: Muncul pesan error `[ERR] Port 7447 sudah dipakai (zenohd bawaan paket?). Cek: sudo systemctl disable --now zenohd` saat deploy atau `./run.sh start`.
- **Akar Masalah**:
  1. `run.sh` hanya mengecek apakah PID file di `run/zenoh.pid` hidup. Jika PID file terhapus/hilang, tetapi proses `zenohd` sebelumnya masih jalan di latar belakang (orphaned process), `port_busy 7447` bernilai `true`.
  2. Pengecekan hanya mematikan service systemd, tetapi jika proses `zenohd` dijalankan secara mandiri oleh user, service systemd berstatus `dead` sehingga proses tidak dimatikan dan skrip langsung keluar dengan kode `exit 1`.
  3. Perintah `./run.sh stop` sebelumnya hanya mematikan PID dari file, sehingga jika PID file hilang, proses tidak pernah mati.
- **Solusi yang Diterapkan di `run.sh`**:
  - Pada `start_zenoh()`: Ditambahkan deteksi proses `zenohd` milik user (`pgrep -u "$USER" -x zenohd`) dan pembersihan otomatis menggunakan `kill` serta `fuser -k -9 "$ZENOH_PORT/tcp"`.
  - Pada `start_backend()`: Ditambahkan deteksi proses `uvicorn main:app` lama milik user sebelum listen di port 8080.
  - Pada `cmd_stop()`: Ditambahkan pembersihan menyeluruh `pkill -u "$USER" -x zenohd` dan `pkill -u "$USER" -f "uvicorn main:app"`.

### Masalah 2: Kompilasi & Keamanan Memori Firmware ESP32
- **Gejala**: Library `zenoh-pico` membutuhkan macro khusus FreeRTOS/ESP32 pada Arduino core, dan fungsi subscriber C berisiko segmentation fault jika payload tidak valid.
- **Solusi yang Diterapkan**:
  - Di `firmware/platformio.ini`: Ditambahkan flag kompilasi:
    ```ini
    build_flags =
        -DZENOH_COMPILER_GCC
        -DZENOH_ARDUINO_ESP32
    ```
  - Di `firmware/src/main.cpp`:
    - Fungsi `onCmd` kini memvalidasi return code `z_bytes_to_string(...) == 0` sebelum mengakses atau melepaskan string payload.
    - Fungsi `applyCmd` kini mendukung tipe boolean maupun integer untuk `r1` dan `r2` (`doc["r1"].is<bool>()` dan `doc["r1"].is<int>()`).
    - Setelah `applyCmd()`, ESP32 seketika mengeksekusi `controlStep()` dan memanggil `publishState()` untuk mengirim umpan balik seketika ke web.

### Masalah 3: Latensi Kontrol Manual Simulator (Lag 2 Detik)
- **Gejala**: Saat menekan tombol atau menggeser slider di website, simulator baru merespons setelah jeda 2 detik (`stop.wait(interval)`).
- **Akar Masalah**: Thread loop simulator tertidur selama interval penuh.
- **Solusi yang Diterapkan di `simulator.py`**:
  - Menambahkan `self.cmd_event = threading.Event()`.
  - Saat callback `on_cmd` menerima payload dari Zenoh, `self.cmd_event.set()` dipanggil.
  - Main loop simulator terbangun seketika (<20ms) untuk mengeksekusi perintah dan langsung mem-publish data status terbaru.

### Masalah 4: Sinkronisasi Mode & Kolom `mode` di Database Readings
- **Gejala**: Endpoint `/api/readings` tidak menyertakan kolom `mode`, sehingga riwayat pembacaan sensor tidak mencatat apakah saat itu dalam mode otomatis atau manual.
- **Solusi yang Diterapkan di `backend/main.py`**:
  - Memperbarui query SQL pada `/api/readings` agar menyertakan kolom `mode`.
  - Menangani error `HTTP 503` dengan pesan ramah jika Zenoh terputus saat pemanggilan `POST /api/cmd`.
  - Menambahkan listener perintah masuk pada WebSocket `/ws` (`{"type": "cmd", "device_id": "...", "payload": {...}}`).

### Masalah 5: Indikator Visual Mode Aktif & Responsivitas UI di Frontend
- **Gejala**: Di dashboard utama, pengguna tidak dapat mengetahui apakah aktuator sedang bekerja dalam mode manual atau otomatis tanpa membuka tab Kontrol. Selain itu, tombol mode terasa lambat berubah warna.
- **Solusi yang Diterapkan di `frontend/`**:
  - Di `frontend/index.html`: Ditambahkan badge visual `#dashMode` di samping judul Aktuator pada Dashboard, serta kolom Mode pada tabel Riwayat.
  - Di `frontend/app.js`: Ditambahkan update optimis (optimistic UI update) saat tombol Manual/Otomatis diklik, pembaruan warna badge `#dashMode` (`Mode: Otomatis` hijau vs `Mode: Manual` kuning peringatan), serta tampilan nilai Mode pada tabel data.

---

## 4. Struktur File Proyek & Deskripsi Komponen

```
smartroom-pi/
├── run.sh                   # [PENTING] Skrip manajemen utama (start|stop|restart|status|simulate|logs)
├── config.env               # Konfigurasi port, topik, kredensial, dan interval
├── config.env.backup        # Backup konfigurasi awal
├── AGENTS.md                # Panduan standar coding untuk agen AI
├── PROGRESS_LOG.md          # [DOKUMEN INI] Dokumentasi teknis & checkpoint progres
├── requirements.txt         # Dependensi Python backend & simulator
├── simulator.py             # Emulator ESP32 interaktif multi-perangkat (mendukung 2-arah)
│
├── backend/                 # Layanan Backend FastAPI
│   └── main.py              # Ingest Zenoh, PostgreSQL ORM, WebSocket, API REST
│
├── firmware/                # Kode ESP32 PlatformIO
│   ├── platformio.ini       # Konfigurasi build PlatformIO & library zenoh-pico
│   └── src/
│       ├── config.h         # SSID WiFi, Locator Zenoh, Device ID & Key default
│       └── main.cpp         # Logika sensor lokal, histeresis, OLED, & Zenoh 2-arah
│
├── frontend/                # Antarmuka Dashboard Web (SPA)
│   ├── index.html           # Struktur layout Dashboard, Riwayat, dan Kontrol
│   ├── app.js               # Logika real-time Chart.js, WebSocket, & kontrol UI
│   ├── style.css            # Desain responsif, CSS variable tema terang/gelap
│   └── vendor/
│       ├── chart.umd.js     # Library Chart.js lokal (offline)
│       └── plus-jakarta-sans.woff2 # Font lokal (offline)
│
├── zenoh/
│   └── router.json5         # Konfigurasi router Zenoh (multicast scouting enabled)
│
├── logs/                    # Folder log runtime (backend.log, zenohd.log, postgres.log, dll)
├── run/                     # Folder PID file proses yang sedang aktif
└── .venv/                   # Virtual environment Python 3
```

---

## 5. Status Verifikasi Sistem (Kondisi Saat Ini: AMAN & SIAP RUN)

Pengujian telah dijalankan dan diverifikasi berhasil 100%:

1. **Uji Restart Bersih**:
   ```bash
   ./run.sh restart
   ```
   *Output*: Semua service lama dimatikan tanpa jejak proses liar, dan menyala kembali dengan port terikat sempurna.

2. **Uji Status Service**:
   ```bash
   ./run.sh status
   ```
   *Hasil*:
   - Zenoh router : jalan (`tcp/10.219.0.208:7447`)
   - Backend/web  : jalan (`http://10.219.0.208:8080`)
   - Simulator    : 3 simulator aktif (`smartroom-01`, `smartroom-02`, `smartroom-03`)
   - PostgreSQL   : jalan (`port 5433`, cluster isolated)

3. **Uji Kontrol Manual 2-Arah**:
   - Kirim perintah manual:
     `curl -X POST "http://127.0.0.1:8080/api/cmd?device_id=smartroom-01" -H "Content-Type: application/json" -d '{"mode":"manual","m1":235,"m2":140,"r1":1,"r2":1}'`
   - Respon telemetri:
     `{"mode":"manual","motor1":235,"motor2":140,"relay1":true,"relay2":true}` seketika terupdate di `/api/latest` dan dikirim via WebSocket ke browser.
   - Kembalikan ke otomatis:
     `curl -X POST "http://127.0.0.1:8080/api/cmd?device_id=smartroom-01" -H "Content-Type: application/json" -d '{"mode":"auto"}'`
   - Logika kontrol lokal ESP32/simulator langsung kembali mengontrol kipas dan ventilasi berdasarkan ambang batas sensor.

---

## 6. Panduan untuk Agen AI / Developer Selanjutnya

Jika Anda adalah agen AI atau developer yang melanjutkan pengembangan proyek ini, ikuti petunjuk berikut:

1. **Aturan Eksekusi Perintah**:
   - **JANGAN PERNAH** menjalankan `./run.sh` menggunakan `sudo`. PostgreSQL menolak berjalan di bawah akun root.
   - Gunakan `./run.sh status` untuk memeriksa kondisi awal.
   - Gunakan `./run.sh simulate-all` untuk menghidupkan simulasi semua perangkat jika hardware fisik ESP32 belum terhubung.

2. **Jika Menambahkan Sensor Baru**:
   - Tambahkan pembacaan di `firmware/src/main.cpp` dan `simulator.py`.
   - Perbarui field payload di `backend/main.py` (pada fungsi `handle_data`), skema tabel `readings`, dan algoritma `comfort()`.
   - Tambahkan tile visual di `frontend/index.html` dan pemetaan data di `frontend/app.js` (`setTile`).

3. **Jika Menambahkan Kontrol Aktuator Baru**:
   - Di `backend/main.py`, tambahkan field baru pada model Pydantic `Cmd`.
   - Di `firmware/src/main.cpp`, tambahkan parsing field pada fungsi `applyCmd()` dan eksekusi pin GPIO pada `controlStep()`.
   - Di `simulator.py`, tambahkan parsing field pada `apply_cmds()`.
   - Di `frontend/index.html` dan `frontend/app.js`, tambahkan input UI (slider/toggle) dan event listener pemanggil `sendCmd()`.

4. **Verifikasi Setelah Melakukan Perubahan**:
   - Cek sintaks shell: `bash -n run.sh`
   - Cek kompilasi Python: `.venv/bin/python -m compileall backend simulator.py`
   - Restart service: `./run.sh restart` lalu `./run.sh status`
   - Pastikan endpoint data merespons: `curl -s http://127.0.0.1:8080/api/devices`


---

## 7. Pembaruan Fitur: Multi-Device Live Overview & Perbaikan Halaman Pairing (6 November 2026)
- **Perbaikan Bug Blank/Kosong**: Tag penutup `</section>` untuk view `#v-kontrol` sebelumnya tertinggal sehingga `#v-pairing` bersarang di dalam container kontrol yang berstatus `hidden`. Tag penutup diperbaiki sehingga halaman Pairing/Perangkat tampil sempurna.
- **Monitoring Multi-Perangkat Sekaligus**:
  - Disediakan kartu grid visual interaktif (`#deviceGrid`) di tab **Perangkat**.
  - Setiap kartu menampilkan metrik lengkap tiap alat secara langsung: Suhu, Kelembapan, Gas MQ-2, Cahaya LDR, Suara, status PWM Kipas 1/2, Relay 1/2, skor kenyamanan, dan badge mode kontrol.
  - **Interaksi Detail 1-Klik**: Mengklik kartu atau tombol *Pantau Detail* seketika mengalihkan fokus ke alat tersebut dan membuka seluruh grafik analitik & peta kenyamanan di tab Dashboard.
  - **Form Tambah Perangkat Terpadu**: Tombol *+ Tambah Perangkat* menyediakan formulir pendaftaran alat baru serta generator kode C++ `config.h` instan yang bisa langsung disalin.
  - **Real-time Sinkronisasi**: Menerima pembaruan data secara langsung via WebSocket tanpa reload halaman.

- **Pemisahan Folder Khusus Database (`database/`)**:
  - Seluruh data cluster PostgreSQL telah dipindahkan dari direktori tersembunyi (`~/.local/share/smartroom-pi/postgres`) ke folder dedicated di dalam project: `database/data/`.
  - Disediakan toolkit pengelolaan manual:
    - `database/console.sh` (dan `./run.sh db`): membuka prompt SQL interaktif secara instan.
    - `database/schema.sql`: berkas DDL skema database untuk referensi manual.
    - `database/export.sh` & `database/import.sh`: skrip backup dan restore database.
    - `database/README.md`: dokumentasi lengkap cara akses CLI, GUI (DBeaver, TablePlus), dan query umum.

- **Model Autentikasi Blynk Auth Token & Perombakan UI Total (6 November 2026)**:
  - Mengubah paradigma kunci manual menjadi **Auth Token Otomatis ala Blynk** (`sr_tok_xxxxxxxxxxxx`).
  - Web dashboard menu *Perangkat* secara otomatis membuat token acak yang aman dan menghasilkan cuplikan C++ lengkap siap salin.
  - Di program ESP32 (`config.h`), token didefinisikan sebagai `#define AUTH_TOKEN "..."` (dan alias `#define DEVICE_KEY AUTH_TOKEN`).
  - Serial Monitor ESP32 kini mendukung perintah `token <token>` maupun `key <token>`.
  - **Desain Ulang UI Menyeluruh**:
    - Layout panel form pendaftaran modern berstandar IoT SaaS (Blynk/Supabase/HomeKit).
    - Desain kartu perangkat multi-device dengan animasi live glow pulse dot untuk status online, indikator skor kenyamanan dengan bar warna dinamis, 4 grid mini-tile metrik sensor, serta aksi cepat (*Pantau Detail*, *Kontrol*, *Lihat Token*, *Hapus*).
    - Selector jalur jaringan interaktif (Wi-Fi LAN vs Tailscale VPN) menggunakan segmented button.
    - Code snippet IDE box dengan styling modern dan tombol *Salin Kode* animasi feedback `✓ Tersalin!`.
    - Modal popup untuk melihat dan menyalin Auth Token perangkat sewaktu-waktu.

---

## 8. Pembaruan Fitur: Token Unik Per-Perangkat & Validasi Ketat (6 November 2026)
- **Token Unik Khusus Setiap ID Perangkat**:
  - Setiap perangkat kini dipastikan memiliki **Auth Token unik sendiri** (`auth_token` bertipe string `sr_tok_xxxxxxxxxxxxxxxx`) yang tersimpan di kolom `devices.auth_token` dan hash SHA-256 di `devices.pairing_hash`.
  - Token tidak lagi dibagi atau dipakai bersama antar ID perangkat (`smartroom-01` memiliki token berbeda dengan `smartroom-02`, `smartroom-03`, dst).
- **Validasi Ketat Autentikasi Backend (`authorize_device`)**:
  - Backend memvalidasi bahwa payload data yang dikirim oleh perangkat cocok dengan token spesifik yang terdaftar untuk `device_id` tersebut.
  - Jika suatu perangkat mengirim data menggunakan ID alat lain atau token yang tidak cocok, request langsung ditolak dengan status warning di log backend (`auth token tidak cocok untuk perangkat '...'`).
- **Pembaruan Endpoint API**:
  - `GET /api/devices` dan `GET /api/devices/{device_id}` menyertakan field `auth_token` dan `device_key`.
  - `POST /api/devices` dan `PATCH /api/devices/{device_id}` menyimpan token ke basis data dan menyinkronkan hash secara otomatis.
- **Peningkatan UX Web Dashboard**:
  - Form pendaftaran secara otomatis mendeteksi ketika input `Device ID` diubah: jika ID baru belum pernah didaftarkan, sistem otomatis men-generate token unik baru. Jika ID sudah ada, token perangkat tersebut langsung dimuat.
  - Kartu monitoring pada `#deviceGrid` menampilkan badge Auth Token langsung di bawah nama alat beserta badge Zenoh Locator aktif.
  - Ditambahkan **Fitur Salin Zenoh Locator 1-Klik**:
    - Di form pendaftaran alat baru: input Zenoh Locator dilengkapi tombol dedicated `Salin Locator` (otomatis berubah sesuai pilihan LAN `tcp/10.219.0.208:7447` vs Tailscale `tcp/100.94.76.81:7447`).
    - Di modal popup `🔑 Token`: disediakan baris khusus Zenoh Locator dengan tombol `Salin Locator` berdampingan dengan `Salin Token`.
  - Modal **🔑 Auth Token Khusus Perangkat** kini menyajikan token spesifik alat, Zenoh Locator, serta cuplikan kode C++ lengkap siap salin ke `firmware/src/config.h` hanya dengan 1 klik.
- **Sinkronisasi Simulator & Firmware**:
  - `simulator.py` dapat mengambil token unik tiap alat secara dinamis dari API server jika tidak disertakan di argumen.
  - Firmware ESP32 `config.h` dikonfigurasi dengan token unik default `smartroom-01` (`sr_tok_8917856590105437`).
- **Hasil Verifikasi**:
  - Uji penolakan token salah: berhasil ditolak (100%).
  - Uji pengiriman data dengan token benar: berhasil diterima dan tersimpan di tabel `readings` PostgreSQL (100%).
  - Uji perintah kontrol dua arah via Zenoh pub/sub: berhasil diterima seketika (<20ms).
  - Uji simulasi multi-perangkat: 3 perangkat (`smartroom-01`, `smartroom-02`, `smartroom-03`) aktif dan online bersamaan secara mulus.

---

## 9. Verifikasi Integrasi Zenoh, PostgreSQL & Zenoh-Pico ESP32 (6 November 2026)
- **Status Zenoh Router (`zenohd` v1.10.2)**:
  - Berjalan stabil pada port `7447` (`0.0.0.0:7447`).
  - Mendukung koneksi dari ESP32 via Wi-Fi lokal LAN (`tcp/10.219.0.208:7447`) maupun via Tailscale VPN (`tcp/100.94.76.81:7447`).
  - Topik Pub/Sub:
    - ESP32 ➔ Server: `smartroom/<device_id>/data` (telemetri sensor, PWM motor, relay, comfort score, uptime, rssi, auth token).
    - Server ➔ ESP32: `smartroom/<device_id>/cmd` (kontrol seketika mode auto/manual, PWM kipas 1/2, relay 1/2, ambang batas).
- **Status Koneksi & Penyimpanan PostgreSQL**:
  - PostgreSQL berjalan pada port `5433` dengan cluster mandiri di `database/data/`.
  - Terkoneksi aktif dengan backend FastAPI (`asyncpg` pool).
  - Setiap data sensor dari Zenoh secara otomatis langsung disimpan ke tabel `readings` (interval 2 detik) dan peristiwa/alarm ke tabel `events`.
  - Berhasil diuji coba dan diverifikasi data masuk secara kontinu (ID pembacaan mencapai puluhan ribu record).
- **Akses & Edit Manual PostgreSQL**:
  - Konfigurasi `postgresql.conf` (`listen_addresses = '*'`) dan `pg_hba.conf` (`host all all 0.0.0.0/0 scram-sha-256`) telah diaktifkan dan dijamin otomatis oleh `run.sh`.
  - Dapat diedit secara manual melalui:
    1. **Terminal CLI**: Perintah `./run.sh db` atau `database/console.sh` untuk prompt SQL interaktif.
    2. **Aplikasi GUI (DBeaver, TablePlus, pgAdmin, VS Code)** dari laptop/PC:
       - Host: `10.219.0.208` (Wi-Fi LAN) atau `100.94.76.81` (Tailscale) atau `127.0.0.1` (Localhost)
       - Port: `5433`
       - Database: `smartroom`
       - Username: `smartroom`
       - Password: `ganti_password_ini_2026`
    - Perubahan data manual (misal mengubah nama/lokasi di tabel `devices`) seketika ter-update pada endpoint API dan UI dashboard tanpa perlu restart service.
- **Kompatibilitas Zenoh-Pico ESP32**:
  - Library PlatformIO `firmware/platformio.ini` dikonfigurasi dengan `https://github.com/eclipse-zenoh/zenoh-pico.git#1.10.2` (versi yang persis serasi dengan `zenohd 1.10.2`).
  - Firmware `firmware/src/main.cpp` menangani koneksi Wi-Fi, Zenoh session open, publisher declare, subscriber declare, serial provisioning NVS (`id`, `token`, `show`, `reset`), serta failover otomatis (reconnect jika gagal publish 3x).
  - Konfigurasi bawaan `firmware/src/config.h` telah disinkronkan dengan Auth Token unik resmi `smartroom-01`.
  - Tombol 1-klik untuk menyalin *Auth Token*, *Zenoh Locator*, dan *Konfigurasi C++ Lengkap* telah aktif di halaman dashboard web.

---

## 10. Pembaruan Fitur: Ekspor Laporan CSV Lengkap & Filter Rentang Tanggal di Web Dashboard (6 November 2026)
- **Laporan Data Sensor Mentah Lengkap (CSV)**:
  - Header dan data CSV diperkaya dari 13 kolom menjadi **22 kolom data lengkap & deskriptif**:
    1. `Waktu (WIB)` (format lokal YYYY-MM-DD HH:MM:SS)
    2. `Timestamp ISO` (ISO 8601 dengan timezone)
    3. `ID Perangkat`
    4. `Nama Ruangan` (dari relasi tabel `devices`)
    5. `Lokasi` (dari relasi tabel `devices`)
    6. `Suhu (°C)`
    7. `Kelembapan (%)`
    8. `Status Sensor DHT` (`Normal` / `Error`)
    9. `Gas MQ-2 (ADC)`
    10. `Indikasi Gas` (`Aman (<1800)` / `Peringatan Gas Tinggi`)
    11. `Cahaya LDR (ADC)`
    12. `Indikasi Cahaya` (`Terang` / `Redup/Gelap`)
    13. `Deteksi Suara` (`Suara Terdeteksi` / `Hening`)
    14. `PWM Kipas 1` (0-255)
    15. `Status Kipas 1 (Suhu)` (`Mati` / `Aktif (X%)`)
    16. `PWM Kipas 2` (0-255)
    17. `Status Kipas 2 (Lembap)` (`Mati` / `Aktif (X%)`)
    18. `Relay 1 (Ventilasi Gas)` (`Aktif (ON)` / `Mati (OFF)`)
    19. `Relay 2 (Lampu)` (`Aktif (ON)` / `Mati (OFF)`)
    20. `Mode Kontrol` (`Otomatis` / `Manual`)
    21. `Skor Kenyamanan` (0-100)
    22. `Kategori Kenyamanan` (`Sangat Nyaman`, `Nyaman`, `Cukup Nyaman`, `Kurang Nyaman`)
  - Ditambahkan **BOM UTF-8 (`\ufeff`)** di awal file CSV agar simbol (°C) dan teks UTF-8 langsung terbaca sempurna tanpa *character encoding error* saat dibuka di Microsoft Excel, LibreOffice Calc, maupun Google Sheets.
- **Peningkatan Backend API (`GET /api/export.csv`)**:
  - Mendukung query parameter:
    - `device_id`: spesifik ID atau `all` untuk mengekspor seluruh perangkat multi-device sekaligus.
    - `start_date`: format `YYYY-MM-DD` atau ISO datetime.
    - `end_date`: format `YYYY-MM-DD` atau ISO datetime.
    - `hours`: fallback durasi relatif (misal `24`, `168`, `720`, atau `0` untuk seluruh data tersimpan).
  - Penamaan file otomatis yang informatif: `laporan_sensor_<target>_<rentang_tanggal>.csv` (contoh: `laporan_sensor_semua_perangkat_20261101_sd_20261106.csv` atau `laporan_sensor_smartroom-01_20261106.csv`).
- **Antarmuka Web Dashboard (Tab Riwayat & Laporan)**:
  - Disediakan **Panel Unduh Laporan Mentah Lengkap**:
    - **Dropdown Pilihan Perangkat**: Memilih satu perangkat tertentu atau `🌐 Semua Perangkat (Semua Data Mentah)`.
    - **Pilihan Rentang Waktu Cepat (Presets)**: `24 Jam Terakhir`, `Hari Ini (Sejak 00:00 WIB)`, `Kemarin Penuh`, `7 Hari Terakhir`, `30 Hari Terakhir`, `Semua Riwayat Tersimpan (Full)`, dan `📅 Rentang Tanggal Kustom...`.
    - **Date Picker Interaktif**: Input `Dari Tanggal` (`#expStartDate`) dan `Sampai Tanggal` (`#expEndDate`) dengan sinkronisasi otomatis ke preset yang dipilih.
    - **Live Summary Bar & Badge**: Menampilkan ringkasan perangkat dan rentang tanggal yang dipilih secara real-time.
    - **Tombol Unduh CSV**: Tombol primer mencolok dengan animasi konfirmasi toast saat diunduh.

---

## 11. Penghentian Total Simulator & Perbaikan Indikator Status Offline Realistis (6 November 2026)
- **Penghentian Simulator**:
  - Seluruh simulator simulasi sensor dihentikan total (`./run.sh stop-sim` dan kill proses).
  - Sistem kini dalam kondisi **murni nihil (idle)** menunggu hardware ESP32 fisik asli terhubung.
- **Perbaikan Bug Status 'Online' Palsu di Web UI**:
  - Ditemukan bahwa fungsi `fetchLatest()` di `app.js` sebelumnya memaksa `st.online = true` saat membaca histori data terakhir dari database, meskipun perangkat fisiknya sebenarnya sedang offline.
  - Diperbaiki: Status `online` kini 100% mengikuti status heartbeat server (`devices_online == 0` ➔ status offline).
  - Tampilan indikator pill di header kini tegas menampilkan: `Ruang Utama offline (nihil)` dengan warna status abu-abu/kuning (waiting) saat tidak ada alat yang terkoneksi.
  - Ring kenyamanan hero menampilkan: `Perangkat Offline (Nihil)` dengan keterangan bahwa server siap menunggu hardware ESP32 fisik.
  - Versi berkas dinaikkan ke `v=2.6` dengan header anti-cache untuk pembaruan instan di browser.

---

## 12. Pembersihan 3 Perangkat Simulator Palsu & Kembali ke Kondisi Nihil (24 November 2026)
- **Gejala**: Dashboard menampilkan 3 perangkat (`smartroom-01`, `smartroom-02`, `smartroom-03`) dalam status terhubung, padahal belum ada hardware ESP32 fisik. Menghapus perangkat lewat UI tidak permanen karena perangkat langsung muncul lagi.
- **Akar Masalah**:
  - Proses simulator dari pengujian sebelumnya (`./run.sh simulate-all` dengan override `HTTP_PORT=8090 DB_PORT=5434`) masih berjalan dan terus mem-publish data ke Zenoh.
  - Backend memiliki `ALLOW_AUTO_REGISTER=true`, sehingga setiap payload simulator yang masuk langsung mendaftarkan ulang perangkat yang baru dihapus.
- **Perbaikan**:
  - Semua simulator dihentikan (`./run.sh stop-sim`); PID file lama dibersihkan.
  - Service dijalankan ulang pada port standar: website/API `8080`, PostgreSQL `5433`, Zenoh `7447`.
  - Ketiga perangkat palsu dihapus permanen beserta data `readings`, `events`, dan `device_settings` (`DELETE /api/devices/<id>?purge=true`).
- **Hasil Verifikasi**:
  - `GET /api/devices` → `[]`, `GET /api/status` → `devices_online: 0`.
  - Tabel `devices`, `readings`, dan `events` kosong (0 baris).
  - `./run.sh status`: Zenoh, backend, dan PostgreSQL jalan; simulator mati.
  - Sistem kembali **murni nihil** dan siap menerima hardware ESP32 asli.

## 13. Pembaruan Endpoint Zenoh & Isolasi IP Tailscale (24 November 2026)
- **Latar Belakang**:
  - IP `100.x.x.x` (Tailscale CGNAT) sebelumnya berpotensi terdeteksi sebagai IP LAN lokal pertama oleh skrip launcher dan backend jika antarmuka Tailscale aktif.
  - Alamat IP Wi-Fi LAN asli Raspberry Pi untuk komunikasi ESP32 lokal telah ditetapkan ke `10.219.1.244`.
- **Perubahan yang Diterapkan**:
  1. **Firmware ESP32 (`firmware/src/config.h`)**:
     - `ZENOH_LOCATOR` diperbarui ke `tcp/10.219.1.244:7447` untuk koneksi lokal LAN.
  2. **Backend API (`backend/main.py`)**:
     - Fungsi `get_network_ips()` diperbarui dengan filtering khusus: memfilter IP loopback (`127.*`) dan IP Tailscale (`100.*`) dari penetapan `local_ip`.
     - Ditambahkan fallback `LOCAL_IP` dari environment (`10.219.1.244`).
  3. **Launcher Shell (`run.sh`)**:
     - Fungsi `my_ip()` diperbarui agar memfilter prefix `100.` dan `127.`, serta memprioritaskan IP LAN riil atau variabel `LOCAL_IP`.
     - Ditambahkan `LOCAL_IP=${LOCAL_IP:-10.219.1.244}` pada `config.env`.
  4. **Frontend & Dokumentasi**:
     - `frontend/index.html`: Default locator input & label Wi-Fi LAN diperbarui ke `tcp/10.219.1.244:7447`.
     - `SETUP_README.md` & `database/README.md`: Alamat URL web LAN dan Zenoh locator diperbarui ke `10.219.1.244`.

## 14. Monitor Database Realtime (CLI + Web) & Panel Topik ESP32 (26 November 2026)
- **Latar Belakang**:
  - Data sensor sudah tersimpan di PostgreSQL, tetapi belum ada tampilan terpusat yang memperlihatkan tabel, topik Zenoh, dan pemetaan payload secara langsung.
  - Saat menyesuaikan firmware ESP32, developer harus membuka beberapa file dan query manual untuk memastikan `DEVICE_ID`, `AUTH_TOKEN`, `ZENOH_LOCATOR`, serta field payload sudah cocok.
- **Skrip Terminal `rundatabase.sh`**:
  - Menampilkan ringkasan seluruh tabel publik (jumlah baris, ukuran, jumlah kolom) secara akurat.
  - Menampilkan `devices` (status, `last_seen`, RSSI, auth token, topik data/cmd), readings terbaru semua perangkat, events terbaru, dan `device_settings`.
  - Mode live berulang dengan opsi `-i/--interval`, `-n/--rows`, `--once`, `--no-clear`, `--no-color`, dan `--help`.
  - Koneksi otomatis mengikuti `config.env` (port `5433`, socket `/tmp`, atau host TCP).
  - Terintegrasi ke launcher: `./run.sh database`, `./run.sh dbwatch`, atau `./run.sh rundatabase`.
  - Footer skrip menampilkan pemetaan payload ESP32 → kolom database dan contoh payload perintah.
- **API Baru `GET /api/db/overview`**:
  - Mengembalikan info database (nama, versi, ukuran, zona waktu), daftar tabel + struktur kolom, jumlah baris, perangkat + token/topik, readings/events terbaru lintas perangkat, dan `device_settings`.
  - Menyertakan konfigurasi topik (`TOPIC_PREFIX`, pola subscribe, template data/cmd, topik legacy, locator LAN/Tailscale) dan status koneksi Zenoh.
  - Menyertakan `PAYLOAD_FIELDS` (field ESP → kolom DB), contoh payload data, dan contoh payload perintah.
- **Tab Database di Website**:
  - Kartu statistik: database, ukuran, total baris, readings, perangkat online/total, events.
  - Tabel live: daftar tabel + ukuran, readings terbaru semua alat, devices + topik + token, events, dan `device_settings` (JSONB).
  - Panel topik Zenoh + endpoint, kontrak payload ESP32, contoh JSON data/perintah, dan snippet `config.h` per perangkat dengan tombol salin.
  - Auto-refresh 2/3/5/10 detik atau manual; ikut diperbarui lewat event WebSocket.
  - Struktur kolom tiap tabel dapat dibuka pada accordion "Struktur Kolom Tabel".
- **Verifikasi**:
  - `bash -n run.sh rundatabase.sh` dan `.venv/bin/python -m compileall backend simulator.py` lolos.
  - `node --check frontend/app.js` lolos; render UI diuji dengan DOM headless (statistik, tabel, topik, payload, snippet terisi).
  - `./rundatabase.sh --once` menampilkan tabel `devices`, `readings`, `events`, `device_settings`, `settings` beserta topik per alat.
  - `curl -s http://127.0.0.1:8080/api/db/overview` mengembalikan `topics.zenoh_connected=true` dan data tabel terbaru.

---

## 15. Database Lengkap: Mode Sheet ala Google Sheets / Excel (27 November 2026)
- **Latar Belakang**:
  - Tab **Database** sebelumnya hanya menampilkan 15 baris ringkasan terbaru pada `#dbReadings` dan `#dbEvents`. Pengguna membutuhkan tombol khusus untuk membuka seluruh isi dan riwayat database secara lengkap dalam tampilan interaktif seperti Google Sheets / Microsoft Excel.
- **Backend API (`backend/main.py`)**:
  - Ditambahkan `SHEET_TABLES`, helper bersama `_fetch_sheet_data()`, dan endpoint `GET /api/db/sheet` dengan dukungan:
    - Pemilihan tabel lengkap (`readings`, `events`, `devices`, `device_settings`) beserta `table_counts` masing-masing tabel.
    - Filter `device_id` (atau `all`), rentang tanggal `start_date`–`end_date` (`readings` & `events`), pencarian teks bebas `q` lintas kolom, pengurutan kolom `sort_by`/`sort_dir`, serta paginasi `limit` (1–2000) & `offset`.
  - Ditambahkan endpoint `GET /api/db/sheet.csv` untuk mengekspor seluruh hasil filter & urutan tabel aktif (`events`, `devices`, `device_settings`, maupun `readings`) dalam format CSV ber-BOM UTF-8; untuk tabel `readings` di UI tetap terhubung ke laporan 22 kolom `/api/export.csv`.
- **Frontend (`frontend/index.html`, `frontend/style.css`, `frontend/app.js`)**:
  - Ditambahkan tombol **📊 Tampilkan Data Lengkap** di toolbar Database, tombol **📊 Lihat Semua Riwayat (Mode Sheet)** di kartu Pembacaan Terbaru, serta klik langsung baris tabel di Daftar Tabel untuk masuk ke `#dbSheetView`.
  - Antarmuka Mode Sheet bergaya Google Sheets / Excel:
    - Header huruf kolom (`A`, `B`, `C`, ...) dan kolom nomor baris global yang tetap (*sticky*) saat digulir.
    - Formula bar (`fx`) menampilkan referensi sel aktif (misal `F12`) beserta isi lengkapnya, dengan tombol **Salin Sel**, klik ganda sel, dan pintasan `Ctrl+C` + navigasi panah keyboard (`↑ ↓ ← →`).
    - Tab sheet di bagian bawah (`readings`, `events`, `devices`, `device_settings`) lengkap dengan jumlah baris real-time.
    - Toolbar filter perangkat, rentang tanggal, pencarian instan (debounced), pilihan baris/halaman (`100`–`2.000`), reset filter, navigasi halaman (`⏮ ◀ ▶ ⏭`), dan tombol **⬇ Ekspor CSV**.
  - Versi aset frontend diperbarui ke `v=3.2` pada `index.html`.
- **Repositori GitHub & Tunnel**:
  - Proyek diinisialisasi ke Git dengan `.gitignore` (mengecualikan `.venv/`, `logs/`, `run/`, `__pycache__/`, `database/data/`, dan file backup dump) serta disinkronkan ke `https://github.com/naufalasy7/smartroom-pi` (`branch: main`).

---

## 16. Persiapan Vercel, CORS Backend, & Cloudflare Tunnel CLI (27 November 2026)
- **Konfigurasi Vercel (`vercel.json`)**:
  - Ditambahkan `vercel.json` di root dengan `"framework": null` dan `"outputDirectory": "frontend"` agar repositori `naufalasy7/smartroom-pi` siap langsung di-deploy sebagai static frontend di Vercel.
- **Backend CORS (`backend/main.py`)**:
  - Ditambahkan `CORSMiddleware` (`allow_origins=["*"]`, `allow_methods=["*"]`, `allow_headers=["*"]`) pada FastAPI agar frontend yang di-host di Vercel dapat mengakses endpoint REST API & ekspor CSV di Raspberry Pi.
- **Frontend Configurable Backend URL (`frontend/index.html`, `frontend/app.js`)**:
  - Ditambahkan dukungan URL backend dinamis (`apiUrl()` & `wsUrl()`) lewat parameter `?api=https://...`, `localStorage` (`smartroom_api_base`), dan modal **🌐 Server Backend** di header (`#serverBtn` / `#serverModal`) lengkap dengan uji koneksi `/api/status` dan reset ke origin lokal.
  - Versi aset diperbarui ke `v=3.3`.
- **Cloudflare Tunnel di `run.sh`**:
  - Ditambahkan subperintah `./run.sh tunnel [start|stop|restart|status|url|logs]` (serta alias `tunnel-start`, `tunnel-stop`, `tunnel-status`, `tunnel-url`) menggunakan `setsid nohup cloudflared tunnel --url http://127.0.0.1:$HTTP_PORT` dengan PID terisolasi di `run/tunnel.pid` dan URL tercatat di `logs/tunnel_url.txt` agar tidak mengganggu tunnel layanan lain.
- **Dokumentasi**:
  - Menambahkan bagian **Deploy Frontend ke Vercel & Cloudflare Tunnel** di `README.md`.

---

## 17. Fitur Edit Baris & Sel Tabel Database di Mode Sheet (27 November 2026)
- **Backend (`backend/main.py`)**:
  - Menambahkan metadata `pk_fields` dan `editable` per kolom pada `SHEET_TABLES` & response `/api/db/sheet`.
  - Menambahkan endpoint `PATCH /api/db/sheet/row` (`SheetRowPatch`) untuk mengubah nilai sel atau multi-kolom per baris secara aman (parameterized query + validasi tipe angka, boolean, mode `auto`/`manual`, timestamp ISO/WIB, JSONB pada `device_settings`, serta sinkronisasi `pairing_hash` & broadcast WebSocket saat `devices` diubah).
- **Frontend (`frontend/index.html`, `frontend/style.css`, `frontend/app.js`)**:
  - Formula bar (`fx`) kini mendukung edit langsung untuk sel yang bersifat editable (`Enter` atau tombol **💾 Simpan Sel**).
  - Menambahkan tombol **✏️** pada kolom nomor baris, tombol **✏️ Edit Baris** di formula bar, serta klik ganda sel untuk membuka modal **Edit Baris Database** (`#sheetEditModal`) lengkap dengan dropdown pilihan (`mode`, `relay1`, `relay2`, `sound`, `dht_ok`, `enabled`) dan editor JSON untuk `device_settings`.

---

## 18. Perbaikan Error "Unexpected token 'T'" Saat Daftar Perangkat dari Vercel (16 Desember 2026)
- **Gejala**: Form **Daftarkan Perangkat Baru** gagal dengan toast `Gagal mendaftarkan: Unexpected token 'T' ...`.
- **Akar masalah**: Dashboard dibuka dari hosting statis Vercel tanpa URL backend (`st.apiBase` kosong), sehingga `POST /api/devices` dikirim ke domain Vercel. Vercel membalas teks biasa `The page could not be found` (HTTP 404), lalu `resp.json()` gagal di-parse dan memunculkan `Unexpected token 'T'`.
- **Frontend (`frontend/app.js`)**:
  - Menambahkan helper `readJsonResponse()` yang membaca body sebagai teks, mem-parse JSON dengan aman, dan menampilkan pesan jelas (`Respons server bukan JSON (HTTP 404) ...`) beserta petunjuk mengatur URL backend.
  - Form pairing kini mendeteksi `isExternalStaticHost() && !st.apiBase`, menampilkan toast, dan langsung membuka modal **🌐 Server Backend** sebelum mengirim request.
  - Tombol hapus perangkat juga memakai helper yang sama agar pesan error konsisten.
  - Versi aset `app.js` di `index.html` dinaikkan ke `v=3.4` agar browser tidak memakai cache lama.
- **Dokumentasi (`README.md`)**: Menambahkan troubleshooting `Unexpected token 'T'` pada bagian Deploy Frontend ke Vercel & Cloudflare Tunnel.
- **Verifikasi**: `curl -X POST https://smartroom-pi.vercel.app/api/devices` mereproduksi body `The page could not be found`; `curl -X POST http://127.0.0.1:8080/api/devices` dan lewat tunnel aktif tetap `201 Created`.

---

## 19. Fitur Edit Ruangan & Sinkronisasi Otomatis Vercel (16 Desember 2026)
- **Latar belakang**: Kartu perangkat hanya memiliki tombol Pantau Detail, Kontrol, Token, dan Hapus. Belum ada tombol untuk mengubah nama ruangan/lokasi/status. Dashboard Vercel juga masih memerlukan pengisian URL backend manual per browser.
- **Backend (`backend/main.py`)**:
  - `PATCH /api/devices/{device_id}` diperketat: validasi nama (maks. 80 karakter), lokasi (maks. 120), token minimal 8 karakter, dan pencatatan event `ruangan` berisi perubahan yang dilakukan.
  - Setiap perubahan tetap di-broadcast sebagai pesan WebSocket `device` sehingga semua dashboard (lokal, Vercel, HP) langsung sinkron.
  - Ditambahkan `GET /api/config` untuk auto-discovery URL publik backend. Nilai diambil dari `PUBLIC_API_BASE` di `config.env`, lalu fallback ke `logs/tunnel_url.txt` yang ditulis `run.sh tunnel start`.
- **Frontend (`frontend/index.html`, `frontend/style.css`, `frontend/app.js`)**:
  - Ditambahkan tombol **✏️ Edit** di header (perangkat terpilih), setiap kartu perangkat, dan tabel Perangkat.
  - Modal **Edit Ruangan / Perangkat** (`#roomModal`) berisi nama ruangan, lokasi, dan status aktif; menyimpan lewat `PATCH /api/devices/{id}` dengan indikator "Menyimpan…" dan toast hasil.
  - Ditambahkan `frontend/backend-config.js` sebagai fallback URL backend statis.
  - Frontend di Vercel kini memanggil `/api/config` saat start; jika environment `SMARTROOM_API_BASE` diisi, URL backend langsung dipakai tanpa perlu klik modal. Modal Server Backend menampilkan sumber URL (environment Vercel, file config, localStorage, manual, atau origin).
  - Daftar perangkat di-refresh periodik (15 detik) dan saat tab kembali aktif sebagai fallback jika WebSocket terputus.
  - Versi aset dinaikkan ke `style.css?v=3.4` dan `app.js?v=3.5`.
- **Vercel (`api/config.js`, `vercel.json`)**:
  - Ditambahkan serverless function `api/config.js` yang membaca `SMARTROOM_API_BASE` (atau `SMARTROOM_BACKEND_URL`) dan mengembalikan JSON `{backend, configured, source}` dengan `Cache-Control: no-store`.
- **CLI (`run.sh`, `config.env`)**:
  - `./run.sh tunnel env` mencetak `SMARTROOM_API_BASE=https://...` siap ditempel di environment Vercel.
  - `PUBLIC_API_BASE` ditambahkan ke `config.env` (opsional, untuk URL publik tetap).
- **Verifikasi**:
  - `bash -n run.sh`, `python -m compileall backend`, `node --check frontend/app.js`, dan `node --check api/config.js` lolos.
  - Uji manual: edit ruangan dari kartu perangkat → nama di selector header, `deviceMeta`, tabel Perangkat, dan tabel `devices` ikut berubah; dashboard lain menerima pesan `device` dan ikut memperbarui tanpa reload.

---

## 20. Perbaikan Sensor Suara MAX4466, Kolom ADC/dB Database, & OLED I2C (17 Desember 2026)
- **Latar belakang**: Sensor suara memakai MAX4466, tetapi label Database masih menyebut CZN-15E. Kolom `sound_value` dan `sound_db` di Mode Sheet kosong (`–`) karena firmware lama hanya mengirim flag `snd` 0/1 tanpa nilai ADC mentah, sementara OLED ESP menampilkan angka.
- **Backend (`backend/main.py`, `config.env`, `database/schema.sql`)**:
  - Label pemetaan payload dan Mode Sheet memakai **MAX4466**; `sound_db` ditambahkan ke referensi `database/schema.sql`.
  - Parser payload menerima alias nilai ADC (`snd_val`, `sound_value`, `max4466`, `snd_adc`, `sound_adc`, `adc_sound`, `mic`) dan `snd_db`/`sound_db`/`db`; jika `snd_db` tidak dikirim, backend menghitung `20·log10(sound_value) + SOUND_DB_OFFSET` dan menyimpannya ke `readings.sound_db`.
  - `SOUND_DB_OFFSET=0` ditambahkan di `config.env` untuk kalibrasi relatif.
- **Firmware (`firmware/src/main.cpp`, `firmware/src/config.h`)**:
  - Menambahkan perhitungan `sndDb` dari ADC peak-to-peak MAX4466 (rumus sama dengan backend) dan mengirim `snd_val` + `snd_db` di payload Zenoh.
  - OLED I2C kini menampilkan angka ADC + level dB MAX4466 beserta status (`ADA`/`OK`); Serial Monitor menampilkan ADC + dB.
  - `SOUND_DB_OFFSET` dapat diatur di `config.h`.
- **Frontend (`frontend/app.js`, `frontend/index.html`)**:
  - Komentar/rumus fallback dB diperbarui ke MAX4466, snippet payload menyertakan `snd_db`, dan versi aset dinaikkan ke `app.js?v=4.0`.
- **Catatan data lama**: baris lama yang hanya memiliki flag `snd` tanpa `sound_value` tidak dapat direkonstruksi nilai ADC/dB-nya; data baru dari firmware yang sudah di-flash akan otomatis terisi angka ADC dan dB di tabel `readings`.

---

## 21. Penyesuaian Nama Sensor (BME280, MAX4466, MQ-135) & Label Parameter (17 Desember 2026)
- **Latar belakang**: Perangkat keras sensor diganti menjadi **BME280** (suhu/kelembapan), **MAX4466** (suara), dan **MQ-135** (gas). Label parameter "Cahaya LDR (ADC)" dan "Sensor Suara (ADC)" disederhanakan menjadi **Cahaya** dan **Suara**.
- **Firmware (`firmware/src/main.cpp`, `firmware/platformio.ini`)**:
  - Driver DHT diganti library **Adafruit BME280** via I2C bersama OLED (SDA 21 / SCL 22, alamat `0x76`/`0x77`); status validitas memakai `bmeValid`/`bmeFail`.
  - Pin/konstanta gas menjadi `MQ135_PIN` dan `MQ135_WARMUP_MS`; OLED & Serial Monitor menampilkan **BME280**, **MQ-135**, dan **Cahaya**.
- **Backend (`backend/main.py`)**:
  - Pemetaan payload: suhu/kelembapan memakai **BME280**, gas **ADC MQ-135**, `ldr` → **Cahaya**, `snd_val` → **Suara**.
  - Label Mode Sheet, header CSV, dan event aktuator diperbarui ke **Status BME280**, **Gas MQ-135**, **Cahaya**, **Suara**, **Relay 1**, dan **Relay 2**. Nama kolom database (`dht_ok`, `light`, `sound_value`, `sound_db`) tetap untuk kompatibilitas data lama.
- **Frontend (`frontend/index.html`, `frontend/app.js`)**:
  - Tile/grafik/kartu perangkat memakai **Gas (MQ-135)**, **Cahaya**, dan **Suara**; header tabel **LDR** → **Cahaya**; versi aset `app.js?v=4.3`.
- **Tooling (`rundatabase.sh`, `README.md`)**: Kolom monitor database `ldr` → `cahaya`; dokumentasi skema disesuaikan.

---

## 22. Deployment Raspberry Pi 4 4GB (Local + Cloudflare Tunnel + Tailscale) — 18 Desember 2026
- **Lokasi project aktif**: `~/Documents/tubes-smester5-main/tubes-smester5-main` (menggantikan deployment lama di `~/Documents/Database/tubes_semester5/smartroom-pi/smartroom-pi`).
- **Penyesuaian untuk Raspberry Pi 4 4GB (aarch64, Debian Bookworm, Python 3.11, PostgreSQL 15)**:
  - `config.env`: `PGDATA_DIR` diubah ke `${ROOT:-$PWD}/database/data`; `run.sh` mengekspor `ROOT` sebelum source `config.env` agar data selalu di folder project aktif (sebelumnya mengarah ke folder lama).
  - Salinan lama `.venv` (shebang mesin x86) dibuat ulang untuk aarch64 dengan `requirements.txt`; `database/data` PG14 dari mesin x86 (tidak kompatibel dengan PG15 board ini) diarsipkan, cluster PG15 baru dibuat, lalu data live dimigrasikan dari dump (`database/backup_live_20261218.sql`): 3 perangkat, 21.687 readings, 492 events, 1 device_settings.
  - **Ollama dinonaktifkan** (`OLLAMA_ENABLED=false`, timeout 120 dtk, interval 60 dtk): benchmark `qwen2.5:1.5b` di Pi 4 4GB >120 detik dengan ~1.2GB RAM dan memicu swap. Endpoint `/api/analysis` & `/api/config` tetap melaporkan `ollama_analysis=false` dengan pesan ramah.
  - `run.sh tunnel start` kini otomatis memperbarui `frontend/backend-config.js` dengan URL tunnel terbaru; `./run.sh autostart` memasang juga `smartroom-tunnel.service` agar tunnels Cloudflare hidup saat boot.
- **Deploy & verifikasi**:
  - **Local**: systemd `smartroom.service` aktif; PostgreSQL 5433 + Zenoh 7447 + backend/website 8080. Uji simulator → Zenoh → PostgreSQL → kontrol manual (`m1`, `r1`) → balik `auto` berhasil; `logs/backend.log` 0 error.
  - **Cloudflare Tunnel**: systemd `smartroom-tunnel.service` aktif; URL dicatat di `logs/tunnel_url.txt` dan `/api/config`; diverifikasi HTTP 200 untuk `/`, `/api/status`, `/api/devices`, `/api/config` via DoH 1.1.1.1 (resolver DNS Tailscale lokal di Pi tidak me-resolve `trycloudflare.com`, pengguna eksternal normal).
  - **Tailscale**: akses langsung `http://100.94.76.81:8080` dan Zenoh `tcp/100.94.76.81:7447` terverifikasi HTTP 200. `tailscale serve --bg 8080` belum aktif karena fitur Serve tailnet belum di-enable (link aktivasi: `https://login.tailscale.com/f/serve?node=nUviduEy9i11CNTRL`).
  - Autostart diuji dengan `systemctl start smartroom smartroom-tunnel` setelah `./run.sh stop` + `./run.sh tunnel stop`.

---

## 23. Verifikasi & Penyesuaian Ollama Local LLM (18 Desember 2026)
- **Status service**: `ollama` aktif (v0.40.19, port `11434`); model tersedia `qwen2.5:0.5b` (dipakai) dan `qwen2.5:1.5b`.
- **Benchmark**: di Pi 4 4GB dengan beban CPU lain, `qwen2.5:0.5b` menghasilkan ~0.8–1.2 token/detik; prompt eval ~14–15 dtk, total analisis ~59–90 dtk. `qwen2.5:1.5b` tidak layak (butuh >934 MiB + waktu jauh lebih lama).
- **Perubahan `config.env`**: `OLLAMA_TIMEOUT=300`, `OLLAMA_MAX_TOKENS=80`, `OLLAMA_INTERVAL=180`, tetap `OLLAMA_MODEL=qwen2.5:0.5b`.
- **Perubahan `backend/main.py`**: ringkasan, penilaian, prioritas, dan pesan keselamatan dihitung deterministik lewat `_rule_analysis`; Ollama hanya menyusun 1–2 saran singkat (prompt ringkas, `keep_alive=5m`, `num_ctx=2048`, `stop=["\n\n"]`) dan hasilnya difilter ketat (harus diawali kata kerja aksi, tanpa angka/judul/markdown); jika tidak lolos, dipakai saran fallback rule-based. Error parsing tidak lagi membuat analisis gagal total.
- **Verifikasi end-to-end**: `GET /api/analysis?device_id=smartdevice01` → `available=true`, selesai ~59 dtk dengan saran valid `"Nyalakan lampu agar pencahayaan ruangan cukup."`; `GET /api/config` melaporkan `ollama_analysis=true`, `ollama_model=qwen2.5:0.5b`. `bash -n run.sh` dan `compileall backend simulator.py` OK; simulator dimatikan.

---

## 23. Mengaktifkan Analisis Ollama (Local LLM) di Raspberry Pi 4 4GB — 18 Desember 2026
- **Aktivasi (`config.env`)**: `OLLAMA_ENABLED=true`, `OLLAMA_URL=http://127.0.0.1:11434`, model **`qwen2.5:0.5b`** (diunduh via `ollama pull`, ~397 MB; service `ollama.service` aktif). `OLLAMA_INTERVAL=180`, `OLLAMA_TIMEOUT=300`, `OLLAMA_MAX_TOKENS=80`.
- **Alasan model 0.5b**: hasil benchmark `qwen2.5:1.5b` di Pi 4 4GB ini >6 menit per analisis (timeout, ~1.2 GB RAM, swap) sehingga tidak layak. `qwen2.5:0.5b` ~0.6 GB RAM dan ~1 token/detik (CPU juga dipakai desktop/agen lain); satu siklus analisis ~55-90 detik.
- **Backend (`backend/main.py`)**:
  - Analisis hybrid: `summary`, `assessment`, `priority`, `safety` dihitung deterministik dari ambang batas sensor (`_rule_analysis`) agar tidak halusinasi; Ollama dipakai untuk menyusun 1-2 saran singkat bahasa Indonesia.
  - Validasi output saran (`_parse_recommendations`): menolak markdown/judul/daftar data/kalimat ngawur; jika tidak valid dipakai saran fallback deterministik (mis. "Nyalakan lampu agar pencahayaan ruangan cukup.").
  - `_OLLAMA_LOCK` men-serialisasi panggilan Ollama antar perangkat; cooldown `OLLAMA_INTERVAL` dihitung setelah analisis selesai (di `finally`) agar CPU tidak dipakai terus-menerus. Request memakai `num_ctx=2048`, `keep_alive=5m`, `stop=["\n\n"]`.
- **Verifikasi**: `./run.sh restart`, `/api/config` melaporkan `ollama_analysis=true`, `ollama_model=qwen2.5:0.5b`; `/api/analysis?device_id=smartdevice01` mengembalikan `available=true` (~55 dtk) dengan ringkasan/penilaian/saran valid; `logs/backend.log` tanpa error baru.
