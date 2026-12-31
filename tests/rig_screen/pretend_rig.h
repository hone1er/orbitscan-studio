// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * A pretend rig around the real firmware: its clock, motors, home switch, knob and network, and what it shows.
 * Everything but the network code (http_api.cpp) is the real thing, from loop() to the steps of the motors.
 */

#pragma once

#undef NDEBUG
#include <assert.h>
#include <string.h>

#include <initializer_list>
#include <string>
#include <vector>

#include <Arduino.h>
#include <Wire.h>
#include <driver/pcnt.h>

#include "code_page.h"
#include "config.h"
#include "http_api.h"
#include "knob_ui.h"
#include "lcd_ui.h"
#include "motion_controller.h"

// What must never be seen without being asked for
inline const char* const SECRETS[] = {"HomeNet", "172.16.9", "Casey", "5EC4E7"};
enum Secret { NETWORK, ADDRESS, RIG_NAME, PASSWORD };
inline bool secretsAllowed = false;
inline const char* const SETUP_PASSWORD = "OrbitScan-5EC4E7AA";

struct Rig {
  int motorType = 1;          // Of the table: 0 for a 28BYJ-48, 1 for a NEMA 17
  bool motorizedArm = false;  // A NEMA 17 with a home switch, as on the XL. Otherwise a servo
  bool apMode = false, connected = false;

  // Where the motors really are, from the pulses they got
  double tableDeg = 405.0, armDeg = 30.0;
  bool switchWorks = true;
  int servoUs = 0;     // 0 while it is switched off, so nobody knows where it is
  std::string servoOnWith;  // What was highlighted when it was switched on
  bool armHeld = false;  // The driver holds the arm. Without it, a heavy arm falls
  bool tableHeld = false;
  bool knobStarts = false;   // The knob is starting a motor right now, to set where it goes
  bool followsKnob = false;  // That is how the last motion has started
  long moves = 0;  // Every step of a motor, and every new position of the servo

  int saves = 0;
  std::vector<std::string> done;  // What the knob made the rig do
  std::string sent;               // The last thing it told Studio
  bool restartsSoon = false;

  bool did(const char* what) {
    const bool found = done.size() == 1 && done[0] == what;
    done.clear();
    return found;
  }
};
extern Rig rig;

// A screen that only remembers what it was told to show, after a start animation
struct FakeScreen : orbitscan::ScreenDriver {
  bool plugged = false, running = false, known = false, found = false, intro = false;
  int begins = 0, calls = 0, room = orbitscan::ScreenCode::LARGEST;
  uint32_t mayTake = 0;  // How long the rig waits for this page before it moves
  double begunMs = 0.0, startedMs = 0.0;
  orbitscan::ScreenPins pins;
  orbitscan::ScreenPage page;
  orbitscan::ScreenCode code;
  std::string everything;  // Every text it ever got

  void begin(const orbitscan::ScreenPins& p, bool k) override {
    begins++;
    pins = p;
    known = k;
    running = intro = true;
    found = false;
    begunMs = startedMs = fakeMs;
  }
  void end() override { running = false; }
  bool ready() const override { return running && plugged && found; }
  bool showsPage() const override { return ready() && !intro; }
  int codeRoom() const override { return room; }
  void service(const orbitscan::ScreenPage& p) override {
    found = plugged && fakeMs - begunMs > 300.0;
    if (p.starting || !ready()) startedMs = fakeMs;
    if (ready() && (p.urgent || fakeMs - startedMs > 1500.0)) intro = false;
    take(p);
  }
  void flush(const orbitscan::ScreenPage& p, uint32_t maxMs) override {
    rig.followsKnob = rig.knobStarts;  // A servo has no pin for the direction
    mayTake = maxMs;
    intro = false;
    take(p);
  }

  std::vector<std::string> texts() const {
    if (intro) return {page.note};
    if (page.menu.open) {
      std::vector<std::string> all = {page.menu.title, page.hint1, page.hint2};
      for (int i = 0; i < page.menu.count; i++) {
        all.push_back(page.menu.lines[i].label);
        all.push_back(page.menu.lines[i].value);
      }
      return all;
    }
    if (page.code != nullptr) return {code.title, code.text1, code.text2, page.name, page.buttons[0].label};
    return {page.name, page.line1, page.line2, page.network, page.address, page.networkAction, page.buttons[0].label,
            page.buttons[1].label};
  }
  bool shows(const char* text) const {
    if (!ready()) return false;
    for (const std::string& t : texts()) {
      if (t.find(text) != std::string::npos) return true;
    }
    return false;
  }

  // What a press would select, as the user sees it: "" for nothing
  std::string highlighted() const {
    if (!ready() || intro || page.light == 0) return "";
    if (page.menu.open) return page.menu.lines[page.menu.chosen].label;
    switch (page.chosen) {
      case orbitscan::SCREEN_CHOICE_NETWORK: return page.networkAction;
      case orbitscan::SCREEN_CHOICE_BUTTON1: return page.buttons[0].label;
      case orbitscan::SCREEN_CHOICE_BUTTON2: return page.buttons[1].label;
      default: return "";
    }
  }
  // With something moving, a press stops it. Only a value that the knob itself is setting stays on the screen.
  bool fitForMotion() const {
    if (rig.followsKnob) return page.menu.open && page.menu.setting;
    return highlighted() == "Stop" && !page.menu.open && page.code == nullptr;
  }

  void take(const orbitscan::ScreenPage& p) {
    assert(running && !isMotionActive());  // Drawing while a motor moves would disturb its steps
    calls++;
    if (!ready()) return;
    page = p;
    if (p.code != nullptr) {
      code = *p.code;
      page.code = &code;
    }
    for (const std::string& t : texts()) {
      assert(t.size() <= (page.code != nullptr ? 21 : 19));  // All of it can be seen on a small screen
      if (everything.find(t) == std::string::npos) everything += t + "\n";
    }
    for (const char* secret : SECRETS) assert(secretsAllowed || !shows(secret));
    assert(!shows("pair="));  // Only in the dots
    checkChoice();
  }

  void checkChoice() const {
    assert(!(page.menu.open && page.code != nullptr));
    if (page.menu.open) {
      assert(page.menu.chosen >= 0 && page.menu.chosen < page.menu.count && page.chosen == orbitscan::SCREEN_CHOICE_NONE);
      return;
    }
    const std::string first = page.buttons[0].label, second = page.buttons[1].label, action = page.networkAction;
    assert(second.empty() || !first.empty());
    assert(page.buttons[0].stop == (first == "Stop") && page.buttons[1].stop == (second == "Stop"));
    const bool choice = !first.empty() || !action.empty();
    assert(choice == (page.chosen != orbitscan::SCREEN_CHOICE_NONE));  // Something is always highlighted
    if (page.chosen == orbitscan::SCREEN_CHOICE_NETWORK) assert(!action.empty());
    if (page.chosen == orbitscan::SCREEN_CHOICE_BUTTON1) assert(!first.empty());
    if (page.chosen == orbitscan::SCREEN_CHOICE_BUTTON2) assert(!second.empty());
  }
};
extern FakeScreen serialScreen, spiScreen;

bool onLcd(const char* text);
bool everShown(const char* text);

void run(double ms);      // The main loop
void untilItStands();     // And what was still waiting has come to its end
void powerUp(bool with1602 = true, bool withScreen = true);

// The knob
extern bool knobIsDown;
void turnContacts(int quarterClicks);
void turn(int clicks);        // One after the other, as a hand does
void press(double ms = 120);  // And lets go
void highlight(const std::string& label);  // Turns it until the screen highlights this
void choose(const std::string& label);     // And presses

// Studio
void studioSays(const char* line1, const char* line2, float seconds = 0.0f);
void studioStops();
uint32_t asksForCode();  // The number of the request for a pairing code that Studio has just got, or 0
bool studioSends(uint32_t request, const std::string& link, uint32_t seconds, const std::string& toKey = codePagePublicKey());
bool studioExplains(uint32_t request, const char* line1, const char* line2);  // Why there is no code
std::string ask(const std::string& question);  // The test in Python answers, see tests/test_rig_screen.py

void homeScenario();
void menuScenario();
void settingsScenario();
void pressesScenario();
void motorsScenario();
void takeOverScenario();
void homingScenario();
void stopScenario();
void servoScenario();
void menuLimitsScenario();
void codeScenario();
void randomScenario();
