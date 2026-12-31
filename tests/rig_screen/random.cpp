// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Uses the knob in any order, while Studio does what it wants. Wherever that leads, the rules must hold: turning only
 * moves the highlight, pressing only does what is highlighted, and nothing moves after a stop.
 */
#include <sys/wait.h>
#include <unistd.h>

#include <functional>
#include <set>

#include "pretend_rig.h"

static const orbitscan::ScreenPage& page = serialScreen.page;
static const orbitscan::ScreenMenu& menu = serialScreen.page.menu;
static std::set<std::string> g_seen;  // What has been highlighted when the knob was pressed
static uint32_t g_random;

static int any(int below) {  // The same numbers on every computer
  g_random = g_random * 1664525U + 1013904223U;
  return static_cast<int>((g_random >> 16) % static_cast<uint32_t>(below));
}

// Everything the knob can change, apart from the angles. With what is highlighted, that is all a user can see of it.
struct State {
  std::string list, label, page;
  bool setting, details, code, reversed;
  int photos, brightness, darkAfter, inverted, privacy, light;

  std::string all() const { return page + "/" + list + "/" + label + "/" + std::to_string(setting) + values(); }
  std::string values() const {
    std::string text;
    for (int value : {int(details), int(code), int(reversed), photos, brightness, darkAfter, inverted, privacy, light}) {
      text += " " + std::to_string(value);
    }
    return text;
  }
};
static State state() {
  State now;
  now.page = menu.open ? "menu" : (page.code != nullptr ? "code" : "home");
  now.list = menu.open ? menu.title : "";
  now.label = serialScreen.highlighted();
  now.setting = menu.open && menu.setting;
  now.details = !lcdHidesDetails();
  now.code = page.code != nullptr;
  now.reversed = g_menuSettings.knobReversed;
  now.photos = g_menuSettings.photos;
  now.brightness = g_menuSettings.brightness;
  now.darkAfter = g_menuSettings.darkAfterMin;
  now.inverted = g_interlock.elevDirInvert;
  now.privacy = lcdPrivacy();
  now.light = g_ledMask;
  return now;
}

static void studioMoves() {
  switch (any(3)) {
    case 0: startTurntableMove(currentTurntableDeg() + static_cast<float>(any(181) - 90)); break;
    case 1: startArmMove(ARM_MIN_DEG + static_cast<float>(any(50))); break;
    default: goToStart();
  }
}

static void studioActs() {
  switch (any(10)) {
    case 0: studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d", 2.0f); break;
    case 1: studioSays("Scan Complete!", "96 photos saved", static_cast<float>(any(3))); break;
    case 2: studioSays("Move Arm -> ~35d", "Tap Btn: Ring 2", 3.0f); break;
    case 3: lcdSetPrivacy(any(2) == 0); break;
    case 4: rig.connected = any(3) != 0; break;
    case 5: rig.apMode = any(3) == 0; break;
    case 6: if (!isMotionActive()) changeElevationDrive(any(4) != 0, 20.0f, any(2) == 0); break;
    case 7: {
      const uint32_t request = asksForCode();
      if (request != 0) studioSends(request, "https://studio.local/phone#pair=" + std::string(100, 'x'), 20);
      break;
    }
    case 8: lcdShowImmediate("Signed OTA...", "0.3.1"); break;
    default: studioStops();
  }
}

// Until the page has been the same for a while
static void lookAtThePage() {
  untilItStands();
  std::string seen;
  for (int same = 0; same < 600; same += 5) {
    run(5.0);
    const std::string now = state().all();
    if (now != seen) same = 0;
    seen = now;
  }
}

// What will happen by itself if nobody touches the knob now. A copy of this program tries it out.
static bool foresee(const std::function<bool()>& what) {
  const pid_t copy = fork();
  assert(copy >= 0);
  if (copy == 0) _exit(what() ? 1 : 0);
  int result = 0;
  assert(waitpid(copy, &result, 0) == copy && WIFEXITED(result));
  return WEXITSTATUS(result) == 1;
}

static bool staysAsItIs(double ms) {
  return foresee([ms] {
    const std::string now = state().all();
    for (double left = ms; left > 0.0; left -= 5.0) {
      run(5.0);
      if (state().all() != now) return false;
    }
    return true;
  });
}

static bool stillMovesAfter(double ms) {
  return foresee([ms] {
    run(ms);
    return isMotionActive();
  });
}

// What the screen promised when the knob was pressed on this
static void checkPress(const State& before, const State& after) {
  const std::string on = before.label;
  const std::string did = rig.done.empty() ? "" : rig.done[0];
  rig.done.clear();
  g_seen.insert(before.list + ":" + on);
  State same = before;  // Everything that is not promised below stays as it was

  if (before.page == "home") {
    if (on == "Start scan" || on == "Ring 2") return assert(did == "scan" && after.values() == before.values());
    if (on == "Stop") return assert(did == "stop" && !isMotionActive() && after.photos == before.photos);
    assert(did.empty());
    if (on == "Menu") return assert(after.list == "Menu" && !after.setting && after.values() == before.values());
    if (on == "Show" || on == "Hide") same.details = on == "Show", same.label = on == "Show" ? "Hide" : "Show";
    if (on == "Show code") return assert(after.code && after.label == "Close");
    return assert(after.all() == same.all());
  }
  if (before.page == "code") return assert(did.empty() && after.page == "home" && !after.code);

  assert(before.setting == false || did.empty());
  if (before.setting) {
    same.setting = false;
  } else if (on == "Close") {
    return assert(did.empty() && after.page == "home" && after.label == "Menu" && after.values() == before.values());
  } else if (on == "Back" || on == "No") {
    return assert(did.empty() && after.page == "menu" && after.list != before.list && after.values() == before.values());
  } else if (on == "Yes") {
    if (before.list == "Restart?") return assert(did == "restart");
    if (before.list == "Wi-Fi setup?") return assert(did == "restart into setup");
    return assert(before.list == "Reverse arm?" && after.inverted != before.inverted && after.list == "Move" &&
                  did == (after.inverted ? "arm reversed" : "arm normal"));
  } else if (on == "Move" || on == "Screen" || on == "Rig") {
    return assert(did.empty() && after.list == on && after.values() == before.values());
  } else if (on == "Reverse arm" || on == "Wi-Fi setup" || on == "Restart") {
    return assert(did.empty() && after.list == on + "?" && after.label == "No" && after.values() == before.values());
  } else if (on == "Pair phone") {
    return assert(did.empty() && after.code && after.label == "Close");
  } else if (on == "Go to start") {
    return assert(did == "start position");
  } else if (on == "Light") {
    same.light = before.light == 0 ? 0x0F : 0;
  } else if (on == "Privacy") {
    same.privacy = !before.privacy;
    same.details = before.privacy;
  } else if (on == "Reverse knob") {
    same.reversed = !before.reversed;
  } else if (on == "Address" || on == "Wi-Fi") {
    same.details = !before.privacy || !before.details;
  } else if (on == "Photos" || on == "Brightness" || on == "Dark after" || on == "Turn table") {
    same.setting = true;
  } else if (on == "Tilt arm") {
    same.setting = std::string(menu.lines[menu.chosen].value) != "not ready";
  } else {
    assert(on == "Signal" || on == "Software");
  }
  assert(did.empty() && after.all() == same.all());
}

// A press at any moment does what was highlighted then, or nothing
static void pressBlindly(double ms) {
  const std::string on = serialScreen.highlighted();
  const bool moving = isMotionActive() && stillMovesAfter(60.0);  // Until the contact counts as closed
  rig.done.clear();
  press(ms);
  if (moving && on == "Stop") return assert(!isMotionActive() && rig.did("stop"));
  if (rig.done.empty()) return;
  const std::string did = rig.done[0].substr(0, rig.done[0].find(" to "));
  const bool fits = (did == "scan" && (on == "Start scan" || on == "Ring 2")) || (did == "stop" && on == "Stop") ||
                    (did == "start position" && on == "Go to start") || on == "Yes" ||
                    ((did == "table" || did == "arm") && on == (did == "table" ? "Turn table" : "Tilt arm"));  // Clicks that waited
  assert(fits);
}

static void pressWhatIsSeen() {
  lookAtThePage();
  const State before = state();
  const bool dark = page.light == 0;
  const double ms = 60.0 + any(1000);
  if (!staysAsItIs(ms + 100.0)) return pressBlindly(ms);
  rig.done.clear();
  knobIsDown = true;
  run(ms);
  assert(rig.done.empty() || (before.label == "Stop" && !dark));  // Only that does not wait until the knob is up again
  knobIsDown = false;
  run(80.0);
  if (dark) assert(rig.done.empty() && page.light > 0 && state().values() == before.values());
  else checkPress(before, state());
}

static void turnWhatIsSeen() {
  lookAtThePage();
  if (!staysAsItIs(100.0)) return;
  const State before = state();
  const bool dark = page.light == 0;
  const int at = menu.chosen, forward = g_menuSettings.knobReversed ? -1 : 1;
  // In a list to any line, and sometimes further than there is one
  const int clicks = before.page == "menu" && !before.setting ? forward * (any(menu.count + 2) - 1 - at) : any(9) - 4;
  rig.done.clear();
  turnContacts(clicks * 4);
  run(60.0);
  const State after = state();
  if (dark || before.page != "menu" || !before.setting) assert(rig.done.empty() && after.values() == before.values());
  assert(after.page == before.page && after.list == before.list && after.setting == before.setting);
  if (before.page != "menu" || dark) return;
  assert(menu.chosen == (before.setting ? at : max(0, min(menu.count - 1, at + forward * clicks))));
}

// While a motor moves, the page shows how to stop it. Only the knob's own motion goes on, and ends with the last click.
static void useOnTheWay() {
  lookAtThePage();
  rig.done.clear();
  studioMoves();
  if (!isMotionActive()) return;  // The arm could not
  const bool setting = menu.open;
  assert(setting ? menu.setting : serialScreen.highlighted() == "Stop");
  turnContacts(any(25) - 12);
  run(any(100));
  assert(rig.done.empty() || setting);
  if (!isMotionActive() || !stillMovesAfter(60.0)) return;
  rig.done.clear();
  press(60.0 + any(200));
  if (!setting) return assert(!isMotionActive() && rig.did("stop"));
  untilItStands();
  assert(rig.done.empty() && !menu.setting);
}

static void hold() {
  turnContacts(any(25) - 12);
  rig.done.clear();
  press(1700.0);
  assert(!isMotionActive() && !rig.done.empty() && rig.done.back() == "stop");
  rig.done.clear();
  const long moves = rig.moves;
  if (any(2) == 0) studioSays("OrbitScan Studio", "Connected");
  run(1000.0);
  assert(rig.moves == moves && rig.done.empty() && !menu.open && page.code == nullptr);
}

void randomScenario() {
  secretsAllowed = true;  // Someone may ask for them at any time
  rig.motorizedArm = true;
  powerUp(false);
  for (uint32_t round = 1; round <= 40; round++) {
    g_random = round;
    for (int step = 0; step < 60; step++) {
      switch (any(12)) {
        case 0: turnWhatIsSeen(); break;
        case 1: pressWhatIsSeen(); break;
        case 2: case 3: pressBlindly(60.0 + any(200)); break;
        case 4: turnContacts(any(25) - 12), run(30.0); break;
        case 5: studioMoves(); break;
        case 6: case 7: studioActs(); break;
        case 8: useOnTheWay(); break;
        case 9: hold(); break;
        default:  // Deeper into the menu
          for (int more = any(10); more >= 0; more--) turnWhatIsSeen(), pressWhatIsSeen();
      }
    }

    // The knob still works after all that
    hold();
    rig.apMode = false;
    rig.connected = true;
    g_menuSettings.darkAfterMin = 0;
    studioSays("OrbitScan Studio", "Connected");
    run(600.0);
    choose("Menu");
    assert(menu.open);
  }

  // It has been everywhere
  std::string missed;
  for (const char* what : {":Start scan", ":Ring 2", ":Stop", ":Menu", ":Show", ":Hide", ":Show code", ":Close", "Menu:Close",
                           "Menu:Photos", "Menu:Move", "Menu:Light", "Menu:Pair phone", "Menu:Screen", "Menu:Rig", "Move:Back",
                           "Move:Turn table", "Move:Tilt arm", "Move:Go to start", "Move:Reverse arm", "Reverse arm?:No",
                           "Reverse arm?:Yes", "Screen:Back", "Screen:Brightness", "Screen:Dark after", "Screen:Privacy",
                           "Screen:Reverse knob", "Rig:Back", "Rig:Address", "Rig:Wi-Fi", "Rig:Signal", "Rig:Software",
                           "Rig:Wi-Fi setup", "Wi-Fi setup?:Yes", "Rig:Restart", "Restart?:Yes"}) {
    if (g_seen.count(what) == 0) missed += std::string(what) + ", ";
  }
  if (!missed.empty()) fprintf(stderr, "never pressed: %s\n", missed.c_str());
  assert(missed.empty());
}
