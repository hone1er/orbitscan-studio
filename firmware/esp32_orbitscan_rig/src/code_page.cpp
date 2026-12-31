// SPDX-License-Identifier: AGPL-3.0-or-later
#include "code_page.h"

#include <qrcode.h>
#include <sodium.h>
#include <string.h>

#include "config.h"
#include "http_api.h"
#include "lcd_ui.h"
#include "motion_controller.h"

using namespace orbitscan;

static constexpr unsigned long PATIENCE_MS = 8000UL;      // For Studio to answer
static constexpr unsigned long JOIN_MS = 120000UL;        // Typing the password into a phone takes a while
static constexpr unsigned long EXPLAIN_MS = 30000UL;
static constexpr uint32_t LONGEST_S = 600U;
static constexpr size_t LONGEST_LINK = 271;               // As much as the largest code for a screen can hold
static constexpr size_t SEAL_BYTES = crypto_aead_chacha20poly1305_ietf_ABYTES;
static constexpr char SEAL_NAME[] = "orbitscan-pairing-v1";

enum State : uint8_t { PAGE_CLOSED, PAGE_ASKS, PAGE_SHOWS };

static State         g_state = PAGE_CLOSED;
static uint32_t      g_request = 0;  // Number of the request that Studio may still answer, or 0
static unsigned long g_sinceMs = 0UL;
static unsigned long g_forMs = 0UL;
static ScreenCode    g_code;

static uint8_t g_secret[RIG_KEY_BYTES];
static uint8_t g_public[RIG_KEY_BYTES];
static char    g_publicHex[2 * RIG_KEY_BYTES + 1] = "";

// ===================== WHAT STUDIO SEALED =====================
void codePageSetKey(const uint8_t secret[RIG_KEY_BYTES]) {
  memcpy(g_secret, secret, RIG_KEY_BYTES);
  g_publicHex[0] = '\0';
  if (crypto_scalarmult_base(g_public, g_secret) != 0) return;
  for (size_t i = 0; i < RIG_KEY_BYTES; i++) snprintf(g_publicHex + 2 * i, 3, "%02x", g_public[i]);
}

const char* codePagePublicKey() { return g_publicHex; }

static int hexDigit(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  return c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
}

// Returns the number of bytes, or 0 when it is not hex or does not fit
static size_t fromHex(const char* hex, uint8_t* out, size_t size) {
  const size_t digits = hex == nullptr ? 0 : strlen(hex);
  if (digits % 2 != 0 || digits / 2 > size) return 0;
  for (size_t i = 0; i < digits; i += 2) {
    const int high = hexDigit(hex[i]), low = hexDigit(hex[i + 1]);
    if (high < 0 || low < 0) return 0;
    out[i / 2] = static_cast<uint8_t>(high << 4 | low);
  }
  return digits / 2;
}

// Studio makes a new key pair for every code. Only the two of them can work out the same secret, and it only fits this
// request, so an old answer cannot be used again.
static bool openSeal(uint32_t request, const char* studioKeyHex, const char* sealedHex, char (&link)[LONGEST_LINK + 1]) {
  uint8_t studioKey[RIG_KEY_BYTES], shared[RIG_KEY_BYTES], key[crypto_hash_sha256_BYTES];
  uint8_t sealed[LONGEST_LINK + SEAL_BYTES];
  if (g_publicHex[0] == '\0' || fromHex(studioKeyHex, studioKey, sizeof(studioKey)) != sizeof(studioKey)) return false;
  const size_t length = fromHex(sealedHex, sealed, sizeof(sealed));
  if (length <= SEAL_BYTES || crypto_scalarmult(shared, g_secret, studioKey) != 0) return false;

  uint8_t about[sizeof(SEAL_NAME) - 1 + 4 + 3 * RIG_KEY_BYTES];
  uint8_t* end = about;
  const auto add = [&end](const void* bytes, size_t size) {
    memcpy(end, bytes, size);
    end += size;
  };
  const uint8_t number[4] = {static_cast<uint8_t>(request >> 24), static_cast<uint8_t>(request >> 16),
                             static_cast<uint8_t>(request >> 8), static_cast<uint8_t>(request)};
  add(SEAL_NAME, sizeof(SEAL_NAME) - 1);
  add(number, sizeof(number));
  add(shared, sizeof(shared));
  add(studioKey, sizeof(studioKey));
  add(g_public, sizeof(g_public));
  crypto_hash_sha256(key, about, sizeof(about));

  const uint8_t once[crypto_aead_chacha20poly1305_ietf_NPUBBYTES] = {};  // The key is never used again
  unsigned long long linkLength = 0;
  uint8_t* const text = reinterpret_cast<uint8_t*>(link);
  if (crypto_aead_chacha20poly1305_ietf_decrypt(text, &linkLength, nullptr, sealed, length, nullptr, 0, once, key) != 0) {
    return false;
  }
  link[linkLength] = '\0';
  return strlen(link) == linkLength;
}

// ===================== THE PAGE =====================
static void turnTo(State state, unsigned long forMs, const char* text1, const char* text2) {
  g_state = state;
  g_sinceMs = millis();
  g_forMs = forMs;
  g_code.size = 0;
  g_code.number++;
  screenCopyText(g_code.text1, sizeof(g_code.text1), text1);
  screenCopyText(g_code.text2, sizeof(g_code.text2), text2);
}

static void keepDots(esp_qrcode_handle_t made) {
  const int size = esp_qrcode_get_size(made);
  if (size > ScreenCode::LARGEST || size > lcdCodeRoom()) return;
  memset(g_code.dots, 0, sizeof(g_code.dots));
  g_code.size = size;
  for (int y = 0; y < size; y++) {
    for (int x = 0; x < size; x++) {
      if (esp_qrcode_get_module(made, x, y)) g_code.setDark(x, y);
    }
  }
}

static bool makeCode(const char* text) {
  esp_qrcode_config_t config = {};
  config.display_func = keepDots;
  config.max_qrcode_version = 10;  // 57 dots on each side
  config.qrcode_ecc_level = ESP_QRCODE_ECC_LOW;
  return esp_qrcode_generate(&config, text) == ESP_OK && g_code.size > 0;
}

void codePagePairPhone() {
  screenCopyText(g_code.title, sizeof(g_code.title), "Pair phone");
  if (httpApiWifiRssi() == 0) return turnTo(PAGE_SHOWS, EXPLAIN_MS, "The rig has to be on", "your Wi-Fi first.");
  turnTo(PAGE_ASKS, PATIENCE_MS, "One moment...", "");
  g_request = askForPairingCode();
}

void codePageJoinWifi() {
  char wifi[96];
  snprintf(wifi, sizeof(wifi), "WIFI:T:WPA;S:%s;P:%s;;", SETUP_AP_SSID, httpApiSetupPassword());
  screenCopyText(g_code.title, sizeof(g_code.title), "Join the rig Wi-Fi");
  turnTo(PAGE_SHOWS, JOIN_MS, "Or type the password:", httpApiSetupPassword());
  if (!makeCode(wifi)) screenCopyText(g_code.text1, sizeof(g_code.text1), "Type the password:");
}

// Not while a motor moves, because opening the seal takes too long for that
static bool waitsFor(uint32_t request) {
  return !isMotionActive() && codePageIsOpen() && request != 0 && request == g_request;
}

static void endRequest() {
  if (g_request != 0) withdrawRequest(g_request);
  g_request = 0;
}

bool codePageTake(uint32_t request, const char* studioKeyHex, const char* sealedHex, uint32_t seconds) {
  char link[LONGEST_LINK + 1];
  if (!waitsFor(request) || !openSeal(request, studioKeyHex, sealedHex, link)) return false;
  endRequest();
  turnTo(PAGE_SHOWS, min(seconds, LONGEST_S) * 1000UL, "Point your phone's", "camera at the code.");
  if (!makeCode(link)) turnTo(PAGE_SHOWS, EXPLAIN_MS, "This screen is too", "small for the code.");
  return true;
}

bool codePageExplain(uint32_t request, const char* line1, const char* line2) {
  if (!waitsFor(request)) return false;
  endRequest();
  turnTo(PAGE_SHOWS, EXPLAIN_MS, line1, line2);
  return true;
}

void codePageClose() {
  if (g_state == PAGE_CLOSED) return;
  g_state = PAGE_CLOSED;
  memset(g_code.dots, 0, sizeof(g_code.dots));
  g_code.size = 0;
  endRequest();
}

bool codePageIsOpen() {
  const bool over = g_state != PAGE_CLOSED && static_cast<unsigned long>(millis() - g_sinceMs) >= g_forMs;
  if (over && g_state == PAGE_ASKS) {
    const bool known = studioIsKnown();  // The answer may still come
    turnTo(PAGE_SHOWS, EXPLAIN_MS, known ? "No answer from" : "Connect this rig in", "OrbitScan Studio.");
  } else if (over) {
    codePageClose();
  }
  return g_state != PAGE_CLOSED;
}

void codePageShow(ScreenPage& page) {
  page.code = &g_code;
  page.timeLeft = -1;
  if (g_code.size == 0) return;
  const unsigned long left = g_forMs - min(g_forMs, static_cast<unsigned long>(millis() - g_sinceMs));
  page.timeLeft = static_cast<int>(static_cast<uint64_t>(left) * 1000U / g_forMs);
}
