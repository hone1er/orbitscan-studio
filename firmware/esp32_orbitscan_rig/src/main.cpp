// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * OrbitScan AutoRig v0.2.0 — Open-Source ESP32 Motorized Lazy Susan & Gimbal Firmware
 *
 * Hardware Safety & Security Guarantees (v0.2.0 Audit-Hardened — Compact + AutoRig XL Dual-Stepper):
 *  - Dedicated TMC2209 EN pins: Turntable EN on GPIO 23 & XL Elevation EN on GPIO 13.
 *    setup() drives BOTH PIN_TMC_EN (GPIO 23) and PIN_ELEV_EN (GPIO 13) HIGH (active-low disabled)
 *    as its VERY FIRST pin operations regardless of configured motor_type / elev_mode
 *    (pair each EN pin with a 10 kOhm pull-up to 3.3V VIO).
 *  - Dual Elevation Drive Modes (persisted in NVS, protected by confirm_hardware:true interlock):
 *      * elev_mode="servo" (AutoRig Compact 202 mm): DS3235/DS3225 servo on GPIO 18.
 *      * elev_mode="stepper" (AutoRig XL 450 mm): Coaxial All-Metal Planetary NEMA 17 (MG20 20:1)
 *        + 2nd TMC2209 (STEP=GPIO 18, DIR=GPIO 22, EN=GPIO 13) + KW11-3Z 15.0° home switch (GPIO 14,
 *        5 ms hardware-EMI debounce + 100 nF filter cap). Refuses /move arm_deg (HTTP 409) until homed,
 *        clamps software limits in steps to [15°, 65°], and holds ELEV_EN on /stop so the 415 mm arm never drops.
 *  - Photometric 4-LED ring defaults OFF (0x00) at boot so 1W LEDs never overload 5V rail.
 *  - Physical Start Scan Momentary Push Button on GPIO 27 (INPUT_PULLUP, active-LOW, 50 ms debounce):
 *      * Hold >= 2.0 s at boot: enters WPA2-protected "OrbitScan-Rig-Setup" SoftAP Captive Portal.
 *      * Short press (< 1.2 s): increments atomic `button_trigger_seq`, sets `pending_action = "start_scan"`,
 *        blinks onboard status LED, and pushes a non-blocking Core-0 FreeRTOS webhook to Studio.
 *      * Long press (>= 1.5 s): increments atomic `button_trigger_seq`, sets `pending_action = "abort_scan"`,
 *        immediately stops stepper, cuts coils, safely homes elevation servo, and pushes abort webhook.
 *  - Safe SoftAP & STA Reconnect: ONLY enters SoftAP when NVS has no stored SSID OR GPIO 27 is held >= 2 s
 *    at boot; NEVER drops to an open AP on transient Wi-Fi blips (retries STA with exponential backoff).
 *    SoftAP uses a random per-device WPA2 password generated via esp_random() and persisted in NVS (logged to Serial).
 *    Submitting a blank token in /setup NEVER clears an existing auth_token.
 *  - CSRF & CORS Hardening: Mutating POST routes require `Content-Type: application/json` (415 otherwise),
 *    restrict `Access-Control-Allow-Origin` to configured `studio_origin` (never `*` on mutating routes),
 *    keep `POST /stop` open as an unauthenticated e-stop, and omit `studio_callback_url` from unauthenticated `/status`.
 *  - RTOS Hygiene: Shared config/action state uses fixed char buffers protected by a FreeRTOS mutex
 *    (zero heap allocations inside critical sections), clamped motion inputs, and `writeMicroseconds` after `attach()`.
 */

#include <Arduino.h>
#include <ArduinoJson.h>
#include <DNSServer.h>
#include <ESP32Servo.h>
#include <ESPmDNS.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <WebServer.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <Wire.h>
#include <atomic>
#include <esp_system.h>
#include <math.h>
#include <string.h>

#if __has_include("secrets.h")
#include "secrets.h"
#endif

#ifndef ORBITSCAN_FW_VERSION
#define ORBITSCAN_FW_VERSION "0.2.0"
#endif
#ifndef ORBITSCAN_WIFI_SSID
#define ORBITSCAN_WIFI_SSID ""
#endif
#ifndef ORBITSCAN_WIFI_PASS
#define ORBITSCAN_WIFI_PASS ""
#endif
#ifndef ORBITSCAN_MDNS_HOST
#define ORBITSCAN_MDNS_HOST "orbitscan-rig"
#endif
#ifndef ORBITSCAN_AUTH_TOKEN
#define ORBITSCAN_AUTH_TOKEN ""
#endif
#ifndef ORBITSCAN_STUDIO_ORIGIN
#define ORBITSCAN_STUDIO_ORIGIN ""
#endif
#ifndef ORBITSCAN_STUDIO_CALLBACK_URL
#define ORBITSCAN_STUDIO_CALLBACK_URL ""
#endif
#ifndef ORBITSCAN_DEFAULT_MOTOR_TYPE
#define ORBITSCAN_DEFAULT_MOTOR_TYPE 0
#endif
#ifndef ORBITSCAN_DEFAULT_ELEV_MODE
#define ORBITSCAN_DEFAULT_ELEV_MODE 0  // 0 = servo (Compact), 1 = stepper (AutoRig XL Planetary NEMA 17)
#endif
#ifndef ORBITSCAN_DEFAULT_ELEVATION_GEAR_RATIO
#define ORBITSCAN_DEFAULT_ELEVATION_GEAR_RATIO 1.0f
#endif

// ===================== HARDWARE & MECHANICAL CONSTANTS =====================
static constexpr const char* FW_VERSION = ORBITSCAN_FW_VERSION;
static constexpr const char* SETUP_AP_SSID = "OrbitScan-Rig-Setup";
static constexpr uint8_t DNS_PORT = 53;

// Mechanical gear ratio of OrbitScan AutoRig: 82T involute platter / 16T pinion = 5.125
static constexpr float GEAR_RATIO = 82.0f / 16.0f;

// True 28BYJ-48 internal gear ratio is 63.68395:1 => 4075.7728 half-steps/pinion rev
// NEMA 17 must be a standard 1.8 deg/step (200 full steps/rev) at 1/16 microstepping => 3200 microsteps/rev
static constexpr float STEPS_PER_REV_28BYJ  = 4075.7728f * GEAR_RATIO;  // 20,888.34 half-steps/platter rev
static constexpr float STEPS_PER_REV_NEMA17 = 3200.0f * GEAR_RATIO;     // 16,400.00 microsteps/platter rev

// Elevation gear ratio bounds:
//   Compact servo: 1.0 (direct drive)
//   AutoRig XL Planetary NEMA 17: 5.0..27.0 (e.g. PG5=5.18, MG10=10.0, PG14=13.73, PG19=19.2, MG20=20.0, PG27=26.85)
static constexpr float ELEV_GEAR_RATIO_MIN = 1.0f;
static constexpr float ELEV_GEAR_RATIO_MAX = 27.0f;
static constexpr float ELEV_DEFAULT_XL_RATIO = 10.0f;  // Fallback only: too low a ratio moves the arm too little, too high a ratio overshoots

// Motion angle bounds (prevents lroundf overflow on arbitrary JSON inputs)
static constexpr float TURNTABLE_MIN_DEG = -36000.0f;
static constexpr float TURNTABLE_MAX_DEG =  36000.0f;
static constexpr float STEP_DELTA_MAX_DEG = 3600.0f;

// Smooth zero-jerk cosine-v^2 S-curve turntable motion parameters
// NEMA 17 (16,400 usteps/rev = 45.556 steps/deg): <= 0.136 g at 450 mm XL rim, 3s idle hold avoids backlash snap
static constexpr float         TT_NEMA_V_MIN_DEG_S   = 14.0f;
static constexpr float         TT_NEMA_V_CRUISE_DEG_S = 100.0f;
static constexpr float         TT_NEMA_A_MAX_DEG_S2  = 340.0f;
static constexpr unsigned long TT_NEMA_COIL_HOLD_MS  = 3000UL;
// 28BYJ-48 (20,888.34 half-steps/rev = 58.02 steps/deg): stay safely inside pull-in/pull-out torque
static constexpr float         TT_28BYJ_V_MIN_DEG_S   = 5.0f;
static constexpr float         TT_28BYJ_V_CRUISE_DEG_S = 12.0f;
static constexpr float         TT_28BYJ_A_MAX_DEG_S2  = 35.0f;

// GPIO Pin Assignments (ESP32-WROOM-32; avoids strapping 0/12/15, SPI flash 6-11, and input-only 34-39.
// Optional 1602 I2C LCD uses GPIO 4 (SDA) & GPIO 5 (SCL) via a BSS138 3.3V<->5V level shifter — GPIO 5's
// default boot strapping state is HIGH, matching I2C idle HIGH.
// Note: GPIO 13/14/25/26/27 are ADC2 pins used strictly as digital I/O here, safe alongside Wi-Fi.
// GPIO 14 emits a brief boot PWM burst on some DevKitC boards — harmless for pulled-up switch input;
// NEVER move ELEV_EN onto GPIO 12 or 14! Use ESP32-WROOM-32, not WROVER, as WROVER uses GPIO 16/17.)
static constexpr int PIN_STATUS_LED   = 2;   // ESP32 DevKitC onboard blue status LED
static constexpr int PIN_SERVO_ARM    = 18;  // Compact: DS3235/DS3225 PWM (mutually exclusive w/ PIN_ELEV_STEP)
static constexpr int PIN_ELEV_STEP    = 18;  // AutoRig XL: TMC2209 #2 STEP
static constexpr int PIN_ELEV_DIR     = 22;  // AutoRig XL: TMC2209 #2 DIR
static constexpr int PIN_ELEV_EN      = 13;  // AutoRig XL: TMC2209 #2 EN (active-LOW; 10 kOhm pull-up to 3.3V!)
static constexpr int PIN_ELEV_HOME    = 14;  // AutoRig XL: KW11-3Z 15.0° home switch (COM->GND, NO->GPIO14 + 100 nF cap)
static constexpr int PIN_START_BUTTON = 27;  // Physical Ø12mm momentary push button -> GND (INPUT_PULLUP)

// Stepper pins:
//   Option A (28BYJ-48 + ULN2003): IN1=26, IN2=25, IN3=33, IN4=32
//   Option B (NEMA 17 + TMC2209):  STEP=26, DIR=25, EN=23 (dedicated pin! Pair with 10 kOhm pull-up to 3.3V VIO)
static constexpr int PIN_IN1    = 26;
static constexpr int PIN_IN2    = 25;
static constexpr int PIN_IN3    = 33;
static constexpr int PIN_IN4    = 32;
static constexpr int PIN_STEP   = 26;
static constexpr int PIN_DIR    = 25;
static constexpr int PIN_TMC_EN = 23;

// 4-LED Photometric Stereo Ring Pins (Top=0, Right=1, Bottom=2, Left=3 — via 2N2222A / logic MOSFET drivers)
static constexpr int PIN_LEDS[4] = {16, 17, 19, 21};

// Optional 1602 (16x2) I2C Character LCD (PCF8574 0x27 / PCF8574A 0x3F — auto-detected at boot!)
// GPIO 5 boot strapping default is HIGH, matching I2C idle HIGH.
// IMPORTANT: Standard 1602 backpacks have 4.7 kOhm pull-ups tied to 5V VCC -> ALWAYS wire SDA/SCL
// through a BSS138 3.3V<->5V bi-directional I2C level shifter (never feed 5V pull-ups to ESP32 GPIOs!).
static constexpr int PIN_LCD_SDA = 4;
static constexpr int PIN_LCD_SCL = 5;
static constexpr uint8_t LCD_I2C_ADDR_PCF8574A = 0x3F;
static constexpr uint8_t LCD_I2C_ADDR_PCF8574  = 0x27;
static constexpr unsigned long LCD_MIN_UPDATE_MS = 200UL;
static constexpr float LCD_OVERRIDE_TTL_MAX_S = 3600.0f;

// Elevation Arm Mechanical Bounds & Exact Servo Microsecond Calibration
static constexpr float ARM_MIN_DEG  = 15.0f;
static constexpr float ARM_MAX_DEG  = 65.0f;
static constexpr float ARM_PARK_DEG = 20.0f;

// Match your physical servo: 270.0f for DS3235-270 / DS3225-270 / DS3218-270, 180.0f for MG996R-180
static constexpr float SERVO_TRAVEL_DEG      = 270.0f;
static constexpr int   SERVO_MIN_US          = 500;
static constexpr int   SERVO_MAX_US          = 2500;
static constexpr float SERVO_ZERO_OFFSET_DEG = 35.0f;
static constexpr bool  SERVO_INVERTED        = false;

// Elevation Stepper Homing & Timing Constants (AutoRig XL Planetary NEMA 17 + TMC2209 #2)
static constexpr bool          ELEV_DIR_UP_LEVEL        = HIGH;  // Flip if motor wiring reverses elevation direction
static constexpr unsigned long HOME_SWITCH_DEBOUNCE_MS  = 5UL;   // >= 5 ms continuous LOW to reject stepper EMI
static constexpr float         ELEV_HOME_MAX_SEEK_DEG   = 60.0f; // Full 50° travel + 10° safety margin
static constexpr float         ELEV_HOME_BACKOFF_DEG    = 3.0f;  // Back off 3° above switch before fine creep
static constexpr float         ELEV_HOME_FINE_MAX_DEG   = 8.0f;  // Max creep distance during fine seek

// Physical Start Scan Button Timing
static constexpr unsigned long BTN_DEBOUNCE_MS      = 50UL;
static constexpr unsigned long BTN_SHORT_MAX_MS     = 1200UL;
static constexpr unsigned long BTN_LONG_PRESS_MS    = 1500UL;
static constexpr unsigned long BTN_BOOT_PORTAL_MS   = 2000UL;
// ===========================================================================

WebServer server(80);
DNSServer dnsServer;
Preferences prefs;
Servo armServo;

// FreeRTOS mutex protecting shared config & button action fixed-size buffers (zero malloc in ISR/critical sections)
static SemaphoreHandle_t g_stateMutex = nullptr;

// Shared state protected by g_stateMutex (fixed char buffers -> zero heap churn under lock)
struct SharedState {
  char pendingAction[24];
  char authToken[96];
  char studioCallbackUrl[256];
  char studioOrigin[128];
};
static SharedState g_shared = {{0}, {0}, {0}, {0}};

// Persistent NVS-backed configuration (Core 1 only)
static String g_wifiSsid;
static String g_wifiPass;
static String g_hostname = ORBITSCAN_MDNS_HOST;
static String g_rigName = "";
static int    g_motorType = ORBITSCAN_DEFAULT_MOTOR_TYPE;  // 0 = 28BYJ-48, 1 = NEMA17
static int    g_elevMode = ORBITSCAN_DEFAULT_ELEV_MODE;    // 0 = servo, 1 = stepper (AutoRig XL Planetary NEMA 17)
static float  g_elevationGearRatio = ORBITSCAN_DEFAULT_ELEVATION_GEAR_RATIO;
static bool   g_elevDirInvert = false;                     // Runtime coil-polarity inversion (NVS "elev_inv")
static bool   g_apMode = false;
static char   g_apPassword[24] = {0};

// STA reconnect backoff state
static bool          g_mdnsStarted = false;
static unsigned long g_nextWifiRetryMs = 0;
static unsigned long g_wifiRetryBackoffMs = 5000UL;

// Servo & LED state (LEDs default OFF at boot to protect 5V rail!)
static bool    g_servoAttached = false;
static uint8_t g_ledMask = 0x00;

// Stepper non-blocking motion state
static long          g_currSteps = 0;
static long          g_targetSteps = 0;
static long          g_moveStartSteps = 0;
static unsigned long g_lastStepUs = 0;
static bool          g_stepperMoving = false;
static unsigned long g_ttNextStepIntervalUs = 1500UL;
static bool          g_ttCoilHoldPending = false;
static unsigned long g_ttCoilReleaseAtMs = 0;

// Elevation arm state (shared across servo & planetary NEMA 17 stepper modes)
static float         g_armDeg = ARM_PARK_DEG;
static float         g_armStartDeg = ARM_PARK_DEG;
static float         g_armTargetDeg = ARM_PARK_DEG;
static unsigned long g_armMoveStartMs = 0;
static unsigned long g_armMoveDurMs = 0;
static unsigned long g_lastServoWriteMs = 0;
static bool          g_armMoving = false;
static bool          g_armHomed = false;  // In stepper mode: MUST home via KW11-3Z before /move arm_deg!

// Elevation planetary stepper motion & non-blocking homing state
enum ElevHomePhase : uint8_t {
  HOME_IDLE = 0,
  HOME_SEEK_SWITCH = 1,
  HOME_BACKOFF = 2,
  HOME_FINE_SEEK = 3
};
static ElevHomePhase g_homePhase = HOME_IDLE;
static long          g_elevCurrSteps = 0;       // 0 steps == ARM_MIN_DEG (15.0°)
static long          g_elevTargetSteps = 0;
static long          g_elevMoveStartSteps = 0;
static unsigned long g_elevLastStepUs = 0;
static long          g_homeStepsTaken = 0;
static long          g_homeMaxSteps = 0;
static long          g_homeBackoffTarget = 0;
static bool          g_elevFirstHomePending = true;  // First homing seek after boot/config change runs gently at 3°/s!

// Safe bounded pre-home direction probe state ([-3.0, +3.0] deg at 3°/s, |net| <= 6.0 deg; NEVER sets g_armHomed!)
static constexpr float ELEV_PROBE_NET_MAX_DEG = 6.0f;
static bool          g_elevProbeActive = false;
static long          g_elevProbeStepsRemaining = 0;
static int           g_elevProbeDir = 0;
static long          g_elevNetProbeSteps = 0;

// Debounced KW11-3Z 15.0° home switch state (requires >= 5 ms continuous LOW to reject stepper EMI)
static bool          g_homeSwRawLast = true;       // HIGH = open, LOW = triggered
static bool          g_homeSwStable = true;        // HIGH = open, LOW = triggered
static unsigned long g_homeSwLastChangeMs = 0;

// Physical Start Scan Button state
static std::atomic<uint32_t> g_buttonTriggerSeq{0};
static bool          g_buttonRawLast = true;       // HIGH = unpressed (INPUT_PULLUP)
static bool          g_buttonStableState = true;   // HIGH = unpressed
static unsigned long g_buttonLastDebounceMs = 0;
static unsigned long g_buttonPressStartMs = 0;
static bool          g_buttonLongPressFired = false;

// Non-blocking onboard status LED blink state
static int           g_blinkTogglesRemaining = 0;
static unsigned long g_blinkIntervalMs = 120UL;
static unsigned long g_blinkLastMs = 0;
static bool          g_blinkPinState = false;

// Deferred reboot timer (after Captive Portal Wi-Fi save)
static bool          g_pendingReboot = false;
static unsigned long g_rebootAtMs = 0;

// Optional 1602 I2C LCD state (zero I2C writes performed when g_lcdDetected == false!)
static bool          g_lcdDetected = false;
static uint8_t       g_lcdAddr = 0x00;
static bool          g_lcdBacklight = true;
static bool          g_lcdDisplayedBacklight = true;
static char          g_lcdDesired[2][17] = {"                ", "                "};
static char          g_lcdDisplayed[2][17] = {"", ""};
static bool          g_lcdDirty = false;
static unsigned long g_lcdLastWriteMs = 0UL;

// External POST /display override state
static bool          g_lcdOverrideActive = false;
static bool          g_lcdOverrideHasExpiry = false;
static unsigned long g_lcdOverrideUntilMs = 0UL;
static bool          g_lcdOverrideBacklight = true;
static char          g_lcdOverrideLines[2][17] = {"                ", "                "};

// Short-lived local event banner (E-Stop, physical button trigger)
static bool          g_lcdBannerActive = false;
static unsigned long g_lcdBannerUntilMs = 0UL;
static char          g_lcdBannerLines[2][17] = {"                ", "                "};

static const uint8_t HALF_STEP_SEQ[8][4] = {
    {1, 0, 0, 0}, {1, 1, 0, 0}, {0, 1, 0, 0}, {0, 1, 1, 0},
    {0, 0, 1, 0}, {0, 0, 1, 1}, {0, 0, 0, 1}, {1, 0, 0, 1},
};

struct CallbackPayload {
  char url[256];
  char token[96];
  char body[384];
};

// ===================== FORWARD DECLARATIONS =====================
void applyLedMask(uint8_t mask);
void releaseStepperCoils();
void configureMotorPins();
void configureElevationPins();
void handleStatus();
void handleStatusWithAck(bool acked, bool authenticated);
bool startArmMove(float targetDeg, float degPerSec = 24.0f);
bool startArmProbe(float deltaDeg);
void startElevationHoming();
void startTurntableMove(float targetDeg);
void lcdInit();
void lcdShowImmediate(const char* line1, const char* line2);
void lcdTriggerBanner(const char* line1, const char* line2, unsigned long durationMs, bool clearOverride);
void lcdService();
void handleDisplay();
// ================================================================

static void lockState() {
  if (g_stateMutex != nullptr) {
    xSemaphoreTake(g_stateMutex, portMAX_DELAY);
  }
}

static void unlockState() {
  if (g_stateMutex != nullptr) {
    xSemaphoreGive(g_stateMutex);
  }
}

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
  out.reserve(min((size_t)40, raw.length()));
  bool prevSpace = true;
  for (size_t i = 0; i < raw.length() && out.length() < 40; i++) {
    unsigned char c = (unsigned char)raw[i];
    if (c < 0x20 || c >= 0x7F) {
      c = ' ';
    }
    if (c == ' ') {
      if (!prevSpace) {
        out += ' ';
        prevSpace = true;
      }
    } else {
      out += (char)c;
      prevSpace = false;
    }
  }
  out.trim();
  return out;
}

static String fullHostname() {
  return g_hostname + ".local";
}

static String currentIpString() {
  return g_apMode ? WiFi.softAPIP().toString() : WiFi.localIP().toString();
}

static inline float stepsPerRev() {
  return (g_motorType == 0) ? STEPS_PER_REV_28BYJ : STEPS_PER_REV_NEMA17;
}

static inline float currentTurntableDeg() {
  return ((float)g_currSteps / stepsPerRev()) * 360.0f;
}

static inline const char* motorTypeName() {
  return (g_motorType == 0) ? "28BYJ-48" : "NEMA17";
}

static inline const char* elevModeName() {
  return (g_elevMode == 1) ? "stepper" : "servo";
}

static inline const char* rigProfileName() {
  return (g_elevMode == 1 || g_elevationGearRatio >= 2.0f) ? "xl_450" : "compact";
}

static inline float clampElevationGearRatio(float ratio) {
  if (!isfinite(ratio)) return (g_elevMode == 1) ? ELEV_DEFAULT_XL_RATIO : 1.0f;
  return constrain(ratio, ELEV_GEAR_RATIO_MIN, ELEV_GEAR_RATIO_MAX);
}

static inline float elevStepsPerDeg() {
  // 1.8° NEMA 17 (200 full steps/rev) × 1/16 TMC2209 microstepping = 3200 microsteps/motor rev
  return (3200.0f * clampElevationGearRatio(g_elevationGearRatio)) / 360.0f;
}

static inline long elevMaxSteps() {
  return max(1L, lroundf((ARM_MAX_DEG - ARM_MIN_DEG) * elevStepsPerDeg()));
}

static inline int elevDirPinLevel(bool movingUp) {
  bool upLevel = g_elevDirInvert ? !ELEV_DIR_UP_LEVEL : ELEV_DIR_UP_LEVEL;
  return movingUp ? (upLevel ? HIGH : LOW) : (upLevel ? LOW : HIGH);
}

static inline bool isHomeSwitchTriggered() {
  return !g_homeSwStable;  // Active-LOW (COM -> GND, NO -> GPIO 14)
}

static inline bool isMotionActive() {
  return (g_stepperMoving || g_armMoving || g_homePhase != HOME_IDLE || g_elevProbeActive);
}

// ===================== OPTIONAL 1602 I2C CHARACTER LCD (PCF8574 / PCF8574A) =====================
// Standard HD44780 4-bit backpack pinout: P0=RS, P1=RW, P2=E, P3=BL, P4..P7=D4..D7
static constexpr uint8_t LCD_BIT_RS = 0x01;
static constexpr uint8_t LCD_BIT_EN = 0x04;
static constexpr uint8_t LCD_BIT_BL = 0x08;

static void sanitizeLcdLine(const char* src, char dst[17]) {
  size_t outIdx = 0;
  if (src != nullptr) {
    for (size_t i = 0; src[i] != '\0' && outIdx < 16; i++) {
      uint8_t c = static_cast<uint8_t>(src[i]);
      dst[outIdx++] = (c >= 0x20 && c <= 0x7E) ? static_cast<char>(c) : ' ';
    }
  }
  while (outIdx < 16) {
    dst[outIdx++] = ' ';
  }
  dst[16] = '\0';
}

static bool probeI2cAddress(uint8_t addr) {
  Wire.beginTransmission(addr);
  return (Wire.endTransmission() == 0);
}

static void lcdExpanderWrite(uint8_t data) {
  if (!g_lcdDetected) return;
  uint8_t bl = g_lcdBacklight ? LCD_BIT_BL : 0x00;
  Wire.beginTransmission(g_lcdAddr);
  Wire.write(data | bl);
  Wire.endTransmission();
}

static void lcdPulseEnable(uint8_t data) {
  lcdExpanderWrite(data | LCD_BIT_EN);
  delayMicroseconds(1);
  lcdExpanderWrite(data & static_cast<uint8_t>(~LCD_BIT_EN));
  delayMicroseconds(50);
}

static void lcdWrite4Bits(uint8_t nibbleWithCtrl) {
  lcdExpanderWrite(nibbleWithCtrl);
  lcdPulseEnable(nibbleWithCtrl);
}

static void lcdSend(uint8_t value, uint8_t mode) {
  uint8_t highNibble = static_cast<uint8_t>(value & 0xF0) | mode;
  uint8_t lowNibble = static_cast<uint8_t>((value << 4) & 0xF0) | mode;
  lcdWrite4Bits(highNibble);
  lcdWrite4Bits(lowNibble);
}

static void lcdCommand(uint8_t cmd) {
  lcdSend(cmd, 0x00);
}

static void lcdWriteChar(char ch) {
  lcdSend(static_cast<uint8_t>(ch), LCD_BIT_RS);
}

static void lcdSetDesired(const char* line1, const char* line2, bool backlight) {
  char clean1[17];
  char clean2[17];
  sanitizeLcdLine(line1, clean1);
  sanitizeLcdLine(line2, clean2);
  if (strcmp(clean1, g_lcdDesired[0]) != 0 ||
      strcmp(clean2, g_lcdDesired[1]) != 0 ||
      backlight != g_lcdBacklight) {
    memcpy(g_lcdDesired[0], clean1, 17);
    memcpy(g_lcdDesired[1], clean2, 17);
    g_lcdBacklight = backlight;
    g_lcdDirty = true;
  }
}

static void lcdFlushNow() {
  if (!g_lcdDetected) return;
  bool row0Changed = (strcmp(g_lcdDesired[0], g_lcdDisplayed[0]) != 0);
  bool row1Changed = (strcmp(g_lcdDesired[1], g_lcdDisplayed[1]) != 0);
  bool blChanged = (g_lcdBacklight != g_lcdDisplayedBacklight);

  if (row0Changed) {
    lcdCommand(0x80);
    for (int i = 0; i < 16; i++) {
      lcdWriteChar(g_lcdDesired[0][i]);
    }
    memcpy(g_lcdDisplayed[0], g_lcdDesired[0], 17);
  }
  if (row1Changed) {
    lcdCommand(0xC0);
    for (int i = 0; i < 16; i++) {
      lcdWriteChar(g_lcdDesired[1][i]);
    }
    memcpy(g_lcdDisplayed[1], g_lcdDesired[1], 17);
  }
  if (blChanged && !row0Changed && !row1Changed) {
    lcdExpanderWrite(0x00);
  }
  g_lcdDisplayedBacklight = g_lcdBacklight;
  g_lcdDirty = false;
  g_lcdLastWriteMs = millis();
}

void lcdShowImmediate(const char* line1, const char* line2) {
  // Only flush immediately when no stepper/homing motion is active!
  if (!g_lcdDetected || isMotionActive()) return;
  lcdSetDesired(line1, line2, true);
  if (g_lcdDirty) {
    lcdFlushNow();
  }
}

void lcdTriggerBanner(const char* line1, const char* line2, unsigned long durationMs, bool clearOverride) {
  if (clearOverride) {
    g_lcdOverrideActive = false;
    g_lcdOverrideHasExpiry = false;
  }
  sanitizeLcdLine(line1, g_lcdBannerLines[0]);
  sanitizeLcdLine(line2, g_lcdBannerLines[1]);
  g_lcdBannerActive = true;
  g_lcdBannerUntilMs = millis() + durationMs;
  g_lcdDirty = true;
}

void lcdInit() {
  g_lcdDetected = false;
  g_lcdAddr = 0x00;

  Wire.begin(PIN_LCD_SDA, PIN_LCD_SCL);
  Wire.setClock(100000);
  Wire.setTimeOut(20);  // Short timeout so a loose SDA/SCL wire never stalls setup() or loop()

  if (probeI2cAddress(LCD_I2C_ADDR_PCF8574A)) {
    g_lcdAddr = LCD_I2C_ADDR_PCF8574A;
    g_lcdDetected = true;
  } else if (probeI2cAddress(LCD_I2C_ADDR_PCF8574)) {
    g_lcdAddr = LCD_I2C_ADDR_PCF8574;
    g_lcdDetected = true;
  }

  if (!g_lcdDetected) {
    Serial.printf("[LCD] No 1602 I2C display detected on SDA=GPIO%d, SCL=GPIO%d (probed 0x3F, 0x27).\n",
                  PIN_LCD_SDA, PIN_LCD_SCL);
    return;
  }

  g_lcdBacklight = true;
  g_lcdDisplayedBacklight = true;
  g_lcdDisplayed[0][0] = '\0';
  g_lcdDisplayed[1][0] = '\0';

  // Standard HD44780 4-bit initialization sequence
  delay(40);
  lcdExpanderWrite(0x00);
  delay(10);
  lcdWrite4Bits(0x30);
  delayMicroseconds(4500);
  lcdWrite4Bits(0x30);
  delayMicroseconds(4500);
  lcdWrite4Bits(0x30);
  delayMicroseconds(150);
  lcdWrite4Bits(0x20);  // Switch to 4-bit bus mode

  lcdCommand(0x28);  // 4-bit, 2 lines, 5x8 font
  lcdCommand(0x0C);  // Display ON, cursor OFF, blink OFF
  lcdCommand(0x01);  // Clear display
  delay(2);
  lcdCommand(0x06);  // Entry mode: increment, no display shift

  Serial.printf("[LCD] Detected 1602 I2C display at 0x%02X (SDA=GPIO%d, SCL=GPIO%d).\n",
                (unsigned int)g_lcdAddr, PIN_LCD_SDA, PIN_LCD_SCL);

  char line2[17];
  snprintf(line2, sizeof(line2), "Booting v%s", FW_VERSION);
  lcdShowImmediate(g_rigName.length() > 0 ? g_rigName.c_str() : "OrbitScan Rig", line2);
}

static void lcdComposeLocalState(char line1[17], char line2[17]) {
  if (g_apMode) {
    sanitizeLcdLine("OrbitScan-Rig", line1);
    sanitizeLcdLine(currentIpString().c_str(), line2);
    return;
  }
  if (WiFi.status() != WL_CONNECTED) {
    sanitizeLcdLine("Wi-Fi Retrying..", line1);
    sanitizeLcdLine(g_wifiSsid.length() > 0 ? g_wifiSsid.c_str() : "Check Router", line2);
    return;
  }
  sanitizeLcdLine(currentIpString().c_str(), line1);
  sanitizeLcdLine("Tap Btn: Start", line2);
}

void lcdService() {
  // Zero I2C writes when no display is attached, AND never write I2C while any stepper/homing is active!
  if (!g_lcdDetected || isMotionActive()) return;

  unsigned long now = millis();
  if (g_lcdBannerActive && (long)(now - g_lcdBannerUntilMs) >= 0) {
    g_lcdBannerActive = false;
    g_lcdDirty = true;
  }
  if (g_lcdOverrideActive && g_lcdOverrideHasExpiry && (long)(now - g_lcdOverrideUntilMs) >= 0) {
    g_lcdOverrideActive = false;
    g_lcdOverrideHasExpiry = false;
    g_lcdDirty = true;
  }

  if (g_lcdBannerActive) {
    lcdSetDesired(g_lcdBannerLines[0], g_lcdBannerLines[1], true);
  } else if (g_lcdOverrideActive) {
    lcdSetDesired(g_lcdOverrideLines[0], g_lcdOverrideLines[1], g_lcdOverrideBacklight);
  } else {
    char l1[17];
    char l2[17];
    lcdComposeLocalState(l1, l2);
    lcdSetDesired(l1, l2, true);
  }

  if (!g_lcdDirty) return;
  if ((unsigned long)(now - g_lcdLastWriteMs) < LCD_MIN_UPDATE_MS) return;
  lcdFlushNow();
}
// ================================================================================================

void updateHomeSwitch() {
  bool raw = (digitalRead(PIN_ELEV_HOME) != LOW);  // true = open/HIGH, false = triggered/LOW
  unsigned long now = millis();
  if (raw != g_homeSwRawLast) {
    g_homeSwRawLast = raw;
    g_homeSwLastChangeMs = now;
  }
  if ((unsigned long)(now - g_homeSwLastChangeMs) >= HOME_SWITCH_DEBOUNCE_MS) {
    g_homeSwStable = raw;
  }
}

static void loadOrCreateApPassword() {
  prefs.begin("orbitscan", false);
  String stored = prefs.getString("ap_pass", "");
  if (stored.length() < 8) {
    // Hardware TRNG via esp_random() — completely independent of broadcast BSSID MAC!
    uint32_t r1 = esp_random();
    uint32_t r2 = esp_random();
    char buf[24];
    snprintf(buf, sizeof(buf), "OrbitScan-%04X%04X",
             (unsigned int)(r1 & 0xFFFFU), (unsigned int)(r2 & 0xFFFFU));
    stored = buf;
    prefs.putString("ap_pass", stored);
  }
  prefs.end();
  strlcpy(g_apPassword, stored.c_str(), sizeof(g_apPassword));
}

void triggerStatusBlink(int flashes, unsigned long intervalMs = 110UL) {
  g_blinkTogglesRemaining = flashes * 2;
  g_blinkIntervalMs = intervalMs;
  g_blinkLastMs = millis();
  g_blinkPinState = true;
  digitalWrite(PIN_STATUS_LED, HIGH);
}

void updateStatusBlink() {
  if (g_blinkTogglesRemaining <= 0) return;
  unsigned long now = millis();
  if ((unsigned long)(now - g_blinkLastMs) >= g_blinkIntervalMs) {
    g_blinkLastMs = now;
    g_blinkTogglesRemaining--;
    if (g_blinkTogglesRemaining <= 0) {
      g_blinkPinState = false;
      digitalWrite(PIN_STATUS_LED, LOW);
    } else {
      g_blinkPinState = !g_blinkPinState;
      digitalWrite(PIN_STATUS_LED, g_blinkPinState ? HIGH : LOW);
    }
  }
}

void applyLedMask(uint8_t mask) {
  g_ledMask = mask & 0x0F;
  for (int i = 0; i < 4; i++) {
    digitalWrite(PIN_LEDS[i], (g_ledMask & (1 << i)) ? HIGH : LOW);
  }
}

void configureMotorPins() {
  // Always keep dedicated TMC2209 EN pin configured and HIGH (disabled) regardless of motor_type
  pinMode(PIN_TMC_EN, OUTPUT);
  digitalWrite(PIN_TMC_EN, HIGH);

  if (g_motorType == 0) {
    pinMode(PIN_IN1, OUTPUT);
    pinMode(PIN_IN2, OUTPUT);
    pinMode(PIN_IN3, OUTPUT);
    pinMode(PIN_IN4, OUTPUT);
  } else {
    pinMode(PIN_STEP, OUTPUT);
    pinMode(PIN_DIR, OUTPUT);
    digitalWrite(PIN_STEP, LOW);
    digitalWrite(PIN_DIR, LOW);
  }
  releaseStepperCoils();
}

void configureElevationPins() {
  // Always keep XL elevation TMC2209 EN pin HIGH (disabled) on boot/reconfigure
  pinMode(PIN_ELEV_EN, OUTPUT);
  digitalWrite(PIN_ELEV_EN, HIGH);
  pinMode(PIN_ELEV_HOME, INPUT_PULLUP);

  // Detach servo if active before switching pin role on GPIO 18
  if (g_servoAttached) {
    armServo.detach();
    g_servoAttached = false;
  }
  g_armMoving = false;
  g_homePhase = HOME_IDLE;
  g_elevProbeActive = false;
  g_elevProbeStepsRemaining = 0;
  g_elevNetProbeSteps = 0;
  g_elevFirstHomePending = true;

  if (g_elevMode == 1) {
    pinMode(PIN_ELEV_STEP, OUTPUT);
    pinMode(PIN_ELEV_DIR, OUTPUT);
    digitalWrite(PIN_ELEV_STEP, LOW);
    digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(true));
    g_armHomed = false;
    g_elevCurrSteps = 0;
    g_elevTargetSteps = 0;
  }
}

void releaseStepperCoils() {
  // Cancel any pending NEMA 17 inter-stop hold and disable turntable TMC2209 immediately on GPIO 23.
  // NOTE: Intentionally does NOT release XL PIN_ELEV_EN so the 415 mm arm never drops or back-drives!
  g_ttCoilHoldPending = false;
  digitalWrite(PIN_TMC_EN, HIGH);
  if (g_motorType == 0) {
    digitalWrite(PIN_IN1, LOW);
    digitalWrite(PIN_IN2, LOW);
    digitalWrite(PIN_IN3, LOW);
    digitalWrite(PIN_IN4, LOW);
  }
}

int armDegToMicros(float logicalDeg) {
  logicalDeg = constrain(logicalDeg, ARM_MIN_DEG, ARM_MAX_DEG);
  float ratio = clampElevationGearRatio(g_elevationGearRatio);
  float servoDeg = 0.0f;
  if (ratio > 1.5f) {
    // External 1-stage spur gear reduction (e.g. AutoRig XL 16T->48T 3:1):
    // Reverses rotation direction relative to 1:1 direct drive, so the 50 deg arm sweep
    // (15..65 deg) maps to 230..80 deg servo travel (80..230 deg centered inside 270 deg DS3235,
    // with 20 deg home park at 215 deg servo angle). Hold arm physically at 20 deg when bolting 16T pinion!
    float deltaServo = (logicalDeg - ARM_MIN_DEG) * ratio;
    float baseServo = 40.0f;
    bool effInverted = !SERVO_INVERTED;
    servoDeg = effInverted
        ? (SERVO_TRAVEL_DEG - baseServo - deltaServo)
        : (baseServo + deltaServo);
  } else {
    servoDeg = SERVO_INVERTED
        ? (SERVO_TRAVEL_DEG - SERVO_ZERO_OFFSET_DEG - logicalDeg)
        : (SERVO_ZERO_OFFSET_DEG + logicalDeg);
  }
  servoDeg = constrain(servoDeg, 0.0f, SERVO_TRAVEL_DEG);
  float frac = servoDeg / SERVO_TRAVEL_DEG;
  return (int)lroundf(SERVO_MIN_US + frac * (SERVO_MAX_US - SERVO_MIN_US));
}

void ensureServoAttached() {
  if (g_elevMode != 0) return;
  if (!g_servoAttached) {
    armServo.setPeriodHertz(50);
    // Attach first, then immediately writeMicroseconds() (in ESP32Servo, write before attach is a no-op)
    armServo.attach(PIN_SERVO_ARM, SERVO_MIN_US, SERVO_MAX_US);
    armServo.writeMicroseconds(armDegToMicros(g_armDeg));
    g_servoAttached = true;
    g_armHomed = true;
  }
}

void startElevationHoming() {
  if (g_elevMode == 0) {
    startArmMove(ARM_PARK_DEG);
    return;
  }
  // AutoRig XL Planetary NEMA 17 Homing Routine via KW11-3Z 15.0° microswitch on GPIO 14
  if (!isMotionActive() && !g_lcdOverrideActive) {
    lcdShowImmediate("Homing Arm...", "Seeking 15 deg");
  }
  g_elevProbeActive = false;
  g_elevProbeStepsRemaining = 0;
  g_elevNetProbeSteps = 0;
  g_armMoving = true;
  g_armHomed = false;
  g_homeStepsTaken = 0;
  g_elevLastStepUs = micros();
  digitalWrite(PIN_ELEV_EN, LOW);  // Enable TMC2209 #2 holding & stepping

  float spd = elevStepsPerDeg();
  // Refresh raw switch reading before choosing initial homing phase
  bool pressedNow = (digitalRead(PIN_ELEV_HOME) == LOW);
  if (pressedNow || isHomeSwitchTriggered()) {
    g_homePhase = HOME_BACKOFF;
    g_homeBackoffTarget = max(10L, lroundf(ELEV_HOME_BACKOFF_DEG * spd));
    g_homeMaxSteps = max(20L, lroundf(10.0f * spd));
    digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(true));
    Serial.println("[Elev] Home switch already triggered -> backing off before fine seek...");
  } else {
    g_homePhase = HOME_SEEK_SWITCH;
    // Cap homing travel strictly to full 50° mechanical range + 10° safety margin (60° max)
    g_homeMaxSteps = max(20L, lroundf(ELEV_HOME_MAX_SEEK_DEG * spd));
    digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(false));
    Serial.printf("[Elev] Homing planetary NEMA 17 (ratio=%.2f, inv=%d, speed=%.1f deg/s, max_steps=%ld)...\n",
                  g_elevationGearRatio, g_elevDirInvert ? 1 : 0,
                  g_elevFirstHomePending ? 3.0f : 10.0f, g_homeMaxSteps);
  }
}

bool startArmProbe(float deltaDeg) {
  if (g_elevMode != 1 || g_armHomed || !isfinite(deltaDeg)) return false;
  deltaDeg = constrain(deltaDeg, -3.0f, 3.0f);
  long steps = labs(lroundf(deltaDeg * elevStepsPerDeg()));
  g_homePhase = HOME_IDLE;
  if (steps == 0) {
    g_elevProbeActive = false;
    g_elevProbeStepsRemaining = 0;
    g_armMoving = false;
    return true;
  }
  if (!isMotionActive() && !g_lcdOverrideActive) {
    char probeBuf[17];
    snprintf(probeBuf, sizeof(probeBuf), "%+.1f deg @3d/s", deltaDeg);
    lcdShowImmediate("Arm Dir Probe", probeBuf);
  }
  bool movingUp = (deltaDeg > 0.0f);
  g_elevProbeDir = movingUp ? 1 : -1;
  g_elevProbeStepsRemaining = steps;
  g_elevProbeActive = true;
  g_elevLastStepUs = micros();
  digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(movingUp));
  digitalWrite(PIN_ELEV_EN, LOW);  // Enable TMC2209 #2 holding & stepping
  g_armMoving = true;
  Serial.printf("[Elev] Safe pre-home direction probe: %+.2f deg (%ld steps @ 3.0 deg/s, inv=%d)\n",
                deltaDeg, steps, g_elevDirInvert ? 1 : 0);
  return true;
}

bool startArmMove(float targetDeg, float degPerSec) {
  if (!isfinite(targetDeg)) return false;
  targetDeg = constrain(targetDeg, ARM_MIN_DEG, ARM_MAX_DEG);

  if (g_elevMode == 1) {
    // SAFETY INTERLOCK: Refuse unhomed stepper arm moves so a 3+ N·m planetary never crashes a hard stop!
    if (!g_armHomed) {
      return false;
    }
    g_homePhase = HOME_IDLE;
    long maxSteps = elevMaxSteps();
    long tgtSteps = constrain(lroundf((targetDeg - ARM_MIN_DEG) * elevStepsPerDeg()), 0L, maxSteps);
    if (tgtSteps == g_elevCurrSteps) {
      g_armDeg = ARM_MIN_DEG + ((float)g_elevCurrSteps / elevStepsPerDeg());
      g_armTargetDeg = g_armDeg;
      g_armMoving = false;
      return true;
    }
    if (!isMotionActive() && !g_lcdOverrideActive &&
        (unsigned long)(millis() - g_lcdLastWriteMs) >= LCD_MIN_UPDATE_MS) {
      char armBuf[17];
      snprintf(armBuf, sizeof(armBuf), "Arm %.1f deg", targetDeg);
      lcdShowImmediate("Elevation Move", armBuf);
    }
    g_elevMoveStartSteps = g_elevCurrSteps;
    g_elevTargetSteps = tgtSteps;
    g_armStartDeg = g_armDeg;
    g_armTargetDeg = ARM_MIN_DEG + ((float)tgtSteps / elevStepsPerDeg());
    g_elevLastStepUs = micros();
    digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(g_elevTargetSteps > g_elevCurrSteps));
    digitalWrite(PIN_ELEV_EN, LOW);  // Keep TMC2209 #2 enabled & holding
    g_elevProbeActive = false;
    g_elevProbeStepsRemaining = 0;
    g_armMoving = true;
    return true;
  }

  ensureServoAttached();
  float delta = fabsf(targetDeg - g_armDeg);
  if (delta < 0.2f) {
    g_armMoving = false;
    return true;
  }
  g_armStartDeg = g_armDeg;
  g_armTargetDeg = targetDeg;
  g_armMoveStartMs = millis();
  g_armMoveDurMs = max(180UL, (unsigned long)((delta / max(5.0f, degPerSec)) * 1000.0f));
  g_armMoving = true;
  return true;
}

static unsigned long computeTurntableStepIntervalUs(long done, long rem, long total) {
  (void)total;
  float stepsPerDeg = stepsPerRev() / 360.0f;
  float vMin = (g_motorType == 0) ? TT_28BYJ_V_MIN_DEG_S : TT_NEMA_V_MIN_DEG_S;
  float vCruise = (g_motorType == 0) ? TT_28BYJ_V_CRUISE_DEG_S : TT_NEMA_V_CRUISE_DEG_S;
  float aMax = (g_motorType == 0) ? TT_28BYJ_A_MAX_DEG_S2 : TT_NEMA_A_MAX_DEG_S2;

  float rampMaxDeg = (PI * 0.25f) * (vCruise * vCruise - vMin * vMin) / max(1.0f, aMax);
  long rampMaxSteps = max(16L, lroundf(rampMaxDeg * stepsPerDeg));
  long ramp = min(total / 2L, rampMaxSteps);
  float vPeakSq = vMin * vMin + (vCruise * vCruise - vMin * vMin) * ((float)ramp / (float)rampMaxSteps);

  float vSq = vPeakSq;
  if (ramp > 0 && done < ramp) {
    float u = (float)done / (float)max(1L, ramp);
    vSq = vMin * vMin + (vPeakSq - vMin * vMin) * (0.5f - 0.5f * cosf(u * PI));
  } else if (ramp > 0 && rem < ramp) {
    float u = (float)rem / (float)max(1L, ramp);
    vSq = vMin * vMin + (vPeakSq - vMin * vMin) * (0.5f - 0.5f * cosf(u * PI));
  }

  float vStepsPerSec = max(1.0f, sqrtf(max(1.0f, vSq)) * stepsPerDeg);
  unsigned long intervalUs = (unsigned long)(1000000.0f / vStepsPerSec);
  return constrain(intervalUs, (g_motorType == 0) ? 1350UL : 190UL, 6000UL);
}

void startTurntableMove(float targetDeg) {
  if (!isfinite(targetDeg)) return;
  float clamped = constrain(targetDeg, TURNTABLE_MIN_DEG, TURNTABLE_MAX_DEG);
  long tgt = lroundf((clamped / 360.0f) * stepsPerRev());
  if (tgt == g_currSteps) {
    g_stepperMoving = false;
    return;
  }
  if (!isMotionActive() && !g_lcdOverrideActive &&
      (unsigned long)(millis() - g_lcdLastWriteMs) >= LCD_MIN_UPDATE_MS) {
    char ttBuf[17];
    snprintf(ttBuf, sizeof(ttBuf), "TT %+.1f deg", clamped);
    lcdShowImmediate("Turntable Move", ttBuf);
  }
  long totalSteps = labs(tgt - g_currSteps);
  g_ttCoilHoldPending = false;
  g_moveStartSteps = g_currSteps;
  g_targetSteps = tgt;
  g_ttNextStepIntervalUs = computeTurntableStepIntervalUs(0L, totalSteps, totalSteps);
  g_lastStepUs = micros();
  g_stepperMoving = true;
  if (g_motorType == 1) {
    digitalWrite(PIN_DIR, (g_targetSteps > g_currSteps) ? HIGH : LOW);
    digitalWrite(PIN_TMC_EN, LOW);  // Active-low enable on dedicated GPIO 23
  }
}

void emergencyStopAndHomeServo() {
  g_stepperMoving = false;
  g_targetSteps = g_currSteps;
  releaseStepperCoils();
  if (g_elevMode == 1) {
    // Keep ELEV_EN enabled (holding torque) so the XL arm never drops!
    g_homePhase = HOME_IDLE;
    g_elevProbeActive = false;
    g_elevProbeStepsRemaining = 0;
    if (g_armHomed) {
      startArmMove(ARM_PARK_DEG, 28.0f);
    } else {
      g_armMoving = false;
      g_elevTargetSteps = g_elevCurrSteps;
      g_armTargetDeg = g_armDeg;
    }
  } else {
    startArmMove(ARM_PARK_DEG, 28.0f);
  }
}

static inline void pulseElevationStep() {
  digitalWrite(PIN_ELEV_STEP, HIGH);
  delayMicroseconds(10);
  digitalWrite(PIN_ELEV_STEP, LOW);
}

void updateMotion() {
  // 1. Elevation Arm Motion (Compact Servo S-curve OR AutoRig XL Planetary NEMA 17 + TMC2209 #2)
  if (g_elevMode == 1) {
    if (g_elevProbeActive) {
      // Safe bounded pre-home direction probe ([-3..+3] deg at gentle 3.0 deg/s; NEVER sets g_armHomed!)
      if (g_elevProbeStepsRemaining <= 0 || (g_elevProbeDir < 0 && isHomeSwitchTriggered())) {
        g_elevProbeActive = false;
        g_elevProbeStepsRemaining = 0;
        g_armMoving = false;
      } else {
        float spd = elevStepsPerDeg();
        unsigned long stepUs = constrain((unsigned long)(1000000.0f / max(1.0f, 3.0f * spd)), 400UL, 8000UL);
        unsigned long nowUs = micros();
        if ((unsigned long)(nowUs - g_elevLastStepUs) >= stepUs) {
          g_elevLastStepUs = nowUs;
          pulseElevationStep();
          g_elevNetProbeSteps += g_elevProbeDir;
          g_elevProbeStepsRemaining--;
          if (g_elevProbeStepsRemaining <= 0) {
            g_elevProbeActive = false;
            g_armMoving = false;
          }
        }
      }
    } else if (g_homePhase != HOME_IDLE) {
      float spd = elevStepsPerDeg();
      // First seek after boot/config change runs gently at 3.0 deg/s so builder can E-stop if coils are reversed!
      float seekSpeed = g_elevFirstHomePending ? 3.0f : 10.0f;
      float targetDegPerSec = (g_homePhase == HOME_FINE_SEEK) ? 3.5f : ((g_homePhase == HOME_BACKOFF) ? 8.0f : seekSpeed);
      unsigned long stepUs = constrain((unsigned long)(1000000.0f / max(1.0f, targetDegPerSec * spd)), 320UL, 8000UL);
      unsigned long nowUs = micros();
      if ((unsigned long)(nowUs - g_elevLastStepUs) >= stepUs) {
        g_elevLastStepUs = nowUs;

        if (g_homePhase == HOME_SEEK_SWITCH) {
          if (isHomeSwitchTriggered()) {
            // Switch hit (debounced >= 5 ms) -> back off cleanly before fine creep
            g_homePhase = HOME_BACKOFF;
            g_homeStepsTaken = 0;
            g_homeBackoffTarget = max(10L, lroundf(ELEV_HOME_BACKOFF_DEG * spd));
            g_homeMaxSteps = max(20L, lroundf(10.0f * spd));
            digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(true));
          } else if (g_homeStepsTaken >= g_homeMaxSteps) {
            // Safety timeout: switch never triggered within 60° -> halt and hold safely
            g_homePhase = HOME_IDLE;
            g_armMoving = false;
            g_armHomed = false;
            Serial.println("[Elev] ERROR: Homing timeout (60 deg limit) — check KW11-3Z switch on GPIO 14!");
          } else {
            pulseElevationStep();
            g_homeStepsTaken++;
          }
        } else if (g_homePhase == HOME_BACKOFF) {
          if (!isHomeSwitchTriggered() && g_homeStepsTaken >= g_homeBackoffTarget) {
            g_homePhase = HOME_FINE_SEEK;
            g_homeStepsTaken = 0;
            g_homeMaxSteps = max(20L, lroundf(ELEV_HOME_FINE_MAX_DEG * spd));
            digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(false));
          } else if (g_homeStepsTaken >= g_homeMaxSteps) {
            g_homePhase = HOME_IDLE;
            g_armMoving = false;
            g_armHomed = false;
            Serial.println("[Elev] ERROR: Home switch stuck LOW during backoff!");
          } else {
            pulseElevationStep();
            g_homeStepsTaken++;
          }
        } else if (g_homePhase == HOME_FINE_SEEK) {
          if (isHomeSwitchTriggered()) {
            // Zero reference at exact 15.0° switch trip, mark homed, and park cleanly at 20.0°
            g_elevCurrSteps = 0;
            g_elevTargetSteps = 0;
            g_armDeg = ARM_MIN_DEG;
            g_armTargetDeg = ARM_MIN_DEG;
            g_armHomed = true;
            g_elevFirstHomePending = false;
            g_homePhase = HOME_IDLE;
            g_armMoving = false;
            Serial.println("[Elev] Homed cleanly at 15.0 deg -> parking at 20.0 deg.");
            startArmMove(ARM_PARK_DEG);
          } else if (g_homeStepsTaken >= g_homeMaxSteps) {
            g_homePhase = HOME_IDLE;
            g_armMoving = false;
            g_armHomed = false;
            Serial.println("[Elev] ERROR: Fine homing seek timeout!");
          } else {
            pulseElevationStep();
            g_homeStepsTaken++;
          }
        }
      }
    } else if (g_armMoving) {
      long total = labs(g_elevTargetSteps - g_elevMoveStartSteps);
      long done = labs(g_elevCurrSteps - g_elevMoveStartSteps);
      long rem = labs(g_elevTargetSteps - g_elevCurrSteps);

      if (rem == 0) {
        g_armMoving = false;
        g_armDeg = ARM_MIN_DEG + ((float)g_elevCurrSteps / elevStepsPerDeg());
      } else {
        int dir = (g_elevTargetSteps > g_elevCurrSteps) ? 1 : -1;
        // Hardware endstop safety guard during downward motion
        if (dir < 0 && isHomeSwitchTriggered()) {
          g_elevCurrSteps = 0;
          g_elevTargetSteps = 0;
          g_armDeg = ARM_MIN_DEG;
          g_armTargetDeg = ARM_MIN_DEG;
          g_armMoving = false;
        } else {
          float spd = elevStepsPerDeg();
          // Smooth S-curve trapezoidal velocity profile (~4 deg/s start/stop, ~16 deg/s cruise)
          unsigned long minDelayUs = constrain((unsigned long)(1000000.0f / max(1.0f, 16.0f * spd)), 220UL, 2500UL);
          unsigned long maxDelayUs = minDelayUs * 3UL;
          long ramp = min(total / 3L, max(12L, lroundf(4.0f * spd)));
          unsigned long stepIntervalUs = minDelayUs;
          if (done < ramp) {
            float t = (float)done / (float)max(1L, ramp);
            float ease = 0.5f + 0.5f * cosf(t * PI);  // 1.0 -> 0.0 S-curve accel
            stepIntervalUs = minDelayUs + (unsigned long)(ease * (float)(maxDelayUs - minDelayUs));
          } else if (rem < ramp) {
            float t = (float)rem / (float)max(1L, ramp);
            float ease = 0.5f + 0.5f * cosf(t * PI);  // 0.0 -> 1.0 S-curve decel
            stepIntervalUs = minDelayUs + (unsigned long)(ease * (float)(maxDelayUs - minDelayUs));
          }

          unsigned long nowUs = micros();
          if ((unsigned long)(nowUs - g_elevLastStepUs) >= stepIntervalUs) {
            g_elevLastStepUs = nowUs;
            long nextSteps = g_elevCurrSteps + dir;
            long maxSteps = elevMaxSteps();
            if (nextSteps < 0L || nextSteps > maxSteps) {
              g_armMoving = false;
              g_elevTargetSteps = g_elevCurrSteps;
            } else {
              pulseElevationStep();
              g_elevCurrSteps = nextSteps;
              g_armDeg = ARM_MIN_DEG + ((float)g_elevCurrSteps / spd);
              if (g_elevCurrSteps == g_elevTargetSteps) {
                g_armMoving = false;
              }
            }
          }
        }
      }
    }
  } else if (g_armMoving) {
    // Compact mode: non-blocking cosine S-curve servo ramp (rate-limited to 50Hz / 20ms)
    unsigned long nowMs = millis();
    unsigned long elapsed = nowMs - g_armMoveStartMs;
    if (elapsed >= g_armMoveDurMs) {
      g_armDeg = g_armTargetDeg;
      armServo.writeMicroseconds(armDegToMicros(g_armDeg));
      g_lastServoWriteMs = nowMs;
      g_armMoving = false;
    } else if ((unsigned long)(nowMs - g_lastServoWriteMs) >= 20UL) {
      g_lastServoWriteMs = nowMs;
      float t = (float)elapsed / (float)g_armMoveDurMs;
      float eased = 0.5f - 0.5f * cosf(t * PI);
      g_armDeg = g_armStartDeg + (g_armTargetDeg - g_armStartDeg) * eased;
      armServo.writeMicroseconds(armDegToMicros(g_armDeg));
    }
  }

  // 2. Non-blocking zero-jerk cosine-v^2 S-curve turntable advance
  if (g_stepperMoving) {
    long total = labs(g_targetSteps - g_moveStartSteps);
    long done = labs(g_currSteps - g_moveStartSteps);
    long rem = labs(g_targetSteps - g_currSteps);

    if (rem == 0) {
      g_stepperMoving = false;
      if (g_motorType == 1) {
        g_ttCoilHoldPending = true;
        g_ttCoilReleaseAtMs = millis() + TT_NEMA_COIL_HOLD_MS;
      } else {
        releaseStepperCoils();
      }
      return;
    }

    unsigned long nowUs = micros();
    if ((unsigned long)(nowUs - g_lastStepUs) >= g_ttNextStepIntervalUs) {
      g_lastStepUs = nowUs;
      int dir = (g_targetSteps > g_currSteps) ? 1 : -1;
      g_currSteps += dir;
      if (g_motorType == 0) {
        int phase = (int)(((g_currSteps % 8) + 8) % 8);
        digitalWrite(PIN_IN1, HALF_STEP_SEQ[phase][0]);
        digitalWrite(PIN_IN2, HALF_STEP_SEQ[phase][1]);
        digitalWrite(PIN_IN3, HALF_STEP_SEQ[phase][2]);
        digitalWrite(PIN_IN4, HALF_STEP_SEQ[phase][3]);
      } else {
        digitalWrite(PIN_STEP, HIGH);
        delayMicroseconds(4);  // 40x TMC2209 100 ns t_STEP requirement
        digitalWrite(PIN_STEP, LOW);
      }
      if (g_currSteps == g_targetSteps) {
        g_stepperMoving = false;
        if (g_motorType == 1) {
          g_ttCoilHoldPending = true;
          g_ttCoilReleaseAtMs = millis() + TT_NEMA_COIL_HOLD_MS;
        } else {
          releaseStepperCoils();
        }
      } else {
        g_ttNextStepIntervalUs = computeTurntableStepIntervalUs(done + 1L, rem - 1L, total);
      }
    }
  } else if (g_ttCoilHoldPending && (long)(millis() - g_ttCoilReleaseAtMs) >= 0) {
    g_ttCoilHoldPending = false;
    releaseStepperCoils();
  }
}

// ===================== NON-BLOCKING BUTTON WEBHOOK TASK =====================
static void buttonCallbackTask(void* arg) {
  CallbackPayload* payload = static_cast<CallbackPayload*>(arg);
  if (payload != nullptr && WiFi.status() == WL_CONNECTED) {
    HTTPClient http;
    http.setConnectTimeout(2500);
    http.setTimeout(3500);
    bool began = false;
    WiFiClient plainClient;
    WiFiClientSecure tlsClient;

    if (strncmp(payload->url, "https://", 8) == 0) {
      // Local LAN Studio server uses a self-signed TLS cert by default
      tlsClient.setInsecure();
      began = http.begin(tlsClient, payload->url);
    } else {
      began = http.begin(plainClient, payload->url);
    }

    if (began) {
      http.addHeader("Content-Type", "application/json");
      if (payload->token[0] != '\0') {
        http.addHeader("X-OrbitScan-Token", payload->token);
      }
      int code = http.POST((uint8_t*)payload->body, strlen(payload->body));
      Serial.printf("[Button] Webhook POST %s -> HTTP %d\n", payload->url, code);
      http.end();
    } else {
      Serial.printf("[Button] Failed to init HTTP client for %s\n", payload->url);
    }
  }
  delete payload;
  vTaskDelete(nullptr);
}

static void dispatchButtonAction(const char* action, uint32_t pressMs) {
  uint32_t seq = g_buttonTriggerSeq.fetch_add(1) + 1;

  char cbUrl[sizeof(g_shared.studioCallbackUrl)];
  char token[sizeof(g_shared.authToken)];

  lockState();
  strlcpy(g_shared.pendingAction, action, sizeof(g_shared.pendingAction));
  strlcpy(cbUrl, g_shared.studioCallbackUrl, sizeof(cbUrl));
  strlcpy(token, g_shared.authToken, sizeof(token));
  unlockState();

  Serial.printf("[Button] Trigger #%lu: action=%s press_ms=%lu\n",
                (unsigned long)seq, action, (unsigned long)pressMs);

  if (strcmp(action, "abort_scan") == 0) {
    emergencyStopAndHomeServo();
    triggerStatusBlink(4, 70UL);
    lcdTriggerBanner("STOPPED!", "Btn Abort Scan", 4000UL, true);
  } else {
    triggerStatusBlink(2, 110UL);
    lcdTriggerBanner("Button Pressed", "Starting Scan...", 3000UL, !g_lcdOverrideHasExpiry);
  }

  if (cbUrl[0] != '\0' && !g_apMode && WiFi.status() == WL_CONNECTED) {
    JsonDocument doc;
    doc["action"] = action;
    doc["seq"] = seq;
    doc["press_ms"] = pressMs;
    doc["hostname"] = fullHostname();
  doc["rig_name"] = g_rigName;
    doc["ip"] = currentIpString();
    doc["fw_version"] = FW_VERSION;

    String body;
    serializeJson(doc, body);

    CallbackPayload* payload = new CallbackPayload();
    if (payload != nullptr) {
      strlcpy(payload->url, cbUrl, sizeof(payload->url));
      strlcpy(payload->token, token, sizeof(payload->token));
      strlcpy(payload->body, body.c_str(), sizeof(payload->body));
      // Pin to Core 0 (Wi-Fi core) with 8 KB stack (safe for TLS handshake) so Core 1 stepper timing is never delayed
      BaseType_t ok = xTaskCreatePinnedToCore(
          buttonCallbackTask, "btn_cb", 8192, payload, 1, nullptr, 0);
      if (ok != pdPASS) {
        delete payload;
      }
    }
  }
}

void updateButton() {
  bool raw = digitalRead(PIN_START_BUTTON);  // HIGH = released, LOW = pressed
  unsigned long now = millis();

  if (raw != g_buttonRawLast) {
    g_buttonLastDebounceMs = now;
    g_buttonRawLast = raw;
  }

  if ((unsigned long)(now - g_buttonLastDebounceMs) >= BTN_DEBOUNCE_MS) {
    if (raw != g_buttonStableState) {
      g_buttonStableState = raw;
      if (!g_buttonStableState) {
        // Button just pressed down (active-LOW)
        g_buttonPressStartMs = now;
        g_buttonLongPressFired = false;
      } else {
        // Button released
        unsigned long heldMs = (unsigned long)(now - g_buttonPressStartMs);
        if (!g_buttonLongPressFired && heldMs < BTN_SHORT_MAX_MS) {
          dispatchButtonAction("start_scan", (uint32_t)heldMs);
        }
      }
    }
  }

  // Fire long-press abort immediately once held >= 1.5 s (no need to wait for release)
  if (!g_buttonStableState && !g_buttonLongPressFired) {
    unsigned long heldMs = (unsigned long)(now - g_buttonPressStartMs);
    if (heldMs >= BTN_LONG_PRESS_MS) {
      g_buttonLongPressFired = true;
      dispatchButtonAction("abort_scan", (uint32_t)heldMs);
    }
  }
}

// ===================== NVS CONFIGURATION STORAGE =====================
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
  g_elevMode = prefs.getInt("elev_mode", ORBITSCAN_DEFAULT_ELEV_MODE);
  if (g_elevMode != 0 && g_elevMode != 1) {
    g_elevMode = 0;
  }
  g_elevationGearRatio = clampElevationGearRatio(
      prefs.getFloat("elev_ratio", ORBITSCAN_DEFAULT_ELEVATION_GEAR_RATIO));
  g_elevDirInvert = prefs.getBool("elev_inv", false);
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
  prefs.putInt("elev_mode", g_elevMode);
  prefs.putFloat("elev_ratio", clampElevationGearRatio(g_elevationGearRatio));
  prefs.putBool("elev_inv", g_elevDirInvert);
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
  return provided == expected;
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
  doc["hostname"] = fullHostname();
  doc["rig_name"] = g_rigName;
  doc["motor_type"] = motorTypeName();
  doc["rig_profile"] = rigProfileName();
  doc["elev_mode"] = elevModeName();
  doc["elev_dir_invert"] = g_elevDirInvert;
  doc["arm_homed"] = g_armHomed;
  doc["home_switch_triggered"] = isHomeSwitchTriggered();
  doc["servo_travel_deg"] = SERVO_TRAVEL_DEG;
  doc["gear_ratio"] = GEAR_RATIO;
  doc["elevation_gear_ratio"] = roundf(g_elevationGearRatio * 100.0f) / 100.0f;
  doc["turntable_deg"] = roundf(currentTurntableDeg() * 100.0f) / 100.0f;
  doc["arm_deg"] = roundf(g_armDeg * 10.0f) / 10.0f;
  doc["led_mask"] = g_ledMask;
  doc["busy"] = (g_stepperMoving || g_armMoving || g_homePhase != HOME_IDLE || g_elevProbeActive);
  doc["ip"] = currentIpString();
  doc["ap_mode"] = g_apMode;
  doc["rssi"] = g_apMode ? 0 : WiFi.RSSI();
  doc["uptime_s"] = (uint32_t)(millis() / 1000UL);
  doc["button_pressed"] = !g_buttonStableState;
  doc["button_trigger_seq"] = g_buttonTriggerSeq.load();
  if (pending[0] != '\0') {
    doc["pending_action"] = pending;
  } else {
    doc["pending_action"] = nullptr;
  }
  doc["callback_configured"] = (cbUrl[0] != '\0');
  doc["auth_required"] = authReq;
  JsonObject displayObj = doc["display"].to<JsonObject>();
  displayObj["detected"] = g_lcdDetected;
  displayObj["type"] = g_lcdDetected ? "lcd1602_i2c" : "none";
  if (g_lcdDetected) {
    char addrBuf[8];
    snprintf(addrBuf, sizeof(addrBuf), "0x%02x", (unsigned int)g_lcdAddr);
    displayObj["address"] = addrBuf;
  } else {
    displayObj["address"] = nullptr;
  }
  displayObj["sda_pin"] = PIN_LCD_SDA;
  displayObj["scl_pin"] = PIN_LCD_SCL;
  // Never leak studio_callback_url to unauthenticated callers when auth is enabled (or on unauth /status)
  if (includePrivateFields && (!authReq || hasValidAuthHeader())) {
    doc["studio_callback_url"] = cbUrl;
  }
}

void handleStatus() {
  bool authConfigured = false;
  bool authed = hasValidAuthHeader(&authConfigured);
  sendCorsHeaders(false);
  JsonDocument doc;
  populateStatusJson(doc, authConfigured && authed);
  String out;
  serializeJson(doc, out);
  server.send(200, "application/json", out);
}

void handleStatusWithAck(bool acked, bool authenticated) {
  sendCorsHeaders(true);
  JsonDocument doc;
  populateStatusJson(doc, authenticated);
  doc["acked"] = acked;
  String out;
  serializeJson(doc, out);
  server.send(200, "application/json", out);
}

void handleButtonAck() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendCorsHeaders(true);
    server.send(400, "application/json", "{\"error\":\"Invalid JSON\"}");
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

void handleConfig() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendCorsHeaders(true);
    server.send(400, "application/json", "{\"error\":\"Invalid JSON\"}");
    return;
  }

  bool changed = false;
  bool motorChanged = false;

  if (doc["studio_callback_url"].is<const char*>()) {
    String raw = doc["studio_callback_url"].as<const char*>();
    String norm = normalizeCallbackUrl(raw);
    if (raw.length() > 0 && norm.length() == 0) {
      sendCorsHeaders(true);
      server.send(400, "application/json", "{\"error\":\"studio_callback_url must start with http:// or https://\"}");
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

  int requestedElevMode = g_elevMode;
  float requestedRatio = g_elevationGearRatio;
  bool requestedDirInvert = g_elevDirInvert;
  bool hasProfile = doc["rig_profile"].is<const char*>();
  bool hasElevMode = doc["elev_mode"].is<const char*>() || doc["elev_mode"].is<int>();
  bool hasRatio = doc["elevation_gear_ratio"].is<float>() || doc["elevation_gear_ratio"].is<int>();
  bool hasDirInvert = doc["elev_dir_invert"].is<bool>();

  if (hasProfile) {
    String prof = doc["rig_profile"].as<const char*>();
    prof.toLowerCase();
    if (prof == "xl_450" || prof == "xl") {
      requestedElevMode = 1;
      requestedRatio = ELEV_DEFAULT_XL_RATIO;  // used only when the request names no ratio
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
    requestedRatio = clampElevationGearRatio(doc["elevation_gear_ratio"].as<float>());
  }
  if (hasDirInvert) {
    requestedDirInvert = doc["elev_dir_invert"].as<bool>();
  }

  bool driveChangeRequested =
      (requestedElevMode != g_elevMode) ||
      (fabsf(requestedRatio - g_elevationGearRatio) > 0.001f) ||
      (requestedDirInvert != g_elevDirInvert);

  if (driveChangeRequested) {
    bool confirmed = doc["confirm_hardware"].is<bool>() && doc["confirm_hardware"].as<bool>();
    if (!confirmed) {
      sendCorsHeaders(true);
      server.send(
          400,
          "application/json",
          "{\"error\":\"Changing elev_mode, elevation_gear_ratio, or elev_dir_invert requires confirm_hardware:true (verify physical elevation drive & direction match)\"}"
      );
      return;
    }
    // Safety interlock: immediately stop arm, disable outputs (servo detach + ELEV_EN HIGH), and require explicit re-home!
    g_elevMode = requestedElevMode;
    g_elevationGearRatio = requestedRatio;
    g_elevDirInvert = requestedDirInvert;
    g_armHomed = false;
    g_elevFirstHomePending = true;
    g_armDeg = ARM_PARK_DEG;
    g_armTargetDeg = ARM_PARK_DEG;
    configureElevationPins();
    changed = true;
  }

  if (doc["rig_name"].is<const char*>()) {
    String newName = sanitizeRigName(String(doc["rig_name"].as<const char*>()));
    if (newName != g_rigName) {
      g_rigName = newName;
      changed = true;
    }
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
    g_stepperMoving = false;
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

void handleLeds() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendCorsHeaders(true);
    server.send(400, "application/json", "{\"error\":\"Invalid JSON\"}");
    return;
  }
  if (doc["mask"].is<int>()) {
    applyLedMask((uint8_t)doc["mask"].as<int>());
  } else if (doc["index"].is<int>()) {
    int idx = doc["index"].as<int>();
    applyLedMask((idx >= 0 && idx < 4) ? (1 << idx) : 0);
  } else if (doc["all"].is<bool>()) {
    applyLedMask(doc["all"].as<bool>() ? 0x0F : 0x00);
  }
  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

void handleMove() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendCorsHeaders(true);
    server.send(400, "application/json", "{\"error\":\"Invalid JSON\"}");
    return;
  }
  bool wantsProbe = doc["arm_probe_deg"].is<float>() || doc["arm_probe_deg"].is<int>();
  bool wantsArm = doc["arm_deg"].is<float>() || doc["arm_deg"].is<int>();
  if (wantsProbe && wantsArm) {
    sendCorsHeaders(true);
    server.send(400, "application/json", "{\"error\":\"Cannot combine arm_probe_deg and arm_deg in the same request\"}");
    return;
  }
  if (wantsArm && g_elevMode == 1 && !g_armHomed) {
    sendCorsHeaders(true);
    server.send(
        409,
        "application/json",
        "{\"error\":\"Elevation stepper not homed — run POST /home before moving arm_deg\"}"
    );
    return;
  }
  if (wantsProbe) {
    if (g_elevMode != 1) {
      sendCorsHeaders(true);
      server.send(400, "application/json", "{\"error\":\"arm_probe_deg is only supported when elev_mode is stepper\"}");
      return;
    }
    if (g_armHomed) {
      sendCorsHeaders(true);
      server.send(409, "application/json", "{\"error\":\"Arm is already homed — use arm_deg instead of arm_probe_deg\"}");
      return;
    }
    float probeDeg = doc["arm_probe_deg"].as<float>();
    if (!isfinite(probeDeg) || probeDeg < -3.0f || probeDeg > 3.0f) {
      sendCorsHeaders(true);
      server.send(400, "application/json", "{\"error\":\"arm_probe_deg must be between -3.0 and +3.0 degrees\"}");
      return;
    }
    float spd = elevStepsPerDeg();
    float projectedNetDeg = ((float)g_elevNetProbeSteps / max(1.0f, spd)) + probeDeg;
    if (fabsf(projectedNetDeg) > (ELEV_PROBE_NET_MAX_DEG + 0.01f)) {
      sendCorsHeaders(true);
      server.send(
          400,
          "application/json",
          "{\"error\":\"Cumulative unhomed probe limit (+/-6.0 deg) exceeded — run POST /home\"}"
      );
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

void handleStep() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendCorsHeaders(true);
    server.send(400, "application/json", "{\"error\":\"Invalid JSON\"}");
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

void handleHome() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  float rem = fmodf(currentTurntableDeg(), 360.0f);
  if (rem > 180.0f) rem -= 360.0f;
  if (rem < -180.0f) rem += 360.0f;
  startTurntableMove(currentTurntableDeg() - rem);
  startElevationHoming();
  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

void handleZero() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  g_stepperMoving = false;
  releaseStepperCoils();
  g_currSteps = 0;
  g_targetSteps = 0;
  sendCorsHeaders(true);
  JsonDocument resp;
  populateStatusJson(resp, true);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

void handleStop() {
  // Intentionally unauthenticated emergency stop (e-stop): stopping motion is always safe!
  // In XL stepper mode, keep PIN_ELEV_EN LOW (holding torque) so the 415 mm arm never drops!
  g_stepperMoving = false;
  g_armMoving = false;
  g_homePhase = HOME_IDLE;
  g_elevProbeActive = false;
  g_elevProbeStepsRemaining = 0;
  g_targetSteps = g_currSteps;
  g_elevTargetSteps = g_elevCurrSteps;
  g_armTargetDeg = g_armDeg;
  releaseStepperCoils();
  lcdTriggerBanner("STOPPED!", "E-Stop Activated", 4000UL, true);
  sendCorsHeaders(false);
  JsonDocument resp;
  populateStatusJson(resp, false);
  String out;
  serializeJson(resp, out);
  server.send(200, "application/json", out);
}

void handleDisplay() {
  if (!requireAuth()) return;
  if (!requireJsonContentType()) return;

  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain")) != DeserializationError::Ok) {
    sendCorsHeaders(true);
    server.send(400, "application/json", "{\"error\":\"Invalid JSON\"}");
    return;
  }

  const char* rawLine1 = doc["line1"].is<const char*>() ? doc["line1"].as<const char*>() : "";
  const char* rawLine2 = doc["line2"].is<const char*>() ? doc["line2"].as<const char*>() : "";
  bool backlight = doc["backlight"].is<bool>() ? doc["backlight"].as<bool>() : true;
  float ttlSec = 0.0f;
  if (doc["ttl_s"].is<float>() || doc["ttl_s"].is<int>()) {
    float rawTtl = doc["ttl_s"].as<float>();
    if (isfinite(rawTtl) && rawTtl > 0.0f) {
      ttlSec = constrain(rawTtl, 0.0f, LCD_OVERRIDE_TTL_MAX_S);
    }
  }

  char clean1[17];
  char clean2[17];
  sanitizeLcdLine(rawLine1, clean1);
  sanitizeLcdLine(rawLine2, clean2);

  // Store sanitized override (cleared automatically after ttl_s when > 0, or held until next local event/override when 0)
  memcpy(g_lcdOverrideLines[0], clean1, 17);
  memcpy(g_lcdOverrideLines[1], clean2, 17);
  g_lcdOverrideBacklight = backlight;
  g_lcdOverrideActive = true;
  g_lcdOverrideHasExpiry = (ttlSec > 0.0f);
  g_lcdOverrideUntilMs = millis() + static_cast<unsigned long>(ttlSec * 1000.0f);
  g_lcdBannerActive = false;
  g_lcdDirty = true;

  sendCorsHeaders(true);
  JsonDocument resp;
  resp["ok"] = true;
  resp["detected"] = g_lcdDetected;
  if (g_lcdDetected) {
    char addrBuf[8];
    snprintf(addrBuf, sizeof(addrBuf), "0x%02x", (unsigned int)g_lcdAddr);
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

// ===================== SOFTAP CAPTIVE PORTAL SETUP UI =====================
void handleSetupPage() {
  if (!g_apMode && !requireAuth()) return;

  char cbUrl[sizeof(g_shared.studioCallbackUrl)];
  bool hasToken = false;
  lockState();
  strlcpy(cbUrl, g_shared.studioCallbackUrl, sizeof(cbUrl));
  hasToken = (g_shared.authToken[0] != '\0');
  unlockState();

  String modeLabel = g_apMode
      ? "Setup Mode (WPA2 AP: OrbitScan-Rig-Setup &middot; 192.168.4.1)"
      : ("Connected to LAN &middot; " + currentIpString() + " (" + fullHostname() + ")");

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
  if (g_elevMode == 0) html += F(" selected");
  html += F(">AutoRig Compact 202mm (DS3235 Servo 1:1 &middot; GPIO 18)</option>"
            "<option value='stepper:10.0'");
  if (g_elevMode == 1 && fabsf(g_elevationGearRatio - 10.0f) < 1.5f) html += F(" selected");
  html += F(">AutoRig XL 450mm (Planetary NEMA 17 MG10 / PG10 10:1 + TMC2209 #2)</option>"
            "<option value='stepper:13.73'");
  if (g_elevMode == 1 && g_elevationGearRatio >= 11.5f && g_elevationGearRatio < 17.0f) html += F(" selected");
  html += F(">AutoRig XL 450mm (Planetary NEMA 17 PG14 13.73:1 + TMC2209 #2)</option>"
            "<option value='stepper:5.18'");
  if (g_elevMode == 1 && g_elevationGearRatio < 8.5f) html += F(" selected");
  html += F(">AutoRig XL 450mm (Planetary NEMA 17 PG5 5.18:1 + TMC2209 #2)</option>"
            "<option value='stepper:19.2'");
  if (g_elevMode == 1 && g_elevationGearRatio >= 17.0f && g_elevationGearRatio < 19.6f) html += F(" selected");
  html += F(">AutoRig XL 450mm (Planetary NEMA 17 PG19 19.2:1 + TMC2209 #2)</option>"
            "<option value='stepper:20.0'");
  if (g_elevMode == 1 && g_elevationGearRatio >= 19.6f) html += F(" selected");
  html += F(">AutoRig XL 450mm (Planetary NEMA 17 MG20 20:1 + TMC2209 #2, recommended)</option></select>"
            "<label style='display:flex;align-items:center;gap:8px;margin-top:12px;cursor:pointer'>"
            "<input type='checkbox' name='elev_inv' value='1' style='width:auto;margin:0'");
  if (g_elevDirInvert) html += F(" checked");
  html += F("> Invert Elevation Stepper Direction (AutoRig XL coil polarity)</label>"
            "<label>mDNS Hostname</label>"
            "<input name='host' maxlength='32' value='");
  html += htmlEscape(g_hostname);
  html += F("' placeholder='orbitscan-rig'>"
            "<label>Optional API Token (X-OrbitScan-Token)</label>"
            "<input name='token' type='password' maxlength='64' placeholder='");
  html += hasToken ? F("Token set — leave blank to keep existing") : F("Optional shared secret (leave blank for open LAN)");
  html += F("'><label>Optional OrbitScan Studio Callback URL</label>"
            "<input name='cb' maxlength='200' value='");
  html += htmlEscape(String(cbUrl));
  html += F("' placeholder='https://your-studio-host:8443/api/rig/button-trigger'>"
            "<label style='display:flex;align-items:center;gap:8px;margin-top:14px;cursor:pointer'>"
            "<input type='checkbox' name='confirm_hardware' value='true' style='width:auto;margin:0'");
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
  html += F("<p class='hint'>Start Scan button (GPIO 27): short press (&lt;1.2s) starts 360&deg; scan; "
            "long press (&ge;1.5s) aborts &amp; homes; hold &ge;2s during power-on to re-enter Setup AP.</p></div></body></html>");

  server.send(200, "text/html", html);
}

void handleSetupSave() {
  // SECURITY (#13): On LAN (non-AP mode), NEVER allow unauthenticated /setup modification!
  // Require a configured shared auth token + valid requireAuth(), plus explicit confirm_hardware when changing motor/elevation.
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
      g_elevMode = (modeStr == "stepper") ? 1 : 0;
      g_elevationGearRatio = clampElevationGearRatio(ratioVal);
    }
  } else if (server.hasArg("elev_ratio")) {
    g_elevationGearRatio = clampElevationGearRatio(server.arg("elev_ratio").toFloat());
    g_elevMode = (g_elevationGearRatio >= 4.5f) ? 1 : 0;
  }
  g_elevDirInvert = server.hasArg("elev_inv") &&
                    (server.arg("elev_inv") == "1" || server.arg("elev_inv") == "true" || server.arg("elev_inv") == "on");
  if (server.hasArg("host")) {
    g_hostname = sanitizeHostname(server.arg("host"));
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
                htmlEscape(fullHostname()) + "</b>.</p></body></html>";
  server.send(200, "text/html", resp);

  g_pendingReboot = true;
  g_rebootAtMs = millis() + 1400UL;
}

static bool isBootPortalButtonHeld() {
  if (digitalRead(PIN_START_BUTTON) != LOW) {
    return false;
  }
  Serial.println("[Boot] GPIO 27 held LOW — hold 2.0s to enter SoftAP Setup Mode...");
  unsigned long t0 = millis();
  while ((unsigned long)(millis() - t0) < BTN_BOOT_PORTAL_MS) {
    digitalWrite(PIN_STATUS_LED, ((millis() / 100UL) % 2) ? HIGH : LOW);
    if (digitalRead(PIN_START_BUTTON) != LOW) {
      digitalWrite(PIN_STATUS_LED, LOW);
      return false;
    }
    delay(25);
  }
  digitalWrite(PIN_STATUS_LED, LOW);
  return true;
}

void startSoftApPortal() {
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
    Serial.printf("[mDNS] Active: http://%s\n", fullHostname().c_str());
  }
}

void connectWifiOrPortal(bool forcePortal) {
  if (forcePortal || g_wifiSsid.length() == 0) {
    Serial.println(forcePortal
                       ? "[Wi-Fi] Boot button held >=2s -> launching WPA2 SoftAP Setup Portal."
                       : "[Wi-Fi] No Wi-Fi SSID in NVS -> launching WPA2 SoftAP Setup Portal.");
    startSoftApPortal();
    return;
  }

  g_apMode = false;
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.setHostname(g_hostname.c_str());
  WiFi.begin(g_wifiSsid.c_str(), g_wifiPass.c_str());
  lcdShowImmediate("Connecting WiFi", g_wifiSsid.c_str());
  Serial.printf("[Wi-Fi] Connecting to '%s'", g_wifiSsid.c_str());

  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED && (unsigned long)(millis() - t0) < 20000UL) {
    digitalWrite(PIN_STATUS_LED, ((millis() / 250UL) % 2) ? HIGH : LOW);
    delay(250);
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
  if ((long)(now - g_nextWifiRetryMs) >= 0) {
    Serial.printf("[Wi-Fi] Retrying STA '%s' (next backoff %lu ms)...\n",
                  g_wifiSsid.c_str(), g_wifiRetryBackoffMs);
    WiFi.disconnect();
    WiFi.begin(g_wifiSsid.c_str(), g_wifiPass.c_str());
    g_nextWifiRetryMs = now + g_wifiRetryBackoffMs;
    g_wifiRetryBackoffMs = min(30000UL, g_wifiRetryBackoffMs * 2UL);
  }
}

void setup() {
  // P0 HARDWARE SAFETY: Drive BOTH TMC2209 EN pins HIGH (disabled) FIRST before anything else!
  pinMode(PIN_TMC_EN, OUTPUT);
  digitalWrite(PIN_TMC_EN, HIGH);
  pinMode(PIN_ELEV_EN, OUTPUT);
  digitalWrite(PIN_ELEV_EN, HIGH);

  // Immediately keep photometric LED ring pins LOW (OFF) so 1W LEDs never overload the 5V rail on boot
  for (int i = 0; i < 4; i++) {
    pinMode(PIN_LEDS[i], OUTPUT);
    digitalWrite(PIN_LEDS[i], LOW);
  }

  pinMode(PIN_STATUS_LED, OUTPUT);
  digitalWrite(PIN_STATUS_LED, LOW);
  pinMode(PIN_START_BUTTON, INPUT_PULLUP);
  pinMode(PIN_ELEV_HOME, INPUT_PULLUP);
  g_homeSwRawLast = (digitalRead(PIN_ELEV_HOME) != LOW);
  g_homeSwStable = g_homeSwRawLast;

  Serial.begin(115200);
  delay(100);

  g_stateMutex = xSemaphoreCreateMutex();

  loadConfigFromNvs();
  configureMotorPins();
  configureElevationPins();
  applyLedMask(0x00);
  lcdInit();

  // Reserve LEDC timer 0 in RAM (does not drive any pin until Compact servo attaches)
  ESP32PWM::allocateTimer(0);

  bool forcePortal = isBootPortalButtonHeld();
  connectWifiOrPortal(forcePortal);

  // Collect auth, CORS, and CSRF headers explicitly for ESP32 WebServer
  const char* headerKeys[] = {"X-OrbitScan-Token", "Authorization", "Content-Type", "Origin"};
  server.collectHeaders(headerKeys, 4);

  // Core Rig REST API
  server.on("/status", HTTP_GET, handleStatus);
  server.on("/move", HTTP_POST, handleMove);
  server.on("/step", HTTP_POST, handleStep);
  server.on("/home", HTTP_POST, handleHome);
  server.on("/zero", HTTP_POST, handleZero);
  server.on("/stop", HTTP_POST, handleStop);
  server.on("/leds", HTTP_POST, handleLeds);
  server.on("/display", HTTP_POST, handleDisplay);
  server.on("/button/ack", HTTP_POST, handleButtonAck);
  server.on("/config", HTTP_POST, handleConfig);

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

  // Disable WebServer's internal idle delay(1) so handleClient() never injects 1 ms jitter
  // into microsecond NEMA 17 step timing (M11).
  server.enableDelay(false);
  server.begin();
  Serial.printf("OrbitScan AutoRig v%s ready (motor=%s, elev=%s@%.2f:1, tmc_en=GPIO%d, elev_en=GPIO%d, home_sw=GPIO%d, btn=GPIO%d, leds=OFF).\n",
                FW_VERSION, motorTypeName(), elevModeName(), g_elevationGearRatio,
                PIN_TMC_EN, PIN_ELEV_EN, PIN_ELEV_HOME, PIN_START_BUTTON);
}

void loop() {
  static unsigned long lastNetServiceUs = 0UL;
  const unsigned long nowUs = micros();

  // Always service steppers at full microsecond cadence without WebServer idle-delay throttling (#19)!
  updateHomeSwitch();
  updateButton();
  updateMotion();
  updateStatusBlink();

  // When steppers are actively moving, throttle WebServer handleClient() to ~250 Hz (every 4 ms)
  // so WebServer's internal idle delay(1) never caps NEMA 17 step rates to ~1,000 steps/s,
  // while keeping /stop emergency-halt latency under 4 ms!
  const bool motionActive = isMotionActive();
  if (!motionActive) {
    lcdService();
  }
  if (!motionActive || (unsigned long)(nowUs - lastNetServiceUs) >= 4000UL) {
    lastNetServiceUs = nowUs;
    if (g_apMode) {
      dnsServer.processNextRequest();
    } else {
      updateWifiReconnect();
    }
    server.handleClient();
  }

  if (g_pendingReboot && (long)(millis() - g_rebootAtMs) >= 0) {
    ESP.restart();
  }
}
