// ESP32-S3 CSI logger (station + router).
//
// CSV format follows ESP32-CSI-Tool by Steven M. Hernandez (MIT License):
// https://github.com/StevenMHernandez/ESP32-CSI-Tool
//
// Lines starting with "#" are status messages; CSI rows start with "CSI_DATA,".

#include <Arduino.h>
#include <WiFi.h>
#include <esp_timer.h>
#include <esp_wifi.h>
#include <ping/ping_sock.h>

// Values for CSI_LTF in config.h
#define CSI_LLTF 1
#define CSI_HT_LTF 2
#define CSI_BOTH 3
#include "config.h"

static_assert(PING_RATE_HZ >= 1 && PING_RATE_HZ <= 1000, "PING_RATE_HZ must be 1..1000");
static_assert(CSI_LTF == CSI_LLTF || CSI_LTF == CSI_HT_LTF || CSI_LTF == CSI_BOTH,
              "CSI_LTF must be CSI_LLTF, CSI_HT_LTF or CSI_BOTH");

static const uint16_t CSI_MAX_BYTES = CSI_LTF == CSI_BOTH ? 256 : 128;  // 2 bytes per subcarrier

struct CsiRecord {
    wifi_pkt_rx_ctrl_t rx;
    int64_t time_us;
    uint8_t mac[6];
    uint16_t len;     // bytes reported by the driver
    uint16_t copied;  // bytes kept in buf
    uint8_t agcGain;  // receiver gain, about 1 dB per step
    int8_t fftGain;   // digital gain, about 0.25 dB per step
    int8_t buf[CSI_MAX_BYTES];
};

static const char *CSV_HEADER =
    "type,role,mac,rssi,rate,sig_mode,mcs,bandwidth,smoothing,not_sounding,aggregation,stbc,"
    "fec_coding,sgi,noise_floor,ampdu_cnt,channel,secondary_channel,local_timestamp,ant,sig_len,"
    "rx_state,real_time_set,real_timestamp,len,CSI_DATA,agc_gain,fft_gain";

static const uint32_t STATUS_PERIOD_MS = 5000;
static const uint32_t RECONNECT_PERIOD_MS = 15000;

static QueueHandle_t csiQueue;
static esp_ping_handle_t pingSession = nullptr;
static uint8_t ownMac[6];
static uint8_t routerMac[6];

static volatile uint32_t seenCount = 0;     // every CSI callback
static volatile uint32_t matchedCount = 0;  // from the router, addressed to us
static volatile uint32_t noHtCount = 0;     // router packets without the HT-LTF we want
static volatile uint32_t droppedCount = 0;  // lost because serial could not keep up

// The gain fields are marked "reserved" in the ESP32-S3 header. Espressif's esp-csi examples read
// them from these bytes; the assert stops the build if a new version changes the structure's size.
static_assert(sizeof(wifi_pkt_rx_ctrl_t) == 48, "wifi_pkt_rx_ctrl_t changed: check the gain bytes");
static const size_t FFT_GAIN_BYTE = 22;
static const size_t AGC_GAIN_BYTE = 23;

// Runs in the Wi-Fi task, so it only filters and copies. Printing is done in loop().
static void onCsi(void *, wifi_csi_info_t *info) {
    if (!info || !info->buf) return;
    seenCount = seenCount + 1;

    // Keep unicast frames from the router to this board; skip beacons and other devices.
    if (memcmp(info->mac, routerMac, 6) != 0 || memcmp(info->dmac, ownMac, 6) != 0) return;
    matchedCount = matchedCount + 1;

    // Older-format packets have no HT-LTF. Mixing them in would look like movement.
    if (CSI_LTF != CSI_LLTF && (info->rx_ctrl.sig_mode == 0 || info->len < CSI_MAX_BYTES)) {
        noHtCount = noHtCount + 1;
        return;
    }

    static CsiRecord rec;  // static: this callback is only ever called from the Wi-Fi task
    rec.rx = info->rx_ctrl;
    rec.time_us = esp_timer_get_time();
    memcpy(rec.mac, info->mac, 6);
    const uint8_t *raw = reinterpret_cast<const uint8_t *>(&info->rx_ctrl);
    rec.agcGain = raw[AGC_GAIN_BYTE];
    rec.fftGain = static_cast<int8_t>(raw[FFT_GAIN_BYTE]);
    rec.len = info->len;
    rec.copied = min<uint16_t>(info->len, CSI_MAX_BYTES);
    memcpy(rec.buf, info->buf, rec.copied);

    if (xQueueSend(csiQueue, &rec, 0) != pdTRUE) droppedCount = droppedCount + 1;
}

static void printRecord(const CsiRecord &r) {
    static char line[320 + CSI_MAX_BYTES * 5];  // "-128 " is the longest value
    const wifi_pkt_rx_ctrl_t &x = r.rx;

    int n = snprintf(line, sizeof(line),
                     "CSI_DATA,STA,%02X:%02X:%02X:%02X:%02X:%02X,"
                     "%d,%u,%u,%u,%u,%u,%u,%u,%u,%u,%u,%d,%u,%u,%u,%lu,%u,%u,%u,0,%.6f,%u,[",
                     r.mac[0], r.mac[1], r.mac[2], r.mac[3], r.mac[4], r.mac[5],
                     (int)x.rssi, (unsigned)x.rate, (unsigned)x.sig_mode, (unsigned)x.mcs,
                     (unsigned)x.cwb, (unsigned)x.smoothing, (unsigned)x.not_sounding,
                     (unsigned)x.aggregation, (unsigned)x.stbc, (unsigned)x.fec_coding,
                     (unsigned)x.sgi, (int)x.noise_floor, (unsigned)x.ampdu_cnt,
                     (unsigned)x.channel, (unsigned)x.secondary_channel,
                     (unsigned long)x.timestamp, (unsigned)x.ant, (unsigned)x.sig_len,
                     (unsigned)x.rx_state, r.time_us / 1e6, (unsigned)r.len);

    for (int i = 0; i < r.copied; i++) {
        n += snprintf(line + n, sizeof(line) - n, "%d ", (int)r.buf[i]);
    }
    n += snprintf(line + n, sizeof(line) - n, "],%u,%d\n", (unsigned)r.agcGain,
                  (int)r.fftGain);
    Serial.write(reinterpret_cast<const uint8_t *>(line), n);
}

static void startPing(const IPAddress &gateway) {
    esp_ping_config_t cfg = ESP_PING_DEFAULT_CONFIG();
    cfg.count = ESP_PING_COUNT_INFINITE;
    cfg.interval_ms = 1000 / PING_RATE_HZ;
    cfg.timeout_ms = 50;  // a lost reply must not stall the stream
    cfg.data_size = 1;
    cfg.task_stack_size = 4096;
    IP_ADDR4(&cfg.target_addr, gateway[0], gateway[1], gateway[2], gateway[3]);

    esp_ping_callbacks_t callbacks = {};
    esp_err_t err = esp_ping_new_session(&cfg, &callbacks, &pingSession);
    if (err == ESP_OK) err = esp_ping_start(pingSession);
    if (err != ESP_OK) Serial.printf("# ERROR: ping failed to start: %s\n", esp_err_to_name(err));
}

static void stopPing() {
    if (!pingSession) return;
    esp_ping_stop(pingSession);
    esp_ping_delete_session(pingSession);
    pingSession = nullptr;
}

static void check(const char *what, esp_err_t err) {
    if (err != ESP_OK) Serial.printf("# ERROR: %s: %s\n", what, esp_err_to_name(err));
}

static void enableCsi() {
    wifi_csi_config_t cfg = {};
    cfg.lltf_en = CSI_LTF != CSI_HT_LTF;
    cfg.htltf_en = true;  // stays on for CSI_LLTF too: `len` then shows that a block was left out
    cfg.stbc_htltf2_en = false;
    cfg.ltf_merge_en = false;       // keep the HT-LTF as measured, not averaged with the LLTF
    cfg.channel_filter_en = false;  // keep neighbouring subcarriers independent
    // Automatic scaling doubles some packets and not others, which hides the real signal level.
    // On the 2026-12-25 test a fixed shift of 2 stopped that and kept values under a third of 127.
    cfg.manu_scale = true;
    cfg.shift = 2;
    check("esp_wifi_set_csi_config", esp_wifi_set_csi_config(&cfg));
    check("esp_wifi_set_csi_rx_cb", esp_wifi_set_csi_rx_cb(onCsi, nullptr));
    check("esp_wifi_set_csi", esp_wifi_set_csi(true));
}

static void onConnected() {
    esp_wifi_set_csi(false);  // no callbacks while routerMac changes
    memcpy(routerMac, WiFi.BSSID(), 6);
    WiFi.macAddress(ownMac);
    Serial.printf("# connected: ip=%s router=%s bssid=%s channel=%d rssi=%d\n",
                  WiFi.localIP().toString().c_str(), WiFi.gatewayIP().toString().c_str(),
                  WiFi.BSSIDstr().c_str(), (int)WiFi.channel(), (int)WiFi.RSSI());
    Serial.println(CSV_HEADER);
    enableCsi();
    startPing(WiFi.gatewayIP());
}

static void printStatus(bool connected) {
    if (connected) {
        Serial.printf("# csi_seen=%lu from_router=%lu no_ht=%lu dropped=%lu rssi=%d\n",
                      (unsigned long)seenCount, (unsigned long)matchedCount,
                      (unsigned long)noHtCount, (unsigned long)droppedCount, (int)WiFi.RSSI());
    } else if (WiFi.status() == WL_NO_SSID_AVAIL) {
        Serial.printf("# network \"%s\" not found (it must be 2.4 GHz)\n", WIFI_SSID);
    } else {
        Serial.printf("# connecting to \"%s\"... (status %d)\n", WIFI_SSID, (int)WiFi.status());
    }
}

void setup() {
    Serial.setTxBufferSize(8192);
    Serial.begin(SERIAL_BAUD);
    delay(500);
    Serial.println("\n# ESP32-S3 CSI logger");

    csiQueue = xQueueCreate(64, sizeof(CsiRecord));
    if (!csiQueue) {
        Serial.println("# ERROR: not enough memory for the CSI queue");
        while (true) delay(1000);
    }

    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);  // power save would delay replies
    check("esp_wifi_set_bandwidth", esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20));
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
}

void loop() {
    static bool wasConnected = false;
    static uint32_t lastStatus = 0;
    static uint32_t lastAttempt = 0;

    const bool connected = WiFi.status() == WL_CONNECTED;
    if (connected && !wasConnected) onConnected();
    if (!connected && wasConnected) {
        stopPing();
        Serial.println("# disconnected");
        lastAttempt = millis();
    }
    wasConnected = connected;

    if (!connected && millis() - lastAttempt > RECONNECT_PERIOD_MS) {
        lastAttempt = millis();
        WiFi.disconnect();
        WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }

    if (millis() - lastStatus > STATUS_PERIOD_MS) {
        lastStatus = millis();
        printStatus(connected);
    }

    static CsiRecord rec;
    if (xQueueReceive(csiQueue, &rec, pdMS_TO_TICKS(20)) == pdTRUE) printRecord(rec);
}
