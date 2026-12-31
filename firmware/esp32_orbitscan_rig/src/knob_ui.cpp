// SPDX-License-Identifier: AGPL-3.0-or-later
#include "knob_ui.h"

#include <driver/pcnt.h>
#include <math.h>
#include <stdio.h>

#include "code_page.h"
#include "config.h"
#include "http_api.h"
#include "knob.h"
#include "lcd_ui.h"
#include "motion_controller.h"
#include "rig_home.h"
#include "rig_menu.h"
#include "safety_interlocks.h"

using namespace orbitscan;

MenuSettings g_menuSettings;

static KnobReader g_button(BTN_SHORT_MAX_MS, BTN_LONG_PRESS_MS, BTN_SECOND_PRESS_MS);
static bool       g_down = false;  // The knob is pressed right now
static struct {                    // The press that is going on, or the last one
  uint32_t target;                 // What was highlighted when it began, because that is what the user pressed for
  bool counts;                     // The user could see that
  bool stopped;                    // It has stopped everything
} g_pressed;

static RigHome       g_home;
static RigMenu       g_menu;
static bool          g_settingEnds = false;  // The user has pressed while the motor was still on its way
static bool          g_unsaved = false;      // A setting was changed and is not in the flash yet
static uint32_t      g_target = 0;           // What a press would do, see target()
static unsigned long g_targetMs = 0UL;       // When that last changed by itself

// If the highlight has just changed by itself, the user has pressed or turned for what was there before
static constexpr unsigned long SETTLE_MS = 500UL;
static constexpr int PAIRING_CODE_DOTS = 45;  // On each side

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

bool knobTurns() { return g_knobStarted; }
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
    case MENU_GO_TO_START: goToStart(); return;
    case MENU_LIGHT: {
      const uint8_t mask = g_ledMask == 0 ? 0x0F : 0x00;
      stopLedSequenceAndLedsOff();
      applyLedMask(mask);
      return;
    }
    case MENU_PAIR_PHONE:
      g_menu.close();
      codePagePairPhone();
      return;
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
    case MENU_RESTART: httpApiRestart(item == MENU_WIFI_SETUP); return;
    case MENU_ADDRESS:
    case MENU_NETWORK: lcdToggleDetails(); return;
    default: return;
  }
}

// ===================== WHAT IS HIGHLIGHTED =====================
enum View : uint8_t {
  VIEW_NONE,   // There is no screen that shows a choice, so a press starts a scan
  VIEW_INTRO,  // The start animation of the screen
  VIEW_HOME,
  VIEW_MENU,
  VIEW_CODE
};

// The knob itself is moving the table or the arm. The screen keeps showing that value, and more clicks can follow.
static bool setsMotor() {
  if (!g_menu.setting()) return false;
  const MenuItem item = g_menu.line(g_menu.chosen()).item;
  return item == MENU_TABLE || item == MENU_ARM;
}

static View view() {
  if (lcdScreenInUse() == nullptr) return VIEW_NONE;
  if (!lcdShowsPage()) return VIEW_INTRO;
  if (lcdSituation().moving && !setsMotor()) return VIEW_HOME;  // With the button that stops it
  if (codePageIsOpen()) return VIEW_CODE;
  return g_menu.isOpen() ? VIEW_MENU : VIEW_HOME;
}

// What a press would do now, as one number to compare
static uint32_t target() {
  const View seen = view();
  uint32_t what = 0;
  bool showsDetails = false;  // Then the same press hides them, and they also hide by themselves
  if (seen == VIEW_HOME) {
    what = g_home.chosen();
    showsDetails = g_home.chosen() == HOME_DETAILS;
  } else if (seen == VIEW_MENU) {
    const MenuItem item = g_menu.line(g_menu.chosen()).item;
    what = g_menu.list() * 256U + item * 2U + g_menu.setting();
    showsDetails = item == MENU_ADDRESS || item == MENU_NETWORK;
  }
  return seen * 65536U + what * 2U + (showsDetails && lcdHidesDetails());
}

static void usersChange() { g_target = target(); }  // The user has seen it coming

// Follows what the rig is doing. Not while a motor moves, because the screen cannot follow then.
static void look(unsigned long now) {
  g_menu.leaveOut(MENU_REVERSE_ARM, g_interlock.elevMode != 1);
  g_menu.leaveOut(MENU_PAIR_PHONE, lcdCodeRoom() < PAIRING_CODE_DOTS);
  g_menu.closeIfForgotten(static_cast<uint32_t>(now));
  HomeSituation situation = lcdSituation();
  g_home.offer(homeItemsFor(situation), static_cast<uint32_t>(now));
  situation.moving = false;  // The menu comes back after that
  if (!situation.isFree()) {
    g_menu.close();
    codePageClose();
  }
  const uint32_t before = g_target;
  g_target = target();
  if (g_target != before) g_targetMs = now;
}

static bool settled(unsigned long now) { return static_cast<unsigned long>(now - g_targetMs) >= SETTLE_MS; }

// ===================== TURNING =====================
static void turned(int clicks, unsigned long now) {
  if (lcdWake() || !settled(now)) return;  // In the dark, turning only brings the light back
  switch (view()) {
    case VIEW_INTRO: lcdSkipIntro(); return;
    case VIEW_HOME: g_home.turn(clicks, static_cast<uint32_t>(now)); break;
    case VIEW_MENU: change(g_menu.turn(clicks, static_cast<uint32_t>(now)), clicks); break;
    default: return;
  }
  usersChange();
}

void knobService() {
  const unsigned long now = millis();
  const int clicks = readClicks(now);  // Also those from the time when a motor moved. The page has changed since, or
  look(now);                           // the knob itself is setting where that motor goes.
  if (g_settingEnds) {
    g_settingEnds = false;
    g_menu.press(static_cast<uint32_t>(now));  // Does nothing if a stop has closed it
    usersChange();
  } else if (clicks != 0 && !g_down) {  // Pressing the knob may turn it a little, and must not hit something else
    turned(clicks, now);
  }

  if (g_unsaved && !g_menu.setting()) {  // Once a value is chosen, not at every click
    g_unsaved = false;
    saveConfigToNvs();
  }
}

void knobForget() {
  g_menu.close();
  codePageClose();
  g_button.forget();
}

// ===================== PRESSING =====================
static void pressOnHome(unsigned long now) {
  switch (g_home.chosen()) {
    case HOME_DETAILS: lcdToggleDetails(); return;
    case HOME_START_SCAN:
    case HOME_NEXT_RING: startScanAtRig(g_button.heldMs()); return;
    case HOME_SHOW_CODE: codePageJoinWifi(); return;
    case HOME_MENU:
      g_menu.open(static_cast<uint32_t>(now));
      usersChange();
      return;
    default: return;  // "Stop" did it when the knob went down
  }
}

static void pressInMenu(unsigned long now) {
  if (isMotionActive()) {
    g_settingEnds = true;
    return;
  }
  if (!g_menu.setting() && g_menu.line(g_menu.chosen()).item == MENU_ARM && !armCanMove()) return;  // The hint says why
  const MenuItem item = g_menu.press(static_cast<uint32_t>(now));
  if (!g_menu.isOpen()) g_home.choose(HOME_MENU, static_cast<uint32_t>(now));  // Back where the user came from
  if (item == MENU_NONE) {
    usersChange();
  } else {
    run(item);
  }
}

static void pressBegins(unsigned long now) {
  const bool moving = isMotionActive();
  if (!moving) look(now);
  g_pressed.target = target();
  g_pressed.counts = !lcdWake() && settled(now);  // In the dark, a press only brings the light back
  g_pressed.stopped = view() == VIEW_HOME && (moving || (g_pressed.counts && g_home.chosen() == HOME_STOP));
  if (g_pressed.stopped) stopAtRig(0U);  // At once, and not when the knob comes up again
}

static void pressEnds(unsigned long now) {
  const bool moving = isMotionActive();
  if (!moving) look(now);
  if (!g_pressed.counts || target() != g_pressed.target) return;
  switch (view()) {
    case VIEW_NONE: startScanAtRig(g_button.heldMs()); return;
    case VIEW_INTRO: lcdSkipIntro(); return;
    case VIEW_HOME:
      if (!moving) pressOnHome(now);
      return;
    case VIEW_MENU: pressInMenu(now); return;
    case VIEW_CODE: codePageClose(); return;
  }
}

void knobButton(bool down) {
  const unsigned long now = millis();
  if (down && !g_down) pressBegins(now);
  g_down = down;

  // Only the small text display needs a second press, to show the details that privacy mode hides. It says so itself.
  const bool twoMatters = lcdAddress() != 0 && lcdPrivacy() && lcdScreenInUse() == nullptr;
  switch (g_button.update(down, static_cast<uint32_t>(now), twoMatters)) {
    case KNOB_ONCE: pressEnds(now); break;
    case KNOB_TWICE: lcdToggleDetails(); break;
    case KNOB_HOLD:  // Always stops, in the dark and in the menu too
      if (!g_pressed.stopped || isMotionActive()) stopAtRig(g_button.heldMs());
      break;
    default: break;
  }
}

// ===================== WHAT THE LINES SHOW =====================
static ScreenIcon iconOf(MenuItem item) {
  switch (item) {
    case MENU_PHOTOS: return SCREEN_ICON_CAMERA;
    case MENU_MOVE: return SCREEN_ICON_MOVE;
    case MENU_LIGHT: return SCREEN_ICON_LIGHT;
    case MENU_PAIR_PHONE: return SCREEN_ICON_PHONE;
    case MENU_SCREEN: return SCREEN_ICON_SCREEN;
    case MENU_RIG: return SCREEN_ICON_RIG;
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
  } else if (item == MENU_PAIR_PHONE) {
    first = "Shows a QR code";
  } else if (item == MENU_PRIVACY) {
    first = "Hides Wi-Fi details";
  } else if ((item == MENU_ADDRESS || item == MENU_NETWORK) && lcdPrivacy()) {
    second = lcdHidesDetails() ? "Press: show" : "Press: hide";
  } else if (item == MENU_ADDRESS || item == MENU_NETWORK || item == MENU_SIGNAL || item == MENU_SOFTWARE) {
    second = "";  // Only to read
  }
  screenCopyText(page.hint1, sizeof(page.hint1), first);
  screenCopyText(page.hint2, sizeof(page.hint2), second);
}

static void showMenu(ScreenPage& page) {
  ScreenMenu& shown = page.menu;
  shown.open = true;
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

// ===================== WHAT THE PAGE SHOWS =====================
static void showButton(ScreenButton& button, HomeItem item) {
  const char* label = "";
  switch (item) {
    case HOME_START_SCAN: label = "Start scan"; break;
    case HOME_NEXT_RING: label = lcdNextRing(); break;
    case HOME_STOP: label = "Stop"; break;
    case HOME_SHOW_CODE: label = "Show code"; break;
    case HOME_MENU: label = "Menu"; break;
    default: break;
  }
  screenCopyText(button.label, sizeof(button.label), label);
  button.stop = item == HOME_STOP;
}

static void showHome(ScreenPage& page) {
  const HomeItems& items = g_home.items();
  const HomeItem chosen = g_home.chosen();
  if (items.box == HOME_DETAILS) {
    screenCopyText(page.networkAction, sizeof(page.networkAction), lcdHidesDetails() ? "Show" : "Hide");
  }
  showButton(page.buttons[0], items.first);
  showButton(page.buttons[1], items.second);
  if (chosen == HOME_NOTHING) return;
  page.chosen = chosen == items.box ? SCREEN_CHOICE_NETWORK
                                    : (chosen == items.first ? SCREEN_CHOICE_BUTTON1 : SCREEN_CHOICE_BUTTON2);
}

void knobShow(ScreenPage& page) {
  look(millis());
  page.menu.open = false;
  page.code = nullptr;
  page.networkAction[0] = page.hint1[0] = page.hint2[0] = '\0';
  page.chosen = SCREEN_CHOICE_NONE;
  showButton(page.buttons[0], HOME_NOTHING);
  showButton(page.buttons[1], HOME_NOTHING);
  switch (view()) {
    case VIEW_MENU: showMenu(page); return;
    case VIEW_CODE:
      codePageShow(page);
      screenCopyText(page.buttons[0].label, sizeof(page.buttons[0].label), "Close");
      page.chosen = SCREEN_CHOICE_BUTTON1;
      return;
    default: showHome(page); return;
  }
}
