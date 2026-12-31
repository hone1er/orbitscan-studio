// SPDX-License-Identifier: AGPL-3.0-or-later
/** Which screen is used, what it is told to show, and keeping private details off it. */
#include "pretend_rig.h"

static void privacy() {
  assert(lcdPrivacy());  // On unless someone turned it off
  serialScreen.plugged = true;
  lcdStartScreen(true);
  lcdInit("OrbitScan Rig");

  // Power-up, connecting, and a long time idle: nothing private, not even for a moment
  for (int i = 0; i < 1500; i++) {
    lcdServiceWhileConnecting(httpApiWifiSsid().c_str());
    fakeMs += 2.0;
  }
  assert(serialScreen.page.starting && serialScreen.shows("Connecting to Wi-Fi"));
  rig.connected = true;
  run(30000.0);
  assert(!serialScreen.page.starting && serialScreen.page.locked);
  assert(serialScreen.shows("OrbitScan Rig") && serialScreen.shows("Wi-Fi connected"));
  assert(serialScreen.shows("Press twice to show"));
  assert(onLcd("Tap 2x: Show IP") && onLcd("Tap Btn: Start"));
  for (const char* secret : SECRETS) assert(!everShown(secret));

  // Two presses show the details for 20 seconds
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  assert(serialScreen.shows("HomeNet 5G") && serialScreen.shows("172.16.9.77") && serialScreen.shows("Casey's rig"));
  assert(!serialScreen.page.locked && serialScreen.page.timeLeft > 900 && !everShown(SECRETS[PASSWORD]));
  assert(onLcd("172.16.9.77"));
  run(18500.0);
  assert(serialScreen.shows("172.16.9.77") && onLcd("172.16.9.77"));
  run(1500.0);
  secretsAllowed = false;
  run(5000.0);

  // Two more presses hide them early
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  assert(serialScreen.shows("172.16.9.77"));
  lcdToggleDetails();
  run(500.0);
  secretsAllowed = false;
  run(5000.0);

  // Nothing is drawn while a motor moves, so the details have to be gone before it starts
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  secretsAllowed = false;
  const int flushes = serialScreen.flushes;
  lcdPrepareForMotion();
  assert(serialScreen.flushes == flushes + 1 && !onLcd("172.16.9.77"));
  rig.moving = true;
  lcdToggleDetails();  // Has no effect now
  run(30000.0);
  rig.moving = false;
  run(5000.0);

  // The same when the firmware shows a message and then blocks the main loop, as for an update
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  secretsAllowed = false;
  lcdShowImmediate("Signed OTA...", "0.3.1");
  assert(serialScreen.flushes == flushes + 2 && serialScreen.shows("Signed OTA...") && onLcd("Signed OTA..."));

  // A text from Studio stays, and makes room on the small display only while the details are shown
  char clean[2][17];
  lcdSetOverride("Scan Complete!", "96 photos saved", true, 0.0f, clean[0], clean[1]);
  run(5000.0);
  assert(onLcd("Scan Complete!") && serialScreen.page.urgent);
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  assert(onLcd("172.16.9.77") && serialScreen.shows("96 photos saved"));
  run(20000.0);
  secretsAllowed = false;
  run(1000.0);
  assert(onLcd("Scan Complete!"));
  lcdTriggerBanner("", "", 1UL, true);

  // Without Wi-Fi the name of the network stays hidden too
  rig.connected = false;
  run(5000.0);
  assert(serialScreen.shows("No Wi-Fi") && onLcd("Check Router"));

  // Wi-Fi setup: every rig has the same network name and address there, but the password is private
  rig.apMode = true;
  run(5000.0);
  assert(serialScreen.shows("OrbitScan-Rig-Setup") && serialScreen.shows("192.168.4.1"));
  assert(serialScreen.shows("Press twice to show") && !everShown(SECRETS[PASSWORD]));
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  assert(serialScreen.shows("OrbitScan-5EC4E7AA"));
  run(55000.0);
  assert(serialScreen.shows("OrbitScan-5EC4E7AA"));  // A minute, because someone is typing it into a phone
  run(5000.0);
  secretsAllowed = false;
  run(5000.0);

  // Turned off, everything is always visible, and two presses change nothing
  lcdSetPrivacy(false);
  secretsAllowed = true;
  run(1000.0);
  assert(serialScreen.shows("OrbitScan-5EC4E7AA"));
  rig.apMode = false;
  rig.connected = true;
  lcdToggleDetails();
  run(60000.0);
  assert(serialScreen.shows("HomeNet 5G") && serialScreen.shows("172.16.9.77") && serialScreen.shows("Casey's rig"));
  assert(onLcd("172.16.9.77"));

  // Turned on again, they disappear at once
  lcdSetPrivacy(true);
  run(200.0);
  secretsAllowed = false;
  run(5000.0);
}

static void page() {
  powerUp();
  const orbitscan::ScreenPage& p = serialScreen.page;
  assert(strcmp(p.line1, "Ready") == 0 && p.tone == orbitscan::SCREEN_TONE_IDLE && p.progress == -1 && !p.urgent);
  assert(strcmp(p.arm, "30.0") == 0 && strcmp(p.table, "45.0") == 0 && p.signal == 4 && p.light == 100);
  assert(strncmp(p.version, "v0.", 3) == 0 && strcmp(p.hint1, "Press: start scan") == 0);

  // The angle of the arm is only known after it has been to its switch
  g_interlock.elevMode = 1;
  run(200.0);
  assert(strcmp(p.arm, "--") == 0);
  g_interlock.armHomed = true;

  // What Studio sends during a scan, with the light off for photos of a dark part
  char clean[2][17];
  lcdSetOverride("Ring 1/4  12/96", "TT:45d  Arm:30d", false, 0.0f, clean[0], clean[1]);
  run(200.0);
  assert(strcmp(p.arm, "30.0") == 0 && p.progress == 125 && p.tone == orbitscan::SCREEN_TONE_BUSY);
  assert(p.urgent && p.light == 4 && strcmp(p.hint1, "") == 0);

  // A short message goes in front of it, with the light on
  lcdTriggerBanner("*** STOPPED! ***", "E-Stop Activated", 3000UL, false);
  run(1000.0);
  assert(p.tone == orbitscan::SCREEN_TONE_STOP && p.light == 100);
  run(3000.0);
  assert(p.progress == 125);
}

static void choice() {
  powerUp();
  assert(strcmp(lcdScreen(), "auto") == 0 && strcmp(lcdTypeName(), "serial-one") == 0 && !serialScreen.known);
  assert(serialScreen.pins.tx == PIN_SCREEN_TX && serialScreen.pins.rx == PIN_SCREEN_RX);
  assert(lcdIsDetected() && lcdAddress() == 0x3F && lcdScreenAnswers());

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
  rig.moving = true;
  assert(lcdSetScreen("spi-one"));
  run(1000.0);
  assert(serialScreen.running && spiScreen.begins == 0);
  rig.moving = false;
  spiScreen.plugged = true;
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
  assert(lcdScreenInUse() == nullptr && !lcdScreenAnswers() && onLcd("Tap Btn: Start"));
}

static void smallMotor() {  // The driver of a 28BYJ-48 needs the serial pins
  assert(lcdSetScreen("auto"));
  lcdStartScreen(false);
  lcdInit("OrbitScan Rig");
  run(1000.0);
  assert(serialScreen.pins.tx == -1 && serialScreen.pins.rx == -1 && serialScreen.pins.sda == PIN_LCD_SDA);

  // The motor type was changed
  lcdStopScreen();
  assert(!serialScreen.running);
  lcdStartScreen(true);
  assert(serialScreen.pins.tx == PIN_SCREEN_TX && serialScreen.running);
  assert(lcdSetScreen("serial-one"));  // Keeps the pins it was given
  run(100.0);
  assert(serialScreen.begins == 3 && serialScreen.pins.tx == PIN_SCREEN_TX);
}

int main(int argc, char** argv) {
  const struct { const char* name; void (*play)(); } SCENARIOS[] = {
      {"privacy", privacy}, {"page", page}, {"choice", choice}, {"small motor", smallMotor},
      {"menu", menuScenario}, {"settings", settingsScenario}, {"motors", motorsScenario}, {"menu limits", menuLimitsScenario},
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
