# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rig's displays: which screen is used, what it is told to show, and keeping private details off it.

The display code of the firmware runs here with a pretend screen, a pretend 1602 LCD and a pretend clock. How a real
screen draws the page is tested in the OrbitScan Screens library: https://github.com/hone1er/orbitscan-screens
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware" / "esp32_orbitscan_rig"
SRC_DIR = FIRMWARE / "src"

ARDUINO_STUB = r"""
#pragma once
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string>
class String {
 public:
  String(const char* text = "") : m_text(text) {}
  const char* c_str() const { return m_text.c_str(); }
  size_t length() const { return m_text.length(); }
 private:
  std::string m_text;
};
extern double fakeMs;
inline unsigned long millis() { return static_cast<unsigned long>(fakeMs); }
inline void delay(unsigned long ms) { fakeMs += static_cast<double>(ms); }
inline void delayMicroseconds(unsigned int us) { fakeMs += us / 1000.0; }
template <typename T> T constrain(T v, T low, T high) { return v < low ? low : (v > high ? high : v); }
struct HardwareSerial {
  void printf(const char*, ...) {}
};
extern HardwareSerial Serial;
"""

WIRE_STUB = r"""
#pragma once
#include <Arduino.h>
#include <string.h>
// A 1602 LCD behind a PCF8574A: P0 = RS, P2 = enable, P4..P7 = data, two halves per byte
struct TwoWire {
  char text[2][17] = {"                ", "                "};
  int row = 0, column = 0, half = -1, writes = 0, begun = 0;
  bool wide = true, enabled = false;
  uint8_t address = 0;
  void begin(int, int) { begun++; wide = true; half = -1; }
  void setClock(uint32_t) {}
  void setTimeOut(uint16_t) {}
  void beginTransmission(uint8_t to) { address = to; }
  uint8_t endTransmission() { return address == 0x3F ? 0 : 2; }
  void write(uint8_t v) {
    writes++;
    const bool enable = (v & 0x04) != 0;
    if (enabled && !enable) latch(v >> 4, v & 0x01);
    enabled = enable;
  }
  void latch(int bits, int isText) {
    if (wide) { wide = bits != 2; return; }  // Until the command that switches to halves
    if (half < 0) { half = bits; return; }
    const int value = half * 16 + bits;
    half = -1;
    if (isText) { if (column < 16) text[row][column++] = static_cast<char>(value); return; }
    if (value == 0x01) { memset(text[0], ' ', 16); memset(text[1], ' ', 16); }
    if (value & 0x80) { row = (value & 0x40) ? 1 : 0; column = value & 0x3F; }
  }
};
extern TwoWire Wire;
"""

HARNESS = r"""
#undef NDEBUG
#include <assert.h>
#include <string.h>

#include <Arduino.h>
#include <Wire.h>
#include "http_api.h"
#include "lcd_ui.h"
#include "motion_controller.h"

double fakeMs = 1000.0;
HardwareSerial Serial;
TwoWire Wire;

// The rest of the firmware, as far as the displays need it
static const char* const SECRETS[] = {"HomeNet", "172.16.9", "Casey", "5EC4E7"};
enum Secret { NETWORK, ADDRESS, RIG_NAME, PASSWORD };
static bool apMode = false, connected = false, moving = false, secretsAllowed = false;
orbitscan::RigInterlockState g_interlock = {};
float g_armDeg = 30.0f;
bool isMotionActive() { return moving; }
float currentTurntableDeg() { return 405.0f; }
bool httpApiIsApMode() { return apMode; }
int httpApiWifiRssi() { return connected ? -50 : 0; }
String httpApiWifiSsid() { return "HomeNet 5G"; }
String httpApiCurrentIpString() { return apMode ? "192.168.4.1" : "172.16.9.77"; }
String httpApiRigName() { return "Casey's rig"; }
const char* httpApiSetupPassword() { return "OrbitScan-5EC4E7AA"; }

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
  bool shows(const char* text) const {
    if (!ready()) return false;
    for (const char* t : {page.name, page.line1, page.line2, page.network, page.address, page.hint1, page.hint2, page.note}) {
      if (strstr(t, text) != nullptr) return true;
    }
    return false;
  }
  void take(const orbitscan::ScreenPage& p) {
    assert(running && !moving);  // Drawing while a motor moves would disturb its steps
    calls++;
    if (!plugged) return;
    page = p;
    for (const char* t : {p.name, p.line1, p.line2, p.network, p.address, p.hint1, p.hint2, p.note}) {
      if (everything.find(t) == std::string::npos) everything += std::string(t) + "\n";
    }
    for (const char* secret : SECRETS) assert(secretsAllowed || !shows(secret));
  }
  void service(const orbitscan::ScreenPage& p) override { take(p); }
  void flush(const orbitscan::ScreenPage& p, uint32_t maxMs) override { assert(maxMs <= 50); flushes++; take(p); }
};
static FakeScreen serialScreen, spiScreen;
static orbitscan::ScreenDriver& serialDriver() { return serialScreen; }
static orbitscan::ScreenDriver& spiDriver() { return spiScreen; }

namespace orbitscan {
const ScreenEntry SCREENS[] = {
    {"serial-one", "Found by itself", true, false, serialDriver},
    {"spi-one", "Needs the I2C pins", false, true, spiDriver},
};
const int SCREEN_COUNT = 2;
}  // namespace orbitscan

static bool onLcd(const char* text) { return strstr(Wire.text[0], text) != nullptr || strstr(Wire.text[1], text) != nullptr; }
static bool everShown(const char* text) { return serialScreen.everything.find(text) != std::string::npos; }

static void run(double ms) {  // The main loop
  for (double t = 0.0; t < ms; t += 5.0) {
    const int writes = Wire.writes;
    lcdService(apMode, connected, httpApiCurrentIpString().c_str(), httpApiWifiSsid().c_str());
    assert(!moving || Wire.writes == writes);
    fakeMs += 5.0;
    for (const char* secret : SECRETS) assert(secretsAllowed || !onLcd(secret));
  }
}

static void powerUp() {
  serialScreen.plugged = true;
  lcdStartScreen(true);
  lcdInit("OrbitScan Rig");
  connected = true;
  run(4000.0);  // The Wi-Fi bars follow every three seconds
}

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
  connected = true;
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
  moving = true;
  lcdToggleDetails();  // Has no effect now
  run(30000.0);
  moving = false;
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
  connected = false;
  run(5000.0);
  assert(serialScreen.shows("No Wi-Fi") && onLcd("Check Router"));

  // Wi-Fi setup: every rig has the same network name and address there, but the password is private
  apMode = true;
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
  apMode = false;
  connected = true;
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
  assert(strcmp(p.arm, "30.0") == 0 && strcmp(p.table, "45.0") == 0 && p.signal == 4 && p.backlight);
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
  assert(p.urgent && !p.backlight && strcmp(p.hint1, "") == 0);

  // A short message goes in front of it, with the light on
  lcdTriggerBanner("*** STOPPED! ***", "E-Stop Activated", 3000UL, false);
  run(1000.0);
  assert(p.tone == orbitscan::SCREEN_TONE_STOP && p.backlight);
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
  moving = true;
  assert(lcdSetScreen("spi-one"));
  run(1000.0);
  assert(serialScreen.running && spiScreen.begins == 0);
  moving = false;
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
  };
  for (const auto& s : SCENARIOS) {
    if (argc != 2 || strcmp(argv[1], s.name) != 0) continue;
    s.play();
    puts("ok");
    return 0;
  }
  return 1;
}
"""


def _pinned_library() -> tuple[str, str]:
    settings = (FIRMWARE / "platformio.ini").read_text(encoding="utf-8")
    found = re.search(r"^\s*(https://github\.com/\S+/orbitscan-screens\.git)#(v[\d.]+)$", settings, re.MULTILINE)
    assert found, "platformio.ini must name one released version of the screens library"
    return found[1], found[2]


@pytest.fixture(scope="session")
def screens_library(pytestconfig: pytest.Config) -> Path:
    """The library in the version that the firmware uses, or a local copy named by ORBITSCAN_SCREENS_DIR."""
    if local := os.environ.get("ORBITSCAN_SCREENS_DIR"):
        return Path(local).expanduser()
    url, version = _pinned_library()
    folder = Path(pytestconfig.cache.mkdir("orbitscan-screens")) / version
    if not (folder / "library.json").is_file():
        shutil.rmtree(folder, ignore_errors=True)
        command = ["git", "clone", "--quiet", "--depth", "1", "--branch", version, url, str(folder)]
        try:
            got = subprocess.run(command, capture_output=True, text=True, timeout=60, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
            problem = got.stderr if got.returncode else ""
        except (OSError, subprocess.TimeoutExpired) as error:
            problem = str(error)
        if problem and not os.environ.get("CI"):
            pytest.skip(f"cannot download the screens library: {problem}")
        assert not problem, problem
    return folder


@pytest.fixture(scope="session")
def displays(screens_library: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    compiler = shutil.which("clang++") or shutil.which("g++")
    if compiler is None:
        pytest.skip("C++ host compiler unavailable")
    folder = tmp_path_factory.mktemp("displays")
    empty = "#pragma once\n"
    files = {
        "Arduino.h": ARDUINO_STUB,
        "Wire.h": WIRE_STUB,
        "DNSServer.h": empty + "class DNSServer {};\n",
        "WebServer.h": empty + "class WebServer {};\n",
        "IPAddress.h": empty + "class IPAddress {};\n",
        "main.cpp": HARNESS,
    }
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    library = screens_library / "src"
    sources = [folder / "main.cpp", library / "screens.cpp", library / "screen_page.cpp"]
    sources += [SRC_DIR / name for name in ("lcd_ui.cpp", "display_privacy.cpp", "safety_interlocks.cpp")]
    flags = ["-std=gnu++17", "-DORBITSCAN_NATIVE_TEST=1", '-DORBITSCAN_FW_VERSION="0.3.0"', "-DORBITSCAN_FW_VERSION_CODE=300U"]
    includes = [f"-I{path}" for path in (folder, SRC_DIR, library)]
    binary = folder / "displays"
    built = subprocess.run([compiler, *flags, *includes, *map(str, sources), "-o", str(binary)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    return binary


@pytest.mark.parametrize("scenario", ["privacy", "page", "choice", "small motor"])
def test_displays(displays: Path, scenario: str) -> None:
    result = subprocess.run([str(displays), scenario], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr


def _config_pins() -> dict[str, int]:
    source = (SRC_DIR / "config.h").read_text(encoding="utf-8")
    return {name: int(pin) for name, pin in re.findall(r"constexpr int (PIN_\w+)\s*=\s*(\d+);", source)}


def test_screen_pins_are_free_on_a_nema_17_build() -> None:
    pins = _config_pins()
    uln2003 = {"PIN_IN1", "PIN_IN2", "PIN_IN3", "PIN_IN4"}
    screen = {"PIN_SCREEN_TX", "PIN_SCREEN_RX"}
    assert screen <= pins.keys() and uln2003 <= pins.keys()
    for name in screen:
        assert pins[name] < 34, "GPIO 34-39 can only be inputs and have no pull-down"
        assert pins[name] not in {0, 2, 5, 12, 15}, "These pins decide how the ESP32 starts"
        clashes = {other for other, pin in pins.items() if pin == pins[name] and other != name}
        assert clashes <= uln2003, f"{name} is also {clashes}"

    # Only the ULN2003 shares them, so the screen has to let go before the motor pins are set up
    motor_setup = (SRC_DIR / "motion_controller.cpp").read_text(encoding="utf-8")
    motor_setup = motor_setup.split("void configureMotorPins()", 1)[1].split("\n}\n", 1)[0]
    pins_set = motor_setup.index("if (g_motorType == 0) {")
    assert motor_setup.index("lcdStopScreen();") < pins_set < motor_setup.index("lcdStartScreen(g_motorType == 1);")


def test_only_the_display_code_draws() -> None:
    for path in sorted(SRC_DIR.glob("*.cpp")):
        source = path.read_text(encoding="utf-8")
        drawing = re.findall(r"\.driver\(\)|g_screens|orbitscan::Screens\b", source)
        assert path.name == "lcd_ui.cpp" or not drawing, path.name


def test_the_chosen_screen_is_saved_and_can_be_changed() -> None:
    http_api = (SRC_DIR / "http_api.cpp").read_text(encoding="utf-8")
    assert 'lcdSetScreen(prefs.getString("screen", "auto").c_str());' in http_api
    assert 'prefs.putString("screen", lcdScreen());' in http_api
    config = http_api.split("static void handleConfig()", 1)[1].split("\n}\n", 1)[0]
    first_change = config.index("lockState();")
    assert config.index('doc["screen"].is<const char*>()') < first_change, "refuse a wrong screen before changing anything"
    setup_page = http_api.split("static void handleSetupPage()", 1)[1].split("\n}\n", 1)[0]
    assert "<select name='screen'>" in setup_page and "orbitscan::SCREENS[i].title" in setup_page


def test_setup_password_never_leaves_the_rig_over_the_network() -> None:
    http_api = (SRC_DIR / "http_api.cpp").read_text(encoding="utf-8")
    uses = [line.strip() for line in http_api.splitlines() if "g_apPassword" in line]
    allowed = ("static char", "strlcpy(", "WiFi.softAP(", "SETUP_AP_SSID, g_apPassword", "const char* httpApiSetupPassword()")
    assert uses and all(line.startswith(allowed) for line in uses), uses
    assert "httpApiSetupPassword" not in http_api.replace("const char* httpApiSetupPassword()", "")
