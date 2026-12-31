// SPDX-License-Identifier: AGPL-3.0-or-later
#include "lcd_ui.h"

#include <Wire.h>
#include <math.h>
#include <string.h>

#include "code_page.h"
#include "config.h"
#include "display_privacy.h"
#include "http_api.h"
#include "knob_ui.h"
#include "motion_controller.h"
#include "safety_interlocks.h"

// Standard HD44780 4-bit backpack pinout: P0=RS, P1=RW, P2=E, P3=BL, P4..P7=D4..D7
static constexpr uint8_t LCD_BIT_RS = 0x01;
static constexpr uint8_t LCD_BIT_EN = 0x04;
static constexpr uint8_t LCD_BIT_BL = 0x08;

static bool          g_lcdDetected = false;
static uint8_t       g_lcdAddr = 0x00;
static bool          g_lcdBacklight = true;
static bool          g_lcdDisplayedBacklight = true;
static char          g_lcdDesired[2][17] = {"                ", "                "};
static char          g_lcdDisplayed[2][17] = {"", ""};
static bool          g_lcdDirty = false;
static unsigned long g_lcdLastWriteMs = 0UL;

static bool          g_lcdOverrideActive = false;
static bool          g_lcdOverrideHasExpiry = false;
static unsigned long g_lcdOverrideUntilMs = 0UL;
static bool          g_lcdOverrideBacklight = true;
static char          g_lcdOverrideLines[2][17] = {"                ", "                "};

static bool          g_lcdBannerActive = false;
static unsigned long g_lcdBannerUntilMs = 0UL;
static char          g_lcdBannerLines[2][17] = {"                ", "                "};

static constexpr unsigned long SCREEN_PAGE_MS = 20UL;      // How often the page is put together. It follows the knob
static constexpr unsigned long SCREEN_FLUSH_MS = 250UL;    // Longest wait for the screen, enough for a new page
static constexpr unsigned long SCREEN_UPDATE_MS = 40UL;    // The same between the moves of a scan
static constexpr unsigned long SCREEN_SIGNAL_MS = 3000UL;  // Slow, so that the Wi-Fi bars do not flicker
static orbitscan::Screens    g_screens;
static orbitscan::ScreenPage g_page;
static char                  g_screenChoice[SCREEN_CHOICE_SIZE] = "auto";
static bool                  g_screenChanged = false;  // Another screen was chosen, so start again with that one
static bool                  g_serialPinsFree = false;
static bool                  g_skipIntro = false;
static bool                  g_online = false;         // Connected to a router
static unsigned long         g_screenUsedMs = 0UL;     // The last turn, press, message or motion, for turning dark

// The page follows the rig all the time, except while the rig is too busy for that. The last page before it says why.
enum Moment : uint8_t { USUAL, BEFORE_MOTION, BEFORE_WORK };
static struct {
  Moment moment = USUAL;
  const char* line1 = "";
  const char* line2 = "";
} g_last;

static constexpr int SCREEN_DIM = 4;  // Percent, when Studio asks for the display light off. Still readable up close
static constexpr unsigned long DETAILS_MS = 20000UL;  // How long the hidden details are shown
static orbitscan::DisplayPrivacy g_privacy;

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
  orbitscan::sanitizeLcdLinePure(line1, clean1);
  orbitscan::sanitizeLcdLinePure(line2, clean2);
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

// ===================== THE PAGE OF THE SCREEN =====================
// Studio's second line while a scan waits for someone to move the arm: "Tap Btn: Ring 2". The page has a button for it.
const char* lcdNextRing() {
  static constexpr char BEFORE_IT[] = "Tap Btn: ";
  const bool waits = g_lcdOverrideActive && strncmp(g_lcdOverrideLines[1], BEFORE_IT, sizeof(BEFORE_IT) - 1) == 0;
  return waits ? g_lcdOverrideLines[1] + sizeof(BEFORE_IT) - 1 : "";
}

orbitscan::HomeSituation lcdSituation() {
  orbitscan::HomeSituation now;
  now.moving = isMotionActive() || g_last.moment == BEFORE_MOTION;
  now.message = g_last.moment == BEFORE_WORK;
  now.setup = httpApiIsApMode();
  now.online = g_online;
  now.detailsHide = g_privacy.enabled();
  now.turns = knobTurns();
  if (now.message || !(g_lcdBannerActive || g_lcdOverrideActive)) return now;

  const orbitscan::ScreenTone tone =
      orbitscan::screenToneFor(g_lcdBannerActive ? g_lcdBannerLines[0] : g_lcdOverrideLines[0]);
  now.stopped = tone == orbitscan::SCREEN_TONE_STOP;
  now.busy = tone == orbitscan::SCREEN_TONE_BUSY || tone == orbitscan::SCREEN_TONE_WAIT;
  now.waitsForArm = !g_lcdBannerActive && lcdNextRing()[0] != '\0';
  now.message = g_lcdBannerActive && !now.stopped && !now.busy;
  return now;
}

static bool screenIsDark() {
  const unsigned long after = static_cast<unsigned long>(g_menuSettings.darkAfterMin) * 60000UL;
  if (after == 0UL || !g_screens.ready() || codePageIsOpen()) return false;
  return static_cast<unsigned long>(millis() - g_screenUsedMs) >= after;
}

static int screenLight() {
  if (codePageIsOpen()) return g_menuSettings.brightness;  // Someone is pointing a phone at that
  if (screenIsDark()) return 0;
  const bool dim = g_lcdOverrideActive && !g_lcdOverrideBacklight && !g_lcdBannerActive;
  return dim ? min(SCREEN_DIM, g_menuSettings.brightness) : g_menuSettings.brightness;
}

bool lcdWake() {
  const bool wasDark = screenIsDark();
  g_screenUsedMs = millis();
  return wasDark;
}

// Same priority as on the 1602: a banner, then text from Studio, then the state of the rig itself
static void fillStatus() {
  const bool beforeMotion = g_last.moment == BEFORE_MOTION;
  if (g_last.moment == BEFORE_WORK || (beforeMotion && !g_lcdOverrideActive)) {
    orbitscan::screenSetStatus(g_page, g_last.line1, g_last.line2);
  } else if (g_lcdBannerActive && !beforeMotion) {
    orbitscan::screenSetStatus(g_page, g_lcdBannerLines[0], g_lcdBannerLines[1]);
  } else if (g_lcdOverrideActive) {
    orbitscan::screenSetStatus(g_page, g_lcdOverrideLines[0], lcdNextRing()[0] != '\0' ? "" : g_lcdOverrideLines[1]);
  } else if (httpApiIsApMode()) {
    orbitscan::screenSetStatus(g_page, "Wi-Fi setup", "Join with phone");
  } else if (!g_online) {
    orbitscan::screenSetStatus(g_page, "Wi-Fi lost", "Retrying...");
  } else {
    char photos[17] = "";
    if (g_menuSettings.photos > 0) snprintf(photos, sizeof(photos), "%d photos", g_menuSettings.photos);
    orbitscan::screenSetStatus(g_page, "Ready", photos);
  }
}

// Private details only go in when they may be seen. Every rig has the same setup network, so that is none.
static void fillPage() {
  static unsigned long lastSignalMs = 0UL;
  const unsigned long now = millis();
  if (lastSignalMs == 0UL || static_cast<unsigned long>(now - lastSignalMs) >= SCREEN_SIGNAL_MS) {
    lastSignalMs = now;
    g_page.signal = orbitscan::screenSignalBars(httpApiWifiRssi());
  }
  const bool setup = httpApiIsApMode();
  const bool hidden = g_privacy.hides(now);
  fillStatus();

  const String name = httpApiRigName();
  orbitscan::screenCopyText(g_page.name, sizeof(g_page.name),
                            (hidden || name.length() == 0) ? "OrbitScan Rig" : name.c_str());
  if (g_interlock.elevMode == 1 && !g_interlock.armHomed) {
    orbitscan::screenFormatDegrees(g_page.arm, NAN, false);  // Not known yet, shown as "--"
  } else {
    orbitscan::screenFormatDegrees(g_page.arm, g_armDeg, false);
  }
  orbitscan::screenFormatDegrees(g_page.table, currentTurntableDeg(), true);

  g_page.locked = hidden && !setup;
  g_page.timeLeft = g_privacy.timeLeft(now);
  if (g_page.locked) {
    orbitscan::screenCopyText(g_page.network, sizeof(g_page.network), g_online ? "Wi-Fi connected" : "No Wi-Fi");
    orbitscan::screenCopyText(g_page.address, sizeof(g_page.address), "Details hidden");
  } else {
    const String network = httpApiWifiSsid();
    const String address = httpApiCurrentIpString();
    orbitscan::screenCopyText(g_page.network, sizeof(g_page.network), setup ? SETUP_AP_SSID : network.c_str());
    orbitscan::screenCopyText(g_page.address, sizeof(g_page.address),
                              (setup || g_online) ? address.c_str() : "Not connected");
  }

  g_page.light = screenLight();
  g_page.starting = false;
  if (g_screens.showsPage()) g_skipIntro = false;
  g_page.urgent = g_skipIntro || g_lcdBannerActive || g_lcdOverrideActive;
  const char* note = setup ? "Wi-Fi setup" : (g_online ? "Connected" : "No Wi-Fi yet");
  orbitscan::screenCopyText(g_page.note, sizeof(g_page.note), note);
  knobShow(g_page);
}

static void fillLastPage(Moment moment, const char* line1, const char* line2) {
  g_last.moment = moment;
  g_last.line1 = line1;
  g_last.line2 = line2;
  fillPage();
  g_last.moment = USUAL;
}

bool lcdSetScreen(const char* choice) {
  if (!orbitscan::Screens::validChoice(choice) || strlen(choice) >= sizeof(g_screenChoice)) return false;
  g_screenChanged = g_screenChanged || strcmp(choice, g_screenChoice) != 0;
  orbitscan::screenCopyText(g_screenChoice, sizeof(g_screenChoice), choice);
  return true;
}

const char* lcdScreen() { return g_screenChoice; }

void lcdStartScreen(bool serialPinsFree) {
  g_serialPinsFree = serialPinsFree;
  g_screenChanged = false;
  orbitscan::ScreenPins pins;
  if (serialPinsFree) {
    pins.tx = PIN_SCREEN_TX;
    pins.rx = PIN_SCREEN_RX;
  }
  pins.sda = PIN_LCD_SDA;
  pins.scl = PIN_LCD_SCL;
  snprintf(g_page.version, sizeof(g_page.version), "v%s", FW_VERSION);
  g_screens.begin(pins, g_screenChoice);
}

void lcdStopScreen() { g_screens.end(); }
const orbitscan::ScreenEntry* lcdScreenInUse() { return g_screens.current(); }
bool lcdScreenAnswers() { return g_screens.answers(); }
bool lcdShowsPage() { return g_screens.showsPage(); }
void lcdSkipIntro() { g_skipIntro = true; }
int lcdCodeRoom() { return g_screens.codeRoom(); }

void lcdShowImmediate(const char* line1, const char* line2) {
  // Only flush immediately when no stepper/homing motion is active!
  if (isMotionActive()) return;
  g_privacy.hide();  // The caller is about to keep the main loop busy, so nobody would hide them later
  if (g_screens.ready()) {
    fillLastPage(BEFORE_WORK, line1, line2);
    g_screens.flush(g_page, SCREEN_FLUSH_MS);
  }
  if (!g_lcdDetected) return;
  lcdSetDesired(line1, line2, true);
  if (g_lcdDirty) {
    lcdFlushNow();
  }
}

void lcdPrepareForMotion(const char* line1, const char* line2) {
  if (isMotionActive()) return;
  const bool detailsSeen = g_privacy.hide();
  if (g_screens.ready()) {
    // While the motor moves, a press stops it. So the page has to show that button before it starts.
    const bool showsStop = g_page.buttons[0].stop && !g_page.menu.open && g_page.code == nullptr;
    g_screenUsedMs = millis();
    fillLastPage(BEFORE_MOTION, line1, line2);
    g_screens.flush(g_page, showsStop ? SCREEN_UPDATE_MS : SCREEN_FLUSH_MS);
  }
  if (!g_lcdDetected) return;
  const bool sayIt = !g_lcdOverrideActive && static_cast<unsigned long>(millis() - g_lcdLastWriteMs) >= LCD_MIN_UPDATE_MS;
  if (sayIt) {
    lcdSetDesired(line1, line2, true);
  } else if (detailsSeen) {
    lcdSetDesired("OrbitScan Rig", "Moving...", true);
  } else {
    return;
  }
  if (g_lcdDirty) {
    lcdFlushNow();
  }
}

void lcdSetPrivacy(bool on) {
  g_privacy.setEnabled(on);
  g_lcdDirty = true;
}

bool lcdPrivacy() { return g_privacy.enabled(); }
bool lcdHidesDetails() { return g_privacy.hides(millis()); }

void lcdToggleDetails() {
  if (!isMotionActive() && !g_privacy.hide()) g_privacy.show(millis(), DETAILS_MS);
}

void lcdTriggerBanner(const char* line1, const char* line2, unsigned long durationMs, bool clearOverride) {
  if (clearOverride) {
    g_lcdOverrideActive = false;
    g_lcdOverrideHasExpiry = false;
  }
  orbitscan::sanitizeLcdLinePure(line1, g_lcdBannerLines[0]);
  orbitscan::sanitizeLcdLinePure(line2, g_lcdBannerLines[1]);
  g_lcdBannerActive = true;
  g_lcdBannerUntilMs = millis() + durationMs;
  g_screenUsedMs = millis();
  g_lcdDirty = true;
}

void lcdSetOverride(const char* rawLine1,
                    const char* rawLine2,
                    bool backlight,
                    float ttlSec,
                    char clean1Out[17],
                    char clean2Out[17]) {
  float clampedTtl = 0.0f;
  if (isfinite(ttlSec) && ttlSec > 0.0f) {
    clampedTtl = constrain(ttlSec, 0.0f, LCD_OVERRIDE_TTL_MAX_S);
  }
  orbitscan::sanitizeLcdLinePure(rawLine1, clean1Out);
  orbitscan::sanitizeLcdLinePure(rawLine2, clean2Out);

  memcpy(g_lcdOverrideLines[0], clean1Out, 17);
  memcpy(g_lcdOverrideLines[1], clean2Out, 17);
  g_lcdOverrideBacklight = backlight;
  g_lcdOverrideActive = true;
  g_lcdOverrideHasExpiry = (clampedTtl > 0.0f);
  g_lcdOverrideUntilMs = millis() + static_cast<unsigned long>(clampedTtl * 1000.0f);
  g_screenUsedMs = millis();
  g_lcdBannerActive = false;
  g_lcdDirty = true;
  // The phone is paired, for example. A message that can wait does not close the code.
  if (orbitscan::screenToneFor(clean1Out) == orbitscan::SCREEN_TONE_DONE) codePageClose();
}

void lcdInit(const char* bootTitle) {
  g_lcdDetected = false;
  g_lcdAddr = 0x00;
  knobStop();

  const orbitscan::ScreenEntry* screen = orbitscan::findScreen(g_screenChoice);
  if (screen != nullptr && screen->usesI2cPins) return;  // That screen needs the pins for itself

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
    Wire.end();
    knobStart();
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
  const char* title = (bootTitle != nullptr && bootTitle[0] != '\0') ? bootTitle : "OrbitScan Rig";
  lcdShowImmediate(title, line2);
}

static void lcdComposeLocalState(bool apMode,
                                 bool wifiConnected,
                                 const char* ipStr,
                                 const char* wifiSsid,
                                 bool hidden,
                                 char line1[17],
                                 char line2[17]) {
  if (apMode) {
    orbitscan::sanitizeLcdLinePure("OrbitScan-Rig", line1);
    orbitscan::sanitizeLcdLinePure(ipStr, line2);
    return;
  }
  if (!wifiConnected) {
    orbitscan::sanitizeLcdLinePure("Wi-Fi Retrying..", line1);
    const char* ssidLabel = (!hidden && wifiSsid != nullptr && wifiSsid[0] != '\0') ? wifiSsid : "Check Router";
    orbitscan::sanitizeLcdLinePure(ssidLabel, line2);
    return;
  }
  // With a color screen as well, the button only does what that one highlights
  const char* const howToShow = g_screens.ready() ? "OrbitScan Rig" : "Tap 2x: Show IP";
  orbitscan::sanitizeLcdLinePure(hidden ? howToShow : ipStr, line1);
  orbitscan::sanitizeLcdLinePure("Tap Btn: Start", line2);
}

void lcdServiceWhileConnecting() {
  fillLastPage(BEFORE_WORK, "Connecting WiFi", "Please wait...");
  g_page.starting = true;
  orbitscan::screenCopyText(g_page.note, sizeof(g_page.note), "Connecting to Wi-Fi");
  g_screens.service(g_page);
}

void lcdService(bool apMode, bool wifiConnected, const char* ipStr, const char* wifiSsid) {
  // Never write to a display while any stepper/homing is active!
  if (isMotionActive()) return;

  if (g_screenChanged) {
    lcdStopScreen();
    lcdInit(nullptr);
    lcdStartScreen(g_serialPinsFree);
  }

  unsigned long now = millis();
  g_online = wifiConnected;
  if (g_lcdBannerActive && (long)(now - g_lcdBannerUntilMs) >= 0) {
    g_lcdBannerActive = false;
    g_lcdDirty = true;
  }
  if (g_lcdOverrideActive && g_lcdOverrideHasExpiry && (long)(now - g_lcdOverrideUntilMs) >= 0) {
    g_lcdOverrideActive = false;
    g_lcdOverrideHasExpiry = false;
    g_lcdDirty = true;
  }

  static unsigned long lastPageMs = 0UL;
  if (static_cast<unsigned long>(now - lastPageMs) >= SCREEN_PAGE_MS) {
    lastPageMs = now;
    fillPage();
  }
  g_screens.service(g_page);
  if (!g_lcdDetected) return;  // Zero I2C writes when no 1602 is attached

  if (g_lcdBannerActive) {
    lcdSetDesired(g_lcdBannerLines[0], g_lcdBannerLines[1], true);
  } else if (g_lcdOverrideActive && !g_privacy.shows(now)) {
    lcdSetDesired(g_lcdOverrideLines[0], g_lcdOverrideLines[1], g_lcdOverrideBacklight);
  } else {
    char l1[17];
    char l2[17];
    lcdComposeLocalState(apMode, wifiConnected, ipStr, wifiSsid, g_privacy.hides(now), l1, l2);
    lcdSetDesired(l1, l2, true);
  }

  if (!g_lcdDirty) return;
  if ((unsigned long)(now - g_lcdLastWriteMs) < LCD_MIN_UPDATE_MS) return;
  lcdFlushNow();
}

bool lcdIsDetected() { return g_lcdDetected || g_screens.ready(); }

const char* lcdTypeName() {
  const orbitscan::ScreenEntry* screen = g_screens.current();
  return screen != nullptr ? screen->id : (g_lcdDetected ? "lcd1602_i2c" : "none");
}
uint8_t lcdAddress() { return g_lcdAddr; }
bool lcdOverrideHasExpiry() { return g_lcdOverrideHasExpiry; }
