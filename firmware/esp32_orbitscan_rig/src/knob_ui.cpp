// SPDX-License-Identifier: AGPL-3.0-or-later
#include "knob_ui.h"

#include <driver/pcnt.h>
#include <math.h>
#include <stdio.h>

#include "config.h"
#include "http_api.h"
#include "knob.h"
#include "lcd_ui.h"
#include "motion_controller.h"
#include "rig_menu.h"
#include "safety_interlocks.h"

using namespace orbitscan;

MenuSettings g_menuSettings;

static KnobReader g_button(BTN_SHORT_MAX_MS, BTN_LONG_PRESS_MS, BTN_SECOND_PRESS_MS);
static bool       g_down = false;  // The knob is pressed right now
static struct {                    // What was there when it went down, because that is what the user pressed for
  bool dark, menu, motion;
} g_pressed;

static RigMenu g_menu;
static bool    g_unsaved = false;  // A setting was changed and is not in the flash yet

static constexpr pcnt_unit_t KNOB_COUNTER = PCNT_UNIT_0;
static bool      g_knobStarted = false;
static long      g_knobCounts = 0;
static KnobTurns g_turns;

static constexpr float TABLE_DEG_PER_CLICK = 5.0f;
static constexpr float ARM_DEG_PER_CLICK = 1.0f;
static constexpr int BRIGHTNESS_PER_CLICK = 10;

struct Choice {
  int value;
  const char* text;
};
static constexpr Choice PHOTOS[] = {{0, "as in Studio"}, {36, "36"}, {72, "72"}, {96, "96"}, {180, "180"}};
static constexpr Choice DARK_AFTER[] = {{0, "never"}, {1, "1 min"}, {5, "5 min"}, {15, "15 min"}, {30, "30 min"}};
static constexpr int CHOICES = 5;

static int choiceIndex(const Choice (&choices)[CHOICES], int value) {
  for (int i = CHOICES - 1; i > 0; i--) {
    if (choices[i].value == value) return i;
  }
  return 0;
}

static int nextChoice(const Choice (&choices)[CHOICES], int value, int clicks) {
  return choices[constrain(choiceIndex(choices, value) + clicks, 0, CHOICES - 1)].value;
}

// ===================== TURNING THE KNOB =====================
// The pulse counter of the ESP32 follows both contacts by itself, so no click is lost while a motor moves
void knobStart() {
  pcnt_config_t contact = {};
  contact.unit = KNOB_COUNTER;
  contact.counter_h_lim = INT16_MAX;
  contact.counter_l_lim = INT16_MIN;
  contact.lctrl_mode = PCNT_MODE_REVERSE;
  contact.hctrl_mode = PCNT_MODE_KEEP;

  contact.channel = PCNT_CHANNEL_0;
  contact.pulse_gpio_num = PIN_KNOB_A;
  contact.ctrl_gpio_num = PIN_KNOB_B;
  contact.pos_mode = PCNT_COUNT_DEC;
  contact.neg_mode = PCNT_COUNT_INC;
  pcnt_unit_config(&contact);

  contact.channel = PCNT_CHANNEL_1;
  contact.pulse_gpio_num = PIN_KNOB_B;
  contact.ctrl_gpio_num = PIN_KNOB_A;
  contact.pos_mode = PCNT_COUNT_INC;
  contact.neg_mode = PCNT_COUNT_DEC;
  pcnt_unit_config(&contact);

  for (int pin : {PIN_KNOB_A, PIN_KNOB_B}) gpio_set_pull_mode(static_cast<gpio_num_t>(pin), GPIO_PULLUP_ONLY);
  pcnt_set_filter_value(KNOB_COUNTER, 1023);  // The longest there is, 13 microseconds
  pcnt_filter_enable(KNOB_COUNTER);
  pcnt_counter_clear(KNOB_COUNTER);
  pcnt_counter_resume(KNOB_COUNTER);
  g_knobStarted = true;
}

void knobStop() {
  if (g_knobStarted) pcnt_counter_pause(KNOB_COUNTER);
  g_knobStarted = false;
}

static int readClicks(unsigned long now) {
  int16_t counts = 0;
  if (g_knobStarted && pcnt_get_counter_value(KNOB_COUNTER, &counts) == ESP_OK && counts != 0) {
    pcnt_counter_clear(KNOB_COUNTER);
  }
  g_knobCounts += counts;
  const int clicks = g_turns.update(counts, static_cast<uint32_t>(now));
  return g_menuSettings.knobReversed ? -clicks : clicks;
}

bool knobTurns() { return g_knobStarted && g_menuSettings.knobTurns; }
long knobCounts() { return g_knobCounts; }

// ===================== WHAT THE LINES DO =====================
static bool armCanMove() { return checkArmMoveAllowed(g_interlock).allowed; }

// The driver holds the arm. It lets go when the rig restarts or the direction of the motor changes.
static bool armIsHeld() { return g_interlock.elevMode == 1 && !g_interlock.elevEnHigh; }

static void change(MenuItem item, int clicks) {
  switch (item) {
    case MENU_TABLE:
      startTurntableMove(currentTurntableDeg() + static_cast<float>(clicks) * TABLE_DEG_PER_CLICK);
      return;
    case MENU_ARM:
      startArmMove(g_armDeg + static_cast<float>(clicks) * ARM_DEG_PER_CLICK);  // Keeps to the limits of the arm
      return;
    case MENU_PHOTOS:
      g_menuSettings.photos = nextChoice(PHOTOS, g_menuSettings.photos, clicks);
      break;
    case MENU_BRIGHTNESS:
      g_menuSettings.brightness =
          constrain(g_menuSettings.brightness + clicks * BRIGHTNESS_PER_CLICK, MENU_BRIGHTNESS_MIN, 100);
      break;
    case MENU_DARK_AFTER:
      g_menuSettings.darkAfterMin = nextChoice(DARK_AFTER, g_menuSettings.darkAfterMin, clicks);
      break;
    default: return;
  }
  g_unsaved = true;
}

static void reverseArm() {
  const bool invert = !g_interlock.elevDirInvert;
  const bool confirmed = true;  // By choosing "Yes"
  if (!checkHardwareConfigChange(g_interlock, g_interlock.elevMode, g_interlock.elevationGearRatio, invert, confirmed).allowed) return;
  changeElevationDrive(g_interlock.elevMode, g_interlock.elevationGearRatio, invert);
  g_unsaved = true;
}

static void run(MenuItem item) {
  switch (item) {
    case MENU_START_SCAN:
      g_menu.close();
      startScanAtRig(0U);
      return;
    case MENU_GO_TO_START: goToStart(); return;
    case MENU_LIGHT: {
      const uint8_t mask = g_ledMask == 0 ? 0x0F : 0x00;
      stopLedSequenceAndLedsOff();
      applyLedMask(mask);
      return;
    }
    case MENU_PRIVACY:
      lcdSetPrivacy(!lcdPrivacy());
      g_unsaved = true;
      return;
    case MENU_REVERSE_KNOB:
      g_menuSettings.knobReversed = !g_menuSettings.knobReversed;
      g_unsaved = true;
      return;
    case MENU_REVERSE_ARM: reverseArm(); return;
    case MENU_WIFI_SETUP:
    case MENU_RESTART:
      g_menu.close();
      lcdTriggerBanner("Restarting", "One moment...", 5000UL, true);
      httpApiRestart(item == MENU_WIFI_SETUP);
      return;
    case MENU_ADDRESS:
    case MENU_NETWORK: lcdToggleDetails(); return;
    default: return;
  }
}

// The menu closes by itself when it no longer fits what the rig is doing
static void checkMenu(unsigned long now) {
  g_menu.leaveOut(MENU_REVERSE_ARM, g_interlock.elevMode != 1);
  g_menu.closeIfForgotten(static_cast<uint32_t>(now));
  if (!lcdMenuAllowed()) g_menu.close();
}

void knobService() {
  const unsigned long now = millis();
  const bool moving = isMotionActive();
  // The screen stands still then, so only a value that is being set can wait for its clicks. Any other turn is dropped.
  if (moving && g_menu.setting()) return;
  const int clicks = readClicks(now);
  if (moving) return;
  checkMenu(now);

  if (clicks != 0 && !g_down) {  // Pressing the knob may turn it a little, and must not hit the next line
    g_unsaved = g_unsaved || !g_menuSettings.knobTurns;
    g_menuSettings.knobTurns = true;
    if (lcdWake()) {
      // In the dark, turning only brings the light back
    } else if (g_menu.isOpen()) {
      change(g_menu.turn(clicks, static_cast<uint32_t>(now)), clicks);
    } else if (lcdMenuAllowed()) {
      g_menu.open(static_cast<uint32_t>(now));
    }
  }

  if (g_unsaved && !g_menu.setting()) {  // Once a value is chosen, not at every click
    g_unsaved = false;
    saveConfigToNvs();
  }
}

void knobForget() {
  g_menu.close();
  g_button.forget();
  readClicks(millis());
}

bool menuIsOpen() { return g_menu.isOpen(); }
void menuClose() { g_menu.close(); }

static void pressOnce() {
  if (g_pressed.dark) return;  // That only brings the light back
  checkMenu(millis());
  if (g_menu.isOpen() != g_pressed.menu) return;  // This was meant for something that is gone
  if (!g_menu.isOpen()) {
    startScanAtRig(g_button.heldMs());
    return;
  }
  if (!g_menu.setting()) {  // Pressing always ends that
    // "Go to start" would begin the homing again, with its limit, and "Reverse arm" would let go of a moving arm.
    // Someone who presses while a motor moves may also want to stop it.
    if (isMotionActive() || g_pressed.motion) return;
    if (g_menu.line(g_menu.chosen()).item == MENU_ARM && !armCanMove()) return;  // The hint says what to do first
  }
  run(g_menu.press(static_cast<uint32_t>(millis())));
}

void knobButton(bool down) {
  if (down && !g_down) g_pressed = {lcdWake(), g_menu.isOpen(), isMotionActive()};
  g_down = down;

  // Two quick presses show the details that privacy mode hides
  const bool twoMatters = !g_menu.isOpen() && lcdPrivacy() && lcdIsDetected();
  switch (g_button.update(down, static_cast<uint32_t>(millis()), twoMatters)) {
    case KNOB_ONCE: pressOnce(); break;
    case KNOB_TWICE: lcdToggleDetails(); break;
    case KNOB_HOLD: stopAtRig(g_button.heldMs()); break;  // Always, in the dark and in the menu too
    default: break;
  }
}

// ===================== WHAT THE LINES SHOW =====================
static ScreenIcon iconOf(MenuItem item) {
  switch (item) {
    case MENU_SCAN: return SCREEN_ICON_CAMERA;
    case MENU_MOVE: return SCREEN_ICON_MOVE;
    case MENU_LIGHT: return SCREEN_ICON_LIGHT;
    case MENU_SCREEN: return SCREEN_ICON_SCREEN;
    case MENU_RIG: return SCREEN_ICON_RIG;
    case MENU_ABOUT: return SCREEN_ICON_INFO;
    case MENU_BACK: return SCREEN_ICON_BACK;
    default: return SCREEN_ICON_NONE;
  }
}

template <size_t SIZE>
static void writeValue(char (&out)[SIZE], MenuItem item) {
  const auto text = [&out](const char* value) { screenCopyText(out, SIZE, value); };
  const auto onOff = [&text](bool on) { text(on ? "on" : "off"); };
  const bool offline = !httpApiIsApMode() && httpApiWifiRssi() == 0;
  char degrees[6];
  switch (item) {
    case MENU_PHOTOS: text(PHOTOS[choiceIndex(PHOTOS, g_menuSettings.photos)].text); return;
    case MENU_TABLE:
      screenFormatDegrees(degrees, currentTurntableDeg(), true);
      snprintf(out, SIZE, "%s deg", degrees);
      return;
    case MENU_ARM:
      screenFormatDegrees(degrees, g_armDeg, false);
      snprintf(out, SIZE, armCanMove() ? "%s deg" : "not ready", degrees);
      return;
    case MENU_LIGHT: onOff(g_ledMask != 0); return;
    case MENU_BRIGHTNESS: snprintf(out, SIZE, "%d%%", g_menuSettings.brightness); return;
    case MENU_DARK_AFTER: text(DARK_AFTER[choiceIndex(DARK_AFTER, g_menuSettings.darkAfterMin)].text); return;
    case MENU_PRIVACY: onOff(lcdPrivacy()); return;
    case MENU_REVERSE_KNOB: onOff(g_menuSettings.knobReversed); return;
    case MENU_REVERSE_ARM: onOff(g_interlock.elevDirInvert); return;
    case MENU_ADDRESS: text(offline ? "none" : (lcdHidesDetails() ? "hidden" : httpApiCurrentIpString().c_str())); return;
    case MENU_NETWORK:
      if (httpApiIsApMode()) return text(SETUP_AP_SSID);  // The same on every rig
      text(lcdHidesDetails() ? "hidden" : httpApiWifiSsid().c_str());
      return;
    case MENU_SIGNAL: snprintf(out, SIZE, offline ? "none" : "%d dBm", httpApiWifiRssi()); return;
    case MENU_SOFTWARE: snprintf(out, SIZE, "v%s", FW_VERSION); return;
    default: text(""); return;
  }
}

// Where the value is between the lowest and the highest one, 0..1000
static int levelOf(MenuItem item) {
  constexpr int STEP = 1000 / (CHOICES - 1);
  switch (item) {
    case MENU_PHOTOS: return choiceIndex(PHOTOS, g_menuSettings.photos) * STEP;
    case MENU_DARK_AFTER: return choiceIndex(DARK_AFTER, g_menuSettings.darkAfterMin) * STEP;
    case MENU_BRIGHTNESS: return g_menuSettings.brightness * 10;
    case MENU_ARM: return static_cast<int>((g_armDeg - ARM_MIN_DEG) / (ARM_MAX_DEG - ARM_MIN_DEG) * 1000.0f);
    case MENU_TABLE: {
      const float turned = fmodf(currentTurntableDeg(), 360.0f);
      return static_cast<int>((turned < 0.0f ? turned + 360.0f : turned) / 360.0f * 1000.0f);
    }
    default: return -1;
  }
}

static void showHints(ScreenPage& page, MenuItem item) {
  const char* first = "Turn: choose";
  const char* second = "Press: select";
  if (g_menu.setting()) {
    first = "Turn: change";
    second = "Press: done";
  } else if (g_menu.asking() && armIsHeld()) {
    first = "The arm lets go.";
    second = "Hold it first.";
  } else if (item == MENU_ARM && !armCanMove()) {
    first = "Go to start first";
    second = "";
  } else if (item == MENU_GO_TO_START) {
    first = "Arm and table move";
  } else if (item == MENU_PRIVACY) {
    first = "Hides Wi-Fi details";
  } else if ((item == MENU_ADDRESS || item == MENU_NETWORK) && lcdHidesDetails()) {
    second = "Press: show";
  }
  screenCopyText(page.hint1, sizeof(page.hint1), first);
  screenCopyText(page.hint2, sizeof(page.hint2), second);
}

void menuShow(ScreenPage& page) {
  ScreenMenu& shown = page.menu;
  shown.open = g_menu.isOpen();
  if (!shown.open) return;
  const MenuItem chosen = g_menu.line(g_menu.chosen()).item;
  shown.setting = g_menu.setting();
  shown.level = shown.setting ? levelOf(chosen) : -1;
  shown.chosen = g_menu.chosen();
  shown.count = min(g_menu.count(), static_cast<int>(ScreenMenu::LINES));
  snprintf(shown.title, sizeof(shown.title), "%s%s", g_menu.title(), g_menu.asking() ? "?" : "");
  for (int i = 0; i < shown.count; i++) {
    const MenuLine& line = g_menu.line(i);
    ScreenMenuLine& to = shown.lines[i];
    screenCopyText(to.label, sizeof(to.label), line.label);
    writeValue(to.value, line.item);
    to.icon = g_menu.asking() ? SCREEN_ICON_NONE : iconOf(line.item);
    to.more = line.kind == MENU_OPENS;
  }
  showHints(page, chosen);
}
