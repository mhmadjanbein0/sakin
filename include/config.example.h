#pragma once

// ---- Edit these two lines -------------------------------------------------
// Must be a 2.4 GHz network: the ESP32-S3 has no 5 GHz radio.
#define WIFI_SSID "your-network-name"
#define WIFI_PASSWORD "your-password"
// ---------------------------------------------------------------------------

// Pings per second, and so the target number of CSI rows per second.
#define PING_RATE_HZ 100

// Which channel measurement in each packet to print:
//   CSI_HT_LTF  56 subcarriers. Needs a router that answers with 802.11n (Wi-Fi 4) packets.
//   CSI_LLTF    52 subcarriers. Works with every router.
//   CSI_BOTH    LLTF, then HT-LTF, for comparing them. Nearly fills the UART port at 100 pings/s.
#define CSI_LTF CSI_HT_LTF

#define SERIAL_BAUD 921600
