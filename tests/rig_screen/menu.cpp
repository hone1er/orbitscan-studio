// SPDX-License-Identifier: AGPL-3.0-or-later
/** Turning only moves the highlight, pressing only does what is highlighted, and holding always stops everything. */
#include <qrcode.h>

#include <functional>

#include "pretend_rig.h"

static const orbitscan::ScreenPage& page = serialScreen.page;
static const orbitscan::ScreenMenu& menu = serialScreen.page.menu;

static bool on(const char* label) { return serialScreen.highlighted() == label; }
static bool set(const char* value) { return strcmp(menu.lines[menu.chosen].value, value) == 0; }
static bool in(const char* title) { return menu.open && strcmp(menu.title, title) == 0; }
static bool hints(const char* first, const char* second) { return strcmp(page.hint1, first) == 0 && strcmp(page.hint2, second) == 0; }
static bool home() { return !menu.open && page.code == nullptr; }
static bool buttons(const char* first, const char* second) {
  return home() && strcmp(page.buttons[0].label, first) == 0 && strcmp(page.buttons[1].label, second) == 0;
}
static bool near(double value, double wanted) { return fabs(value - wanted) < 0.1; }

// Studio's next message after a stop, which replaces "STOPPED!" on the screen. Nothing may start again.
static void nothingStartsAgain() {
  assert(!isMotionActive() && rig.armHeld == rig.motorizedArm);
  studioSays("OrbitScan Studio", "Connected");
  const long moves = rig.moves;
  run(6000.0);
  assert(rig.moves == moves && rig.done.empty() && home());
}

// ===================== THE MAIN PAGE =====================
void homeScenario() {
  powerUp(false);
  assert(counter.running && counter.pulledUp[PIN_KNOB_A] && counter.pulledUp[PIN_KNOB_B]);

  // Turning goes through everything there is to choose, in the order on the page, and does nothing else
  assert(buttons("Start scan", "Menu") && strcmp(page.networkAction, "Show") == 0 && on("Start scan"));
  turn(1);
  assert(on("Menu") && knobCounts() == 4);
  turn(1);
  assert(on("Menu"));  // It stops at the end
  turn(-1);
  assert(on("Start scan"));
  turn(-1);
  assert(on("Show"));
  turn(-3);
  assert(on("Show"));
  turn(9);
  assert(on("Menu") && home() && rig.done.empty() && rig.saves == 0 && lcdHidesDetails());

  // Touching it without a click does not even do that
  for (int i = 0; i < 20; i++) {
    turnContacts(i % 2 == 0 ? 2 : -2);
    run(400.0);
  }
  assert(on("Menu"));

  // A press does what is highlighted, at once. A second one right after it was not meant for what comes next.
  highlight("Start scan");
  press(60.0);
  assert(rig.did("scan") && rig.sent.find("start_scan") != std::string::npos && rig.sent.find("photos") == std::string::npos);
  assert(buttons("Stop", "") && on("Stop") && serialScreen.shows("Starting Scan..."));
  press(60.0);
  assert(rig.done.empty());

  // While a scan runs there is only one choice, and it does not wait until the knob comes up again
  studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d");
  run(600.0);
  assert(buttons("Stop", "") && on("Stop") && page.buttons[0].stop && page.networkAction[0] == '\0');
  turn(3);
  assert(on("Stop") && rig.done.empty());
  knobIsDown = true;
  run(70.0);
  assert(rig.did("stop") && rig.sent.find("abort_scan") != std::string::npos);
  run(3000.0);
  assert(rig.done.empty());  // Holding it longer is not a second stop
  knobIsDown = false;
  run(100.0);

  // There is nothing to choose while the page says so
  assert(serialScreen.shows("STOPPED!") && buttons("", ""));
  studioSays("*** STOPPED! ***", "Motors Halted", 8.0f);
  run(600.0);
  press();
  turn(1);
  assert(rig.done.empty() && buttons("", ""));
  run(8000.0);
  assert(buttons("Start scan", "Menu") && on("Start scan"));

  // A scan that waits for someone to move the arm
  for (const char* line : {"Move Arm -> ~35d", "Manual Ring Done"}) {
    studioSays(line, "Tap Btn: Ring 2");
    run(600.0);
    assert(buttons("Ring 2", "Stop") && on("Ring 2") && serialScreen.shows(line) && !serialScreen.shows("Tap Btn"));
    press();
    assert(rig.did("scan"));
    studioSays(line, "Tap Btn: Ring 3");
    run(600.0);
    choose("Stop");
    assert(rig.did("stop"));
    run(4100.0);
  }
  studioSays("Manual Ring Done", "Tap Btn: Ring 2", 1.0f);
  run(1100.0);
  assert(buttons("Start scan", "Menu") && lcdNextRing()[0] == '\0');

  // The phone is gone for a moment, and then the scan is over
  studioSays("Phone Reconnect", "Paused  Wait 20s");
  run(100.0);
  assert(buttons("Stop", ""));
  studioSays("Scan Complete!", "96 photos saved", 12.0f);
  run(600.0);
  assert(buttons("Start scan", "Menu") && on("Start scan") && serialScreen.shows("96 photos saved"));

  // The page changes at the last moment: whoever presses or turns now has not seen it yet
  highlight("Menu");
  studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d");
  run(200.0);
  press();
  assert(rig.done.empty() && on("Stop"));
  studioSays("Scan Complete!", "96 photos saved");
  run(50.0);
  turn(1);
  assert(on("Start scan"));
  knobIsDown = true;
  run(600.0);
  studioSays("Move Arm -> ~35d", "Tap Btn: Ring 2");
  run(100.0);
  knobIsDown = false;
  run(100.0);
  assert(rig.done.empty() && on("Ring 2"));
  lcdTriggerBanner("", "", 1UL, true);
  run(600.0);

  // Nobody touches the knob for a minute, so the next one finds the page as usual
  highlight("Menu");
  run(59000.0);
  assert(on("Menu"));
  run(1500.0);
  assert(on("Start scan"));

  // Without Wi-Fi nobody would hear about a scan
  rig.connected = false;
  run(600.0);
  assert(buttons("Menu", "") && on("Menu") && serialScreen.shows("Wi-Fi lost"));
  highlight("Show");
  rig.connected = true;
  run(600.0);

  // A motor moves, whoever started it: the page was ready for that before it began. Pressing stops it, dark or not.
  for (const int darkAfter : {0, 1}) {
    g_menuSettings.darkAfterMin = darkAfter;
    run(61000.0);
    assert((page.light == 0) == (darkAfter == 1));
    startTurntableMove(currentTurntableDeg() + 90.0f);
    assert(isMotionActive() && on("Stop") && page.light == 100 && serialScreen.shows("Turntable Move"));
    run(200.0);
    press(60.0);
    assert(!isMotionActive() && rig.did("stop") && serialScreen.shows("STOPPED!"));
    run(5000.0);
  }

  // Between the photos of a scan the button is already there, so the rig need not wait for the screen
  studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d", 2.0f);
  run(100.0);
  startTurntableMove(currentTurntableDeg() + 5.0f);
  assert(isMotionActive() && serialScreen.mayTake == 40 && on("Stop") && serialScreen.shows("Ring 1/4  12/96"));
  untilItStands();
  run(3000.0);

  // The start animation: a turn or a press only ends it
  for (const bool byTurn : {true, false}) {
    assert(lcdSetScreen(byTurn ? "serial-one" : "auto"));
    run(1000.0);
    assert(serialScreen.intro && serialScreen.shows("Connected"));
    if (byTurn) turn(1);
    else press();
    assert(!serialScreen.intro && on("Start scan") && rig.done.empty());
    run(2000.0);
  }

  // The first page a user sees is not one to press by accident either
  assert(lcdSetScreen("serial-one"));
  run(10.0);
  while (serialScreen.intro) run(10.0);
  press();
  assert(rig.done.empty() && on("Start scan"));

  // Setting up the Wi-Fi
  rig.apMode = true;
  run(600.0);
  assert(buttons("Show code", "Menu") && on("Show code"));
}

// ===================== THE MENU =====================
void menuScenario() {
  powerUp(false);
  choose("Menu");
  assert(in("Menu") && on("Photos") && menu.count == 7 && !page.urgent && rig.done.empty());
  assert(hints("Turn: choose", "Press: select") && menu.lines[menu.chosen].icon == orbitscan::SCREEN_ICON_CAMERA);
  for (const char* label : {"Move", "Screen", "Rig"}) {
    highlight(label);
    assert(menu.lines[menu.chosen].more);
  }

  // Closing it leads back to where it was opened, so another press opens it again and starts nothing
  highlight("Close");
  press(60.0);
  assert(home() && on("Menu"));
  press(60.0);
  assert(in("Menu") && on("Photos") && rig.done.empty());

  // A quick user does not have to wait for anything in there
  turnContacts(4);
  run(30.0);
  press(60.0);
  turnContacts(4);
  run(30.0);
  press(60.0);
  assert(in("Move") && on("Tilt arm") && menu.setting);
  press();
  choose("Back");

  choose("Light");
  assert(on("Light") && set("on") && g_ledMask == 0x0F);
  run(50000.0);
  press();
  assert(set("off") && g_ledMask == 0 && rig.done.empty() && lcdHidesDetails());

  // Also after a long time in there
  run(50000.0);
  choose("Close");
  assert(on("Menu"));
  press();

  // A forgotten menu closes by itself
  run(59000.0);
  assert(menu.open);
  run(1500.0);
  assert(home() && on("Start scan"));
}

void settingsScenario() {
  powerUp(false);
  choose("Menu");

  // The light follows while the knob turns, and only the last value is kept
  choose("Screen");
  assert(in("Screen") && on("Brightness") && set("100%"));
  press();
  assert(menu.setting && menu.level == 1000 && hints("Turn: change", "Press: done"));
  turn(-3);
  assert(set("70%") && page.light == 70 && menu.level == 700 && rig.saves == 0);
  turn(-20);
  assert(set("10%") && page.light == 10);  // Never so dark that nobody finds the way back
  turn(6);
  press();
  assert(!menu.setting && set("70%") && rig.saves == 1 && g_menuSettings.brightness == 70);

  // A dark screen: the first turn or press only brings the light back
  choose("Dark after");
  turn(1);
  press();
  assert(set("1 min") && rig.saves == 2 && g_menuSettings.darkAfterMin == 1);
  run(59000.0);
  assert(page.light == 70);
  run(2000.0);
  assert(page.light == 0 && !menu.open);
  press();
  run(1000.0);
  assert(page.light == 70 && rig.done.empty() && on("Start scan"));
  run(61000.0);
  assert(page.light == 0);
  turn(1);
  assert(page.light == 70 && on("Start scan"));
  run(61000.0);
  assert(page.light == 0);
  press(1600.0);  // Holding stops, dark or not
  assert(rig.did("stop") && page.light == 70);
  run(61000.0);
  assert(page.light == 0);
  studioStops();
  run(200.0);
  assert(page.light == 70);
  run(61000.0);
  assert(page.light == 0);
  studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d");  // Something to see
  run(200.0);
  assert(page.light == 70);
  run(61000.0);
  assert(page.light == 0);
  press();
  run(1000.0);
  assert(page.light == 70 && rig.done.empty());  // Even if the button behind it is "Stop", as long as nothing moves
  press();
  assert(rig.did("stop"));
  g_menuSettings.darkAfterMin = 0;
  run(5000.0);

  // The number of photos is on the page, because Studio takes that many when the scan is started here
  choose("Menu");
  assert(on("Photos") && set("as in Studio"));
  press();
  assert(menu.setting && menu.level == 0);
  turn(3);
  assert(set("96") && menu.level == 750);
  turn(9);
  assert(set("180") && menu.level == 1000);
  turn(-1);
  press();
  choose("Close");
  assert(g_menuSettings.photos == 96 && serialScreen.shows("96 photos"));
  choose("Start scan");
  assert(rig.did("scan") && rig.sent.find("photos: 96") != std::string::npos);
  run(4000.0);

  // A knob that turns the wrong way
  choose("Menu");
  choose("Screen");
  choose("Reverse knob");
  assert(set("on") && g_menuSettings.knobReversed);
  turn(1);
  assert(on("Privacy"));
  turn(-1);
  assert(on("Reverse knob"));
  press();
  assert(set("off") && !g_menuSettings.knobReversed);

  // Private details: hidden, shown for a short time after a press, or always visible
  highlight("Privacy");
  assert(set("on") && page.hint1 == std::string("Hides Wi-Fi details"));
  choose("Back");
  choose("Rig");
  assert(in("Rig") && on("Address") && set("hidden") && hints("Turn: choose", "Press: show"));
  assert(serialScreen.shows("-50 dBm") && serialScreen.shows("v0.3.0"));
  secretsAllowed = true;
  press();
  assert(set("172.16.9.77") && serialScreen.shows("HomeNet 5G") && hints("Turn: choose", "Press: hide"));
  run(18000.0);
  assert(set("172.16.9.77"));
  run(2100.0);
  assert(set("hidden"));
  press();  // For hiding them, but that has just happened
  assert(set("hidden"));
  secretsAllowed = false;
  run(1000.0);
  secretsAllowed = true;
  press();
  assert(set("172.16.9.77"));
  secretsAllowed = false;
  startTurntableMove(0.0f);  // By Studio: nothing is drawn now, so they have to be gone, and the way to stop it there
  assert(isMotionActive() && on("Stop") && home());
  untilItStands();
  assert(in("Rig") && on("Address") && set("hidden"));  // And then the menu is back
  for (const char* label : {"Signal", "Software"}) {
    highlight(label);
    assert(hints("Turn: choose", ""));
    press();
    assert(on(label) && rig.done.empty());
  }
  choose("Back");
  choose("Screen");
  rig.saves = 0;
  secretsAllowed = true;
  choose("Privacy");
  assert(set("off") && !lcdPrivacy() && rig.saves == 1);
  choose("Back");
  choose("Rig");
  assert(set("172.16.9.77") && hints("Turn: choose", ""));
  press();
  assert(set("172.16.9.77"));
}

void pressesScenario() {  // A press counts for what was highlighted when the knob went down
  rig.motorizedArm = true;
  powerUp(false);

  // The knob turns a little while it is pressed
  choose("Menu");
  highlight("Light");
  knobIsDown = true;
  run(100.0);
  turn(2);
  knobIsDown = false;
  run(100.0);
  assert(on("Light") && set("on"));
  press();
  assert(set("off"));

  // Studio starts a motion while the knob is down: that press was not for the "Stop" that comes up now
  knobIsDown = true;
  run(100.0);
  startTurntableMove(currentTurntableDeg() + 5.0f);
  knobIsDown = false;
  untilItStands();
  assert(on("Light") && set("off") && rig.done.empty());

  // Nor is a press right after that motion for the menu that comes back
  startTurntableMove(currentTurntableDeg() + 5.0f);
  while (isMotionActive()) run(1.0);
  run(50.0);
  press();
  turn(1);
  assert(on("Light") && set("off"));

  // The page changes in the very same moment, before the screen can show it
  choose("Pair phone");
  run(600.0);
  studioSays("Phone Paired!", "Ready to scan", 1.0f);
  knobButton(true);
  run(1000.0);
  assert(on("Start scan") && rig.done.empty());
  choose("Menu");
  highlight("Light");

  // A press too long to be a short one, and too short to be a long one, does nothing
  press(1350.0);
  assert(on("Light") && set("off") && rig.done.empty());

  // A scan begins, or Studio changes the arm to a servo, at the last moment before the press counts
  for (int wait = 40; wait < 50; wait++) {
    for (const bool scan : {true, false}) {
      if (!menu.open) choose("Menu");
      choose("Move");
      choose("Reverse arm");
      highlight("Yes");
      knobIsDown = true;
      run(100.0);
      knobIsDown = false;
      run(wait);
      if (scan) studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d");
      else changeElevationDrive(0, 1.0f, false);
      run(1000.0);
      assert(home() && rig.done.empty() && !g_interlock.elevDirInvert);
      studioSays("OrbitScan Studio", "Connected");
      changeElevationDrive(1, 20.0f, false);
      run(600.0);
    }
  }
}

void motorsScenario() {
  rig.motorizedArm = true;
  powerUp(false);
  choose("Menu");
  choose("Move");

  // The table follows the knob. Clicks while it moves are counted and come next, and nothing is drawn meanwhile.
  assert(on("Turn table") && set("45.0 deg"));
  press();
  assert(menu.setting && menu.level == 125);
  turnContacts(4);
  run(20.0);
  assert(isMotionActive() && rig.did("table to 410"));
  const int calls = serialScreen.calls;
  turnContacts(4);
  run(100.0);
  turnContacts(8);
  run(100.0);
  assert(isMotionActive() && rig.done.empty() && serialScreen.calls == calls);
  untilItStands();
  assert(rig.did("table to 425") && set("65.0 deg") && near(rig.tableDeg, 425.0));

  // Pressing ends the setting on the way too, and that was it
  turnContacts(-4);
  run(20.0);
  turnContacts(-12);
  press();
  turnContacts(-12);
  assert(isMotionActive() && rig.did("table to 420") && menu.setting);  // As the screen still says
  untilItStands();
  assert(rig.done.empty() && near(rig.tableDeg, 420.0));
  assert(!menu.setting && on("Turn table") && set("60.0 deg"));
  turn(1);
  assert(on("Tilt arm"));

  // The arm only moves after it has been to its switch
  assert(set("not ready") && hints("Go to start first", ""));
  press();
  assert(!menu.setting && rig.done.empty());
  assert(startArmProbe(2.0f) && isMotionActive() && on("Stop") && serialScreen.shows("Arm Dir Probe"));  // By Studio
  untilItStands();
  assert(near(rig.armDeg, 32.0));
  run(500.0);
  highlight("Go to start");
  assert(page.hint1 == std::string("Arm and table move"));
  press();
  assert(isMotionActive() && rig.did("start position") && on("Stop"));
  turn(-2);
  untilItStands();
  run(500.0);
  assert(in("Move") && on("Go to start"));  // Turning could not be seen, so it does not count later
  assert(near(rig.tableDeg, 360.0) && near(rig.armDeg, 20.0));
  choose("Tilt arm");
  assert(menu.setting && set("20.0 deg") && menu.level == 100);
  turnContacts(-32);
  untilItStands();
  assert(rig.did("arm to 15") && set("15.0 deg") && menu.level == 0 && near(rig.armDeg, 15.0));

  // The arm can lose its place meanwhile
  changeElevationDrive(1, 10.0f, false);  // By Studio
  press();
  assert(!menu.setting && on("Tilt arm") && set("not ready"));
  press();
  assert(!menu.setting);
  startElevationHoming();
  untilItStands();
  run(500.0);
  press();
  assert(menu.setting && set("20.0 deg"));
  press();

  // Studio moves the table while something else is being set. The way to stop that comes first.
  choose("Back");
  choose("Photos");
  assert(menu.setting);
  startTurntableMove(currentTurntableDeg() + 20.0f);
  assert(on("Stop") && home());
  turn(3);
  untilItStands();
  assert(menu.setting && on("Photos") && set("as in Studio"));
  press();
  assert(menu.setting);  // Too early, it has only just come back
  run(500.0);
  press();
  assert(!menu.setting);

  // The same for a scan in one go. The first one tilts the arm before it turns the table.
  orbitscan::SweepRequest sweep;
  sweep.sweepId = "one";
  sweep.hasDeltaTt = sweep.hasArmDeg = true;
  sweep.deltaTtDeg = 90.0f;
  sweep.armDeg = 40.0f;
  for (const char* first : {"Elevation Move", "Turntable Move"}) {
    const double from = rig.tableDeg;
    assert(startContinuousSweep(sweep, IPAddress()).allowed && isMotionActive());
    assert(on("Stop") && home() && serialScreen.shows(first));
    untilItStands();
    assert(near(rig.armDeg, 40.0) && near(rig.tableDeg, from + 90.0) && on("Photos"));
  }
  run(500.0);

  // Changing the direction of the arm's motor lets it go, so that needs a yes
  choose("Move");
  choose("Reverse arm");
  assert(in("Reverse arm?") && on("No") && menu.count == 2 && hints("The arm lets go.", "Hold it first."));
  press();
  assert(in("Move") && on("Reverse arm") && rig.done.empty() && set("off"));
  press();
  rig.saves = 0;
  highlight("Yes");
  startArmMove(30.0f);  // By Studio. Changing the direction now would drop it, and this press only stops it
  press();
  assert(!isMotionActive() && rig.did("stop") && rig.saves == 0 && !g_interlock.elevDirInvert);
  run(5000.0);
  choose("Menu");
  choose("Move");
  choose("Reverse arm");
  highlight("Yes");
  press(60.0);
  assert(rig.did("arm reversed") && in("Move") && set("on") && rig.saves == 1 && g_interlock.elevDirInvert);
  press(60.0);
  assert(in("Move"));  // A second press right after it asks nothing
  run(500.0);
  press();
  assert(in("Reverse arm?") && hints("Turn: choose", "Press: select"));  // Nothing holds it any more
  choose("No");

  // The same for restarting
  startElevationHoming();
  untilItStands();
  run(500.0);
  choose("Back");
  choose("Rig");
  choose("Restart");
  assert(in("Restart?") && hints("The arm lets go.", "Hold it first."));
  choose("Yes");
  assert(rig.did("restart") && buttons("", "") && serialScreen.shows("Restarting"));
  run(6000.0);
  choose("Menu");
  choose("Rig");
  choose("Wi-Fi setup");
  assert(in("Wi-Fi setup?"));
  choose("Yes");
  assert(rig.did("restart into setup"));
}

// Someone is setting an angle with the knob, and then Studio moves something. The knob has not started that, so the
// screen shows how to stop it, whether the knob's own motor stood still or not.
void takeOverScenario() {
  rig.motorizedArm = true;
  powerUp(false);
  goToStart();
  untilItStands();
  orbitscan::SweepRequest sweep;
  sweep.sweepId = "one";
  sweep.hasDeltaTt = true;
  sweep.deltaTtDeg = 90.0f;
  double table = 0.0, arm = 0.0;  // Where the motors have to be in the end
  const std::vector<std::function<bool()>> motions = {
      [&] {
        table += 90.0;
        startTurntableMove(currentTurntableDeg() + 90.0f);
        return true;
      },
      [&] {
        arm = arm > 40.0 ? 25.0 : 60.0;
        return startArmMove(static_cast<float>(arm));
      },
      [&] {
        table = 360.0 * round(table / 360.0);
        arm = ARM_PARK_DEG;
        goToStart();
        return true;
      },
      [&] {
        table += 90.0;
        return startContinuousSweep(sweep, IPAddress()).allowed;
      },
  };

  for (const char* what : {"Turn table", "Tilt arm"}) {
    for (const bool onTheWay : {false, true}) {
      for (const bool stopped : {false, true}) {
        for (const auto& studioStarts : motions) {
          run(600.0);
          if (!g_interlock.armHomed) {  // The round before has stopped it on its way there
            goToStart();
            untilItStands();
          }
          choose("Menu");
          choose("Move");
          choose(what);
          turnContacts(g_armDeg > 40.0f ? -16 : 16);
          run(20.0);
          assert(menu.setting && isMotionActive() && rig.done.size() == 1);
          if (!onTheWay) untilItStands();
          rig.done.clear();
          run(100.0);
          const double from = arm = rig.armDeg;
          table = rig.tableDeg;
          if (!studioStarts()) {  // A sweep has to wait until the rig stands, so the knob's motion just goes on
            assert(onTheWay && isMotionActive() && menu.setting);
            studioStops();
            nothingStartsAgain();
            continue;
          }
          assert(isMotionActive() && on("Stop") && home());
          turnContacts(20);  // Nobody can see what that would set
          run(300.0);
          assert(isMotionActive() && (rig.armDeg == from) == (arm == from));
          if (stopped) {
            press();
            assert(!isMotionActive() && rig.did("stop"));
            nothingStartsAgain();
            continue;
          }
          untilItStands();
          assert(menu.setting && on(what) && near(rig.tableDeg, table) && near(rig.armDeg, arm));
          assert(near(currentTurntableDeg(), table) && near(g_armDeg, arm));
          const long moves = rig.moves;
          run(3500.0);
          assert(rig.moves == moves && rig.done.empty() && rig.armHeld && !rig.tableHeld);
          turnContacts(4);  // From here on it sets the angle again
          run(20.0);
          assert(isMotionActive() && rig.done.size() == 1);
          untilItStands();
          rig.done.clear();
          press(1700.0);
          assert(rig.did("stop"));
          run(4500.0);
        }
      }
    }
  }

  // The knob was already done with it when Studio came
  choose("Menu");
  choose("Move");
  choose("Turn table");
  turnContacts(16);
  run(20.0);
  press();
  startArmMove(50.0f);
  untilItStands();
  assert(in("Move") && on("Turn table") && !menu.setting);
}

// However often the arm is told to go to its start, it looks for the switch there for 60 degrees at most
void homingScenario() {
  rig.motorizedArm = true;
  rig.switchWorks = false;
  powerUp(false);
  goToStart();
  for (int i = 0; i < 3; i++) {
    run(5000.0);
    assert(isMotionActive());
    goToStart();
  }
  untilItStands();
  assert(near(rig.armDeg, 30.0 - 60.0) && strcmp(page.arm, "--") == 0);

  // With a switch that works, being told twice does no harm. After a stop it can start again.
  rig.switchWorks = true;
  rig.armDeg = 40.0;
  for (int i = 0; i < 2; i++) {
    goToStart();
    run(2000.0);
    goToStart();
    assert(isMotionActive());
    if (i == 0) studioStops();
  }
  untilItStands();
  assert(near(rig.armDeg, 20.0) && strcmp(page.arm, "20.0") == 0);
}

void stopScenario() {
  rig.motorizedArm = true;
  powerUp(false);
  goToStart();
  untilItStands();

  // A press stops the arm where it is, and it goes nowhere from there. So does holding, wherever it begins.
  startArmMove(60.0f);
  run(1000.0);
  press();
  assert(rig.did("stop") && serialScreen.shows("STOPPED!") && rig.armDeg > 25.0 && rig.armDeg < 55.0);
  nothingStartsAgain();
  highlight("Menu");
  knobIsDown = true;
  run(1000.0);
  startArmMove(ARM_MIN_DEG);  // By Studio, while someone is pressing the knob
  run(600.0);
  assert(!isMotionActive() && rig.did("stop"));
  knobIsDown = false;
  run(100.0);
  nothingStartsAgain();

  // Studio starts another motion while the knob is still down
  startArmMove(60.0f);
  knobIsDown = true;
  run(100.0);
  assert(!isMotionActive() && rig.did("stop"));
  startArmMove(60.0f);
  run(1500.0);
  assert(!isMotionActive() && rig.did("stop"));
  knobIsDown = false;
  run(100.0);
  nothingStartsAgain();

  // Clicks that still wait for a motor start nothing any more, whoever stops it
  for (const char* what : {"Turn table", "Tilt arm"}) {
    for (const bool byKnob : {true, false}) {
      choose("Menu");
      choose("Move");
      choose(what);
      assert(menu.setting);
      turnContacts(4);
      run(20.0);
      assert(isMotionActive() && rig.done.size() == 1);
      turnContacts(24);
      run(20.0);
      rig.done.clear();
      if (byKnob) {
        press(1700.0);
        assert(rig.did("stop"));
      } else {
        studioStops();
      }
      nothingStartsAgain();
    }
  }

  // Nor does a press that has begun before the stop
  for (const char* label : {"Start scan", "Menu"}) {
    highlight(label);
    knobIsDown = true;
    run(100.0);
    studioStops();
    knobIsDown = false;
    nothingStartsAgain();
  }

  // Without its switch the arm stops after the longest way there is
  rig.switchWorks = false;
  const double from = rig.armDeg;
  choose("Menu");
  choose("Move");
  choose("Go to start");
  assert(rig.did("start position"));
  untilItStands();
  assert(near(from - rig.armDeg, ELEV_HOME_MAX_SEEK_DEG) && !g_interlock.armHomed && rig.done.empty());
}

void servoScenario() {  // The small rig, where a servo tilts the arm
  powerUp(false);
  assert(rig.servoUs == 0);
  startArmMove(20.0f);  // It should be there, but switching it on moves it if someone has tilted the arm by hand
  assert(isMotionActive() && rig.servoOnWith == "Stop");
  untilItStands();
  startArmMove(20.0f);
  assert(!isMotionActive());
  run(500.0);
  choose("Menu");
  choose("Move");
  assert(menu.count == 4);  // It has no direction to choose
  choose("Tilt arm");
  assert(menu.setting && set("20.0 deg"));
  turnContacts(8);
  run(20.0);
  assert(isMotionActive() && rig.did("arm to 22"));
  untilItStands();
  assert(set("22.0 deg"));
  turnContacts(40);
  run(100.0);
  assert(isMotionActive() && rig.did("arm to 32") && menu.setting);
  startTurntableMove(currentTurntableDeg() + 30.0f);  // By Studio
  const int us = rig.servoUs;
  assert(on("Stop"));
  untilItStands();
  assert(rig.servoUs == us && menu.setting && !set("32.0 deg"));
  run(500.0);
  press();

  // It stops where it is too
  startArmMove(60.0f, 10.0f);
  assert(on("Stop") && serialScreen.shows("Elevation Move"));
  run(1500.0);
  press();
  assert(rig.did("stop") && g_armDeg > 25.0f && g_armDeg < 55.0f);
  nothingStartsAgain();
}

void menuLimitsScenario() {
  // With a 1602, its two pins cannot read the knob. Then the page has only one thing to choose.
  powerUp(true);
  assert(!counter.running && !knobTurns());
  turn(3);
  assert(buttons("Start scan", "") && on("Start scan"));
  studioSays("Move Arm -> ~35d", "Tap Btn: Ring 2");
  run(100.0);
  assert(buttons("Ring 2", ""));
  lcdTriggerBanner("", "", 1UL, true);

  // Without one they can
  Wire.plugged = false;
  assert(lcdSetScreen("serial-one"));
  run(4000.0);
  assert(counter.running && buttons("Start scan", "Menu"));

  // No menu during a scan, and none that covers what Studio says about it
  choose("Menu");
  for (const char* line : {"Ring 1/4  1/96", "Phone Reconnect", "*** STOPPED! ***"}) {
    studioSays("OrbitScan Studio", "Connected");  // This can wait
    run(600.0);
    if (!menu.open) choose("Menu");
    studioSays(line, "");
    run(200.0);
    assert(home() && serialScreen.shows(line));
  }
  studioSays("Scan Complete!", "96 photos saved");
  run(600.0);
  choose("Menu");
  lcdTriggerBanner("STOPPED!", "E-Stop Activated", 3000UL, true);
  run(200.0);
  assert(buttons("", ""));
  run(4000.0);

  // Without Wi-Fi, and while the rig waits for someone to set it up
  rig.connected = false;
  run(600.0);
  choose("Menu");
  choose("Rig");
  assert(on("Address") && set("none"));
  choose("Back");
  choose("Close");
  rig.apMode = true;
  run(600.0);
  choose("Menu");
  choose("Rig");
  choose("Restart");
  choose("Yes");
  assert(rig.did("restart"));
  run(6000.0);
  rig.apMode = false;
  rig.connected = true;
  run(600.0);

  // An update keeps the rig busy, so its message must not be behind the menu
  choose("Menu");
  lcdShowImmediate("Signed OTA...", "0.3.1");
  assert(buttons("", "") && serialScreen.shows("Signed OTA..."));
  run(600.0);

  // The screen fails while the menu is open: a press must not hit something nobody can see
  choose("Menu");
  highlight("Light");
  knobIsDown = true;
  run(100.0);
  serialScreen.plugged = false;
  run(100.0);
  knobIsDown = false;
  run(1000.0);
  assert(g_ledMask == 0 && rig.done.empty());
  press();  // From now on it is a start button
  assert(rig.did("scan"));
  turn(5);

  // Nor does a missing screen turn dark, which would cost a press
  g_menuSettings.darkAfterMin = 1;
  run(61000.0);
  press();
  assert(rig.did("scan"));
  press(1600.0);
  assert(rig.did("stop"));
  serialScreen.plugged = true;
  run(4500.0);
  assert(buttons("Start scan", "Menu"));

  // A screen that needs the two pins takes them
  choose("Menu");
  spiScreen.plugged = true;
  assert(lcdSetScreen("spi-one"));
  run(3000.0);
  assert(!counter.running && !knobTurns() && lcdScreenInUse() == &orbitscan::SCREENS[1]);
  assert(spiScreen.highlighted() == "Start scan" && spiScreen.page.buttons[1].label[0] == '\0' && !spiScreen.page.menu.open);
}

// ===================== QR CODES =====================
static const std::string LINK = "https://172.16.9.20:8443/phone#pk=" + std::string(64, 'a') + "&pair=" + std::string(32, 'b');

static bool shownAsCode(const std::string& text) {
  if (page.code == nullptr || page.code->size != esp_qrcode_get_size(text.c_str())) return false;
  for (int y = 0; y < page.code->size; y++) {
    for (int x = 0; x < page.code->size; x++) {
      if (page.code->dark(x, y) != esp_qrcode_get_module(text.c_str(), x, y)) return false;
    }
  }
  return true;
}
static bool explains(const char* line1, const char* line2) {
  return page.code != nullptr && page.code->size == 0 && page.timeLeft == -1 && on("Close") && serialScreen.shows(line1) &&
         serialScreen.shows(line2);
}
static bool closed() {  // Nothing of it is left, and Studio does not find the request any more
  return page.code == nullptr && g_shared.pendingAction[0] == '\0';
}
static uint32_t pairPhone() {
  run(600.0);
  choose("Menu");
  choose("Pair phone");
  return asksForCode();
}

void codeScenario() {
  powerUp(false);
  choose("Menu");
  highlight("Pair phone");
  assert(menu.lines[menu.chosen].icon == orbitscan::SCREEN_ICON_PHONE && hints("Shows a QR code", "Press: select"));
  press(60.0);
  uint32_t request = asksForCode();
  assert(request != 0 && serialScreen.shows("Pair phone") && explains("One moment...", ""));
  press(60.0);
  assert(page.code != nullptr);  // A second press right after it does not close it

  // Studio's link is only in the dots, and there for as long as it works
  assert(studioSends(request, LINK, 118));
  run(100.0);
  assert(shownAsCode(LINK) && page.code->size == 45 && page.timeLeft > 990 && on("Close") && rig.done.empty());
  assert(serialScreen.shows("Point your phone's") && serialScreen.shows("camera at the code."));
  assert(!studioSends(request, LINK, 118) && !studioExplains(0, "Nobody has asked", ""));  // It has been answered
  g_menuSettings.darkAfterMin = 1;
  turn(3);
  run(110000.0);
  assert(shownAsCode(LINK) && page.timeLeft > 40 && page.timeLeft < 80 && page.light == 100);  // Nor does it turn dark
  run(8000.0);
  assert(closed() && home());
  lcdWake();
  assert(studioSends(pairPhone(), LINK, 118));
  run(70000.0);
  press();
  assert(closed());  // The first press counts, because the screen was not dark
  g_menuSettings.darkAfterMin = 0;

  // A phone has used it: Studio's message comes instead. One that can wait does not close it. And when Studio has
  // switched the light of the screen off, the code is still bright enough to read.
  assert(studioSends(pairPhone(), LINK, 118));
  char clean[2][17];
  lcdSetOverride("OrbitScan Studio", "Connected", false, 0.0f, clean[0], clean[1]);
  run(1000.0);
  assert(shownAsCode(LINK) && page.light == 100);
  studioSays("Phone Paired!", "Ready to scan", 8.0f);
  run(100.0);
  assert(closed() && serialScreen.shows("Phone Paired!") && buttons("Start scan", "Menu"));

  // While a motor moves, the way to stop it is more important. Then the code is back, like the menu.
  request = pairPhone();
  assert(studioSends(request, LINK, 118));
  startTurntableMove(currentTurntableDeg() + 20.0f);
  assert(isMotionActive() && on("Stop") && page.code == nullptr);
  untilItStands();
  assert(shownAsCode(LINK));
  run(500.0);
  press();
  request = pairPhone();
  startTurntableMove(currentTurntableDeg() + 20.0f);
  assert(isMotionActive() && !studioSends(request, LINK, 118) && !studioExplains(request, "Not now", ""));
  untilItStands();
  assert(studioSends(request, LINK, 118));
  run(500.0);
  press();

  // Whatever else is more important closes it, and nothing that comes for it later opens it again
  for (const char* what : {"press", "stop", "scan", "update"}) {
    for (const bool answered : {false, true}) {
      request = pairPhone();
      assert(request != 0 && g_shared.pendingAction[0] != '\0');
      if (answered) assert(studioSends(request, LINK, 118));
      run(600.0);
      assert(page.code != nullptr);
      if (what[0] == 'p') press();
      if (what == std::string("stop")) studioStops(), studioSays("OrbitScan Studio", "Connected");
      if (what == std::string("scan")) studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d");
      if (what[0] == 'u') lcdShowImmediate("Signed OTA...", "0.3.1");
      run(100.0);
      assert(closed() && !studioSends(request, LINK, 118) && !studioExplains(request, "Late", "") && rig.done.empty());
      studioSays("Scan Complete!", "96 photos saved");
      run(100.0);
      assert(page.code == nullptr);
      lcdTriggerBanner("", "", 1UL, true);
    }
  }

  // Closing it does not take back something newer that Studio has not seen yet
  pairPhone();
  startScanAtRig(100U);
  run(600.0);
  assert(page.code == nullptr && strcmp(g_shared.pendingAction, "start_scan") == 0);
  run(4000.0);
  pairPhone();
  run(600.0);
  press(1700.0);
  assert(rig.did("stop") && strcmp(g_shared.pendingAction, "abort_scan") == 0);
  run(4000.0);
  g_shared.pendingAction[0] = '\0';  // It has now

  // Sealed for another rig, or for an earlier request
  request = pairPhone();
  const std::string mine = codePagePublicKey(), other = ask("public " + std::string(64, '5'));
  assert(mine.size() == 64 && !studioSends(request, LINK, 118, other) && explains("One moment...", ""));
  const std::string tooLong(900, 'a');
  assert(!codePageTake({request, "", "zz", 118, "", ""}) && !codePageTake({request, mine.c_str(), "zz", 118, "", ""}));
  assert(!codePageTake({request, mine.c_str(), tooLong.c_str(), 118, "", ""}));
  assert(!studioSends(request - 1, LINK, 118) && !studioSends(0, LINK, 118));
  const std::string sealed = ask("studio " + std::to_string(request - 1) + " " + mine + " " + LINK);
  assert(!codePageTake({request, sealed.substr(0, 64).c_str(), sealed.substr(65).c_str(), 118, "", ""}));

  // Nor something that says nothing, or that is over already
  assert(!studioExplains(request, "", "") && !studioExplains(request, "", "OrbitScan Studio.") && !studioSends(request, LINK, 0));
  run(100.0);
  assert(explains("One moment...", ""));

  // Not even Studio can leave it there for hours
  assert(studioSends(request, LINK, 100000));
  run(590000.0);
  assert(shownAsCode(LINK));
  run(11000.0);
  assert(closed());
  assert(studioSends(pairPhone(), LINK, 118));

  // Studio does not answer. If it still does later, that counts.
  run(600.0);
  press();
  request = pairPhone();
  run(7000.0);
  assert(explains("One moment...", ""));
  run(1500.0);
  assert(explains("No answer from", "OrbitScan Studio."));
  assert(studioSends(request, LINK, 118));
  run(600.0);
  press();
  request = pairPhone();
  run(39000.0);
  assert(closed());

  // Studio says why there is none
  request = pairPhone();
  assert(studioExplains(request, "Allow this first in", "OrbitScan Studio."));
  run(20000.0);
  assert(explains("Allow this first in", "OrbitScan Studio."));
  run(11000.0);
  assert(closed());

  // No Studio has ever connected to this rig
  const std::string studio = g_shared.studioCallbackUrl;
  g_shared.studioCallbackUrl[0] = '\0';
  assert(pairPhone() == 0);
  run(9000.0);
  assert(explains("Connect this rig in", "OrbitScan Studio."));
  press();
  strlcpy(g_shared.studioCallbackUrl, studio.c_str(), sizeof(g_shared.studioCallbackUrl));

  // Not on the Wi-Fi, so there is nobody to ask
  rig.connected = false;
  assert(pairPhone() == 0 && explains("The rig has to be on", "your Wi-Fi first."));
  run(500.0);
  press();
  assert(closed());
  rig.connected = true;

  // Too much for a small screen. One without any room for a code does not offer it.
  serialScreen.room = 45;
  assert(studioSends(pairPhone(), LINK + std::string(40, 'c'), 118));
  run(100.0);
  assert(explains("This screen is too", "small for the code."));
  run(500.0);
  press();
  serialScreen.room = 0;
  run(100.0);
  choose("Menu");
  assert(menu.count == 6 && !serialScreen.shows("Pair phone"));
  choose("Close");

  // Joining the setup Wi-Fi of the rig. A phone reads the password from the code, and a laptop needs it to read.
  rig.apMode = true;
  run(600.0);
  secretsAllowed = true;
  choose("Show code");
  assert(explains("Type the password:", SETUP_PASSWORD));
  run(500.0);
  press();
  serialScreen.room = 57;
  run(600.0);
  assert(on("Show code"));
  press();
  assert(shownAsCode(std::string("WIFI:T:WPA;S:OrbitScan-Rig-Setup;P:") + SETUP_PASSWORD + ";;"));
  assert(serialScreen.shows("Join the rig Wi-Fi") && serialScreen.shows("Or type the password:") && serialScreen.shows(SETUP_PASSWORD));
  run(119000.0);
  assert(page.code != nullptr);
  run(1500.0);
  secretsAllowed = false;
  run(1000.0);
  assert(closed() && on("Show code"));
}
