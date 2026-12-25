// Smart Room Comfort Mapping - ESP32 + zenoh-pico (multi-perangkat)
// Logika kontrol tetap jalan LOKAL di ESP32 (WiFi/router mati pun kipas & relay tetap bekerja).
// Zenoh dipakai untuk: publish data sensor ke <prefix>/<device_id>/data dan
// subscribe perintah dari <prefix>/<device_id>/cmd (pola publish/subscribe).
// Setiap alat punya device_id unik; topik dibentuk otomatis dari ID tersebut.

#include <Arduino.h>
#include <WiFi.h>
#include <Wire.h>
#include <Preferences.h>
#include <esp_mac.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <ArduinoJson.h>
#include <Adafruit_BME280.h>
#include <zenoh-pico.h>
#include "config.h"

// ===============================  OLED
#define SCREEN_WIDTH 128
#define SCREEN_HEIGHT 64
#define OLED_RESET -1
#define OLED_ADDRESS 0x3C
Adafruit_SSD1306 display(SCREEN_WIDTH, SCREEN_HEIGHT, &Wire, OLED_RESET);
bool oledOk = false;

// ===============================  PIN
#define MQ135_PIN 34
#define LDR_PIN 35
#define MAX4466_PIN 33          // ADC1_CH5 (sensor suara analog MAX4466, aman dipakai bersamaan dengan Wi-Fi)
#define RELAY1_PIN 16
#define RELAY2_PIN 17
#define MOTOR1_PWM 25
#define MOTOR2_PWM 32
Adafruit_BME280 bme;            // BME280 via I2C (SDA 21 / SCL 22, alamat 0x76 atau 0x77)

#define RELAY_ON LOW
#define RELAY_OFF HIGH

// ===============================  PENGATURAN
#define MQ135_WARMUP_MS 20000UL // MQ-135 butuh pemanasan sebelum pembacaannya dipercaya
#define LOOP_MS 2000UL          // BME280 dibaca tiap 2 dtk

struct Cfg {                    // nilai awal = nilai di program lama; bisa diubah dari website
  float temp = 30.0f;           // kipas 1 ON jika suhu > temp
  float hum = 75.0f;            // kipas 2 ON jika kelembapan > hum
  int gas = 1800;               // relay 1 ON jika gas > gas
  int ldr = 1500;               // relay 2 ON jika cahaya < ldr
  int snd = 1800;               // deteksi suara ON jika ADC suara > snd
  int sp1 = 180;                // PWM motor 1
  int sp2 = 180;                // PWM motor 2
} cfg;

// histeresis supaya relay/kipas tidak "ngetik" di sekitar ambang
const float H_TEMP = 0.5f, H_HUM = 2.0f;
const int H_GAS = 100, H_LDR = 100;

// ===============================  STATE
float temp = NAN, hum = NAN;
int gas = 0, ldr = 0, snd = 0, sndVal = 0;
float sndDb = 0.0f;
bool bmeReady = false, bmeValid = false;
int bmeFail = 0;

bool manualMode = false;
int manM1 = 0, manM2 = 0;
bool manR1 = false, manR2 = false;

bool fan1 = false, fan2 = false, rel1 = false, rel2 = false;
int pwm1 = 0, pwm2 = 0;

// ===============================  IDENTITAS (bisa diubah lewat Serial)
// Disimpan di NVS (Preferences) supaya satu firmware bisa dipakai beberapa
// alat. Topik dibentuk ulang setiap kali ID berubah.
char deviceId[33] = DEVICE_ID;
char deviceKey[129] = DEVICE_KEY;
char topicData[96];
char topicCmd[96];
char serialBuf[160];
size_t serialLen = 0;

bool validDeviceId(const char *id) {
  size_t n = strlen(id);
  if (n < 1 || n > 32) return false;
  if (id[0] == '-' || id[n - 1] == '-') return false;
  for (size_t i = 0; i < n; i++) {
    char c = id[i];
    if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-')) return false;
  }
  return true;
}

void buildTopics() {
  snprintf(topicData, sizeof(topicData), "%s/%s/data", TOPIC_PREFIX, deviceId);
  snprintf(topicCmd, sizeof(topicCmd), "%s/%s/cmd", TOPIC_PREFIX, deviceId);
}

void loadIdentity() {
  Preferences p;
  p.begin("smartroom", true);
  String savedId = p.getString("device_id", "");
  String savedKey = p.getString("device_key", "");
  p.end();

  if (savedId.length()) savedId.toCharArray(deviceId, sizeof(deviceId));
  if (savedKey.length()) savedKey.toCharArray(deviceKey, sizeof(deviceKey));

  // "auto" = ID unik dari MAC ESP32, cocok untuk banyak alat satu firmware.
  if (strlen(deviceId) == 0 || strcmp(deviceId, "auto") == 0) {
    uint8_t mac[6] = {0};
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    snprintf(deviceId, sizeof(deviceId), "smartroom-%02x%02x%02x", mac[3], mac[4], mac[5]);
  }
  if (!validDeviceId(deviceId)) {
    Serial.printf("[id] DEVICE_ID '%s' tidak valid, pakai smartroom-01\n", deviceId);
    snprintf(deviceId, sizeof(deviceId), "smartroom-01");
  }
  buildTopics();
}

void saveIdentity(const char *id, const char *key) {
  Preferences p;
  p.begin("smartroom", false);
  if (id) p.putString("device_id", id);
  if (key) p.putString("device_key", key);
  p.end();
}

void loadControlState() {
  Preferences p;
  p.begin("control", true);
  manualMode = p.getBool("manual", false);
  manM1 = constrain(p.getInt("m1", 0), 0, 255);
  manM2 = constrain(p.getInt("m2", 0), 0, 255);
  manR1 = p.getBool("r1", false);
  manR2 = p.getBool("r2", false);
  cfg.temp = p.getFloat("temp", cfg.temp);
  cfg.hum = p.getFloat("hum", cfg.hum);
  cfg.gas = constrain(p.getInt("gas", cfg.gas), 0, 4095);
  cfg.ldr = constrain(p.getInt("ldr", cfg.ldr), 0, 4095);
  cfg.snd = constrain(p.getInt("snd", cfg.snd), 0, 4095);
  cfg.sp1 = constrain(p.getInt("sp1", cfg.sp1), 0, 255);
  cfg.sp2 = constrain(p.getInt("sp2", cfg.sp2), 0, 255);
  p.end();
}

void saveControlState() {
  Preferences p;
  p.begin("control", false);
  p.putBool("manual", manualMode);
  p.putInt("m1", manM1);
  p.putInt("m2", manM2);
  p.putBool("r1", manR1);
  p.putBool("r2", manR2);
  p.putFloat("temp", cfg.temp);
  p.putFloat("hum", cfg.hum);
  p.putInt("gas", cfg.gas);
  p.putInt("ldr", cfg.ldr);
  p.putInt("snd", cfg.snd);
  p.putInt("sp1", cfg.sp1);
  p.putInt("sp2", cfg.sp2);
  p.end();
}

void printIdentity() {
  Serial.printf("[id] device_id : %s\n", deviceId);
  Serial.printf("[id] key       : %s (%u karakter)\n",
                strlen(deviceKey) ? "tersimpan" : "kosong", (unsigned)strlen(deviceKey));
  Serial.printf("[id] topic data: %s\n", topicData);
  Serial.printf("[id] topic cmd : %s\n", topicCmd);
  Serial.println("[id] perintah Serial: id <baru> | key <kunci> | show | reset");
}

char *trimLine(char *s) {
  while (*s == ' ' || *s == '\t') s++;
  char *e = s + strlen(s);
  while (e > s && (e[-1] == ' ' || e[-1] == '\t')) *--e = 0;
  return s;
}

void handleSerialCommand(char *line) {
  line = trimLine(line);
  if (!*line) return;

  if (!strncmp(line, "id ", 3)) {
    char *value = trimLine(line + 3);
    if (!validDeviceId(value)) {
      Serial.println("[id] tidak valid: pakai huruf kecil, angka, tanda hubung (1-32)");
      return;
    }
    saveIdentity(value, nullptr);
    Serial.printf("[id] disimpan: %s. Restart...\n", value);
    delay(250);
    ESP.restart();
  } else if (!strncmp(line, "token ", 6) || !strncmp(line, "key ", 4)) {
    char *value = trimLine(line + (line[0] == 't' ? 6 : 4));
    size_t n = strlen(value);
    if (n < 1 || n >= sizeof(deviceKey)) {
      Serial.println("[id] token kosong/terlalu panjang (maks 128 karakter)");
      return;
    }
    saveIdentity(nullptr, value);
    Serial.println("[id] token disimpan. Restart...");
    delay(250);
    ESP.restart();
  } else if (!strcmp(line, "show")) {
    printIdentity();
  } else if (!strcmp(line, "reset")) {
    Preferences p;
    p.begin("smartroom", false);
    p.clear();
    p.end();
    Serial.println("[id] ID/key dihapus, kembali ke config.h. Restart...");
    delay(250);
    ESP.restart();
  } else if (!strcmp(line, "help") || !strcmp(line, "?")) {
    printIdentity();
  } else {
    Serial.printf("[id] perintah tidak dikenal: %s\n", line);
  }
}

void pollSerial() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      serialBuf[serialLen] = 0;
      if (serialLen) handleSerialCommand(serialBuf);
      serialLen = 0;
    } else if (serialLen < sizeof(serialBuf) - 1) {
      serialBuf[serialLen++] = c;
    }
  }
}

// ===============================  ZENOH
z_owned_session_t sess;
z_owned_publisher_t pub;
z_owned_subscriber_t sub;
bool zOk = false;
int pubFail = 0;
unsigned long lastZTry = 0;

static char cmdBuf[384];
static volatile bool cmdPending = false;

// dipanggil dari task baca zenoh-pico -> hanya titip string, diproses di loop()
void onCmd(z_loaned_sample_t *sample, void *arg) {
  (void)arg;
  z_owned_string_t v;
  if (z_bytes_to_string(z_sample_payload(sample), &v) == 0) {
    size_t n = z_string_len(z_string_loan(&v));
    if (!cmdPending && n < sizeof(cmdBuf)) {
      memcpy(cmdBuf, z_string_data(z_string_loan(&v)), n);
      cmdBuf[n] = 0;
      cmdPending = true;
    }
    z_string_drop(z_string_move(&v));
  }
}

void zenohClose() {
  if (zOk) {
    zp_stop_read_task(z_session_loan_mut(&sess));
    zp_stop_lease_task(z_session_loan_mut(&sess));
  }
  z_subscriber_drop(z_subscriber_move(&sub));
  z_publisher_drop(z_publisher_move(&pub));
  z_close(z_session_loan_mut(&sess), NULL);
  z_session_drop(z_session_move(&sess));
  zOk = false;
}

bool zenohConnect() {
  Serial.printf("[zenoh] device %s -> " ZENOH_LOCATOR " ... ", deviceId);
  z_owned_config_t config;
  z_config_default(&config);
  zp_config_insert(z_config_loan_mut(&config), Z_CONFIG_MODE_KEY, "client");
  zp_config_insert(z_config_loan_mut(&config), Z_CONFIG_CONNECT_KEY, ZENOH_LOCATOR);
  if (z_open(&sess, z_config_move(&config), NULL) < 0) {
    Serial.println("gagal");
    return false;
  }
  if (zp_start_read_task(z_session_loan_mut(&sess), NULL) < 0 ||
      zp_start_lease_task(z_session_loan_mut(&sess), NULL) < 0) {
    Serial.println("task baca/lease gagal");
    z_close(z_session_loan_mut(&sess), NULL);
    z_session_drop(z_session_move(&sess));
    return false;
  }
  z_view_keyexpr_t ke;
  z_view_keyexpr_from_str_unchecked(&ke, topicData);
  if (z_declare_publisher(z_session_loan(&sess), &pub, z_view_keyexpr_loan(&ke), NULL) < 0) {
    Serial.println("publisher gagal");
    z_close(z_session_loan_mut(&sess), NULL);
    z_session_drop(z_session_move(&sess));
    return false;
  }
  z_owned_closure_sample_t cb;
  z_closure_sample(&cb, onCmd, NULL, NULL);
  z_view_keyexpr_t ke2;
  z_view_keyexpr_from_str_unchecked(&ke2, topicCmd);
  if (z_declare_subscriber(z_session_loan(&sess), &sub, z_view_keyexpr_loan(&ke2), z_closure_sample_move(&cb), NULL) < 0) {
    Serial.println("subscriber gagal");
    z_publisher_drop(z_publisher_move(&pub));
    z_close(z_session_loan_mut(&sess), NULL);
    z_session_drop(z_session_move(&sess));
    return false;
  }
  Serial.println("OK");
  pubFail = 0;
  zOk = true;
  return true;
}

bool zenohPublish(const char *s) {
  z_owned_bytes_t p;
  z_bytes_copy_from_str(&p, s);
  return z_publisher_put(z_publisher_loan(&pub), z_bytes_move(&p), NULL) >= 0;
}

// ===============================  KONTROL
int readAvg(int pin) {
  long s = 0;
  for (int i = 0; i < 8; i++) { s += analogRead(pin); delayMicroseconds(200); }
  return (int)(s / 8);
}

// MAX4466 menghasilkan sinyal AC di sekitar VCC/2 (~2048 ADC), sehingga
// intensitas suara diukur dari amplitudo puncak-ke-puncak selama 50 ms.
int readMax4466PeakToPeak(int pin) {
  unsigned long start = millis();
  int sigMax = 0;
  int sigMin = 4095;
  while (millis() - start < 50) {
    int sample = analogRead(pin);
    if (sample < 4096) {
      if (sample > sigMax) sigMax = sample;
      if (sample < sigMin) sigMin = sample;
    }
  }
  return max(0, sigMax - sigMin);
}

#ifndef SOUND_DB_OFFSET
#define SOUND_DB_OFFSET 0.0f
#endif

// Level suara relatif (dB) dari ADC MAX4466, rumus sama dengan backend.
float max4466ToDb(int adc) {
  float v = (float)constrain(adc, 1, 4095);
  float db = 20.0f * log10f(v) + SOUND_DB_OFFSET;
  return constrain(db, 0.0f, 120.0f);
}

void controlStep() {
  if (manualMode) {
    pwm1 = manM1; pwm2 = manM2;
    rel1 = manR1; rel2 = manR2;
    fan1 = pwm1 > 0; fan2 = pwm2 > 0;
  } else {
    if (bmeValid) {
      if (!fan1 && temp > cfg.temp) fan1 = true;
      else if (fan1 && temp < cfg.temp - H_TEMP) fan1 = false;
      if (!fan2 && hum > cfg.hum) fan2 = true;
      else if (fan2 && hum < cfg.hum - H_HUM) fan2 = false;
    } else {
      fan1 = fan2 = false;       // BME280 error -> motor mati
    }
    pwm1 = fan1 ? cfg.sp1 : 0;
    pwm2 = fan2 ? cfg.sp2 : 0;

    bool warm = millis() < MQ135_WARMUP_MS;
    if (warm) rel1 = false;
    else if (!rel1 && gas > cfg.gas) rel1 = true;
    else if (rel1 && gas < cfg.gas - H_GAS) rel1 = false;

    if (!rel2 && ldr < cfg.ldr) rel2 = true;
    else if (rel2 && ldr > cfg.ldr + H_LDR) rel2 = false;
  }
  analogWrite(MOTOR1_PWM, pwm1);
  analogWrite(MOTOR2_PWM, pwm2);
  digitalWrite(RELAY1_PIN, rel1 ? RELAY_ON : RELAY_OFF);
  digitalWrite(RELAY2_PIN, rel2 ? RELAY_ON : RELAY_OFF);
}

void applyCmd() {
  JsonDocument doc;
  if (deserializeJson(doc, cmdBuf)) { Serial.println("[cmd] JSON tidak valid"); return; }
  Serial.printf("[cmd] %s\n", cmdBuf);
  if (doc["mode"].is<const char *>()) {
    manualMode = strcmp(doc["mode"].as<const char *>(), "manual") == 0;
  } else if (doc["mode"].is<String>()) {
    manualMode = doc["mode"].as<String>() == "manual";
  }
  if (doc["m1"].is<int>()) manM1 = constrain(doc["m1"].as<int>(), 0, 255);
  if (doc["m2"].is<int>()) manM2 = constrain(doc["m2"].as<int>(), 0, 255);
  if (doc["r1"].is<bool>()) manR1 = doc["r1"].as<bool>();
  else if (doc["r1"].is<int>()) manR1 = doc["r1"].as<int>() != 0;
  else if (doc["r1"].is<String>()) manR1 = doc["r1"].as<String>() == "1" || doc["r1"].as<String>() == "true";
  if (doc["r2"].is<bool>()) manR2 = doc["r2"].as<bool>();
  else if (doc["r2"].is<int>()) manR2 = doc["r2"].as<int>() != 0;
  else if (doc["r2"].is<String>()) manR2 = doc["r2"].as<String>() == "1" || doc["r2"].as<String>() == "true";
  JsonObject c = doc["cfg"];
  if (!c.isNull()) {
    if (c["temp"].is<float>()) cfg.temp = c["temp"].as<float>();
    if (c["hum"].is<float>()) cfg.hum = c["hum"].as<float>();
    if (c["gas"].is<int>()) cfg.gas = c["gas"].as<int>();
    if (c["ldr"].is<int>()) cfg.ldr = c["ldr"].as<int>();
    if (c["snd"].is<int>()) cfg.snd = constrain(c["snd"].as<int>(), 0, 4095);
    if (c["sp1"].is<int>()) cfg.sp1 = constrain(c["sp1"].as<int>(), 0, 255);
    if (c["sp2"].is<int>()) cfg.sp2 = constrain(c["sp2"].as<int>(), 0, 255);
  }
  saveControlState();
}

// ===============================  OUTPUT
void publishState() {
  if (!zOk) return;
  JsonDocument d;
  d["device_id"] = deviceId;
  d["token"] = deviceKey;
  d["key"] = deviceKey;
  if (bmeValid) { d["t"] = roundf(temp * 10) / 10; d["h"] = roundf(hum * 10) / 10; }
  else { d["t"] = nullptr; d["h"] = nullptr; }
  d["gas"] = gas; d["ldr"] = ldr; d["snd"] = snd; d["snd_val"] = sndVal;
  d["snd_db"] = roundf(sndDb * 10) / 10;
  d["m1"] = pwm1; d["m2"] = pwm2; d["r1"] = rel1 ? 1 : 0; d["r2"] = rel2 ? 1 : 0;
  d["mode"] = manualMode ? "manual" : "auto";
  d["up"] = millis() / 1000; d["rssi"] = WiFi.RSSI();
  JsonObject c = d["cfg"].to<JsonObject>();
  c["temp"] = cfg.temp; c["hum"] = cfg.hum; c["gas"] = cfg.gas; c["ldr"] = cfg.ldr; c["snd"] = cfg.snd; c["sp1"] = cfg.sp1; c["sp2"] = cfg.sp2;
  char buf[640];
  size_t n = serializeJson(d, buf, sizeof(buf));
  if (n == 0 || n >= sizeof(buf)) return;
  if (zenohPublish(buf)) pubFail = 0;
  else if (++pubFail >= 3) { Serial.println("[zenoh] publish gagal 3x, reconnect"); zenohClose(); }
}

void drawOled() {
  if (!oledOk) return;
  display.clearDisplay();
  display.setTextSize(1);
  display.setTextColor(SSD1306_WHITE);
  display.setCursor(0, 0);
  display.println("SMART ROOM MONITOR");
  display.drawLine(0, 10, 127, 10, SSD1306_WHITE);
  display.setCursor(0, 13);
  if (bmeValid) {
    display.printf("Suhu : %.1f C\n", temp);
    display.printf("Hum  : %.1f %%\n", hum);
  } else {
    display.println("BME280: Error");
    display.println("Hum  : Error");
  }
  display.printf("Gas  : %d\n", gas);
  display.printf("Suara:%4d %.1fdB %s\n", sndVal, sndDb, snd ? "ADA" : "OK");
  display.printf("Cahaya:%d\n", ldr);
  display.setCursor(0, 56);
  display.printf("W:%s Z:%s %s", WiFi.status() == WL_CONNECTED ? "OK" : "--", zOk ? "OK" : "--", manualMode ? "MAN" : "AUTO");
  display.display();
}

void printSerial() {
  Serial.printf("\n===== DATA SENSOR (%s) =====\n", deviceId);
  if (bmeValid) {
    Serial.printf("Suhu       : %.1f C\n", temp);
    Serial.printf("Kelembapan : %.1f %%\n", hum);
  } else {
    Serial.println("BME280     : Error");
  }
  Serial.printf("MQ-135     : %d\n", gas);
  Serial.printf("Suara      : %d ADC / %.1f dB (%s)\n", sndVal, sndDb, snd ? "Terdeteksi" : "Normal");
  Serial.printf("Cahaya     : %d\n", ldr);
  Serial.printf("Motor 1/2  : %d / %d\n", pwm1, pwm2);
  Serial.printf("Relay 1/2  : %s / %s\n", rel1 ? "ON" : "OFF", rel2 ? "ON" : "OFF");
  Serial.printf("Mode %s | WiFi %s | Zenoh %s\n", manualMode ? "MANUAL" : "AUTO",
                WiFi.status() == WL_CONNECTED ? "OK" : "putus", zOk ? "OK" : "putus");
}

// ===============================  SETUP / LOOP
void setup() {
  Serial.begin(115200);
  loadIdentity();
  loadControlState();
  printIdentity();

  Wire.begin(21, 22);
  bmeReady = bme.begin(0x76) || bme.begin(0x77);
  if (!bmeReady) Serial.println("BME280 tidak ditemukan! (cek I2C 0x76/0x77)");

  digitalWrite(RELAY1_PIN, RELAY_OFF); pinMode(RELAY1_PIN, OUTPUT);   // set level dulu -> relay tidak "klik" saat boot
  digitalWrite(RELAY2_PIN, RELAY_OFF); pinMode(RELAY2_PIN, OUTPUT);
  pinMode(MOTOR1_PWM, OUTPUT);
  pinMode(MOTOR2_PWM, OUTPUT);

  analogReadResolution(12);
  analogSetPinAttenuation(MQ135_PIN, ADC_11db);
  analogSetPinAttenuation(LDR_PIN, ADC_11db);
  analogSetPinAttenuation(MAX4466_PIN, ADC_11db);

  oledOk = display.begin(SSD1306_SWITCHCAPVCC, OLED_ADDRESS);
  if (!oledOk) Serial.println("OLED tidak ditemukan! (lanjut tanpa OLED)");
  else {
    display.clearDisplay();
    display.setTextColor(SSD1306_WHITE);
    display.setTextSize(1);
    display.setCursor(0, 0);
    display.println("SMART ROOM");
    display.println("COMFORT MAPPING");
    display.println("Initializing...");
    display.display();
  }

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("WiFi");
  for (int i = 0; i < 30 && WiFi.status() != WL_CONNECTED; i++) { delay(500); Serial.print("."); }
  Serial.printf(" %s  IP %s\n", WiFi.status() == WL_CONNECTED ? "OK" : "belum terhubung", WiFi.localIP().toString().c_str());
  delay(1000);
}

void loop() {
  pollSerial();                    // provisioning ID/key lewat Serial Monitor

  if (cmdPending) {                // perintah dari website -> langsung diterapkan
    applyCmd();
    cmdPending = false;
    controlStep();
    publishState();
  }

  static unsigned long last = 0;
  if (millis() - last < LOOP_MS) { delay(20); return; }
  last = millis();

  // --- sensor
  float t = NAN, h = NAN;
  if (bmeReady) {
    t = bme.readTemperature();
    h = bme.readHumidity();
  }
  if (!isnan(t) && !isnan(h)) { temp = t; hum = h; bmeFail = 0; bmeValid = true; }
  else if (++bmeFail >= 3) bmeValid = false;      // toleransi 2x gagal baca berturut-turut
  gas = readAvg(MQ135_PIN);
  ldr = readAvg(LDR_PIN);
  sndVal = readMax4466PeakToPeak(MAX4466_PIN);
  sndDb = max4466ToDb(sndVal);
  snd = sndVal > cfg.snd ? 1 : 0;

  controlStep();
  printSerial();
  drawOled();

  // --- jaringan (tidak mengganggu kontrol lokal)
  if (WiFi.status() == WL_CONNECTED) {
    if (!zOk && millis() - lastZTry > 5000) { lastZTry = millis(); zenohConnect(); }
    publishState();
  } else if (zOk) {
    zenohClose();
  }
}
