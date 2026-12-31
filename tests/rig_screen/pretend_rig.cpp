// SPDX-License-Identifier: AGPL-3.0-or-later
#include "pretend_rig.h"

double fakeMs = 1000.0;
HardwareSerial Serial;
TwoWire Wire;
FakeCounter counter;
Rig rig;
FakeScreen serialScreen, spiScreen;
bool knobIsDown = false;

// The rest of the firmware, as far as the displays and the knob need it
orbitscan::RigInterlockState g_interlock = {};
float g_armDeg = 30.0f;
uint8_t g_ledMask = 0;
bool isMotionActive() { return rig.moving; }
float currentTurntableDeg() { return rig.tableDeg; }
bool httpApiIsApMode() { return rig.apMode; }
int httpApiWifiRssi() { return rig.connected ? -50 : 0; }
String httpApiWifiSsid() { return "HomeNet 5G"; }
String httpApiCurrentIpString() { return rig.apMode ? "192.168.4.1" : "172.16.9.77"; }
String httpApiRigName() { return "Casey's rig"; }
const char* httpApiSetupPassword() { return "OrbitScan-5EC4E7AA"; }
void saveConfigToNvs() {
  assert(!rig.moving);  // Writing to the flash stops everything else for a moment
  rig.saves++;
}

void applyLedMask(uint8_t mask) { g_ledMask = mask; }
void stopLedSequenceAndLedsOff() { g_ledMask = 0; }
static void startMotion() {
  assert(!rig.moving || rig.byStudio);
  lcdPrepareForMotion();
  rig.moving = true;
  rig.movingUntilMs = fakeMs + rig.motionMs;
}
void startTurntableMove(float deg) {
  startMotion();
  rig.tableDeg = deg;
  rig.done.push_back("table to " + std::to_string(static_cast<int>(deg)));
}
bool startArmMove(float deg, float) {
  if (!orbitscan::checkArmMoveAllowed(g_interlock).allowed) return false;
  startMotion();
  g_armDeg = constrain(deg, ARM_MIN_DEG, ARM_MAX_DEG);
  rig.done.push_back("arm to " + std::to_string(static_cast<int>(g_armDeg)));
  return true;
}
void goToStart() {
  startMotion();
  rig.tableDeg = 360.0f;
  g_armDeg = ARM_PARK_DEG;
  g_interlock.armHomed = true;
  rig.done.push_back("start position");
}
void changeElevationDrive(int mode, float ratio, bool invert) {
  assert(!rig.moving);  // It lets go of the arm
  g_interlock.elevMode = mode;
  g_interlock.elevationGearRatio = ratio;
  g_interlock.elevDirInvert = invert;
  g_interlock.armHomed = false;
  g_interlock.elevEnHigh = true;
  rig.done.push_back(invert ? "arm reversed" : "arm normal");
}
void startScanAtRig(uint32_t) {
  rig.done.push_back("scan");
  lcdTriggerBanner("Button Pressed", "Starting Scan...", 3000UL, true);
}
void stopAtRig(uint32_t) {
  rig.moving = false;
  rig.done.push_back("stop");
  lcdTriggerBanner("STOPPED!", "Btn Abort Scan", 4000UL, true);
}
void httpApiRestart(bool intoSetup) {
  assert(!rig.moving);
  rig.done.push_back(intoSetup ? "restart into setup" : "restart");
}

static orbitscan::ScreenDriver& serialDriver() { return serialScreen; }
static orbitscan::ScreenDriver& spiDriver() { return spiScreen; }
namespace orbitscan {
const ScreenEntry SCREENS[] = {
    {"serial-one", "Found by itself", true, false, serialDriver},
    {"spi-one", "Needs the I2C pins", false, true, spiDriver},
};
const int SCREEN_COUNT = 2;
}  // namespace orbitscan

bool onLcd(const char* text) { return strstr(Wire.text[0], text) != nullptr || strstr(Wire.text[1], text) != nullptr; }
bool everShown(const char* text) { return serialScreen.everything.find(text) != std::string::npos; }

void run(double ms) {
  for (double t = 0.0; t < ms; t += 5.0) {
    knobButton(knobIsDown);
    if (rig.moving && rig.movingUntilMs > 0.0 && fakeMs >= rig.movingUntilMs) rig.moving = false;
    knobService();
    const int writes = Wire.writes;
    lcdService(rig.apMode, rig.connected, httpApiCurrentIpString().c_str(), httpApiWifiSsid().c_str());
    assert(!rig.moving || Wire.writes == writes);
    fakeMs += 5.0;
    for (const char* secret : SECRETS) assert(secretsAllowed || !onLcd(secret));
  }
}

void powerUp(bool with1602) {
  Wire.plugged = with1602;
  serialScreen.plugged = true;
  lcdStartScreen(true);
  lcdInit("OrbitScan Rig");
  rig.connected = true;
  run(4000.0);  // The Wi-Fi bars follow every three seconds
}

void turnContacts(int quarterClicks) {
  static int at = 0;  // Both contacts are open at rest, and one closes before the other
  static const bool A[] = {true, false, false, true}, B[] = {true, true, false, false};
  for (; quarterClicks != 0; quarterClicks += quarterClicks > 0 ? -1 : 1) {
    at = (at + (quarterClicks > 0 ? 1 : 3)) % 4;
    counter.pin(PIN_KNOB_A, A[at]);
    counter.pin(PIN_KNOB_B, B[at]);
  }
}

void turn(int clicks) {
  for (int left = clicks < 0 ? -clicks : clicks; left > 0; left--) {
    turnContacts(clicks > 0 ? 4 : -4);
    run(30.0);
  }
  run(100.0);
}

void press(double ms) {
  knobIsDown = true;
  run(ms);
  knobIsDown = false;
  run(30.0);
}
