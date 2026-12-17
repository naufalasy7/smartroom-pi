#pragma once

// =====================================================================
//  Identitas alat. Satu alat = satu DEVICE_ID unik.
//  device_id: huruf kecil, angka, tanda hubung (contoh: smartroom-01).
//
//  DEVICE_ID bisa diubah saat alat berjalan lewat Serial Monitor
//  (kirim satu perintah, tunggu alat restart, baru kirim perintah berikutnya):
//      id smartroom-02      -> simpan ke NVS lalu restart
//      key <device_key>     -> simpan kunci pairing lalu restart
//      show                 -> tampilkan ID/topik aktif
//      reset                -> hapus ID/key yang disimpan, kembali ke config.h
//
//  Untuk banyak alat dengan SATU file firmware:
//      #define DEVICE_ID "auto"
//  ID akan dibuat otomatis dari MAC ESP32, mis. smartroom-a1b2c3.
// =====================================================================
// =====================================================================
//  Identitas alat & Auth Token (Mirip Blynk Auth Token)
//  Satu alat = satu DEVICE_ID unik & satu AUTH_TOKEN
//  
//  AUTH_TOKEN bisa didapatkan otomatis dari Web Dashboard:
//  Buka menu "Perangkat" -> "+ Tambah Perangkat"
// =====================================================================
#define DEVICE_ID   "smartroom-01"
#define DEVICE_NAME "Ruang Utama"

// Token autentikasi unik untuk perangkat ini (ala Blynk Auth Token):
#define AUTH_TOKEN  "sr_tok_8917856590105437"
#define DEVICE_KEY  AUTH_TOKEN   // alias kompatibilitas sistem lama

// Prefix topik. Harus sama dengan TOPIC_PREFIX di config.env server.
#define TOPIC_PREFIX "smartroom"

// ---- WiFi (samakan dengan WiFi tempat ESP32 dan Raspberry Pi terhubung) ----
#define WIFI_SSID "ISI_NAMA_WIFI"
#define WIFI_PASS "ISI_PASSWORD_WIFI"

// ---- Zenoh router (Raspberry Pi) ----
// Gunakan IP Lokal LAN jika ESP32 berada di satu Wi-Fi dengan Raspberry Pi:
#define ZENOH_LOCATOR "tcp/10.219.1.244:7447"
// Atau jika lewat jaringan Tailscale VPN:
// #define ZENOH_LOCATOR "tcp/100.94.76.81:7447"

// ---- Kalibrasi sensor suara MAX4466 (dB relatif) ----
// Level dB = 20*log10(ADC peak-to-peak) + offset, dibatasi 0..120 dB.
#define SOUND_DB_OFFSET 0.0f

// ---- Topic dibentuk otomatis di main.cpp (tidak perlu diubah manual) ----
// Data : <TOPIC_PREFIX>/<DEVICE_ID>/data
// Cmd  : <TOPIC_PREFIX>/<DEVICE_ID>/cmd
