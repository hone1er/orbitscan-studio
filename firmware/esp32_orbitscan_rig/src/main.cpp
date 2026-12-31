// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * OrbitScan AutoRig v0.3.0 — Thin Setup/Loop Coordinator.
 *
 * Modularized architecture:
 *  - config.h            : hardware pinout, mechanical ratios, timing & version constants
 *  - safety_interlocks.* : pure host-testable hardware interlock state machine
 *  - diagnostics.*       : esp_task_wdt watchdog & esp_reset_reason() reporting
 *  - motion_controller.* : S-curve turntable/arm stepping, 3-phase homing, button webhook
 *  - lcd_ui.*            : optional 1602A I2C LCD (PCF8574A 0x3F / PCF8574 0x27), and screens of the screens library
 *  - knob_ui.*           : start button or knob (knob.*), and what it can choose on such a screen (rig_home.*, rig_menu.*)
 *  - code_page.*         : QR codes on such a screen, for pairing a phone
 *  - http_api.*          : REST API, Captive Portal (/setup), NVS & Wi-Fi/mDNS lifecycle
 */

#include <Arduino.h>
#include <ESP32Servo.h>
#include <WiFi.h>

#include "config.h"
#include "diagnostics.h"
#include "http_api.h"
#include "knob_ui.h"
#include "lcd_ui.h"
#include "motion_controller.h"

// Shared Captive Portal hardware confirmation attribute rendered by http_api.cpp
const char* const SETUP_CONFIRM_HARDWARE_ATTR = "name='confirm_hardware'";
static bool g_otaBootConfirmed = false;

// Rest in every round while nothing moves. Without it, the constant work of the loop disturbs the radio: the rig still
// hears everything, but after a few seconds its own answers stop getting through and it looks switched off.
static constexpr uint32_t IDLE_PAUSE_MS = 1U;
static constexpr unsigned long DISPLAY_SERVICE_MS = 5UL;  // Often enough for the displays, and most of the work

void setup() {
  // P0 HARDWARE SAFETY: Drive BOTH TMC2209 EN pins (GPIO 23 & GPIO 13) HIGH (disabled)
  // and photometric LEDs LOW FIRST before any serial, NVS, Wi-Fi, or timer setup.
  initBootSafePins();

  Serial.begin(115200);
  delay(100);

  initStateMutex();
  loadConfigFromNvs();
  configureMotorPins();
  configureElevationPins();
  applyLedMask(0x00);

  String bootTitle = httpApiRigName();
  lcdInit(bootTitle.length() > 0 && !lcdPrivacy() ? bootTitle.c_str() : "OrbitScan Rig");

  // Reserve LEDC timer 0 in RAM (does not drive any pin until Compact servo attaches)
  ESP32PWM::allocateTimer(0);

  // Initialize Task Watchdog before potentially blocking boot-portal / Wi-Fi loops
  diagnosticsInitWatchdog(WDT_TIMEOUT_S);

  const bool setupRequested = httpApiTakeSetupRequest();
  bool forcePortal = isBootPortalButtonHeld() || setupRequested;
  connectWifiOrPortal(forcePortal);

  httpApiRegisterRoutes();

  // Disable WebServer's internal idle delay(1) so handleClient() never injects 1 ms jitter
  // into microsecond NEMA 17 step timing (M11).
  server.enableDelay(false);
  server.begin();

  // Dual-slot OTA rollback confirmation: only mark the newly booted OTA slot valid
  // AFTER EN-high boot safety pins, NVS/I2C, watchdog, HTTP server, AND network
  // (SoftAP portal or STA Wi-Fi connected) are up! If STA Wi-Fi fails, defer until
  // first WL_CONNECTED in loop() so a Wi-Fi-broken OTA rolls back automatically.
  if (httpApiIsApMode() || WiFi.status() == WL_CONNECTED) {
    g_otaBootConfirmed = diagnosticsConfirmBootValid();
  }

  Serial.printf(
      "OrbitScan AutoRig v%s (code=%lu, part=%s) ready (motor=%s, elev=%s@%.2f:1, tmc_en=GPIO%d, elev_en=GPIO%d, "
      "home_sw=GPIO%d, btn=GPIO%d, leds=OFF, reset=%s).\n",
      FW_VERSION,
      static_cast<unsigned long>(FW_VERSION_CODE),
      diagnosticsRunningPartitionLabel(),
      motorTypeName(),
      elevModeName(),
      g_interlock.elevationGearRatio,
      PIN_TMC_EN,
      PIN_ELEV_EN,
      PIN_ELEV_HOME,
      PIN_START_BUTTON,
      diagnosticsResetReasonString());
}

void loop() {
  static unsigned long lastNetServiceUs = 0UL;
  static unsigned long lastDisplayMs = 0UL;
  const unsigned long nowUs = micros();

  // Service steppers, switches, button & blink at full microsecond cadence (#19)
  updateHomeSwitch();
  updateButton();
  updateMotion();
  updateStatusBlink();

  const bool motionActive = isMotionActive();
  if (static_cast<unsigned long>(millis() - lastDisplayMs) >= DISPLAY_SERVICE_MS) {
    lastDisplayMs = millis();
    // Never while steppers or homing are actively stepping: writing to a display would disturb that
    if (!motionActive) {
      knobService();
      String ipStr = httpApiCurrentIpString();
      String ssidStr = httpApiWifiSsid();
      lcdService(httpApiIsApMode(), WiFi.status() == WL_CONNECTED, ipStr.c_str(), ssidStr.c_str());
    }
  }

  // Throttle WebServer handleClient() to ~250 Hz (4 ms) during active stepping
  // so step rates stay smooth while keeping /stop latency under 4 ms
  if (!motionActive || static_cast<unsigned long>(nowUs - lastNetServiceUs) >= 4000UL) {
    lastNetServiceUs = nowUs;
    if (httpApiIsApMode()) {
      dnsServer.processNextRequest();
    } else {
      updateWifiReconnect();
      if (!g_otaBootConfirmed && WiFi.status() == WL_CONNECTED) {
        g_otaBootConfirmed = diagnosticsConfirmBootValid();
      }
    }
    server.handleClient();
    diagnosticsFeedWatchdog();
  }

  if (httpApiPendingRebootDue()) {
    ESP.restart();
  }

  // Never while a motor steps. Asked again here, because a request may have started a motion in this round.
  if (!isMotionActive()) delay(IDLE_PAUSE_MS);
}
