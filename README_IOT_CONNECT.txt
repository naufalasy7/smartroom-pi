SMART ROOM COMFORT MAPPING - PANDUAN HUBUNGKAN IOT
===================================================

Dokumen ini menjelaskan cara menghubungkan ESP32 ke dashboard, Zenoh router,
dan PostgreSQL melalui backend.

1. ALUR SISTEM
--------------

    ESP32 -> Zenoh router:7447 -> backend FastAPI:8080 -> PostgreSQL:5433
       ^                               |
       +--------- topic cmd ------------+

ESP32 tidak terhubung langsung ke PostgreSQL. ESP32 hanya mengirim JSON ke
Zenoh. Backend memvalidasi token, menyimpan data sensor ke PostgreSQL, lalu
menyediakan data ke website melalui REST API dan WebSocket.

2. SIAPKAN SERVER LOCAL
-----------------------

Pasang dependensi sistem satu kali:

    sudo apt update
    sudo apt install -y zenoh postgresql python3-venv curl iproute2

Jalankan dari root project sebagai user biasa, bukan sudo:

    ./run.sh start
    ./run.sh status

Service yang harus hidup:

    PostgreSQL : 127.0.0.1:5433
    Zenoh      : 0.0.0.0:7447
    Backend    : 0.0.0.0:8080

PostgreSQL memakai data terisolasi di database/data/. Konfigurasi database
berada di config.env:

    DB_HOST=127.0.0.1
    DB_PORT=5433
    DB_NAME=smartroom
    DB_USER=smartroom
    DB_PASSWORD=<ganti_password>

Ganti DB_PASSWORD sebelum deployment nyata. Pastikan juga PAIRING_KEY dan
DEVICE_KEY tidak memakai nilai contoh.

Verifikasi database dan tabel:

    ./rundatabase.sh --once -n 20
    ./run.sh db

Endpoint pemeriksaan:

    curl -s http://127.0.0.1:8080/api/devices
    curl -s 'http://127.0.0.1:8080/api/status?device_id=smartroom-01'
    curl -s 'http://127.0.0.1:8080/api/latest?device_id=smartroom-01'

5. AKTIFKAN ANALISIS OTOMATIS OLLAMA
------------------------------------

Ollama berjalan lokal di server dan membaca snapshot semua sensor terbaru dari
backend. ESP32 tidak perlu mengirim field tambahan dan pengguna tidak perlu
menulis pertanyaan.

Pasang Ollama dan model ringan 1.5B:

    curl -fsSL https://ollama.com/install.sh | sh
    ollama pull qwen2.5:1.5b
    curl -s http://127.0.0.1:11434/api/tags

Jalankan Ollama jika belum aktif:

    ollama serve

Pastikan config.env berisi:

    OLLAMA_ENABLED=true
    OLLAMA_URL=http://127.0.0.1:11434
    OLLAMA_MODEL=qwen2.5:1.5b
    OLLAMA_INTERVAL=30
    OLLAMA_TIMEOUT=25
    OLLAMA_MAX_TOKENS=180

Restart backend setelah mengubah config.env:

    ./run.sh restart

Setiap perangkat akan dianalisis otomatis dari suhu, kelembapan, gas, cahaya,
suara, skor kenyamanan, mode, PWM kipas, relay, ambang cfg, uptime, dan RSSI.
Hasil tampil pada kartu "Analisis otomatis Ollama" di Dashboard, diperbarui
melalui WebSocket. Model hanya memberikan summary, assessment, rekomendasi,
prioritas, dan catatan aman; model tidak mengeksekusi kontrol aktuator.

API analisis per perangkat:

    curl -s 'http://127.0.0.1:8080/api/analysis?device_id=smartroom-01'

6. DAFTARKAN PERANGKAT DAN TOKEN
---------------------------------

Mode strict direkomendasikan untuk ESP32 asli. Daftarkan perangkat lebih dulu:

    ./run.sh pair smartroom-01 "Ruang Utama" "Lantai 1"

Simpan auth_token yang ditampilkan. Token hanya ditampilkan saat pairing.
Setiap ESP32 wajib memiliki token unik.

Jika hanya ingin uji cepat dengan simulator, gunakan auto-register:

    ALLOW_AUTO_REGISTER=true
    REQUIRE_DEVICE_KEY=false

Simulator dapat dijalankan dengan:

    ./run.sh simulate smartroom-01
    ./run.sh simulate-all

7. KONFIGURASI ESP32
---------------------

Edit firmware/src/config.h. Isi ID, token, Wi-Fi, dan alamat Zenoh router:

    #define DEVICE_ID     "smartroom-01"
    #define AUTH_TOKEN    "sr_tok_token_unik_perangkat"
    #define DEVICE_KEY    AUTH_TOKEN
    #define TOPIC_PREFIX  "smartroom"
    #define WIFI_SSID     "NAMA_WIFI"
    #define WIFI_PASS     "PASSWORD_WIFI"

Jika ESP32 dan server berada pada Wi-Fi/LAN yang sama:

    #define ZENOH_LOCATOR "tcp/192.168.0.103:7447"

Ganti 192.168.0.103 dengan IP LAN server yang sebenarnya. Cek dengan:

    hostname -I

Jika jaringan IoT memiliki akses ke tailnet melalui gateway atau perangkat
yang mendukung Tailscale, gunakan:

    #define ZENOH_LOCATOR "tcp/100.110.169.22:7447"

Catatan: ESP32 biasa tidak menjalankan Tailscale secara langsung. Untuk
percobaan normal, gunakan IP LAN. IP Tailscale hanya dapat dipakai jika ESP32
memiliki jalur routing ke jaringan Tailscale.

8. UPLOAD DAN CEK SERIAL
------------------------

Dari folder firmware dengan PlatformIO:

    pio run
    pio run -t upload
    pio device monitor -b 115200

Log yang diharapkan:

    WiFi.............. OK
    [zenoh] device smartroom-01 -> tcp/<ip-server>:7447 ... OK

Jika memakai provisioning melalui Serial Monitor 115200:

    id smartroom-01
    token sr_tok_token_unik_perangkat
    show

Perintah id/token menyimpan nilai ke NVS dan perangkat akan restart.

9. TOPIC YANG HARUS DIPAKAI
----------------------------

ESP32 publish telemetry:

    smartroom/smartroom-01/data

ESP32 subscribe perintah:

    smartroom/smartroom-01/cmd

Format lengkap payload dan field tersedia di README_TOPICS.txt. Minimal data
yang harus dikirim mencakup device_id, token atau key, t, h, gas, ldr, snd,
m1, m2, r1, r2, mode, cfg, up, dan rssi.

10. UJI DATA MASUK
-----------------

Pantau topic dan payload dari server:

    .venv/bin/python zenoh_bridge.py --monitor

Pastikan perangkat muncul:

    ./run.sh devices
    curl -s http://127.0.0.1:8080/api/devices

Pastikan reading tersimpan di PostgreSQL:

    ./rundatabase.sh --once -n 20
    curl -s 'http://127.0.0.1:8080/api/history?minutes=60&device_id=smartroom-01'

11. UJI PERINTAH DARI DASHBOARD
-------------------------------

Perintah dari website dikirim backend ke topic cmd. Uji melalui API:

    curl -X POST \
      'http://127.0.0.1:8080/api/cmd?device_id=smartroom-01' \
      -H 'Content-Type: application/json' \
      -d '{"mode":"manual","m1":200,"m2":120,"r1":1,"r2":0}'

Kembalikan mode otomatis:

    curl -X POST \
      'http://127.0.0.1:8080/api/cmd?device_id=smartroom-01' \
      -H 'Content-Type: application/json' \
      -d '{"mode":"auto"}'

ESP32 menerapkan perintah lokal lalu mengirim state terbaru kembali melalui
topic data. Perubahan dapat dilihat di dashboard dan tabel readings PostgreSQL.

12. URL DASHBOARD
----------------

    Lokal host : http://127.0.0.1:8080
    LAN        : http://<IP-LAN-SERVER>:8080
    Tailscale  : http://<IP-TAILSCALE-SERVER>:8080

Pada host dokumentasi ini, alamatnya adalah:

    LAN        : http://192.168.0.103:8080
    Tailscale  : http://100.110.169.22:8080

13. TROUBLESHOOTING
-------------------

- PostgreSQL mati: jalankan ./run.sh status dan baca logs/postgres.log.
- Zenoh mati: pastikan port 7447 tidak dipakai proses lain.
- ESP32 tidak connect: cek Wi-Fi, IP server, dan port 7447.
- Data ditolak: cek device_id dan token unik di firmware.
- Perintah tidak bereaksi: cek topic cmd, mode, dan monitor Zenoh.
- Data tidak masuk database: pastikan backend aktif dan lihat ./run.sh logs.
- AI offline: cek Ollama aktif, model sudah di-pull, dan endpoint port 11434.
- AI lambat: naikkan OLLAMA_INTERVAL atau turunkan OLLAMA_MAX_TOKENS.

Jangan membuka port PostgreSQL 5433 ke internet. Batasi port 7447 dan 8080
ke jaringan LAN/Tailscale menggunakan firewall.
