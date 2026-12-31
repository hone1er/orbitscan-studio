// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * OrbitScan AutoRig v0.3.0 — Hardware Pinout, Mechanical & Safety Configuration.
 *
 * Pure C++ header (zero Arduino/ESP-IDF dependency) so host unit tests under
 * PlatformIO [env:native] share the exact same pins, bounds, and version string.
 */

#pragma once

#include <stddef.h>
#include <stdint.h>

#if !defined(ORBITSCAN_NATIVE_TEST) && defined(__has_include)
#if __has_include("secrets.h")
#include "secrets.h"
#endif
#if __has_include("ota_public_key.h")
#include "ota_public_key.h"
#endif
#endif

#ifndef ORBITSCAN_FW_VERSION
#define ORBITSCAN_FW_VERSION "0.3.0"
#endif
#ifndef ORBITSCAN_FW_VERSION_CODE
#define ORBITSCAN_FW_VERSION_CODE 300U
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
static constexpr uint32_t FW_VERSION_CODE = ORBITSCAN_FW_VERSION_CODE;
static constexpr const char* SETUP_AP_SSID = "OrbitScan-Rig-Setup";
static constexpr uint8_t DNS_PORT = 53;

// Signed LAN OTA constants (min_spiffs.csv dual-slot partition table: 0x1E0000 = 1,966,080 B per slot)
static constexpr uint32_t OTA_MAX_IMAGE_BYTES = 1966080U;
static constexpr const char* OTA_SIGNING_DOMAIN = "orbitscan-ota-v1";
static constexpr float ARM_PARK_TOLERANCE_DEG = 2.0f;

// Task Watchdog timeout (seconds); fed in loop() and long Wi-Fi/portal loops
static constexpr uint32_t WDT_TIMEOUT_S = 30U;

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
static constexpr float ELEV_DEFAULT_XL_RATIO = 10.0f;  // Fallback only: too low moves too little, too high overshoots

// Motion angle bounds (prevents lroundf overflow on arbitrary JSON inputs)
static constexpr float TURNTABLE_MIN_DEG = -36000.0f;
static constexpr float TURNTABLE_MAX_DEG =  36000.0f;
static constexpr float STEP_DELTA_MAX_DEG = 3600.0f;

// Smooth zero-jerk cosine-v^2 S-curve turntable motion parameters
// Compact NEMA 17 (16,400 usteps/rev = 45.556 steps/deg): 3s idle hold avoids backlash snap
static constexpr float         TT_NEMA_V_MIN_DEG_S      = 14.0f;
static constexpr float         TT_NEMA_V_CRUISE_DEG_S   = 100.0f;
static constexpr float         TT_NEMA_A_MAX_DEG_S2     = 340.0f;
static constexpr unsigned long TT_NEMA_MIN_STEP_US      = 190UL;
static constexpr unsigned long TT_NEMA_COIL_HOLD_MS     = 3000UL;
// AutoRig XL NEMA 17 (heavy Ø520 mm 8-wedge platter): gentle soft-stop ramp avoids skipped steps & arm sway
static constexpr float         TT_NEMA_XL_V_MIN_DEG_S    = 1.5f;
static constexpr float         TT_NEMA_XL_V_CRUISE_DEG_S = 35.0f;
static constexpr float         TT_NEMA_XL_A_MAX_DEG_S2   = 65.0f;
static constexpr unsigned long TT_NEMA_XL_MIN_STEP_US    = 550UL;
static constexpr unsigned long TT_NEMA_XL_MAX_STEP_US    = 20000UL;
// AutoRig XL Elevation planetary stepper soft-stop cruise & accel limits
static constexpr float         ELEV_XL_V_CRUISE_DEG_S    = 16.0f;
static constexpr float         ELEV_XL_A_MAX_DEG_S2      = 24.0f;
// 28BYJ-48 (20,888.34 half-steps/rev = 58.02 steps/deg): stay safely inside pull-in/pull-out torque
static constexpr float         TT_28BYJ_V_MIN_DEG_S     = 5.0f;
static constexpr float         TT_28BYJ_V_CRUISE_DEG_S  = 12.0f;
static constexpr float         TT_28BYJ_A_MAX_DEG_S2    = 35.0f;
static constexpr unsigned long TT_28BYJ_MIN_STEP_US     = 1350UL;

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
// IMPORTANT: Standard 1602 backpacks have 4.7 kOhm pull-ups tied to 5V VCC -> ALWAYS wire SDA/SCL
// through a BSS138 3.3V<->5V bi-directional I2C level shifter (never feed 5V pull-ups to ESP32 GPIOs!).
static constexpr int PIN_LCD_SDA = 4;
static constexpr int PIN_LCD_SCL = 5;
static constexpr uint8_t LCD_I2C_ADDR_PCF8574A = 0x3F;
static constexpr uint8_t LCD_I2C_ADDR_PCF8574  = 0x27;
static constexpr unsigned long LCD_MIN_UPDATE_MS = 200UL;
static constexpr float LCD_OVERRIDE_TTL_MAX_S = 3600.0f;

// Optional screen from https://github.com/hone1er/orbitscan-screens, which also says how to connect each one.
// These two pins are only free with NEMA 17 motors: the ULN2003 of a 28BYJ-48 build needs them. A screen can also use
// the I2C pins of the 1602 above.
static constexpr int PIN_SCREEN_TX = 33;  // Rig to screen
static constexpr int PIN_SCREEN_RX = 32;  // Screen to rig
static constexpr size_t SCREEN_CHOICE_SIZE = 32;  // Longest id of a screen, with the zero at its end

// Turning contacts A and B of the knob on such a screen, with 1 kOhm in series. They take the pins of the 1602, so a rig
// has one or the other. Pressing the knob is the start button on GPIO 27.
static constexpr int PIN_KNOB_A = PIN_LCD_SDA;
static constexpr int PIN_KNOB_B = PIN_LCD_SCL;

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

// Elevation Stepper Homing & Direction Probe Constants (AutoRig XL Planetary NEMA 17 + TMC2209 #2)
static constexpr bool          ELEV_DIR_UP_IS_HIGH      = true;   // Flip if motor wiring reverses elevation direction
static constexpr unsigned long HOME_SWITCH_DEBOUNCE_MS  = 5UL;    // >= 5 ms continuous LOW to reject stepper EMI
static constexpr float         ELEV_HOME_MAX_SEEK_DEG   = 60.0f;  // Full 50° travel + 10° safety margin
static constexpr float         ELEV_HOME_BACKOFF_DEG    = 3.0f;   // Back off 3° above switch before fine creep
static constexpr float         ELEV_HOME_FINE_MAX_DEG   = 8.0f;   // Max creep distance during fine seek
static constexpr float         ELEV_PROBE_SINGLE_MAX_DEG = 3.0f;  // Single pre-home direction probe bound [-3..+3] deg
static constexpr float         ELEV_PROBE_NET_MAX_DEG    = 6.0f;  // Cumulative pre-home probe bound [-6..+6] deg

// Physical Start Scan Button Timing
static constexpr unsigned long BTN_DEBOUNCE_MS      = 50UL;
static constexpr unsigned long BTN_SHORT_MAX_MS     = 1200UL;
static constexpr unsigned long BTN_LONG_PRESS_MS    = 1500UL;
static constexpr unsigned long BTN_SECOND_PRESS_MS  = 400UL;   // Longest pause between two presses that belong together
static constexpr unsigned long BTN_BOOT_PORTAL_MS   = 2000UL;
