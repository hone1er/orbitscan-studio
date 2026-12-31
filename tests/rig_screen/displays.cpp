// SPDX-License-Identifier: AGPL-3.0-or-later
/** Which screen is used, what it is told to show, and keeping private details off it. */
#include "pretend_rig.h"

static const orbitscan::ScreenPage& page = serialScreen.page;

static void privacy() {
  assert(lcdPrivacy());  // On unless someone turned it off

  // Power-up, connecting, and a long time idle: nothing private, not even for a moment
  powerUp(false);
  run(30000.0);
  assert(!page.starting && page.locked && serialScreen.shows("OrbitScan Rig") && serialScreen.shows("Wi-Fi connected"));
  assert(serialScreen.shows("Details hidden"));
  for (const char* secret : SECRETS) assert(!everShown(secret));

  // They are shown for 20 seconds when someone asks for them
  highlight("Show");
  secretsAllowed = true;
  press();
  assert(serialScreen.shows("HomeNet 5G") && serialScreen.shows("172.16.9.77") && serialScreen.shows("Casey's rig"));
  assert(!page.locked && page.timeLeft > 900 && !everShown(SECRETS[PASSWORD]) && serialScreen.highlighted() == "Hide");
  run(19000.0);
  assert(serialScreen.shows("172.16.9.77"));
  run(1000.0);
  secretsAllowed = false;
  run(5000.0);
  assert(serialScreen.highlighted() == "Show");

  // Or until someone hides them. Two quick presses are no way to see them and hide them at once.
  secretsAllowed = true;
  press(60.0);
  press(60.0);
  assert(serialScreen.shows("172.16.9.77"));
  run(500.0);
  press();
  secretsAllowed = false;
  run(5000.0);
  assert(serialScreen.highlighted() == "Show");

  // Nothing is drawn while a motor moves, so the details have to be gone before it starts
  secretsAllowed = true;
  press();
  secretsAllowed = false;
  startTurntableMove(0.0f);
  assert(isMotionActive() && serialScreen.mayTake == 250 && serialScreen.shows("Turntable Move"));
  lcdToggleDetails();  // Has no effect now
  untilItStands();
  run(5000.0);

  // The same when the firmware shows a message and then blocks the main loop, as for an update. Nobody can press then.
  highlight("Show");
  secretsAllowed = true;
  press();
  secretsAllowed = false;
  lcdShowImmediate("Signed OTA...", "0.3.1");
  assert(serialScreen.shows("Signed OTA...") && serialScreen.highlighted().empty());

  // Without Wi-Fi the name of the network stays hidden too
  rig.connected = false;
  run(5000.0);
  assert(serialScreen.shows("Wi-Fi lost") && serialScreen.shows("No Wi-Fi"));

  // Wi-Fi setup: every rig has the same network name and address there
  rig.apMode = true;
  run(5000.0);
  assert(serialScreen.shows("OrbitScan-Rig-Setup") && !page.locked);
  assert(strcmp(page.address, "192.168.4.1") == 0 && !everShown(SECRETS[PASSWORD]));

  // Turned off, everything is always visible, and there is nothing to choose there
  rig.apMode = false;
  rig.connected = true;
  lcdSetPrivacy(false);
  secretsAllowed = true;
  run(60000.0);
  assert(serialScreen.shows("HomeNet 5G") && serialScreen.shows("172.16.9.77") && serialScreen.shows("Casey's rig"));
  assert(!page.locked && page.timeLeft == -1 && page.networkAction[0] == '\0');

  // Turned on again, they disappear at once
  lcdSetPrivacy(true);
  run(100.0);
  secretsAllowed = false;
  run(5000.0);
}

// The small display has no room for choices, so it says itself what one press and two presses do
static void smallDisplay() {
  powerUp(true, false);
  assert(onLcd("Tap 2x: Show IP") && onLcd("Tap Btn: Start") && lcdScreenInUse() == nullptr);
  press();
  assert(rig.done.empty());
  run(400.0);
  assert(rig.did("scan") && onLcd("Starting Scan..."));
  run(4000.0);

  const auto showDetails = [] {
    press();
    secretsAllowed = true;
    press();
    run(1000.0);
    assert(onLcd("172.16.9.77") && rig.done.empty());
  };
  showDetails();
  run(18000.0);
  assert(onLcd("172.16.9.77"));
  run(1500.0);
  secretsAllowed = false;
  run(5000.0);
  assert(onLcd("Tap 2x: Show IP"));

  // Two more presses hide them early
  showDetails();
  press();
  press();
  run(500.0);
  secretsAllowed = false;
  run(1000.0);

  // Gone before a motor starts, even if there is no time to say why
  for (const bool soon : {true, false}) {
    press();
    secretsAllowed = true;
    press();
    if (!soon) run(1000.0);
    assert(onLcd("172.16.9.77"));
    secretsAllowed = false;
    startTurntableMove(currentTurntableDeg() + 90.0f);
    assert(isMotionActive() && !onLcd("172.16.9.77") && onLcd(soon ? "Moving..." : "Turntable Move"));
    untilItStands();
    run(1000.0);
  }

  // Studio's text stays, and makes room only while the details are shown
  studioSays("Scan Complete!", "96 photos saved");
  run(5000.0);
  assert(onLcd("Scan Complete!"));
  showDetails();
  run(20000.0);
  secretsAllowed = false;
  run(1000.0);
  assert(onLcd("Scan Complete!"));
  lcdTriggerBanner("", "", 1UL, true);

  rig.connected = false;
  run(5000.0);
  assert(onLcd("Check Router"));
  rig.apMode = true;
  run(1000.0);
  assert(onLcd("OrbitScan-Rig") && onLcd("192.168.4.1"));
  rig.apMode = false;
  rig.connected = true;
  lcdSetPrivacy(false);  // Then one press does not have to wait for a second one
  secretsAllowed = true;
  run(1000.0);
  assert(onLcd("172.16.9.77"));
  press();
  assert(rig.did("scan"));
}

static void content() {
  rig.motorizedArm = true;
  powerUp();
  assert(strcmp(page.line1, "Ready") == 0 && page.tone == orbitscan::SCREEN_TONE_IDLE && page.progress == -1 && !page.urgent);
  assert(strcmp(page.table, "45.0") == 0 && page.signal == 4 && page.light == 100);
  assert(strncmp(page.version, "v0.", 3) == 0);

  // The angle of the arm is only known after it has been to its switch
  assert(strcmp(page.arm, "--") == 0);
  startElevationHoming();
  assert(serialScreen.shows("Homing Arm...") && serialScreen.highlighted() == "Stop");
  untilItStands();
  assert(strcmp(page.arm, "20.0") == 0);

  // What Studio sends during a scan, with the light off for photos of a dark part
  char clean[2][17];
  lcdSetOverride("Ring 1/4  12/96", "TT:45d  Arm:30d", false, 0.0f, clean[0], clean[1]);
  run(200.0);
  assert(page.progress == 125 && page.tone == orbitscan::SCREEN_TONE_BUSY && page.urgent && page.light == 4);

  // It stays there while the rig moves
  startTurntableMove(0.0f);
  assert(isMotionActive() && serialScreen.shows("Ring 1/4  12/96"));
  untilItStands();

  // A short message goes in front of it, with the light on
  lcdTriggerBanner("*** STOPPED! ***", "E-Stop Activated", 3000UL, false);
  run(1000.0);
  assert(page.tone == orbitscan::SCREEN_TONE_STOP && page.light == 100);
  run(3000.0);
  assert(page.progress == 125);
}

static void choice() {
  powerUp();
  assert(strcmp(lcdScreen(), "auto") == 0 && strcmp(lcdTypeName(), "serial-one") == 0 && !serialScreen.known);
  assert(serialScreen.pins.tx == PIN_SCREEN_TX && serialScreen.pins.rx == PIN_SCREEN_RX);
  assert(lcdIsDetected() && lcdAddress() == 0x3F && lcdScreenAnswers());

  // With both displays, a press does what the color screen highlights. The knob cannot be turned then.
  assert(onLcd("OrbitScan Rig") && onLcd("Tap Btn: Start") && serialScreen.highlighted() == "Start scan");
  assert(page.networkAction[0] == '\0' && page.buttons[1].label[0] == '\0');
  press(60.0);
  press(60.0);
  assert(rig.did("scan") && lcdHidesDetails());
  run(4000.0);

  // Something this version does not know changes nothing
  for (const char* bad : {"", "nonsense", static_cast<const char*>(nullptr)}) assert(!lcdSetScreen(bad));
  assert(lcdSetScreen("auto"));
  run(100.0);
  assert(serialScreen.begins == 1 && strcmp(lcdScreen(), "auto") == 0);

  // Picked by hand, it is used even if it gives no sign of life
  assert(lcdSetScreen("serial-one"));
  run(100.0);
  assert(serialScreen.begins == 2 && serialScreen.known);

  // This one needs the pins of the 1602, so nobody may talk to the 1602 any more. The change waits for the motor.
  startTurntableMove(0.0f);
  assert(lcdSetScreen("spi-one"));
  run(1000.0);
  assert(isMotionActive() && serialScreen.running && spiScreen.begins == 0);
  spiScreen.plugged = true;
  untilItStands();
  const int writes = Wire.writes, begun = Wire.begun;
  run(5000.0);
  lcdShowImmediate("Signed OTA...", "0.3.1");
  assert(!serialScreen.running && spiScreen.known && strcmp(lcdTypeName(), "spi-one") == 0 && lcdAddress() == 0);
  assert(spiScreen.pins.sda == PIN_LCD_SDA && spiScreen.pins.scl == PIN_LCD_SCL);
  assert(spiScreen.shows("Signed OTA...") && Wire.writes == writes && Wire.begun == begun);

  // Without a screen the 1602 comes back
  assert(lcdSetScreen("off"));
  run(1000.0);
  assert(!spiScreen.running && !serialScreen.running && strcmp(lcdTypeName(), "lcd1602_i2c") == 0);
  assert(lcdScreenInUse() == nullptr && !lcdScreenAnswers() && onLcd("Tap Btn: Start") && onLcd("Tap 2x: Show IP"));
}

static void smallMotor() {  // The driver of a 28BYJ-48 needs the serial pins
  rig.motorType = 0;
  powerUp();
  assert(serialScreen.pins.tx == -1 && serialScreen.pins.rx == -1 && serialScreen.pins.sda == PIN_LCD_SDA);

  // The motor type was changed
  g_motorType = 1;
  configureMotorPins();
  assert(serialScreen.pins.tx == PIN_SCREEN_TX && serialScreen.running);
  assert(lcdSetScreen("serial-one"));  // Keeps the pins it was given
  run(100.0);
  assert(serialScreen.begins == 3 && serialScreen.pins.tx == PIN_SCREEN_TX);
}

int main(int argc, char** argv) {
  const struct { const char* name; void (*play)(); } SCENARIOS[] = {
      {"privacy", privacy}, {"small display", smallDisplay}, {"page", content}, {"choice", choice},
      {"small motor", smallMotor}, {"home", homeScenario}, {"menu", menuScenario}, {"settings", settingsScenario},
      {"presses", pressesScenario}, {"motors", motorsScenario}, {"take over", takeOverScenario}, {"homing", homingScenario},
      {"stop", stopScenario}, {"servo", servoScenario}, {"menu limits", menuLimitsScenario}, {"code", codeScenario},
      {"anything", randomScenario},
  };
  for (const auto& s : SCENARIOS) {
    if (argc != 2 || strcmp(argv[1], s.name) != 0) continue;
    s.play();
    puts("ok");
    return 0;
  }
  return 1;
}
