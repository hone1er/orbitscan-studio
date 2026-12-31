// SPDX-License-Identifier: AGPL-3.0-or-later
/** Uses the knob in any order. Wherever that leads, the rules that keep a rig safe must hold. */
#include <set>

#include "pretend_rig.h"

static const orbitscan::ScreenMenu& menu = serialScreen.page.menu;
static std::set<std::string> g_seen;  // What the knob made the rig do, without the angles
static uint32_t g_random;

static int any(int below) {  // The same numbers on every computer
  g_random = g_random * 1664525U + 1013904223U;
  return static_cast<int>((g_random >> 16) % static_cast<uint32_t>(below));
}

static void studioSays(const char* line1, const char* line2, float seconds) {
  char clean[2][17];
  lcdSetOverride(line1, line2, true, seconds, clean[0], clean[1]);
}

static bool nothingDone() {
  const bool nothing = rig.done.empty();
  for (const std::string& what : rig.done) g_seen.insert(what.substr(0, what.find(" to ")));
  rig.done.clear();
  return nothing;
}

static void studioMoves() {
  nothingDone();
  rig.byStudio = true;
  switch (any(3)) {
    case 0: startTurntableMove(static_cast<float>(any(720))); break;
    case 1: startArmMove(ARM_MIN_DEG + static_cast<float>(any(50))); break;
    default: goToStart();
  }
  rig.byStudio = false;
  rig.done.clear();
}

static void studioActs() {
  nothingDone();
  switch (any(6)) {
    case 0: studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d", 2.0f); break;
    case 1: studioSays("Scan Complete!", "96 photos saved", 0.0f); break;
    case 2: lcdSetPrivacy(any(2) == 0); break;
    case 3: rig.connected = any(3) != 0; break;
    case 4: if (!rig.moving) changeElevationDrive(any(4) != 0, 20.0f, any(2) == 0); break;
    default: stopAtRig(0U);
  }
  rig.done.clear();
}

static void untilItStands() {
  while (rig.moving) run(50.0);
  run(50.0);
}

// Everything the knob can change, apart from the angles
static std::string state() {
  std::string all = menuIsOpen() ? menu.title + std::string(menu.setting ? " sets " : " ") + menu.lines[menu.chosen].label : "";
  for (int value : {g_menuSettings.photos, g_menuSettings.brightness, g_menuSettings.darkAfterMin, int(g_menuSettings.knobReversed),
                    int(g_interlock.elevDirInvert), int(lcdPrivacy()), int(g_ledMask)}) {
    all += " " + std::to_string(value);
  }
  return all;
}

static void turnSomewhere() {
  if (!menu.open || menu.setting) return turn(any(9) - 4);
  const int lines = any(menu.count) - menu.chosen;
  turn(g_menuSettings.knobReversed ? -lines : lines);
}

// While a motor moves, the knob can only stop it, end a setting, or tell Studio to start
static void useOnTheWay() {
  run(500.0);  // A press before this may have been waiting for a second one
  untilItStands();
  const bool open = menuIsOpen(), setting = open && menu.setting;
  const std::string before = state();
  studioMoves();
  if (!rig.moving) return;  // The arm could not
  if (!setting) turnContacts(any(25) - 12);
  if (open) press(60.0 + any(200));
  assert(nothingDone());
  untilItStands();
  assert(nothingDone() && (setting ? !menu.setting : state() == before));
}

static void hold() {
  turnContacts(any(25) - 12);
  press(1700.0);
  assert(!rig.moving && rig.done.back() == "stop");
  nothingDone();
  run(1000.0);
  assert(!rig.moving && nothingDone());
}

void randomScenario() {
  secretsAllowed = true;  // Two presses may show them at any time
  g_interlock.elevMode = 1;
  powerUp(false);
  for (uint32_t round = 1; round <= 80; round++) {
    g_random = round;
    for (int step = 0; step < 150; step++) {
      rig.motionMs = 300.0 + any(1500);
      const int what = any(20);
      if (what < 8) turnSomewhere();
      else if (what < 13) press(60.0 + any(200));
      else if (what < 14) press(60.0 + any(1100));
      else if (what < 15) turnContacts(any(25) - 12);
      else if (what < 16) studioMoves();
      else if (what < 17) studioActs();
      else if (what < 19) useOnTheWay();
      else hold();
    }

    // The knob still works after all that
    studioSays("OrbitScan Studio", "Connected", 0.0f);
    hold();
    run(5000.0);
    turn(1);
    assert(menuIsOpen());
  }
  for (const char* what : {"table", "arm", "start position", "arm reversed", "arm normal", "restart", "restart into setup", "scan", "stop"}) {
    assert(g_seen.count(what) == 1);  // It has been everywhere
  }
}
