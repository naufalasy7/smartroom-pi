SMART ROOM COMFORT MAPPING - README TOPIC ZENOH
===============================================

Dokumen ini adalah kontrak komunikasi antara ESP32/simulator, Zenoh router,
backend FastAPI, dan dashboard.

1. KONFIGURASI DASAR
---------------------

Prefix default:

    smartroom

Port default Zenoh router:

    7447/TCP

Format topic per perangkat:

    smartroom/<device_id>/data
    smartroom/<device_id>/cmd

Contoh untuk perangkat smartroom-01:

    smartroom/smartroom-01/data
    smartroom/smartroom-01/cmd

Aturan device_id:

- 1 sampai 32 karakter.
- Hanya huruf kecil, angka, dan tanda hubung (-).
- Harus unik di dalam sistem.
- Contoh valid: smartroom-01, kamar-02, dapur.

2. ARAH KOMUNIKASI
-------------------

ESP32/simulator -> Zenoh -> backend:

    Publish ke smartroom/<device_id>/data

Backend/dashboard -> Zenoh -> ESP32/simulator:

    Publish ke smartroom/<device_id>/cmd

Backend subscribe ke seluruh perangkat menggunakan:

    smartroom/*/data

Backend juga subscribe topic legacy berikut jika ALLOW_LEGACY=true:

    smartroom/data

Untuk perangkat default, backend dapat mengirim kompatibilitas ke:

    smartroom/cmd

Topic legacy hanya dipakai firmware lama yang tidak membawa device_id. Untuk
firmware baru, selalu gunakan topic per perangkat.

3. PAYLOAD TELEMETRI DATA
--------------------------

Payload wajib berbentuk object JSON. Contoh:

    {
      "device_id": "smartroom-01",
      "token": "sr_tok_xxxxxxxxxxxxxxxx",
      "key": "sr_tok_xxxxxxxxxxxxxxxx",
      "t": 26.4,
      "h": 61.7,
      "gas": 509,
      "ldr": 459,
      "snd": 0,
      "snd_val": 850,
      "snd_db": 58.6,
      "m1": 0,
      "m2": 0,
      "r1": 0,
      "r2": 1,
      "mode": "auto",
      "cfg": {
        "temp": 30,
        "hum": 75,
        "gas": 1800,
        "ldr": 1500,
        "snd": 1800,
        "sp1": 180,
        "sp2": 180
      },
      "up": 652,
      "rssi": -63
    }

Pemetaan field:

    device_id  string    ID perangkat, wajib untuk topic per perangkat
    token      string    token autentikasi unik perangkat
    key        string    alias token untuk kompatibilitas
    t          number    suhu Celsius
    h          number    kelembapan persen
    gas        number    nilai sensor gas/MQ
    ldr        number    nilai sensor cahaya
    snd        0/1       flag suara terdeteksi; dapat berupa nilai ADC > 1
    snd_val    number    nilai ADC suara 0..4095
    snd_db     number    level dB relatif, 0..120
    m1         integer   PWM motor/kipas 1, 0..255
    m2         integer   PWM motor/kipas 2, 0..255
    r1         0/1       status relay 1
    r2         0/1       status relay 2
    mode       string    auto atau manual
    cfg        object    konfigurasi ambang dan kecepatan
    up         integer   uptime perangkat dalam detik
    rssi       integer   RSSI Wi-Fi dalam dBm

Field token/key harus sesuai dengan token perangkat di database jika
REQUIRE_DEVICE_KEY=true. Token setiap perangkat tidak boleh dipakai silang.

4. PAYLOAD PERINTAH CMD
------------------------

Topic:

    smartroom/<device_id>/cmd

Contoh mode manual:

    {
      "device_id": "smartroom-01",
      "mode": "manual",
      "m1": 200,
      "m2": 150,
      "r1": 1,
      "r2": 0
    }

Contoh kembali ke mode otomatis:

    {
      "device_id": "smartroom-01",
      "mode": "auto"
    }

Contoh mengubah konfigurasi ambang:

    {
      "device_id": "smartroom-01",
      "cfg": {
        "temp": 30,
        "hum": 75,
        "gas": 1800,
        "ldr": 1500,
        "snd": 1800,
        "sp1": 180,
        "sp2": 180
      }
    }

Field perintah:

    device_id  string    target perangkat
    mode       string    auto atau manual
    m1/m2      integer   PWM motor, 0..255
    r1/r2      0/1       relay mati/nyala; boolean juga diterima firmware
    cfg        object    ambang sensor dan speed preset

Setelah menerima perintah, firmware menerapkan kontrol dan mengirim state
terbaru kembali ke topic data.

5. CONTOH PUBLIKASI DARI TERMINAL
----------------------------------

Monitor data dan perintah:

    .venv/bin/python zenoh_bridge.py --monitor

Kirim kontrol manual:

    .venv/bin/python zenoh_bridge.py --cmd \
      --device smartroom-01 --mode manual --m1 255 --m2 150 --r1 1 --r2 0

Kembalikan ke otomatis:

    .venv/bin/python zenoh_bridge.py --cmd \
      --device smartroom-01 --mode auto

Simulator memakai topic yang sama:

    ./run.sh simulate smartroom-01
    ./run.sh simulate-all

6. CONTOH AKSES HTTP
---------------------

Dashboard lokal:

    http://127.0.0.1:8080

Dashboard LAN:

    http://<IP-LAN-HOST>:8080

Dashboard Tailscale:

    http://<IP-TAILSCALE-HOST>:8080

API status perangkat:

    curl -s 'http://127.0.0.1:8080/api/status?device_id=smartroom-01'

Kirim perintah melalui backend:

    curl -X POST \
      'http://127.0.0.1:8080/api/cmd?device_id=smartroom-01' \
      -H 'Content-Type: application/json' \
      -d '{"mode":"manual","m1":200,"r1":1}'

7. PAIRING PERANGKAT
--------------------

Auto-register untuk percobaan:

- Server: ALLOW_AUTO_REGISTER=true.
- Firmware mengirim device_id dan PAIRING_KEY pada token/key.
- Backend mendaftarkan perangkat saat payload data pertama diterima.

Pairing strict untuk produksi:

    ./run.sh pair smartroom-02 "Kamar" "Lantai 2"

Simpan auth_token dari output, lalu masukkan ke firmware:

    #define DEVICE_ID  "smartroom-02"
    #define AUTH_TOKEN "sr_tok_xxxxxxxxxxxxxxxx"

8. LOKATOR ZENOH UNTUK DEPLOYMENT SAAT INI
--------------------------------------------

Host saat dokumen dibuat memiliki alamat:

    LAN       192.168.0.103
    Tailscale 100.110.169.22

Contoh konfigurasi ESP32 di firmware/src/config.h:

    #define ZENOH_LOCATOR "tcp/192.168.0.103:7447"

atau:

    #define ZENOH_LOCATOR "tcp/100.110.169.22:7447"

Gunakan alamat LAN saat ESP32 dan host berada pada jaringan Wi-Fi yang sama.
Gunakan alamat Tailscale hanya jika jalur jaringan ESP32 mendukung Tailscale.

9. TROUBLESHOOTING TOPIC
-------------------------

- Tidak ada data: cek Zenoh router dan port 7447.
- Data ditolak: cek device_id dan token/key perangkat.
- Perintah tidak sampai: cek topic cmd dan pastikan device_id sama.
- Topic tidak terlihat: jalankan zenoh_bridge.py --monitor.
- Cek status router/backend/database: ./run.sh status
- Lihat log backend dan Zenoh: ./run.sh logs

Kontrak topic ini mengikuti implementasi backend/main.py, simulator.py, dan
firmware/src/main.cpp. Jika field payload berubah, perbarui ketiga komponen
tersebut bersama dokumen ini.
