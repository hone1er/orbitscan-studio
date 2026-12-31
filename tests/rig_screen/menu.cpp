// SPDX-License-Identifier: AGPL-3.0-or-later
/** What turning, pressing and holding the knob do, with and without the menu. */
#include "pretend_rig.h"

static const orbitscan::ScreenPage& page = serialScreen.page;
static const orbitscan::ScreenMenu& menu = serialScreen.page.menu;

static const orbitscan::ScreenMenuLine& chosen() { return menu.lines[menu.chosen]; }
static bool on(const char* label) { return menu.open && strcmp(chosen().label, label) == 0; }
static bool set(const char* value) { return strcmp(chosen().value, value) == 0; }
static bool in(const char* title) { return menu.open && strcmp(menu.title, title) == 0; }
static bool hints(const char* first, const char* second) { return strcmp(page.hint1, first) == 0 && strcmp(page.hint2, second) == 0; }

static void turnTo(const char* label) {
  turn(-menu.count);
  for (int i = 0; i < menu.count && !on(label); i++) turn(1);
  assert(on(label));
}

static void choose(const char* label) {
  turnTo(label);
  press();
}

static void openMenu() {
  assert(!menu.open);
  turn(1);
  assert(in("Menu") && on("Scan"));
}

// Studio's next message after a stop, which replaces "STOPPED!" on the screen. Nothing may start again.
static void nothingStartsAgain() {
  assert(!isMotionActive() && !menuIsOpen() && rig.armHeld == rig.motorizedArm);
  studioSays("OrbitScan Studio", "Connected");
  const long moves = rig.moves;
  run(6000.0);
  assert(rig.moves == moves && rig.done.empty() && !menu.open);
}

static bool near(double value, double wanted) { return fabs(value - wanted) < 0.1; }

void menuScenario() {
  powerUp(false);
  assert(counter.running && counter.pulledUp[PIN_KNOB_A] && counter.pulledUp[PIN_KNOB_B]);
  assert(!menu.open && hints("Press: start scan", "Hold: stop"));  // Nobody knows yet whether it can be turned

  // One click opens the menu, and from then on the page says so
  openMenu();
  assert(menu.count == 7 && rig.saves == 1 && knobTurns() && knobCounts() == 4 && page.urgent);
  assert(hints("Turn: choose", "Press: select") && chosen().icon == orbitscan::SCREEN_ICON_CAMERA && chosen().more);
  turn(-1);
  assert(on("Close"));
  press();
  assert(!menu.open && rig.done.empty() && hints("Press: start scan", "Turn: menu"));

  // A press in the menu counts at once, although two presses mean something else outside of it
  openMenu();
  turnTo("Light");
  assert(set("off"));
  press();
  assert(set("on") && g_ledMask == 0x0F);
  press();
  assert(set("off") && g_ledMask == 0 && rig.done.empty() && lcdHidesDetails());

  // Start a scan
  choose("Scan");
  assert(in("Scan") && on("Start scan"));
  press();
  assert(!menu.open && rig.did("scan") && serialScreen.shows("Starting Scan..."));
  assert(rig.sent.find("start_scan") != std::string::npos && rig.sent.find("photos") == std::string::npos);
  run(4000.0);

  // Without the menu, one press still starts a scan and two show the details
  press();
  assert(rig.done.empty());
  run(500.0);
  assert(rig.did("scan"));
  run(4000.0);
  press();
  secretsAllowed = true;
  press();
  assert(rig.done.empty() && serialScreen.shows("172.16.9.77"));

  // Touching the knob without a click does nothing
  lcdToggleDetails();
  run(100.0);
  secretsAllowed = false;
  for (int i = 0; i < 20; i++) {
    turnContacts(i % 2 == 0 ? 2 : -2);
    run(400.0);
  }
  assert(!menu.open && rig.done.empty());

  // A forgotten menu closes by itself
  openMenu();
  run(59000.0);
  assert(menu.open);
  run(1500.0);
  assert(!menu.open);
}

void settingsScenario() {
  powerUp(false);
  openMenu();
  rig.saves = 0;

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
  assert(page.light == 70 && rig.done.empty());
  run(61000.0);
  assert(page.light == 0);
  turn(1);
  assert(page.light == 70 && !menu.open);
  run(61000.0);
  assert(page.light == 0);
  press(1600.0);  // Holding stops, dark or not
  assert(rig.did("stop") && page.light == 70);
  run(61000.0);
  assert(page.light == 0);
  studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d");  // Something to see
  run(200.0);
  assert(page.light == 70);
  lcdTriggerBanner("", "", 1UL, true);
  run(200.0);

  // The number of photos is on the page, because Studio may be set to another one
  assert(serialScreen.shows("Press to scan"));
  openMenu();
  choose("Scan");
  choose("Photos");
  assert(menu.setting && set("as in Studio") && menu.level == 0);
  turn(3);
  assert(set("96") && menu.level == 750);
  turn(9);
  assert(set("180") && menu.level == 1000);
  turn(-1);
  press();
  choose("Back");
  assert(in("Menu") && on("Scan"));
  choose("Close");
  assert(g_menuSettings.photos == 96 && serialScreen.shows("96 photos") && !serialScreen.shows("Press to scan"));
  press();
  run(500.0);
  assert(rig.did("scan") && rig.sent.find("photos: 96") != std::string::npos);
  run(4000.0);

  // A knob that turns the wrong way
  openMenu();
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
  turnTo("Privacy");
  assert(set("on") && page.hint1 == std::string("Hides Wi-Fi details"));
  choose("Back");
  choose("About");
  assert(in("About") && on("Address") && set("hidden") && hints("Turn: choose", "Press: show"));
  assert(serialScreen.shows("-50 dBm") && serialScreen.shows("v0.3.0"));
  secretsAllowed = true;
  press();
  assert(set("172.16.9.77") && serialScreen.shows("HomeNet 5G"));
  run(18000.0);
  assert(set("172.16.9.77"));
  run(3000.0);
  secretsAllowed = false;
  run(1000.0);
  assert(set("hidden"));
  secretsAllowed = true;
  press();
  assert(set("172.16.9.77"));
  secretsAllowed = false;
  startTurntableMove(0.0f);  // By Studio: nothing is drawn now, so they have to be gone
  assert(isMotionActive() && serialScreen.shows("hidden"));
  untilItStands();
  choose("Back");
  choose("Screen");
  secretsAllowed = true;
  choose("Privacy");
  assert(set("off") && !lcdPrivacy() && rig.saves > 0);
  choose("Back");
  choose("About");
  assert(set("172.16.9.77") && hints("Turn: choose", "Press: select"));
}

void pressesScenario() {  // A press counts for what was there when the knob went down
  rig.motorizedArm = true;
  powerUp(false);

  // A press and then a turn: that opens the menu, and the press does nothing any more
  press();
  turn(1);
  assert(on("Scan"));
  run(1000.0);
  assert(on("Scan") && rig.done.empty());
  menuClose();
  run(1000.0);

  // With a second press, which belongs to the menu and does not show the private details
  press();
  turn(1);
  press();
  assert(in("Scan") && lcdHidesDetails() && rig.done.empty());

  // The knob turns a little while it is pressed
  menuClose();
  run(1000.0);
  openMenu();
  turnTo("Light");
  knobIsDown = true;
  run(100.0);
  turn(2);
  knobIsDown = false;
  run(100.0);
  assert(on("Light") && set("on"));
  press();
  assert(set("off"));

  // Something moves when the knob goes down, or when it comes up again
  startTurntableMove(currentTurntableDeg() + 5.0f);
  knobIsDown = true;
  untilItStands();
  knobIsDown = false;
  run(100.0);
  knobIsDown = true;
  run(100.0);
  startTurntableMove(currentTurntableDeg() + 5.0f);
  knobIsDown = false;
  untilItStands();
  assert(on("Light") && set("off"));

  // A scan begins, or Studio changes the arm to a servo, at the last moment before the press counts
  for (int wait = 40; wait < 50; wait++) {
    for (const bool scan : {true, false}) {
      if (!menu.open) openMenu();
      choose("Rig");
      choose("Reverse arm");
      turnTo("Yes");
      knobIsDown = true;
      run(100.0);
      knobIsDown = false;
      run(wait);
      if (scan) studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d");
      else changeElevationDrive(0, 1.0f, false);
      run(1000.0);
      assert(!menu.open && rig.done.empty() && !g_interlock.elevDirInvert);
      studioSays("OrbitScan Studio", "Connected");
      changeElevationDrive(1, 20.0f, false);
      run(100.0);
    }
  }
}

void motorsScenario() {
  rig.motorizedArm = true;
  powerUp(false);
  openMenu();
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
  turnContacts(-4);
  run(20.0);
  turnContacts(-12);
  press();
  assert(isMotionActive() && rig.did("table to 420"));
  untilItStands();
  assert(rig.done.empty() && near(rig.tableDeg, 420.0));  // Pressing ends the setting on the way too, and that was it
  assert(!menu.setting && on("Turn table") && set("60.0 deg"));

  // The arm only moves after it has been to its switch
  turnTo("Tilt arm");
  assert(set("not ready") && hints("Go to start first", ""));
  press();
  assert(!menu.setting && rig.done.empty());
  turnTo("Go to start");
  assert(page.hint1 == std::string("Arm and table move"));
  press();
  assert(isMotionActive() && rig.did("start position"));
  press();
  assert(isMotionActive() && rig.done.empty());  // Starting over would also restart the limit of the homing
  turn(-2);
  untilItStands();
  assert(on("Go to start"));  // Nothing was drawn meanwhile, so those turns do not count later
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
  press();
  assert(menu.setting && set("20.0 deg"));
  press();
  menuClose();

  // Changing the direction of its motor lets the arm go, so that needs a yes
  run(100.0);
  openMenu();
  choose("Rig");
  assert(on("Reverse arm") && set("off"));
  press();
  assert(in("Reverse arm?") && on("No") && menu.count == 2 && hints("The arm lets go.", "Hold it first."));
  press();
  assert(in("Rig") && on("Reverse arm") && rig.done.empty());
  press();
  rig.saves = 0;
  turnTo("Yes");
  startArmMove(30.0f);  // By Studio. Changing the direction now would drop it
  press();
  assert(isMotionActive() && rig.done.empty() && rig.saves == 0);
  untilItStands();
  assert(in("Reverse arm?") && on("Yes"));
  press();
  assert(rig.did("arm reversed") && in("Rig") && set("on") && rig.saves == 1 && g_interlock.elevDirInvert);
  press();
  assert(in("Reverse arm?") && hints("Turn: choose", "Press: select"));  // Nothing holds it any more
  choose("No");

  // The same for restarting
  startElevationHoming();
  untilItStands();
  choose("Restart");
  assert(in("Restart?") && hints("The arm lets go.", "Hold it first."));
  choose("Yes");
  assert(rig.did("restart") && !menu.open && serialScreen.shows("Restarting"));
  run(6000.0);
  openMenu();
  choose("Rig");
  choose("Wi-Fi setup");
  assert(in("Wi-Fi setup?"));
  choose("Yes");
  assert(rig.did("restart into setup"));
  run(6000.0);

  // Turning the knob while something moves does not open the menu afterwards
  startTurntableMove(0.0f);
  turn(3);
  assert(isMotionActive());
  untilItStands();
  run(500.0);
  assert(!menu.open && rig.done.empty());
}

void stopScenario() {
  rig.motorizedArm = true;
  powerUp(false);
  goToStart();
  untilItStands();

  // Holding the knob stops the arm where it is, and it goes nowhere from there
  startArmMove(60.0f);
  press(1700.0);
  assert(rig.did("stop") && serialScreen.shows("STOPPED!") && rig.armDeg > 25.0 && rig.armDeg < 55.0);
  nothingStartsAgain();

  // Clicks that still wait for a motor start nothing any more, whoever stops it
  for (const char* what : {"Turn table", "Tilt arm"}) {
    for (const bool byKnob : {true, false}) {
      openMenu();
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
  press();
  studioStops();
  nothingStartsAgain();
  knobIsDown = true;
  run(100.0);
  studioStops();
  knobIsDown = false;
  nothingStartsAgain();

  // Without its switch the arm stops after the longest way there is, and pressing on the way does not make it longer
  rig.switchWorks = false;
  const double from = rig.armDeg;
  openMenu();
  choose("Move");
  choose("Go to start");
  assert(rig.did("start position"));
  for (int i = 0; i < 5; i++) {
    press();
    run(500.0);
    assert(isMotionActive() && rig.done.empty());
  }
  untilItStands();
  assert(near(from - rig.armDeg, ELEV_HOME_MAX_SEEK_DEG) && !g_interlock.armHomed);
}

void servoScenario() {  // The small rig, where a servo tilts the arm
  powerUp(false);
  openMenu();
  choose("Move");
  choose("Tilt arm");
  assert(menu.setting && set("20.0 deg"));
  turnContacts(8);
  run(20.0);
  assert(isMotionActive() && rig.did("arm to 22"));
  untilItStands();
  assert(set("22.0 deg"));

  // It stops where it is too
  startArmMove(60.0f, 10.0f);
  press(1700.0);
  assert(rig.did("stop") && g_armDeg > 25.0f && g_armDeg < 55.0f);
  nothingStartsAgain();

  // It has no direction to choose
  openMenu();
  choose("Rig");
  assert(menu.count == 3 && on("Wi-Fi setup"));
}

void menuLimitsScenario() {
  // With a 1602, its two pins cannot read the knob
  powerUp(true);
  assert(!counter.running && !knobTurns());
  turn(3);
  assert(!menu.open && hints("Press: start scan", "Hold: stop"));

  // Without one they can
  Wire.plugged = false;
  assert(lcdSetScreen("serial-one"));
  run(100.0);
  assert(counter.running);

  // No menu during a scan, and none that covers what Studio says about it
  studioSays("Ring 1/4  12/96", "TT:45d  Arm:30d");
  run(200.0);
  turn(5);
  assert(!menu.open && page.hint2 == std::string("Hold: stop"));
  studioSays("Scan Complete!", "96 photos saved");
  run(200.0);
  openMenu();
  for (const char* line : {"Ring 1/4  1/96", "Phone Reconnect", "*** STOPPED! ***"}) {
    studioSays("OrbitScan Studio", "Connected");  // This can wait
    run(200.0);
    if (!menu.open) openMenu();
    studioSays(line, "");
    run(200.0);
    assert(!menu.open && serialScreen.shows(line));
  }
  lcdTriggerBanner("STOPPED!", "E-Stop Activated", 3000UL, true);
  run(200.0);
  turn(2);
  assert(!menu.open);
  run(4000.0);

  // Without Wi-Fi, and while the rig waits for someone to set it up
  rig.connected = false;
  openMenu();
  choose("About");
  assert(on("Address") && set("none") && serialScreen.shows("none"));
  menuClose();
  rig.apMode = true;
  run(200.0);
  openMenu();
  choose("Rig");
  choose("Restart");
  choose("Yes");
  assert(rig.did("restart"));
  run(6000.0);

  // An update keeps the rig busy, so its message must not be behind the menu
  openMenu();
  menuClose();
  lcdShowImmediate("Signed OTA...", "0.3.1");
  assert(!menu.open && serialScreen.shows("Signed OTA..."));

  // The screen fails while the menu is open: a press must not hit something nobody can see
  run(200.0);
  openMenu();
  turnTo("Light");
  serialScreen.plugged = false;
  run(100.0);
  press();
  run(500.0);
  assert(g_ledMask == 0 && rig.did("scan"));
  turn(5);

  // Nor does a missing screen turn dark, which would cost a press
  g_menuSettings.darkAfterMin = 1;
  run(61000.0);
  press();
  run(500.0);
  assert(rig.did("scan"));
  serialScreen.plugged = true;
  run(4000.0);
  assert(!menu.open);

  // A screen that needs the two pins takes them
  openMenu();
  spiScreen.plugged = true;
  assert(lcdSetScreen("spi-one"));
  run(200.0);
  assert(!counter.running && !knobTurns() && lcdScreenInUse() == &orbitscan::SCREENS[1]);
}
