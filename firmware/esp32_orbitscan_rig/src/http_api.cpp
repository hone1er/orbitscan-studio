// SPDX-License-Identifier: AGPL-3.0-or-later
#include "http_api.h"

#include <ArduinoJson.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <Update.h>
#include <WiFi.h>
#include <esp_system.h>
#include <math.h>
#include <mbedtls/sha256.h>
#include <stdlib.h>
#include <string.h>

#include "code_page.h"
#include "config.h"
#include "diagnostics.h"
#include "input_shaper.h"
#include "knob_ui.h"
#include "lcd_ui.h"
#include "motion_controller.h"
#include "ota_security.h"
#include "safety_interlocks.h"
#include "sweep_controller.h"

WebServer server(80);
DNSServer dnsServer;
static Preferences prefs;

// Persistent NVS-backed configuration (Core 1 only)
static String g_wifiSsid;
static String g_wifiPass;
static String g_hostname = ORBITSCAN_MDNS_HOST;
static String g_rigName = "";
static bool   g_apMode = false;
static char   g_apPassword[24] = {0};

// STA reconnect backoff state
static bool          g_mdnsStarted = false;
static unsigned long g_nextWifiRetryMs = 0;
static unsigned long g_wifiRetryBackoffMs = 5000UL;

// Deferred reboot timer (after Captive Portal Wi-Fi save)
static bool          g_pendingReboot = false;
static unsigned long g_rebootAtMs = 0;

static String sanitizeHostname(String raw) {
  raw.trim();
  raw.toLowerCase();
  if (raw.endsWith(".local")) {
    raw.remove(raw.length() - 6);
  }
  String out;
  out.reserve(raw.length());
  for (size_t i = 0; i < raw.length() && out.length() < 32; i++) {
    char c = raw[i];
    if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-') {
      out += c;
    }
  }
  while (out.startsWith("-")) out.remove(0, 1);
  while (out.endsWith("-")) out.remove(out.length() - 1);
  return out.length() > 0 ? out : String("orbitscan-rig");
}

static String normalizeCallbackUrl(String raw) {
  raw.trim();
  if (raw.length() == 0) return "";
  if (!raw.startsWith("http://") && !raw.startsWith("https://")) {
    return "";
  }
  while (raw.endsWith("/")) {
    raw.remove(raw.length() - 1);
  }
  if (!raw.endsWith("/api/rig/button-trigger")) {
    raw += "/api/rig/button-trigger";
  }
  return raw;
}

static String extractOriginFromUrl(const String& url) {
  int schemeIdx = url.indexOf("://");
  if (schemeIdx <= 0) return "";
  int slashIdx = url.indexOf('/', schemeIdx + 3);
  String origin = (slashIdx > 0) ? url.substring(0, slashIdx) : url;
  origin.trim();
  return origin;
}

static String htmlEscape(const String& s) {
  String out;
  out.reserve(s.length() + 16);
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '&') out += "&amp;";
    else if (c == '<') out += "&lt;";
    else if (c == '>') out += "&gt;";
    else if (c == '"') out += "&quot;";
    else if (c == '\'') out += "&#39;";
    else out += c;
  }
  return out;
}

static String sanitizeRigName(String raw) {
  String out;
  out.reserve(min(static_cast<size_t>(40), raw.length()));
  bool prevSpace = true;
  for (size_t i = 0; i < raw.length() && out.length() < 40; i++) {
    unsigned char c = static_cast<unsigned char>(raw[i]);
    if (c < 0x20 || c >= 0x7F) {
      c = ' ';
    }
    if (c == ' ') {
      if (!prevSpace) {
        out += ' ';
        prevSpace = true;
      }
    } else {
      out += static_cast<char>(c);
      prevSpace = false;
    }
  }
  out.trim();
  return out;
}

bool httpApiIsApMode() { return g_apMode; }
String httpApiWifiSsid() { return g_wifiSsid; }
int httpApiWifiRssi() { return (!g_apMode && WiFi.status() == WL_CONNECTED) ? WiFi.RSSI() : 0; }
String httpApiFullHostname() { return g_hostname + ".local"; }
String httpApiCurrentIpString() { return g_apMode ? WiFi.softAPIP().toString() : WiFi.localIP().toString(); }
String httpApiRigName() { return g_rigName; }
const char* httpApiSetupPassword() { return g_apPassword; }
bool httpApiPendingRebootDue() { return g_pendingReboot && static_cast<long>(millis() - g_rebootAtMs) >= 0; }

void httpApiRestart(bool intoSetup) {
  lcdTriggerBanner("Restarting", "One moment...", 5000UL, true);
  if (intoSetup) {
    prefs.begin("orbitscan", false);
    prefs.putBool("setup_once", true);
    prefs.end();
  }
  g_pendingReboot = true;
  g_rebootAtMs = millis() + 1400UL;
}

bool httpApiTakeSetupRequest() {
  prefs.begin("orbitscan", false);
  const bool asked = prefs.getBool("setup_once", false);
  if (asked) prefs.remove("setup_once");
  prefs.end();
  return asked;
}

// ===================== NVS CONFIGURATION STORAGE =====================
static void loadOrCreateApPassword() {
  prefs.begin("orbitscan", false);
  String stored = prefs.getString("ap_pass", "");
  if (stored.length() < 8) {
    // Hardware TRNG via esp_random() — completely independent of broadcast BSSID MAC!
    uint32_t r1 = esp_random();
    uint32_t r2 = esp_random();
    char buf[24];
    snprintf(buf, sizeof(buf), "OrbitScan-%04X%04X",
             static_cast<unsigned int>(r1 & 0xFFFFU), static_cast<unsigned int>(r2 & 0xFFFFU));
    stored = buf;
    prefs.putString("ap_pass", stored);
  }
  prefs.end();
  strlcpy(g_apPassword, stored.c_str(), sizeof(g_apPassword));
}

// OrbitScan Studio seals pairing codes for this key. To be called with the radio on, as above.
static void loadOrCreatePairingKey() {
  uint8_t secret[RIG_KEY_BYTES];
  prefs.begin("orbitscan", false);
  if (prefs.getBytes("pair_key", secret, sizeof(secret)) != sizeof(secret)) {
    esp_fill_random(secret, sizeof(secret));
    prefs.putBytes("pair_key", secret, sizeof(secret));
  }
  prefs.end();
  codePageSetKey(secret);
}

void loadConfigFromNvs() {
  prefs.begin("orbitscan", true);
  g_wifiSsid = prefs.getString("wifi_ssid", "");
  g_wifiPass = prefs.getString("wifi_pass", "");
  g_hostname = sanitizeHostname(prefs.getString("hostname", ORBITSCAN_MDNS_HOST));
  g_rigName = sanitizeRigName(prefs.getString("rig_name", ""));
  String tok = prefs.getString("auth_token", "");
  String cb = normalizeCallbackUrl(prefs.getString("cb_url", ""));
  String origin = prefs.getString("origin", "");
  g_motorType = prefs.getInt("motor_type", ORBITSCAN_DEFAULT_MOTOR_TYPE);
  g_interlock.elevMode = prefs.getInt("elev_mode", ORBITSCAN_DEFAULT_ELEV_MODE);
  if (g_interlock.elevMode != 0 && g_interlock.elevMode != 1) {
    g_interlock.elevMode = 0;
  }
  g_interlock.elevationGearRatio = clampElevationGearRatio(
      prefs.getFloat("elev_ratio", ORBITSCAN_DEFAULT_ELEVATION_GEAR_RATIO));
  g_interlock.elevDirInvert = prefs.getBool("elev_inv", false);
  lcdSetPrivacy(prefs.getBool("privacy", true));
  lcdSetScreen(prefs.getString("screen", "auto").c_str());
  g_menuSettings.photos = prefs.getInt("photos", 0);
  g_menuSettings.brightness = constrain(prefs.getInt("brightness", 100), MENU_BRIGHTNESS_MIN, 100);
  g_menuSettings.darkAfterMin = max(0, prefs.getInt("dark_after", 0));
  g_menuSettings.knobReversed = prefs.getBool("knob_rev", false);
  g_inputShaper.type = static_cast<orbitscan::ShaperType>(prefs.getUChar("shp_type", static_cast<uint8_t>(orbitscan::SHAPER_NONE)));
  g_inputShaper.ttFreqHz = prefs.getFloat("shp_tt_hz", 0.0f);
  g_inputShaper.elevFreqHz = prefs.getFloat("shp_el_hz", 0.0f);
  g_inputShaper.damping = prefs.getFloat("shp_zeta", orbitscan::SHAPER_DEFAULT_DAMPING);
  orbitscan::sanitizeShaperConfig(g_inputShaper);
  prefs.end();

  // Optional compile-time fallbacks from include/secrets.h (if NVS not configured)
  if (g_wifiSsid.length() == 0 && strlen(ORBITSCAN_WIFI_SSID) > 0 &&
      strcmp(ORBITSCAN_WIFI_SSID, "YOUR_WIFI_SSID") != 0) {
    g_wifiSsid = ORBITSCAN_WIFI_SSID;
    g_wifiPass = ORBITSCAN_WIFI_PASS;
  }
  if (tok.length() == 0 && strlen(ORBITSCAN_AUTH_TOKEN) > 0) {
    tok = ORBITSCAN_AUTH_TOKEN;
  }
  if (cb.length() == 0 && strlen(ORBITSCAN_STUDIO_CALLBACK_URL) > 0) {
    cb = normalizeCallbackUrl(ORBITSCAN_STUDIO_CALLBACK_URL);
  }
  if (origin.length() == 0 && strlen(ORBITSCAN_STUDIO_ORIGIN) > 0) {
    origin = extractOriginFromUrl(String(ORBITSCAN_STUDIO_ORIGIN));
  }
  if (origin.length() == 0 && cb.length() > 0) {
    origin = extractOriginFromUrl(cb);
  }
  if (g_motorType != 0 && g_motorType != 1) {
    g_motorType = 0;
  }

  lockState();
  strlcpy(g_shared.authToken, tok.c_str(), sizeof(g_shared.authToken));
  strlcpy(g_shared.studioCallbackUrl, cb.c_str(), sizeof(g_shared.studioCallbackUrl));
  strlcpy(g_shared.studioOrigin, origin.c_str(), sizeof(g_shared.studioOrigin));
  unlockState();
}

void saveConfigToNvs() {
  char tok[sizeof(g_shared.authToken)];
  char cb[sizeof(g_shared.studioCallbackUrl)];
  char origin[sizeof(g_shared.studioOrigin)];

  lockState();
  strlcpy(tok, g_shared.authToken, sizeof(tok));
  strlcpy(cb, g_shared.studioCallbackUrl, sizeof(cb));
  strlcpy(origin, g_shared.studioOrigin, sizeof(origin));
  unlockState();

  prefs.begin("orbitscan", false);
  prefs.putString("wifi_ssid", g_wifiSsid);
  prefs.putString("wifi_pass", g_wifiPass);
  prefs.putString("hostname", g_hostname);
  prefs.putString("rig_name", g_rigName);
  prefs.putString("auth_token", tok);
  prefs.putString("cb_url", cb);
  prefs.putString("origin", origin);
  prefs.putInt("motor_type", g_motorType);
  prefs.putInt("elev_mode", g_interlock.elevMode);
  prefs.putFloat("elev_ratio", clampElevationGearRatio(g_interlock.elevationGearRatio));
  prefs.putBool("elev_inv", g_interlock.elevDirInvert);
  prefs.putBool("privacy", lcdPrivacy());
  prefs.putString("screen", lcdScreen());
  prefs.putInt("photos", g_menuSettings.photos);
  prefs.putInt("brightness", g_menuSettings.brightness);
  prefs.putInt("dark_after", g_menuSettings.darkAfterMin);
  prefs.putBool("knob_rev", g_menuSettings.knobReversed);
  orbitscan::sanitizeShaperConfig(g_inputShaper);
  prefs.putUChar("shp_type", static_cast<uint8_t>(g_inputShaper.type));
  prefs.putFloat("shp_tt_hz", g_inputShaper.ttFreqHz);
  prefs.putFloat("shp_el_hz", g_inputShaper.elevFreqHz);
  prefs.putFloat("shp_zeta", g_inputShaper.damping);
  prefs.end();
}

// ===================== HTTP SERVER, CORS & CSRF HELPERS =====================
static void sendCorsHeaders(bool isMutating) {
  char allowedOrigin[sizeof(g_shared.studioOrigin)];
  lockState();
  strlcpy(allowedOrigin, g_shared.studioOrigin, sizeof(allowedOrigin));
  unlockState();

  if (allowedOrigin[0] != '\0') {
    String reqOrigin = server.header("Origin");
    if (reqOrigin.length() == 0 || reqOrigin == allowedOrigin) {
      server.sendHeader("Access-Control-Allow-Origin", allowedOrigin);
      server.sendHeader("Vary", "Origin");
    }
  } else if (!isMutating) {
    // Allow read-only discovery GET /status before studio_origin is paired; NEVER send '*' on mutating routes!
    server.sendHeader("Access-Control-Allow-Origin", "*");
  }
  server.sendHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
  server.sendHeader("Access-Control-Allow-Headers", "Content-Type, X-OrbitScan-Token, Authorization");
}

static void sendJsonError(int statusCode, const char* msg) {
  sendCorsHeaders(true);
  JsonDocument errDoc;
  errDoc["error"] = msg ? msg : "Request rejected";
  String out;
  serializeJson(errDoc, out);
  server.send(statusCode, "application/json", out);
}

static bool hasValidAuthHeader(bool* authConfiguredOut = nullptr) {
  char expected[sizeof(g_shared.authToken)];
  lockState();
  strlcpy(expected, g_shared.authToken, sizeof(expected));
  unlockState();

  bool configured = (expected[0] != '\0');
  if (authConfiguredOut != nullptr) {
    *authConfiguredOut = configured;
  }
  if (!configured) return true;

  String provided = server.header("X-OrbitScan-Token");
  if (provided.length() == 0) {
    String authz = server.header("Authorization");
    if (authz.startsWith("Bearer ")) {
      provided = authz.substring(7);
      provided.trim();
    }
  }
  return orbitscan::constantTimeStringEqual(
      provided.c_str(), provided.length(), expected, strlen(expected));
}

static bool requireAuth() {
  if (hasValidAuthHeader()) return true;
  sendCorsHeaders(true);
  server.send(401, "application/json", "{\"error\":\"Unauthorized\"}");
  return false;
}

static bool requireJsonContentType() {
  // Reject non-application/json POST bodies (blocks simple cross-site browser CSRF requests!)
  String ct = server.header("Content-Type");
  ct.trim();
  ct.toLowerCase();
  if (ct.startsWith("application/json")) {
    return true;
  }
  sendCorsHeaders(true);
  server.send(415, "application/json", "{\"error\":\"Content-Type must be application/json\"}");
  return false;
}

static void populateStatusJson(JsonDocument& doc, bool includePrivateFields) {
  char pending[sizeof(g_shared.pendingAction)];
  char cbUrl[sizeof(g_shared.studioCallbackUrl)];
  bool authReq = false;

  lockState();
  strlcpy(pending, g_shared.pendingAction, sizeof(pending));
  strlcpy(cbUrl, g_shared.studioCallbackUrl, sizeof(cbUrl));
  authReq = (g_shared.authToken[0] != '\0');
  unlockState();

  doc["online"] = true;
  doc["fw_version"] = FW_VERSION;
  doc["fw_version_code"] = FW_VERSION_CODE;
  doc["hostname"] = httpApiFullHostname();
  doc["rig_name"] = g_rigName;
  doc["motor_type"] = motorTypeName();
  doc["rig_profile"] = rigProfileName();
  doc["elev_mode"] = elevModeName();
  doc["elev_dir_invert"] = g_interlock.elevDirInvert;
  doc["arm_homed"] = g_interlock.armHomed;
  doc["home_switch_triggered"] = isHomeSwitchTriggered();
  doc["servo_travel_deg"] = SERVO_TRAVEL_DEG;
  doc["gear_ratio"] = GEAR_RATIO;
  doc["elevation_gear_ratio"] = roundf(g_interlock.elevationGearRatio * 100.0f) / 100.0f;
  doc["turntable_deg"] = roundf(currentTurntableDeg() * 100.0f) / 100.0f;
  doc["arm_deg"] = roundf(g_armDeg * 10.0f) / 10.0f;
  doc["led_mask"] = g_ledMask;
  doc["busy"] = isMotionActive();
  doc["sweep_active"] = isSweepActive();
  const char* swId = currentSweepId();
  if (swId != nullptr) {
    doc["sweep_id"] = swId;
  } else {
    doc["sweep_id"] = nullptr;
  }
  doc["sweep_supported"] = true;
  doc["led_sequence_supported"] = true;
  doc["led_sequence_active"] = isLedSequenceActive();
  doc["shaper_supported"] = true;
  JsonObject shaperObj = doc["input_shaper"].to<JsonObject>();
  shaperObj["type"] = orbitscan::shaperTypeToString(g_inputShaper.type);
  shaperObj["tt_freq_hz"] = roundf(g_inputShaper.ttFreqHz * 100.0f) / 100.0f;
  shaperObj["elev_freq_hz"] = roundf(g_inputShaper.elevFreqHz * 100.0f) / 100.0f;
  shaperObj["damping"] = roundf(g_inputShaper.damping * 1000.0f) / 1000.0f;
  doc["ip"] = httpApiCurrentIpString();
  doc["ap_mode"] = g_apMode;
  doc["rssi"] = g_apMode ? 0 : WiFi.RSSI();
  doc["uptime_s"] = static_cast<uint32_t>(millis() / 1000UL);
  doc["reset_reason"] = diagnosticsResetReasonString();
  doc["reset_reason_code"] = diagnosticsResetReasonCode();
  doc["button_pressed"] = !g_buttonStableState;
  doc["button_trigger_seq"] = g_buttonTriggerSeq.load();
  if (pending[0] != '\0') {
    doc["pending_action"] = pending;
  } else {
    doc["pending_action"] = nullptr;
  }
  doc["scan_photos"] = g_menuSettings.photos;
  doc["pairing_key"] = codePagePublicKey();
  doc["callback_configured"] = (cbUrl[0] != '\0');
  doc["auth_required"] = authReq;

  JsonObject displayObj = doc["display"].to<JsonObject>();
  displayObj["detected"] = lcdIsDetected();
  displayObj["type"] = lcdTypeName();
  if (lcdAddress() != 0) {
    char addrBuf[8];
    snprintf(addrBuf, sizeof(addrBuf), "0x%02x", static_cast<unsigned int>(lcdAddress()));
    displayObj["address"] = addrBuf;
  } else {
    displayObj["address"] = nullptr;
  }
  displayObj["privacy_mode"] = lcdPrivacy();
  displayObj["sda_pin"] = PIN_LCD_SDA;
  displayObj["scl_pin"] = PIN_LCD_SCL;
  displayObj["screen"] = lcdScreen();
  displayObj["knob_counts"] = knobCounts();
  if (lcdScreenInUse() != nullptr) {
    displayObj["title"] = lcdScreenInUse()->title;
    displayObj["answered"] = lcdScreenAnswers();
  }

  size_t otaPubKeyLen = 0;
  const uint8_t* otaPubKey = orbitscan::getCompiledOtaPublicKey(&otaPubKeyLen);
  JsonObject otaObj = doc["ota"].to<JsonObject>();
  otaObj["enabled"] = (otaPubKey != nullptr && otaPubKeyLen > 0);
  otaObj["partition"] = diagnosticsRunningPartitionLabel();
  otaObj["max_image_bytes"] = OTA_MAX_IMAGE_BYTES;
  otaObj["signing_domain"] = OTA_SIGNING_DOMAIN;

  // Never leak studio_callback_url to unauthenticated callers when auth is enabled (or on unauth /status)
  if (includePrivateFields && (!authReq || hasValidAuthHeader())) {
    doc["studio_callback_url"] = cbUrl;
  }
}

static void handleStatus() {
  bool authConfigured = false;
  bool authed = hasValidAuthHeader(&authConfigured);
  sendCorsHeaders(false);
  JsonDocument doc;
  populateStatusJson(doc, authConfigured && authed);
  String out;
  serializeJson(doc, out);
  server.send(200, "application/json", out);
}

static void handleStatusWithAck(bool acked, bool authenticated) {
  sendCorsHeaders(true);
  JsonDocument doc;
  populateStatusJson(doc, authenticated);
  doc["acked"] = acked;
  String out;
  serializeJson(doc, out);
  server.send(200, "application/json", out);
}

static void handleButtonAck() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendJsonError(400, "Invalid JSON");
    return;
  }

  uint32_t reqSeq = doc["seq"] | 0U;
  uint32_t curSeq = g_buttonTriggerSeq.load();
  bool acked = false;

  lockState();
  if (reqSeq == curSeq && g_shared.pendingAction[0] != '\0') {
    g_shared.pendingAction[0] = '\0';
    acked = true;
  }
  unlockState();

  handleStatusWithAck(acked, true);
}

static void handleConfig() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendJsonError(400, "Invalid JSON");
    return;
  }

  bool changed = false;
  bool motorChanged = false;

  if (doc["screen"].is<const char*>()) {
    if (!lcdSetScreen(doc["screen"].as<const char*>())) {
      sendJsonError(400, "This rig does not know that screen. GET /screens lists the ones it knows");
      return;
    }
    changed = true;
  }

  if (doc["studio_callback_url"].is<const char*>()) {
    String raw = doc["studio_callback_url"].as<const char*>();
    String norm = normalizeCallbackUrl(raw);
    if (raw.length() > 0 && norm.length() == 0) {
      sendJsonError(400, "studio_callback_url must start with http:// or https://");
      return;
    }
    String derivedOrigin = extractOriginFromUrl(norm);
    lockState();
    strlcpy(g_shared.studioCallbackUrl, norm.c_str(), sizeof(g_shared.studioCallbackUrl));
    if (derivedOrigin.length() > 0) {
      strlcpy(g_shared.studioOrigin, derivedOrigin.c_str(), sizeof(g_shared.studioOrigin));
    }
    unlockState();
    changed = true;
  }

  if (doc["studio_origin"].is<const char*>()) {
    String orig = extractOriginFromUrl(String(doc["studio_origin"].as<const char*>()));
    lockState();
    strlcpy(g_shared.studioOrigin, orig.c_str(), sizeof(g_shared.studioOrigin));
    unlockState();
    changed = true;
  }

  if (doc["auth_token"].is<const char*>()) {
    String tok = doc["auth_token"].as<const char*>();
    tok.trim();
    lockState();
    strlcpy(g_shared.authToken, tok.c_str(), sizeof(g_shared.authToken));
    unlockState();
    changed = true;
  }

  if (doc["motor_type"].is<const char*>()) {
    String mt = doc["motor_type"].as<const char*>();
    mt.toUpperCase();
    int newMotor = (mt == "NEMA17" || mt == "1") ? 1 : 0;
    if (newMotor != g_motorType) {
      g_motorType = newMotor;
      motorChanged = true;
      changed = true;
    }
  } else if (doc["motor_type"].is<int>()) {
    int newMotor = (doc["motor_type"].as<int>() == 1) ? 1 : 0;
    if (newMotor != g_motorType) {
      g_motorType = newMotor;
      motorChanged = true;
      changed = true;
    }
  }

  int requestedElevMode = g_interlock.elevMode;
  float requestedRatio = g_interlock.elevationGearRatio;
  bool requestedDirInvert = g_interlock.elevDirInvert;
  bool hasProfile = doc["rig_profile"].is<const char*>();
  bool hasElevMode = doc["elev_mode"].is<const char*>() || doc["elev_mode"].is<int>();
  bool hasRatio = doc["elevation_gear_ratio"].is<float>() || doc["elevation_gear_ratio"].is<int>();
  bool hasDirInvert = doc["elev_dir_invert"].is<bool>();

  if (hasProfile) {
    String prof = doc["rig_profile"].as<const char*>();
    prof.toLowerCase();
    if (prof == "xl_450" || prof == "xl") {
      requestedElevMode = 1;
      requestedRatio = ELEV_DEFAULT_XL_RATIO;
    } else {
      requestedElevMode = 0;
      requestedRatio = 1.0f;
    }
  }
  if (hasElevMode) {
    if (doc["elev_mode"].is<const char*>()) {
      String em = doc["elev_mode"].as<const char*>();
      em.toLowerCase();
      requestedElevMode = (em == "stepper" || em == "1") ? 1 : 0;
    } else {
      requestedElevMode = (doc["elev_mode"].as<int>() == 1) ? 1 : 0;
    }
    if (!hasRatio && !hasProfile) {
      requestedRatio = (requestedElevMode == 1) ? ELEV_DEFAULT_XL_RATIO : 1.0f;
    }
  }
  if (hasRatio) {
    requestedRatio = orbitscan::clampElevationGearRatioValue(doc["elevation_gear_ratio"].as<float>(), requestedElevMode);
  }
  if (hasDirInvert) {
    requestedDirInvert = doc["elev_dir_invert"].as<bool>();
  }

  bool driveChangeRequested = orbitscan::isDriveChangeRequested(
      g_interlock, requestedElevMode, requestedRatio, requestedDirInvert);
  if (driveChangeRequested) {
    bool confirmed = doc["confirm_hardware"].is<bool>() && doc["confirm_hardware"].as<bool>();
    orbitscan::InterlockResult cfgCheck = orbitscan::checkHardwareConfigChange(
        g_interlock, requestedElevMode, requestedRatio, requestedDirInvert, confirmed);
    if (!cfgCheck.allowed) {
      sendJsonError(cfgCheck.httpStatus, cfgCheck.error);
      return;
    }
    changeElevationDrive(requestedElevMode, requestedRatio, requestedDirInvert);
    changed = true;
  }

  if (doc["rig_name"].is<const char*>()) {
    String newName = sanitizeRigName(String(doc["rig_name"].as<const char*>()));
    if (newName != g_rigName) {
      g_rigName = newName;
      changed = true;
    }
  }

  if (doc["privacy_mode"].is<bool>() && doc["privacy_mode"].as<bool>() != lcdPrivacy()) {
    lcdSetPrivacy(!lcdPrivacy());
    changed = true;
  }

  // Optional Input Shaper configuration (does not require confirm_hardware, but blocked while moving).
  bool hasShaperObj = doc["input_shaper"].is<JsonObject>();
  bool hasFlatShaper = doc["shaper_type"].is<const char*>() ||
                       doc["shaper_tt_freq_hz"].is<float>() || doc["shaper_tt_freq_hz"].is<int>() ||
                       doc["shaper_elev_freq_hz"].is<float>() || doc["shaper_elev_freq_hz"].is<int>() ||
                       doc["shaper_damping"].is<float>() || doc["shaper_damping"].is<int>();
  if (hasShaperObj || hasFlatShaper) {
    if (isMotionActive()) {
      sendJsonError(409, "Cannot update input_shaper while motors are moving");
      return;
    }
    orbitscan::InputShaperConfig nextShaper = g_inputShaper;

    auto parseShaperFieldType = [&](JsonVariantConst v) -> bool {
      if (v.isNull()) return true;
      if (!v.is<const char*>()) {
        sendJsonError(400, "input_shaper.type must be 'none', 'zv', 'zvd', or 'ei'");
        return false;
      }
      orbitscan::ShaperType parsed = orbitscan::SHAPER_NONE;
      if (!orbitscan::parseShaperType(v.as<const char*>(), &parsed)) {
        sendJsonError(400, "input_shaper.type must be 'none', 'zv', 'zvd', or 'ei'");
        return false;
      }
      nextShaper.type = parsed;
      return true;
    };

    auto parseShaperFreq = [&](JsonVariantConst v, float* dst, const char* label) -> bool {
      if (v.isNull()) return true;
      if (!(v.is<float>() || v.is<int>() || v.is<double>())) {
        sendJsonError(400, label);
        return false;
      }
      float f = v.as<float>();
      if (!orbitscan::isValidShaperFreqHz(f)) {
        sendJsonError(400, label);
        return false;
      }
      *dst = f;
      return true;
    };

    auto parseShaperDamp = [&](JsonVariantConst v) -> bool {
      if (v.isNull()) return true;
      if (!(v.is<float>() || v.is<int>() || v.is<double>())) {
        sendJsonError(400, "input_shaper.damping must be between 0.01 and 0.35");
        return false;
      }
      float d = v.as<float>();
      if (!isfinite(d) || d < orbitscan::SHAPER_DAMPING_MIN || d > orbitscan::SHAPER_DAMPING_MAX) {
        sendJsonError(400, "input_shaper.damping must be between 0.01 and 0.35");
        return false;
      }
      nextShaper.damping = d;
      return true;
    };

    if (hasShaperObj) {
      JsonObjectConst shSrc = doc["input_shaper"].as<JsonObjectConst>();
      if (!parseShaperFieldType(shSrc["type"])) return;
      if (!parseShaperFreq(shSrc["tt_freq_hz"], &nextShaper.ttFreqHz,
                           "input_shaper.tt_freq_hz must be 0 or 1.0..60.0")) return;
      if (!parseShaperFreq(shSrc["elev_freq_hz"], &nextShaper.elevFreqHz,
                           "input_shaper.elev_freq_hz must be 0 or 1.0..60.0")) return;
      if (!parseShaperDamp(shSrc["damping"])) return;
    } else {
      if (!parseShaperFieldType(doc["shaper_type"])) return;
      if (!parseShaperFreq(doc["shaper_tt_freq_hz"], &nextShaper.ttFreqHz,
                           "shaper_tt_freq_hz must be 0 or 1.0..60.0")) return;
      if (!parseShaperFreq(doc["shaper_elev_freq_hz"], &nextShaper.elevFreqHz,
                           "shaper_elev_freq_hz must be 0 or 1.0..60.0")) return;
      if (!parseShaperDamp(doc["shaper_damping"])) return;
    }
    orbitscan::sanitizeShaperConfig(nextShaper);
    g_inputShaper = nextShaper;
    changed = true;
  }

  if (doc["hostname"].is<const char*>()) {
    String newHost = sanitizeHostname(doc["hostname"].as<const char*>());
    if (newHost != g_hostname) {
      g_hostname = newHost;
      if (!g_apMode && WiFi.status() == WL_CONNECTED) {
        MDNS.end();
        g_mdnsStarted = false;
        if (MDNS.begin(g_hostname.c_str())) {
          MDNS.addService("http", "tcp", 80);
          MDNS.addServiceTxt("http", "tcp", "product", "OrbitScan-AutoRig");
          MDNS.addServiceTxt("http", "tcp", "fw", FW_VERSION);
          g_mdnsStarted = true;
        }
      }
      changed = true;
    }
  }

  if (motorChanged) {
    g_interlock.stepperMoving = false;
    configureMotorPins();
  }
  if (changed) {
    saveConfigToNvs();
  }

  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

// Every screen this version knows, for the list in OrbitScan Studio
static void handleScreens() {
  sendCorsHeaders(false);
  JsonDocument doc;
  doc["screen"] = lcdScreen();
  JsonArray list = doc["screens"].to<JsonArray>();
  for (int i = 0; i < orbitscan::SCREEN_COUNT; i++) {
    JsonObject one = list.add<JsonObject>();
    one["id"] = orbitscan::SCREENS[i].id;
    one["title"] = orbitscan::SCREENS[i].title;
  }
  String out;
  serializeJson(doc, out);
  server.send(200, "application/json", out);
}

static void handleLeds() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendJsonError(400, "Invalid JSON");
    return;
  }
  if (doc["mask"].is<int>()) {
    stopLedSequenceAndLedsOff();
    applyLedMask(static_cast<uint8_t>(doc["mask"].as<int>()));
  } else if (doc["index"].is<int>()) {
    stopLedSequenceAndLedsOff();
    int idx = doc["index"].as<int>();
    applyLedMask((idx >= 0 && idx < 4) ? (1 << idx) : 0);
  } else if (doc["all"].is<bool>()) {
    stopLedSequenceAndLedsOff();
    applyLedMask(doc["all"].as<bool>() ? 0x0F : 0x00);
  }
  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

static void handleLedsSequence() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendJsonError(400, "Invalid JSON");
    return;
  }
  if (!doc["masks"].is<JsonArray>()) {
    sendJsonError(400, "masks array is required");
    return;
  }
  JsonArray masksArr = doc["masks"].as<JsonArray>();
  if (masksArr.size() == 0 || masksArr.size() > orbitscan::LED_SEQ_MAX_MASKS) {
    sendJsonError(400, "masks must contain 1..16 entries");
    return;
  }

  orbitscan::LedSequenceRequest req = {};
  req.maskCount = masksArr.size();
  size_t idx = 0;
  for (JsonVariant v : masksArr) {
    if (!v.is<int>()) {
      sendJsonError(400, "Each LED mask must be an integer in 0..15");
      return;
    }
    int m = v.as<int>();
    if (m < 0 || m > 15) {
      sendJsonError(400, "Each LED mask must be within 0..15");
      return;
    }
    req.masks[idx++] = static_cast<uint8_t>(m);
  }

  if (!doc["dwell_ms"].isNull() && !doc["dwell_ms"].is<int>()) {
    sendJsonError(400, "dwell_ms must be an integer");
    return;
  }
  if (!doc["settle_ms"].isNull() && !doc["settle_ms"].is<int>()) {
    sendJsonError(400, "settle_ms must be an integer");
    return;
  }
  if (!doc["repeat"].isNull() && !doc["repeat"].is<int>()) {
    sendJsonError(400, "repeat must be an integer");
    return;
  }
  if (!doc["one_hot"].isNull() && !doc["one_hot"].is<bool>()) {
    sendJsonError(400, "one_hot must be a boolean");
    return;
  }
  req.dwellMs = doc["dwell_ms"].is<int>() ? doc["dwell_ms"].as<int>() : 100;
  req.settleMs = doc["settle_ms"].is<int>() ? doc["settle_ms"].as<int>() : 0;
  req.repeat = doc["repeat"].is<int>() ? doc["repeat"].as<int>() : 1;
  req.oneHot = doc["one_hot"].is<bool>() ? doc["one_hot"].as<bool>() : true;

  orbitscan::InterlockResult res = startLedSequence(req);
  if (!res.allowed) {
    stopLedSequenceAndLedsOff();
    sendJsonError(res.httpStatus, res.error);
    return;
  }

  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  resp["mask_count"] = req.maskCount;
  resp["dwell_ms"] = req.dwellMs;
  resp["settle_ms"] = req.settleMs;
  resp["repeat"] = req.repeat;
  resp["one_hot"] = req.oneHot;
  resp["total_duration_ms"] = static_cast<uint32_t>(req.maskCount) *
                              static_cast<uint32_t>(req.repeat) *
                              static_cast<uint32_t>(req.dwellMs + req.settleMs);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

static void handleSweep() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendJsonError(400, "Invalid JSON");
    return;
  }

  orbitscan::SweepRequest req = {};
  if (doc["sweep_id"].is<const char*>()) {
    req.sweepId = doc["sweep_id"].as<const char*>();
  }
  if (doc["target_tt_deg"].is<float>() || doc["target_tt_deg"].is<int>()) {
    req.hasTargetTt = true;
    req.targetTtDeg = doc["target_tt_deg"].as<float>();
  }
  if (doc["delta_tt_deg"].is<float>() || doc["delta_tt_deg"].is<int>()) {
    req.hasDeltaTt = true;
    req.deltaTtDeg = doc["delta_tt_deg"].as<float>();
  }
  if (doc["arm_deg"].is<float>() || doc["arm_deg"].is<int>()) {
    req.hasArmDeg = true;
    req.armDeg = doc["arm_deg"].as<float>();
  }
  if (doc["speed_deg_s"].is<float>() || doc["speed_deg_s"].is<int>()) {
    req.hasSpeed = true;
    req.speedDegS = doc["speed_deg_s"].as<float>();
  }
  if (doc["accel_deg_s2"].is<float>() || doc["accel_deg_s2"].is<int>()) {
    req.hasAccel = true;
    req.accelDegS2 = doc["accel_deg_s2"].as<float>();
  }
  if (!doc["udp_port"].isNull()) {
    if (!doc["udp_port"].is<int>()) {
      sendJsonError(400, "udp_port must be an integer in [1024, 65535]");
      return;
    }
    req.hasUdpPort = true;
    req.udpPort = doc["udp_port"].as<int>();
  }

  // SECURITY: Always target authenticated HTTP caller IP only — never accept an arbitrary udp_host!
  IPAddress callerIp = server.client().remoteIP();
  orbitscan::SweepPlan plan = {};
  orbitscan::InterlockResult res = startContinuousSweep(req, callerIp, &plan);
  if (!res.allowed) {
    sendJsonError(res.httpStatus, res.error);
    return;
  }

  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  resp["sweep_id"] = plan.sweepId;
  resp["target_tt_deg"] = roundf(plan.targetTtDeg * 100.0f) / 100.0f;
  resp["delta_tt_deg"] = roundf(plan.deltaTtDeg * 100.0f) / 100.0f;
  resp["speed_deg_s"] = plan.speedDegS;
  resp["accel_deg_s2"] = plan.accelDegS2;
  resp["udp_port"] = plan.udpPort;
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

static void handleMove() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendJsonError(400, "Invalid JSON");
    return;
  }
  bool wantsProbe = doc["arm_probe_deg"].is<float>() || doc["arm_probe_deg"].is<int>();
  bool wantsArm = doc["arm_deg"].is<float>() || doc["arm_deg"].is<int>();

  orbitscan::InterlockResult comboCheck = orbitscan::checkMoveRequestCombination(wantsArm, wantsProbe);
  if (!comboCheck.allowed) {
    sendJsonError(comboCheck.httpStatus, comboCheck.error);
    return;
  }
  if (wantsArm) {
    orbitscan::InterlockResult armCheck = orbitscan::checkArmMoveAllowed(g_interlock);
    if (!armCheck.allowed) {
      sendJsonError(armCheck.httpStatus, armCheck.error);
      return;
    }
  }
  if (wantsProbe) {
    float probeDeg = doc["arm_probe_deg"].as<float>();
    orbitscan::InterlockResult probeCheck = orbitscan::checkArmProbeAllowed(g_interlock, probeDeg);
    if (!probeCheck.allowed) {
      sendJsonError(probeCheck.httpStatus, probeCheck.error);
      return;
    }
    startArmProbe(probeDeg);
  }
  if (wantsArm) {
    startArmMove(doc["arm_deg"].as<float>());
  }
  if (doc["turntable_deg"].is<float>() || doc["turntable_deg"].is<int>()) {
    float deg = constrain(doc["turntable_deg"].as<float>(), TURNTABLE_MIN_DEG, TURNTABLE_MAX_DEG);
    startTurntableMove(deg);
  }
  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

static void handleStep() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendJsonError(400, "Invalid JSON");
    return;
  }
  float delta = doc["delta_deg"] | 15.0f;
  delta = constrain(delta, -STEP_DELTA_MAX_DEG, STEP_DELTA_MAX_DEG);
  startTurntableMove(currentTurntableDeg() + delta);
  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

static void handleHome() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  goToStart();
  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

static void handleZero() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  zeroTurntablePosition();
  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

static void handleStop() {
  // Intentionally unauthenticated emergency stop (e-stop): stopping motion is always safe!
  // In XL stepper mode, keep PIN_ELEV_EN LOW (holding torque) so the 415 mm arm never drops!
  emergencyStopImmediate();
  lcdTriggerBanner("STOPPED!", "E-Stop Activated", 4000UL, true);
  sendCorsHeaders(false);
  JsonDocument resp;
  populateStatusJson(resp, false);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

static void handleDisplay() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendJsonError(400, "Invalid JSON");
    return;
  }

  const char* rawLine1 = doc["line1"].is<const char*>() ? doc["line1"].as<const char*>() : "";
  const char* rawLine2 = doc["line2"].is<const char*>() ? doc["line2"].as<const char*>() : "";
  bool backlight = doc["backlight"].is<bool>() ? doc["backlight"].as<bool>() : true;
  float ttlSec = 0.0f;
  if (doc["ttl_s"].is<float>() || doc["ttl_s"].is<int>()) {
    ttlSec = doc["ttl_s"].as<float>();
  }

  char clean1[17];
  char clean2[17];
  lcdSetOverride(rawLine1, rawLine2, backlight, ttlSec, clean1, clean2);

  sendCorsHeaders(true);
  JsonDocument resp;
  resp["ok"] = true;
  resp["detected"] = lcdIsDetected();
  if (lcdAddress() != 0) {
    char addrBuf[8];
    snprintf(addrBuf, sizeof(addrBuf), "0x%02x", static_cast<unsigned int>(lcdAddress()));
    resp["address"] = addrBuf;
  } else {
    resp["address"] = nullptr;
  }
  resp["line1"] = clean1;
  resp["line2"] = clean2;
  resp["backlight"] = backlight;
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

// Studio's answer when someone asks for a pairing code at the rig. SECURITY.md has the details.
static void handlePairingCode() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendJsonError(400, "Invalid JSON");
    return;
  }

  const PairingAnswer answer = {doc["request"] | 0U,      doc["key"] | "",   doc["sealed"] | "",
                                doc["expires_in_s"] | 0U, doc["line1"] | "", doc["line2"] | ""};
  if (!codePageTake(answer)) {
    sendJsonError(409, "Nobody at the rig is waiting for this, or it cannot be used on this rig");
    return;
  }
  sendCorsHeaders(true);
  server.send(200, "application/json", "{\"ok\":true}");
}

// ===================== SIGNED LAN OTA ENDPOINT (POST /ota) =====================
struct OtaUploadSession {
  bool sawUpload = false;
  bool active = false;
  bool shaInitialized = false;
  bool succeeded = false;
  int errorStatus = 0;
  char errorMsg[160] = {0};
  uint32_t bytesWritten = 0;
  orbitscan::OtaManifest manifest = {};
  mbedtls_sha256_context shaCtx = {};
};
static OtaUploadSession g_ota;

static void otaResetSession() {
  if (g_ota.shaInitialized) {
    mbedtls_sha256_free(&g_ota.shaCtx);
    g_ota.shaInitialized = false;
  }
  g_ota.sawUpload = false;
  g_ota.active = false;
  g_ota.succeeded = false;
  g_ota.errorStatus = 0;
  g_ota.errorMsg[0] = '\0';
  g_ota.bytesWritten = 0;
  g_ota.manifest = orbitscan::OtaManifest{};
}

static void otaFail(int status, const char* msg) {
  if (g_ota.active) {
    Update.abort();
    g_ota.active = false;
  }
  if (g_ota.shaInitialized) {
    mbedtls_sha256_free(&g_ota.shaCtx);
    g_ota.shaInitialized = false;
  }
  if (g_ota.errorStatus == 0) {
    g_ota.errorStatus = status;
    strlcpy(g_ota.errorMsg, msg ? msg : "OTA rejected", sizeof(g_ota.errorMsg));
  }
  // Never release ELEV_EN during OTA abort/reject so an energized XL arm stays safely held!
  if (g_interlock.elevMode == 1 && !g_interlock.elevEnHigh) {
    digitalWrite(PIN_ELEV_EN, LOW);
  }
}

static bool parseOtaUint32(const String& raw, uint32_t* outVal) {
  String s = raw;
  s.trim();
  if (s.length() == 0 || s.length() > 10) return false;
  for (size_t i = 0; i < s.length(); i++) {
    if (s[i] < '0' || s[i] > '9') return false;
  }
  unsigned long long v = strtoull(s.c_str(), nullptr, 10);
  if (v > 0xFFFFFFFFULL) return false;
  *outVal = static_cast<uint32_t>(v);
  return true;
}

static orbitscan::InterlockResult evaluateOtaPreflight(orbitscan::OtaManifest* manifestOut) {
  size_t pubKeyLen = 0;
  const uint8_t* pubKey = orbitscan::getCompiledOtaPublicKey(&pubKeyLen);

  bool authConfigured = false;
  bool validAuth = hasValidAuthHeader(&authConfigured);
  // Require an explicitly configured & verified auth token for OTA (never allow open-LAN OTA!)
  bool otaAuthed = authConfigured && validAuth;

  String confirmRaw = server.header("X-OrbitScan-Confirm-Hardware");
  bool confirmed = orbitscan::isExactConfirmHardwareTrue(confirmRaw.c_str());

  orbitscan::OtaGateInput gate = {};
  gate.authenticated = otaAuthed;
  gate.confirmHardware = confirmed;
  gate.otaPublicKeyConfigured = (pubKey != nullptr && pubKeyLen > 0);
  gate.interlock = g_interlock;
  gate.armParked = orbitscan::isArmParkedForOta(g_interlock, g_armDeg);

  orbitscan::InterlockResult gateRes = orbitscan::canStartOta(gate);
  if (!gateRes.allowed) return gateRes;

  orbitscan::OtaManifest mf = {};
  if (!parseOtaUint32(server.header("X-OrbitScan-OTA-Version-Code"), &mf.versionCode)) {
    return orbitscan::InterlockResult{false, 400, "Missing or invalid X-OrbitScan-OTA-Version-Code header"};
  }
  String verStr = server.header("X-OrbitScan-OTA-Version");
  verStr.trim();
  if (verStr.length() == 0 || verStr.length() >= sizeof(mf.versionStr)) {
    return orbitscan::InterlockResult{false, 400, "Missing or oversized X-OrbitScan-OTA-Version header"};
  }
  strlcpy(mf.versionStr, verStr.c_str(), sizeof(mf.versionStr));

  if (!parseOtaUint32(server.header("X-OrbitScan-OTA-Size"), &mf.imageSize)) {
    return orbitscan::InterlockResult{false, 400, "Missing or invalid X-OrbitScan-OTA-Size header"};
  }
  String shaStr = server.header("X-OrbitScan-OTA-SHA256");
  shaStr.trim();
  if (shaStr.length() != 64) {
    return orbitscan::InterlockResult{false, 400, "X-OrbitScan-OTA-SHA256 must be exactly 64 hex characters"};
  }
  strlcpy(mf.sha256Hex, shaStr.c_str(), sizeof(mf.sha256Hex));

  String sigStr = server.header("X-OrbitScan-OTA-Signature");
  sigStr.trim();
  if (sigStr.length() == 0 || sigStr.length() >= sizeof(mf.signatureHex)) {
    return orbitscan::InterlockResult{false, 400, "Missing or oversized X-OrbitScan-OTA-Signature header"};
  }
  strlcpy(mf.signatureHex, sigStr.c_str(), sizeof(mf.signatureHex));

  // Verify manifest bounds, anti-rollback, AND ECDSA P-256 signature BEFORE erasing flash!
  orbitscan::InterlockResult sigRes = orbitscan::verifyOtaManifestSignature(
      mf,
      FW_VERSION_CODE,
      OTA_MAX_IMAGE_BYTES,
      pubKey,
      pubKeyLen,
      orbitscan::verifyEcdsaP256MbedTls);
  if (!sigRes.allowed) return sigRes;

  if (manifestOut != nullptr) {
    *manifestOut = mf;
  }
  return orbitscan::InterlockResult{true, 200, nullptr};
}

static void handleOtaUpload() {
  HTTPUpload& upload = server.upload();
  if (upload.status == UPLOAD_FILE_START) {
    if (g_ota.sawUpload) {
      // Reject multi-file multipart uploads so a second part can never clobber in-progress OTA state!
      otaFail(400, "Only one firmware file part is allowed on POST /ota");
      return;
    }
    otaResetSession();
    g_ota.sawUpload = true;

    orbitscan::InterlockResult pre = evaluateOtaPreflight(&g_ota.manifest);
    if (!pre.allowed) {
      otaFail(pre.httpStatus, pre.error);
      return;
    }

    // Release turntable coils safely before erasing inactive OTA slot (keeps ELEV_EN held!)
    releaseStepperCoils();
    lcdShowImmediate("Signed OTA...", g_ota.manifest.versionStr);

    mbedtls_sha256_init(&g_ota.shaCtx);
    if (mbedtls_sha256_starts_ret(&g_ota.shaCtx, 0) != 0) {
      mbedtls_sha256_free(&g_ota.shaCtx);
      otaFail(500, "Failed to initialize SHA-256 context");
      return;
    }
    g_ota.shaInitialized = true;

    if (!Update.begin(g_ota.manifest.imageSize, U_FLASH)) {
      otaFail(500, "Update.begin failed on inactive OTA partition");
      return;
    }
    g_ota.active = true;
  } else if (upload.status == UPLOAD_FILE_WRITE) {
    if (!g_ota.active) return;
    diagnosticsFeedWatchdog();
    if (upload.currentSize > g_ota.manifest.imageSize ||
        g_ota.bytesWritten > (g_ota.manifest.imageSize - upload.currentSize)) {
      otaFail(400, "OTA payload exceeded declared X-OrbitScan-OTA-Size");
      return;
    }
    if (mbedtls_sha256_update_ret(&g_ota.shaCtx, upload.buf, upload.currentSize) != 0) {
      otaFail(500, "SHA-256 update failed during OTA stream");
      return;
    }
    size_t written = Update.write(upload.buf, upload.currentSize);
    if (written != upload.currentSize) {
      otaFail(500, "Flash write failed during OTA stream");
      return;
    }
    g_ota.bytesWritten += static_cast<uint32_t>(written);
  } else if (upload.status == UPLOAD_FILE_END) {
    if (!g_ota.active) return;
    diagnosticsFeedWatchdog();
    if (g_ota.bytesWritten != g_ota.manifest.imageSize) {
      otaFail(400, "OTA byte count mismatch against X-OrbitScan-OTA-Size");
      return;
    }

    uint8_t digest[32];
    if (mbedtls_sha256_finish_ret(&g_ota.shaCtx, digest) != 0) {
      otaFail(500, "SHA-256 finalization failed");
      return;
    }
    mbedtls_sha256_free(&g_ota.shaCtx);
    g_ota.shaInitialized = false;

    static const char kHexChars[] = "0123456789abcdef";
    char actualHex[65];
    for (int i = 0; i < 32; i++) {
      actualHex[i * 2] = kHexChars[(digest[i] >> 4) & 0x0F];
      actualHex[i * 2 + 1] = kHexChars[digest[i] & 0x0F];
    }
    actualHex[64] = '\0';

    size_t pubKeyLen = 0;
    const uint8_t* pubKey = orbitscan::getCompiledOtaPublicKey(&pubKeyLen);
    orbitscan::InterlockResult finalCheck = orbitscan::verifyOtaImageAndSignature(
        g_ota.manifest,
        actualHex,
        FW_VERSION_CODE,
        OTA_MAX_IMAGE_BYTES,
        pubKey,
        pubKeyLen,
        orbitscan::verifyEcdsaP256MbedTls);
    if (!finalCheck.allowed) {
      otaFail(finalCheck.httpStatus, finalCheck.error);
      return;
    }

    // Use strict size enforcement (`evenIfRemaining = false`) inside Arduino Update
    if (!Update.end(false)) {
      otaFail(500, "Update.end failed while activating OTA partition");
      return;
    }
    g_ota.active = false;
    g_ota.succeeded = true;
    lcdShowImmediate("OTA Verified!", "Rebooting...");
  } else if (upload.status == UPLOAD_FILE_ABORTED) {
    otaFail(400, "OTA upload aborted by client");
    otaResetSession();
  }
}

static void handleOtaFinish() {
  if (!g_ota.sawUpload) {
    orbitscan::OtaManifest mf = {};
    orbitscan::InterlockResult pre = evaluateOtaPreflight(&mf);
    if (!pre.allowed) {
      sendJsonError(pre.httpStatus, pre.error);
      return;
    }
    sendJsonError(400, "Multipart firmware file upload required on POST /ota");
    return;
  }

  if (!g_ota.succeeded) {
    int code = g_ota.errorStatus != 0 ? g_ota.errorStatus : 400;
    const char* msg = g_ota.errorMsg[0] != '\0' ? g_ota.errorMsg : "OTA update failed";
    otaResetSession();
    sendJsonError(code, msg);
    return;
  }

  JsonDocument resp;
  resp["ok"] = true;
  resp["rebooting"] = true;
  resp["version"] = g_ota.manifest.versionStr;
  resp["version_code"] = g_ota.manifest.versionCode;
  resp["size"] = g_ota.manifest.imageSize;
  resp["sha256"] = g_ota.manifest.sha256Hex;
  otaResetSession();

  sendCorsHeaders(true);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);

  httpApiRestart(false);
}

// ===================== SOFTAP CAPTIVE PORTAL SETUP UI =====================
static void handleSetupPage() {
  if (!g_apMode && !requireAuth()) return;

  char cbUrl[sizeof(g_shared.studioCallbackUrl)];
  bool hasToken = false;
  lockState();
  strlcpy(cbUrl, g_shared.studioCallbackUrl, sizeof(cbUrl));
  hasToken = (g_shared.authToken[0] != '\0');
  unlockState();

  String modeLabel = g_apMode
      ? "Setup Mode (WPA2 AP: OrbitScan-Rig-Setup &middot; 192.168.4.1)"
      : ("Connected to LAN &middot; " + httpApiCurrentIpString() + " (" + httpApiFullHostname() + ")");

  String html;
  html.reserve(3000);
  html += F("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>OrbitScan AutoRig Setup</title>"
            "<style>"
            "body{margin:0;font-family:-apple-system,BlinkMacSystemFont,system-ui,sans-serif;"
            "background:#0f172a;color:#e2e8f0;padding:20px;display:flex;justify-content:center;}"
            ".card{width:100%;max-width:440px;background:#1e293b;border:1px solid #334155;"
            "border-radius:16px;padding:22px;box-shadow:0 16px 40px rgba(0,0,0,.35);}"
            "h1{margin:0 0 6px;font-size:20px;color:#f8fafc;}"
            ".sub{margin:0 0 18px;font-size:13px;color:#94a3b8;}"
            "label{display:block;font-size:12px;font-weight:600;color:#cbd5e1;margin:12px 0 5px;}"
            "input,select{width:100%;box-sizing:border-box;padding:10px 12px;border-radius:10px;"
            "border:1px solid #475569;background:#0f172a;color:#f8fafc;font-size:14px;}"
            "button{margin-top:18px;width:100%;padding:12px;border:0;border-radius:10px;"
            "background:#0ea5b7;color:#082f49;font-weight:700;font-size:15px;cursor:pointer;}"
            ".hint{margin-top:12px;font-size:11px;color:#94a3b8;line-height:1.45;}"
            ".pill{display:inline-block;padding:3px 9px;border-radius:999px;background:#0f172a;"
            "border:1px solid #334155;font-size:11px;color:#38bdf8;margin-bottom:12px;}"
            "</style></head><body><div class='card'>"
            "<span class='pill'>OrbitScan AutoRig Firmware v");
  html += FW_VERSION;
  html += F("</span><h1>Wi-Fi &amp; Rig Setup</h1><p class='sub'>");
  html += modeLabel;
  html += F("</p><form method='POST' action='/setup'>"
            "<label>Wi-Fi Network Name (SSID)</label>"
            "<input name='ssid' required maxlength='63' value='");
  html += htmlEscape(g_wifiSsid);
  html += F("' placeholder='Enter 2.4 GHz Wi-Fi SSID'>"
            "<label>Wi-Fi Password</label>"
            "<input name='pass' type='password' maxlength='63' placeholder='Leave blank to keep existing password'>"
            "<label>Turntable Motor Type</label>"
            "<select name='motor'>"
            "<option value='0'");
  if (g_motorType == 0) html += F(" selected");
  html += F(">28BYJ-48 (5V) + ULN2003 (Standard Build)</option><option value='1'");
  if (g_motorType == 1) html += F(" selected");
  html += F(">NEMA 17 (1.8&deg;) + TMC2209 (Silent Pro Build, EN=GPIO23)</option></select>"
            "<label>Rig Edition &amp; Elevation Drive</label>"
            "<select name='elev_preset'>"
            "<option value='servo:1.0'");
  if (g_interlock.elevMode == 0) html += F(" selected");
  html += F(">AutoRig Compact 202mm (DS3235 Servo 1:1 &middot; GPIO 18)</option>"
            "<option value='stepper:10.0'");
  if (g_interlock.elevMode == 1 && fabsf(g_interlock.elevationGearRatio - 10.0f) < 1.5f) html += F(" selected");
  html += F(">AutoRig XL 450mm (Planetary NEMA 17 MG10 / PG10 10:1 + TMC2209 #2)</option>"
            "<option value='stepper:13.73'");
  if (g_interlock.elevMode == 1 && g_interlock.elevationGearRatio >= 11.5f && g_interlock.elevationGearRatio < 17.0f) html += F(" selected");
  html += F(">AutoRig XL 450mm (Planetary NEMA 17 PG14 13.73:1 + TMC2209 #2)</option>"
            "<option value='stepper:5.18'");
  if (g_interlock.elevMode == 1 && g_interlock.elevationGearRatio < 8.5f) html += F(" selected");
  html += F(">AutoRig XL 450mm (Planetary NEMA 17 PG5 5.18:1 + TMC2209 #2)</option>"
            "<option value='stepper:19.2'");
  if (g_interlock.elevMode == 1 && g_interlock.elevationGearRatio >= 17.0f && g_interlock.elevationGearRatio < 19.6f) html += F(" selected");
  html += F(">AutoRig XL 450mm (Planetary NEMA 17 PG19 19.2:1 + TMC2209 #2)</option>"
            "<option value='stepper:20.0'");
  if (g_interlock.elevMode == 1 && g_interlock.elevationGearRatio >= 19.6f) html += F(" selected");
  html += F(">AutoRig XL 450mm (Planetary NEMA 17 MG20 20:1 + TMC2209 #2, recommended)</option></select>"
            "<label style='display:flex;align-items:center;gap:8px;margin-top:12px;cursor:pointer'>"
            "<input type='checkbox' name='elev_inv' value='1' style='width:auto;margin:0'");
  if (g_interlock.elevDirInvert) html += F(" checked");
  html += F("> Invert Elevation Stepper Direction (AutoRig XL coil polarity)</label>"
            "<label>mDNS Hostname</label>"
            "<input name='host' maxlength='32' value='");
  html += htmlEscape(g_hostname);
  html += F("' placeholder='orbitscan-rig'>"
            "<label>Screen</label>"
            "<select name='screen'>"
            "<option value='auto'");
  if (strcmp(lcdScreen(), "auto") == 0) html += F(" selected");
  html += F(">Find it automatically (recommended)</option>");
  for (int i = 0; i < orbitscan::SCREEN_COUNT; i++) {
    html += F("<option value='");
    html += orbitscan::SCREENS[i].id;
    html += strcmp(lcdScreen(), orbitscan::SCREENS[i].id) == 0 ? F("' selected>") : F("'>");
    html += orbitscan::SCREENS[i].title;
    html += F("</option>");
  }
  html += F("<option value='off'");
  if (strcmp(lcdScreen(), "off") == 0) html += F(" selected");
  html += F(">None, or only the small 1602 text display</option></select>"
            "<label>Privacy Mode</label>"
            "<select name='privacy'>"
            "<option value='1'");
  if (lcdPrivacy()) html += F(" selected");
  html += F(">On: the rig's display hides the Wi-Fi details until someone asks for them</option>"
            "<option value='0'");
  if (!lcdPrivacy()) html += F(" selected");
  html += F(">Off: always show Wi-Fi name and address</option></select>"
            "<label>Optional API Token (X-OrbitScan-Token)</label>"
            "<input name='token' type='password' maxlength='64' placeholder='");
  html += hasToken ? F("Token set — leave blank to keep existing") : F("Optional shared secret (leave blank for open LAN)");
  html += F("'><label>Optional OrbitScan Studio Callback URL</label>"
            "<input name='cb' maxlength='200' value='");
  html += htmlEscape(String(cbUrl));
  html += F("' placeholder='https://your-studio-host:8443/api/rig/button-trigger'>"
            "<label style='display:flex;align-items:center;gap:8px;margin-top:14px;cursor:pointer'>"
            "<input type='checkbox' ");
  html += SETUP_CONFIRM_HARDWARE_ATTR;
  html += F(" value='true' style='width:auto;margin:0'");
  if (g_apMode) html += F(" checked");
  html += F("> Confirm motor type, elevation drive &amp; direction match physical rig</label>");
  if (!g_apMode) {
    html += F("<label>Current API Token (required to save over LAN)</label>"
              "<input id='lan_auth_token' type='password' maxlength='64' placeholder='Enter current X-OrbitScan-Token'>"
              "<div id='setup_msg' class='hint' style='color:#fca5a5'></div>");
  }
  html += F("<button type='submit'>Save to Flash &amp; Reboot</button>"
            "</form>");
  if (!g_apMode) {
    html += F("<script>"
              "document.querySelector('form').addEventListener('submit', async function(ev){"
              "ev.preventDefault(); const f=ev.target; const msg=document.getElementById('setup_msg');"
              "const tok=(document.getElementById('lan_auth_token').value||'').trim();"
              "const body=new URLSearchParams(new FormData(f));"
              "try{const r=await fetch('/setup',{method:'POST',headers:tok?{'X-OrbitScan-Token':tok}:{},body:body});"
              "const t=await r.text(); msg.style.color=r.ok?'#86efac':'#fca5a5'; msg.textContent=t;}"
              "catch(e){msg.style.color='#fca5a5'; msg.textContent='Save failed: '+e;}"
              "});</script>");
  }
  html += F("<p class='hint'>Start Scan button (GPIO 27): short press (&lt;1.2s) starts 360&deg; scan, "
            "or does what is highlighted on the rig's screen; "
            "long press (&ge;1.5s) stops the motors; hold &ge;2s during power-on to re-enter Setup AP.</p></div></body></html>");

  server.send(200, "text/html", html);
}

static void handleSetupSave() {
  // SECURITY (#13): On LAN (non-AP mode), NEVER allow unauthenticated /setup modification!
  if (!g_apMode) {
    bool hasToken = false;
    lockState();
    hasToken = (g_shared.authToken[0] != '\0');
    unlockState();
    if (!hasToken) {
      server.send(403, "text/plain",
                  "Refused: LAN /setup changes require a configured API token. "
                  "Hold GPIO 27 >=2s during power-on to enter local Setup AP mode.");
      return;
    }
    if (!requireAuth()) return;
    bool hwChanged = server.hasArg("motor") || server.hasArg("elev_preset") ||
                     server.hasArg("elev_ratio") || server.hasArg("elev_inv");
    if (hwChanged) {
      String conf = server.arg("confirm_hardware");
      conf.toLowerCase();
      if (conf != "true" && conf != "1") {
        server.send(400, "text/plain",
                    "Refused: changing motor or elevation settings over LAN requires confirm_hardware=true.");
        return;
      }
    }
  }

  String ssid = server.arg("ssid");
  ssid.trim();
  if (ssid.length() == 0) {
    server.send(400, "text/plain", "Wi-Fi SSID is required.");
    return;
  }

  g_wifiSsid = ssid;
  if (server.hasArg("pass") && server.arg("pass").length() > 0) {
    g_wifiPass = server.arg("pass");
  }
  if (server.hasArg("motor")) {
    g_motorType = (server.arg("motor") == "1") ? 1 : 0;
  }
  if (server.hasArg("elev_preset")) {
    String ep = server.arg("elev_preset");
    int sep = ep.indexOf(':');
    if (sep > 0) {
      String modeStr = ep.substring(0, sep);
      float ratioVal = ep.substring(sep + 1).toFloat();
      g_interlock.elevMode = (modeStr == "stepper") ? 1 : 0;
      g_interlock.elevationGearRatio = clampElevationGearRatio(ratioVal);
    }
  } else if (server.hasArg("elev_ratio")) {
    g_interlock.elevationGearRatio = clampElevationGearRatio(server.arg("elev_ratio").toFloat());
    g_interlock.elevMode = (g_interlock.elevationGearRatio >= 4.5f) ? 1 : 0;
  }
  g_interlock.elevDirInvert = server.hasArg("elev_inv") &&
                              (server.arg("elev_inv") == "1" || server.arg("elev_inv") == "true" || server.arg("elev_inv") == "on");
  if (server.hasArg("host")) {
    g_hostname = sanitizeHostname(server.arg("host"));
  }
  if (server.hasArg("screen")) {
    lcdSetScreen(server.arg("screen").c_str());
  }
  if (server.hasArg("privacy")) {
    lcdSetPrivacy(server.arg("privacy") != "0");
  }

  // SECURITY: Never clear an existing auth_token when a blank token is submitted in /setup!
  if (server.hasArg("token")) {
    String tok = server.arg("token");
    tok.trim();
    if (tok.length() > 0) {
      lockState();
      strlcpy(g_shared.authToken, tok.c_str(), sizeof(g_shared.authToken));
      unlockState();
    }
  }
  if (server.hasArg("cb")) {
    String norm = normalizeCallbackUrl(server.arg("cb"));
    String orig = extractOriginFromUrl(norm);
    lockState();
    strlcpy(g_shared.studioCallbackUrl, norm.c_str(), sizeof(g_shared.studioCallbackUrl));
    if (orig.length() > 0) {
      strlcpy(g_shared.studioOrigin, orig.c_str(), sizeof(g_shared.studioOrigin));
    }
    unlockState();
  }

  saveConfigToNvs();
  triggerStatusBlink(3, 90UL);

  String resp = "<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;padding:32px;text-align:center;}</style>"
                "</head><body><h2>Saved! Rebooting OrbitScan AutoRig...</h2><p>Connect back to <b>" +
                htmlEscape(g_wifiSsid) + "</b> and open OrbitScan Studio to auto-discover <b>http://" +
                htmlEscape(httpApiFullHostname()) + "</b>.</p></body></html>";
  server.send(200, "text/html", resp);

  httpApiRestart(false);
}

// ===================== WI-FI, SOFTAP & mDNS LIFECYCLE =====================
bool isBootPortalButtonHeld() {
  if (digitalRead(PIN_START_BUTTON) != LOW) {
    return false;
  }
  Serial.println("[Boot] GPIO 27 held LOW — hold 2.0s to enter SoftAP Setup Mode...");
  unsigned long t0 = millis();
  while (static_cast<unsigned long>(millis() - t0) < BTN_BOOT_PORTAL_MS) {
    digitalWrite(PIN_STATUS_LED, ((millis() / 100UL) % 2) ? HIGH : LOW);
    if (digitalRead(PIN_START_BUTTON) != LOW) {
      digitalWrite(PIN_STATUS_LED, LOW);
      return false;
    }
    diagnosticsFeedWatchdog();
    delay(25);
  }
  digitalWrite(PIN_STATUS_LED, LOW);
  return true;
}

static void startSoftApPortal() {
  g_apMode = true;
  WiFi.disconnect(true);
  delay(100);
  WiFi.mode(WIFI_AP);
  // Call AFTER WiFi.mode(WIFI_AP) so RF radio is active and esp_random() uses hardware TRNG entropy
  loadOrCreateApPassword();
  // WPA2-protected per-device setup AP using hardware-TRNG NVS password (never an open AP!)
  WiFi.softAP(SETUP_AP_SSID, g_apPassword);
  delay(150);
  IPAddress apIp = WiFi.softAPIP();
  dnsServer.start(DNS_PORT, "*", apIp);
  lcdShowImmediate("OrbitScan-Rig", apIp.toString().c_str());
  Serial.printf("\n[Wi-Fi] WPA2 SoftAP Setup Portal active -> SSID: %s | Password: %s | URL: http://%s\n",
                SETUP_AP_SSID, g_apPassword, apIp.toString().c_str());
}

static void startMdnsService() {
  if (g_mdnsStarted) return;
  if (MDNS.begin(g_hostname.c_str())) {
    MDNS.addService("http", "tcp", 80);
    MDNS.addServiceTxt("http", "tcp", "product", "OrbitScan-AutoRig");
    MDNS.addServiceTxt("http", "tcp", "fw", FW_VERSION);
    g_mdnsStarted = true;
    Serial.printf("[mDNS] Active: http://%s\n", httpApiFullHostname().c_str());
  }
}

void connectWifiOrPortal(bool forcePortal) {
  if (forcePortal || g_wifiSsid.length() == 0) {
    Serial.println(forcePortal
                       ? "[Wi-Fi] Setup asked for (button held >=2s, or menu) -> launching WPA2 SoftAP Setup Portal."
                       : "[Wi-Fi] No Wi-Fi SSID in NVS -> launching WPA2 SoftAP Setup Portal.");
    startSoftApPortal();
    return;
  }

  g_apMode = false;
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);  // Always listen. With power saving, some routers lose most messages that go to the rig.
  WiFi.setAutoReconnect(true);
  WiFi.setHostname(g_hostname.c_str());
  WiFi.begin(g_wifiSsid.c_str(), g_wifiPass.c_str());
  lcdShowImmediate("Connecting WiFi", lcdPrivacy() ? "Please wait..." : g_wifiSsid.c_str());
  Serial.printf("[Wi-Fi] Connecting to '%s'", g_wifiSsid.c_str());

  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED && static_cast<unsigned long>(millis() - t0) < 20000UL) {
    digitalWrite(PIN_STATUS_LED, ((millis() / 250UL) % 2) ? HIGH : LOW);
    diagnosticsFeedWatchdog();
    for (int i = 0; i < 125; i++) {  // 250 ms, in steps short enough to keep the color screen moving
      lcdServiceWhileConnecting();
      delay(2);
    }
    Serial.print(".");
  }
  digitalWrite(PIN_STATUS_LED, LOW);

  if (WiFi.status() == WL_CONNECTED) {
    g_wifiRetryBackoffMs = 5000UL;
    Serial.printf("\n[Wi-Fi] Connected! IP: %s | RSSI: %d dBm\n",
                  WiFi.localIP().toString().c_str(), WiFi.RSSI());
    startMdnsService();
    triggerStatusBlink(2, 140UL);
  } else {
    // SECURITY: NEVER fall back to SoftAP on a transient router outage — keep retrying STA with backoff!
    g_nextWifiRetryMs = millis() + g_wifiRetryBackoffMs;
    Serial.println("\n[Wi-Fi] Initial STA connect timed out -> staying in STA mode and retrying with backoff.");
    Serial.println("[Wi-Fi] (To reconfigure Wi-Fi, hold GPIO 27 button >=2s during power-on.)");
  }
}

void updateWifiReconnect() {
  if (g_apMode) return;
  if (WiFi.status() == WL_CONNECTED) {
    if (!g_mdnsStarted) {
      g_wifiRetryBackoffMs = 5000UL;
      Serial.printf("[Wi-Fi] Reconnected! IP: %s | RSSI: %d dBm\n",
                    WiFi.localIP().toString().c_str(), WiFi.RSSI());
      startMdnsService();
    }
    return;
  }
  g_mdnsStarted = false;
  unsigned long now = millis();
  if (static_cast<long>(now - g_nextWifiRetryMs) >= 0) {
    Serial.printf("[Wi-Fi] Retrying STA '%s' (next backoff %lu ms)...\n",
                  g_wifiSsid.c_str(), g_wifiRetryBackoffMs);
    WiFi.disconnect();
    WiFi.begin(g_wifiSsid.c_str(), g_wifiPass.c_str());
    g_nextWifiRetryMs = now + g_wifiRetryBackoffMs;
    g_wifiRetryBackoffMs = min(30000UL, g_wifiRetryBackoffMs * 2UL);
  }
}

void httpApiRegisterRoutes() {
  loadOrCreatePairingKey();

  // Collect auth, CORS, CSRF, and signed OTA headers explicitly for ESP32 WebServer
  const char* headerKeys[] = {
      "X-OrbitScan-Token",
      "Authorization",
      "Content-Type",
      "Origin",
      "X-OrbitScan-Confirm-Hardware",
      "X-OrbitScan-OTA-Version-Code",
      "X-OrbitScan-OTA-Version",
      "X-OrbitScan-OTA-Size",
      "X-OrbitScan-OTA-SHA256",
      "X-OrbitScan-OTA-Signature",
  };
  server.collectHeaders(headerKeys, sizeof(headerKeys) / sizeof(headerKeys[0]));

  // Core Rig REST API
  server.on("/status", HTTP_GET, handleStatus);
  server.on("/screens", HTTP_GET, handleScreens);
  server.on("/move", HTTP_POST, handleMove);
  server.on("/step", HTTP_POST, handleStep);
  server.on("/sweep", HTTP_POST, handleSweep);
  server.on("/home", HTTP_POST, handleHome);
  server.on("/zero", HTTP_POST, handleZero);
  server.on("/stop", HTTP_POST, handleStop);
  server.on("/leds", HTTP_POST, handleLeds);
  server.on("/leds/sequence", HTTP_POST, handleLedsSequence);
  server.on("/display", HTTP_POST, handleDisplay);
  server.on("/pairing-code", HTTP_POST, handlePairingCode);
  server.on("/button/ack", HTTP_POST, handleButtonAck);
  server.on("/config", HTTP_POST, handleConfig);
  server.on("/ota", HTTP_POST, handleOtaFinish, handleOtaUpload);

  // Captive Portal & Web Setup UI
  server.on("/", HTTP_GET, handleSetupPage);
  server.on("/setup", HTTP_GET, handleSetupPage);
  server.on("/setup", HTTP_POST, handleSetupSave);
  server.on("/generate_204", HTTP_GET, handleSetupPage);
  server.on("/hotspot-detect.html", HTTP_GET, handleSetupPage);
  server.on("/ncsi.txt", HTTP_GET, handleSetupPage);
  server.on("/connecttest.txt", HTTP_GET, handleSetupPage);
  server.on("/fwlink", HTTP_GET, handleSetupPage);

  server.onNotFound([]() {
    if (server.method() == HTTP_OPTIONS) {
      sendCorsHeaders(true);
      server.send(204);
      return;
    }
    if (g_apMode) {
      server.sendHeader("Location", String("http://") + WiFi.softAPIP().toString() + "/", true);
      server.send(302, "text/plain", "");
      return;
    }
    sendCorsHeaders(false);
    server.send(404, "application/json", "{\"error\":\"Not found\"}");
  });
}
