// SPDX-License-Identifier: AGPL-3.0-or-later
#include "pretend_rig.h"

#include <ESP32Servo.h>
#include <HTTPClient.h>
#include <WiFi.h>

#include "diagnostics.h"

void setup();
void loop();

double fakeMs = 1000.0;
HardwareSerial Serial;
EspClass ESP;
FakeWiFi WiFi;
WebServer server;
DNSServer dnsServer;
TwoWire Wire;
FakeCounter counter;
Rig rig;
FakeScreen serialScreen, spiScreen;
bool knobIsDown = false;

// ===================== MOTORS AND SWITCHES =====================
static int levels[40];

void digitalWrite(int pin, int level) {
  const bool rises = level == HIGH && levels[pin] == LOW;
  levels[pin] = level;
  if (pin == PIN_ELEV_EN) rig.armHeld = level == LOW;
  if (!rises) return;
  if (pin == PIN_ELEV_EN) assert(!isMotionActive());  // Now the arm lets go
  if (pin == PIN_STEP && g_motorType == 1 && levels[PIN_TMC_EN] == LOW) {
    rig.tableDeg += (levels[PIN_DIR] == HIGH ? 360.0 : -360.0) / stepsPerRev();
    rig.moves++;
  }
  if (pin == PIN_ELEV_STEP && g_interlock.elevMode == 1 && levels[PIN_ELEV_EN] == LOW) {
    rig.armDeg += (levels[PIN_ELEV_DIR] == elevDirPinLevel(true) ? 1.0 : -1.0) / elevStepsPerDeg();
    rig.moves++;
  }
}

int digitalRead(int pin) {
  if (pin == PIN_START_BUTTON) return knobIsDown ? LOW : HIGH;
  if (pin == PIN_ELEV_HOME) return rig.switchWorks && rig.armDeg <= ARM_MIN_DEG ? LOW : HIGH;
  return levels[pin];
}

void Servo::writeMicroseconds(int us) {
  rig.moves += us != rig.servoUs;
  rig.servoUs = us;
}

// ===================== NETWORK AND FLASH =====================
bool httpApiIsApMode() { return rig.apMode; }
int httpApiWifiRssi() { return rig.connected ? -50 : 0; }
int FakeWiFi::status() const { return rig.connected ? WL_CONNECTED : 0; }
String httpApiWifiSsid() { return "HomeNet 5G"; }
String httpApiCurrentIpString() { return rig.apMode ? "192.168.4.1" : "172.16.9.77"; }
String httpApiFullHostname() { return "orbitscan-rig"; }
String httpApiRigName() { return "Casey's rig"; }
const char* httpApiSetupPassword() { return "OrbitScan-5EC4E7AA"; }
void httpApiRegisterRoutes() {}
bool httpApiTakeSetupRequest() { return false; }
bool isBootPortalButtonHeld() { return false; }
void connectWifiOrPortal(bool) {
  for (int i = 0; i < 1500; i++) {
    lcdServiceWhileConnecting(httpApiWifiSsid().c_str());
    delay(2);
  }
  if (serialScreen.ready()) assert(serialScreen.page.starting && serialScreen.shows("Connecting to Wi-Fi"));
  rig.connected = true;
}
void updateWifiReconnect() {}
void httpApiRestart(bool) {}
bool httpApiPendingRebootDue() { return false; }

int HTTPClient::POST(uint8_t* body, size_t size) {
  rig.sent.assign(reinterpret_cast<const char*>(body), size);
  return 200;
}

void loadConfigFromNvs() {
  g_motorType = rig.motorType;
  g_interlock.elevMode = rig.motorizedArm ? 1 : 0;
  g_interlock.elevationGearRatio = rig.motorizedArm ? 20.0f : 1.0f;
  strlcpy(g_shared.studioCallbackUrl, "http://studio.local", sizeof(g_shared.studioCallbackUrl));
}

void saveConfigToNvs() {
  assert(!isMotionActive());  // Writing to the flash stops everything else for a moment
  rig.saves++;
}

void diagnosticsInitWatchdog(uint32_t) {}
void diagnosticsFeedWatchdog() {}
bool diagnosticsConfirmBootValid() { return true; }
const char* diagnosticsRunningPartitionLabel() { return ""; }
const char* diagnosticsResetReasonString() { return ""; }

// ===================== SCREENS =====================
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
static void checkLcd() {
  for (const char* secret : SECRETS) assert(secretsAllowed || !onLcd(secret));
}

// ===================== USING IT =====================
void run(double ms) {
  for (const double until = fakeMs + ms; fakeMs < until; fakeMs += 0.05) {  // What a round takes
    const int writes = Wire.writes;
    loop();
    if (Wire.writes != writes) checkLcd();
  }
  checkLcd();
}

void untilItStands() {
  const double start = fakeMs;
  do {
    while (isMotionActive()) run(10.0);
    run(50.0);  // The displays follow, and clicks that have waited move it again
    assert(fakeMs - start < 120000.0);
  } while (isMotionActive());
}

void powerUp(bool with1602) {
  Wire.plugged = with1602;
  serialScreen.plugged = true;
  setup();
  g_currSteps = g_targetSteps = lround(rig.tableDeg / 360.0 * stepsPerRev());  // It has turned before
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
  run(80.0);  // Until the contact counts as open
}

void studioSays(const char* line1, const char* line2, float seconds) {
  char clean[2][17];
  lcdSetOverride(line1, line2, true, seconds, clean[0], clean[1]);
}

void studioStops() {  // Like handleStop() in http_api.cpp
  emergencyStopImmediate();
  lcdTriggerBanner("STOPPED!", "E-Stop Activated", 4000UL, true);
}
