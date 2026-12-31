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

#include "config.h"
#include "http_api.h"
#include "knob_ui.h"
#include "lcd_ui.h"
#include "motion_controller.h"

// What must never be seen without being asked for
inline const char* const SECRETS[] = {"HomeNet", "172.16.9", "Casey", "5EC4E7"};
enum Secret { NETWORK, ADDRESS, RIG_NAME, PASSWORD };
inline bool secretsAllowed = false;

struct Rig {
  int motorType = 1;          // Of the table: 0 for a 28BYJ-48, 1 for a NEMA 17
  bool motorizedArm = false;  // A NEMA 17 with a home switch, as on the XL. Otherwise a servo
  bool apMode = false, connected = false;

  // Where the motors really are, from the pulses they got
  double tableDeg = 405.0, armDeg = 30.0;
  bool switchWorks = true;
  int servoUs = 0;
  bool armHeld = false;  // The driver holds the arm. Without it, a heavy arm falls
  long moves = 0;  // Every step of a motor, and every new position of the servo

  int saves = 0;
  std::vector<std::string> done;  // What the knob made the rig do
  std::string sent;               // The last thing it told Studio

  bool did(const char* what) {
    const bool found = done.size() == 1 && done[0] == what;
    done.clear();
    return found;
  }
};
extern Rig rig;

// A screen that only remembers what it was told to show
struct FakeScreen : orbitscan::ScreenDriver {
  bool plugged = false, running = false, known = false;
  int begins = 0, calls = 0, flushes = 0;
  orbitscan::ScreenPins pins;
  orbitscan::ScreenPage page;
  std::string everything;  // Every text it ever got

  void begin(const orbitscan::ScreenPins& p, bool k) override { begins++; pins = p; known = k; running = true; }
  void end() override { running = false; }
  bool ready() const override { return running && plugged; }
  void service(const orbitscan::ScreenPage& p) override { take(p); }
  void flush(const orbitscan::ScreenPage& p, uint32_t maxMs) override { assert(maxMs <= 50); flushes++; take(p); }

  static std::vector<std::string> texts(const orbitscan::ScreenPage& p) {
    if (!p.menu.open) return {p.name, p.line1, p.line2, p.network, p.address, p.hint1, p.hint2, p.note};
    std::vector<std::string> all = {p.menu.title, p.hint1, p.hint2};
    for (int i = 0; i < p.menu.count; i++) {
      all.push_back(p.menu.lines[i].label);
      all.push_back(p.menu.lines[i].value);
    }
    return all;
  }
  bool shows(const char* text) const {
    if (!ready()) return false;
    for (const std::string& t : texts(page)) {
      if (t.find(text) != std::string::npos) return true;
    }
    return false;
  }
  void take(const orbitscan::ScreenPage& p) {
    assert(running && !isMotionActive());  // Drawing while a motor moves would disturb its steps
    calls++;
    if (!plugged) return;
    page = p;
    for (const std::string& t : texts(p)) {
      assert(t.size() <= 19);  // All of it can be seen on a small screen
      if (everything.find(t) == std::string::npos) everything += t + "\n";
    }
    for (const char* secret : SECRETS) assert(secretsAllowed || !shows(secret));
  }
};
extern FakeScreen serialScreen, spiScreen;

bool onLcd(const char* text);
bool everShown(const char* text);

void run(double ms);      // The main loop
void untilItStands();     // And what was still waiting has come to its end
void powerUp(bool with1602 = true);

// The knob
extern bool knobIsDown;
void turnContacts(int quarterClicks);
void turn(int clicks);        // One after the other, as a hand does
void press(double ms = 120);  // And lets go

// Studio
void studioSays(const char* line1, const char* line2, float seconds = 0.0f);
void studioStops();

void menuScenario();
void settingsScenario();
void pressesScenario();
void motorsScenario();
void stopScenario();
void servoScenario();
void menuLimitsScenario();
void randomScenario();
