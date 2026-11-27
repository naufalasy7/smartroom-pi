# 🗄️ PANDUAN PENGELOLAAN DATABASE SMARTROOM

Folder ini adalah **folder khusus database** untuk sistem Smart Room Comfort Mapping. Di sini tersimpan seluruh data cluster PostgreSQL, skema tabel, skrip manajemen, dan pencadangan (backup).

---

## 📂 Struktur Folder `database/`

```text
database/
├── data/              <-- Berkas fisik cluster PostgreSQL (jangan hapus berkas di sini)
├── schema.sql         <-- Skema DDL lengkap seluruh tabel & indeks
├── console.sh         <-- Buka terminal SQL interaktif untuk query & edit langsung
├── export.sh          <-- Skrip backup database ke file .sql
├── import.sh          <-- Skrip restore / import database dari file .sql
└── README.md          <-- Panduan ini
```

---

## 🚀 Cara Akses & Edit Database Manual

### 1. Masuk ke Terminal SQL Interaktif (CLI)
Cukup jalankan perintah ini dari terminal:
```bash
# Dari dalam folder database:
./console.sh

# Atau dari folder utama project:
./run.sh db
```
Anda akan langsung masuk ke prompt `smartroom=>`.

#### Perintah Navigasi psql:
- `\dt` : Melihat daftar seluruh tabel
- `\d readings` : Melihat struktur kolom tabel readings
- `\q` : Keluar dari terminal SQL

### 1b. Monitor Realtime di Terminal (`rundatabase.sh`)
Untuk melihat isi database terus-menerus tanpa mengetik query:
```bash
./rundatabase.sh                 # refresh tiap 2 detik
./run.sh database                # alias yang sama
./rundatabase.sh -i 1 -n 20      # refresh 1 detik, 20 baris terbaru
./rundatabase.sh --once          # snapshot sekali lalu keluar
./rundatabase.sh --help          # daftar opsi
```
Tampilan mencakup:
- ringkasan semua tabel (baris, ukuran, kolom);
- perangkat + auth token + topik data/cmd;
- readings dan events terbaru dari semua perangkat;
- `device_settings` (ambang batas JSONB);
- pemetaan payload ESP32 → kolom database dan contoh payload perintah.

---

### 2. Contoh Query Manual yang Sering Digunakan

#### A. Melihat 10 Data Sensor Terbaru:
```sql
SELECT ts, device_id, temperature, humidity, gas, light, mode, comfort 
FROM readings 
ORDER BY ts DESC 
LIMIT 10;
```

#### B. Mengubah Nama atau Lokasi Ruangan Manual:
```sql
UPDATE devices 
SET name = 'Laboratorium IoT', location = 'Lantai 3' 
WHERE device_id = 'smartroom-01';
```

#### C. Menghapus Data Tertentu (Misal Data Uji Coba):
```sql
DELETE FROM readings WHERE device_id = 'alat-lama';
```

#### D. Melihat Catatan Kejadian / Alarm Sistem:
```sql
SELECT ts, device_id, kind, message 
FROM events 
ORDER BY ts DESC 
LIMIT 20;
```

#### E. Reset Total Seluruh Riwayat Pembacaan (Jika Ingin Mulai dari Nol):
```sql
TRUNCATE TABLE readings RESTART IDENTITY;
```

---

### 3. Koneksi Menggunakan Aplikasi GUI (DBeaver, TablePlus, pgAdmin, VS Code)

Jika Anda ingin melihat dan mengedit database menggunakan aplikasi antarmuka visual (GUI):

| Pengaturan | Nilai | Keterangan |
| :--- | :--- | :--- |
| **Host** | `10.219.1.244` (Wi-Fi LAN) atau `100.94.76.81` (Tailscale VPN) atau `127.0.0.1` | IP Server Raspberry Pi |
| **Port** | `5433` | Port khusus SmartRoom (bukan port default 5432) |
| **Database** | `smartroom` | Nama database |
| **Username** | `smartroom` | User database |
| **Password** | `ganti_password_ini_2026` | Sesuai `DB_PASSWORD` di `config.env` |

---

### 4. Backup & Restore Database

#### Cadangkan Database ke Berkas SQL:
```bash
./database/export.sh
# File hasil ekspor akan otomatis disimpan dengan nama: backup_YYYYMMDD_HHMMSS.sql
```

#### Pulihkan (Restore) Database dari Berkas SQL:
```bash
./database/import.sh backup_20261106_004701.sql
```
