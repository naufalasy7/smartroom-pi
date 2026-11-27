# PANDUAN CEPAT SETUP SMART ROOM (PLUG & PLAY)
**Sistem Monitoring & Kontrol 2-Arah Berbasis ESP32 + Eclipse Zenoh + Raspberry Pi**

Panduan ini dibuat agar Anda bisa **langsung pakai tanpa ribet**. Cukup samakan Wi-Fi, masukkan `DEVICE_ID` di program ESP32, dan alat akan seketika terhubung (*publish & subscribe*) secara otomatis.

---

## 🚀 3 Langkah Langsung Jadi

### Langkah 1: Pastikan Server Raspberry Pi Berjalan

Masuk ke folder project di Raspberry Pi lalu jalankan:
```bash
cd ~/Documents/Database/tubes_semester5/smartroom-pi/smartroom-pi
./run.sh start
```
*(Atau `./run.sh restart` jika ingin menyalakan ulang dengan bersih).*

Server akan menampilkan alamat aktif:
- **Web Lokal (Wi-Fi LAN)**: `http://10.219.1.244:8080`
- **Web Jarak Jauh (Tailscale)**: `http://100.94.76.81:8080`
- **Zenoh Broker/Router Port**: `7447`

---

### Langkah 2: Atur ID & Wi-Fi di ESP32 (`config.h`)

Buka file **`firmware/src/config.h`** pada project PlatformIO / Arduino Anda. Cukup sesuaikan baris ini (atau langsung salin dari Web Dashboard menu **Perangkat** -> **+ Tambah Perangkat**):

```cpp
// 1. Masukkan ID alat & Token Autentikasi (Dibuat otomatis seperti Blynk Auth Token)
#define DEVICE_ID     "smartroom-01"
#define AUTH_TOKEN    "sr_tok_xxxxxxxxxxxx"

// 2. Masukkan Wi-Fi yang sama dengan Raspberry Pi
#define WIFI_SSID     "Nama_WiFi_Anda"
#define WIFI_PASS     "Password_WiFi_Anda"

// 3. Masukkan IP Zenoh Raspberry Pi:
// Jika satu Wi-Fi lokal LAN:
#define ZENOH_LOCATOR "tcp/10.219.1.244:7447"

// Jika via Tailscale VPN:
// #define ZENOH_LOCATOR "tcp/100.94.76.81:7447"
```

> **Catatan Penting**: Sistem menggunakan model **Auth Token otomatis (ala Blynk)**. Buka menu **Perangkat** di web, klik **+ Tambah Perangkat**, dan kode C++ di atas akan terbuat secara instan dan siap disalin!

---

### Langkah 3: Upload Firmware ke ESP32

Upload program ke board ESP32 Anda (`pio run -t upload` atau via Arduino IDE / VSCode).

Buka **Serial Monitor (115200 baud)**:
```text
WiFi.............. OK  IP 10.219.1.xxx
[zenoh] device smartroom-01 -> tcp/10.219.1.244:7447 ... OK
```

🎉 **Selesai!**
Buka browser Anda di `http://10.219.1.244:8080` atau `http://100.94.76.81:8080`.
Perangkat Anda langsung berstatus **ONLINE (Hijau)**, grafik sensor mulai terisi, dan tombol kontrol manual (kipas & relay) langsung bisa digerakkan.

---

## 📡 Skema Topik Zenoh (Otomatis Sesuai ID)

Setiap perangkat otomatis memiliki topik masing-masing berdasarkan `DEVICE_ID`:

| Arah Komunikasi | Topik Zenoh | Deskripsi |
|:---|:---|:---|
| **ESP32 ➔ Server (Pub)** | `smartroom/<DEVICE_ID>/data` | ESP32 mem-publish suhu, kelembapan, gas, cahaya, suara, status motor & relay |
| **Server ➔ ESP32 (Sub)** | `smartroom/<DEVICE_ID>/cmd` | ESP32 mendengarkan perintah mode manual/auto, PWM motor 1-2, dan Relay 1-2 |

### Contoh Format JSON Telemetri (ESP32 ➔ Zenoh):
```json
{
  "device_id": "smartroom-01",
  "t": 28.5,
  "h": 65.0,
  "gas": 750,
  "ldr": 1820,
  "snd": 0,
  "m1": 0,
  "m2": 0,
  "r1": 0,
  "r2": 0,
  "mode": "auto"
}
```

### Contoh Format JSON Perintah (Web ➔ ESP32):
```json
{
  "device_id": "smartroom-01",
  "mode": "manual",
  "m1": 200,
  "m2": 150,
  "r1": 1,
  "r2": 0
}
```

---

## 🛠️ Alat Bantu Zenoh Bridge & Monitor CLI

Kami juga menyediakan script jembatan / monitor lalu lintas Zenoh langsung dari terminal di Raspberry Pi:

### 1. Memantau Lalu Lintas Data & Perintah Secara Real-time:
```bash
./run.sh zenoh-bridge
# atau:
.venv/bin/python zenoh_bridge.py --monitor
```
Setiap ada data telemetri dari ESP32 atau perintah dari web, terminal akan menampilkannya detik itu juga.

### 2. Menguji Kontrol ESP32 Langsung dari Terminal:
```bash
# Ubah ke mode manual dan hidupkan kipas & relay:
.venv/bin/python zenoh_bridge.py --cmd --device smartroom-01 --mode manual --m1 255 --r1 1

# Kembalikan ke mode otomatis:
.venv/bin/python zenoh_bridge.py --cmd --device smartroom-01 --mode auto
```

### 3. Memantau Database, Topik & Payload per Alat:
```bash
./run.sh database              # refresh tiap 2 detik (Ctrl+C berhenti)
./rundatabase.sh --once -n 20  # snapshot 20 baris terbaru lalu keluar
```
Tampilan mencakup ringkasan semua tabel PostgreSQL, auth token + topik tiap alat,
readings/events terbaru, `device_settings`, serta pemetaan payload ESP32.
Di web, buka tab **Database** untuk melihat data yang sama plus snippet `config.h`
siap salin per perangkat.

---

## 📋 Perintah Cepat `run.sh`

| Perintah | Fungsi |
|:---|:---|
| `./run.sh start` | Menyalakan database PostgreSQL, Zenoh router, dan Web Dashboard |
| `./run.sh stop` | Menghentikan semua service secara bersih (bebas port leak) |
| `./run.sh restart` | Restart bersih seluruh sistem |
| `./run.sh status` | Cek status router Zenoh, Web, Database, dan jumlah alat online |
| `./run.sh database` | Monitor tabel, topik, payload, dan konfigurasi ESP realtime di terminal |
| `./run.sh logs` | Melihat log aktivitas server secara langsung |
| `./run.sh simulate` | Menjalankan simulator ESP32 tiruan untuk pengujian tanpa alat |
| `./run.sh stop-sim` | Menghentikan simulator tiruan |
