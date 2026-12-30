# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rig's displays: finding the Ender 3 V2 color screen, talking to it, and keeping private details off both.

The display code of the firmware runs here against a pretend serial port, a pretend 1602 LCD and a pretend clock.
What the page looks like is tested in `firmware/esp32_orbitscan_rig/test/test_dwin_page`.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "firmware" / "esp32_orbitscan_rig" / "src"

ARDUINO_STUB = r"""
#pragma once
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string>
#include <vector>
#define HIGH 1
#define LOW 0
#define INPUT 0x01
#define OUTPUT 0x03
#define INPUT_PULLDOWN 0x09
#define SERIAL_8N1 0x800001c
class String {
 public:
  String(const char* text = "") : m_text(text) {}
  const char* c_str() const { return m_text.c_str(); }
  size_t length() const { return m_text.length(); }
 private:
  std::string m_text;
};
extern double fakeMs;
extern bool fakeWire;
extern int fakePinMode[40];
inline unsigned long millis() { return static_cast<unsigned long>(fakeMs); }
inline int digitalRead(int pin) { return pin == 32 && fakeWire ? HIGH : LOW; }
inline void pinMode(int pin, int mode) { fakePinMode[pin] = mode; }
struct HardwareSerial {
  bool open = false, overrun = false;
  double fifo = 0.0;
  std::vector<uint8_t> sent, inbox;
  struct Command { double ms; uint8_t code; };
  std::vector<Command> commands;
  std::string log;
  void begin(unsigned long baud, uint32_t, int rx, int tx) { open = (baud == 115200UL && rx == 32 && tx == 33); }
  void end() { open = false; fifo = 0.0; }
  int available() { return static_cast<int>(inbox.size()); }
  int read() { int v = inbox.front(); inbox.erase(inbox.begin()); return v; }
  bool answers = false;  // Whether a screen on the other end answers greetings
  int availableForWrite() { return static_cast<int>(128.0 - fifo); }
  size_t write(const uint8_t* data, size_t len) {
    if (!open || len > static_cast<size_t>(availableForWrite())) overrun = true;  // Would make the main loop wait
    fifo += static_cast<double>(len);
    commands.push_back({fakeMs, data[1]});
    sent.insert(sent.end(), data, data + len);
    if (answers && len == 6 && data[1] == 0x00) {
      const uint8_t answer[] = {0xAA, 0x00, 'O', 'K', 0xCC, 0x33, 0xC3, 0x3C};
      inbox.insert(inbox.end(), answer, answer + sizeof(answer));
    }
    return len;
  }
  void println(const char* text) { log += text; }
  void printf(const char* format, ...) {
    char text[200];
    va_list args;
    va_start(args, format);
    vsnprintf(text, sizeof(text), format, args);
    va_end(args);
    log += text;
  }
};
extern HardwareSerial Serial, Serial2;
inline void passTime(double ms) {
  fakeMs += ms;
  Serial2.fifo -= ms * 11.52;  // 115200 baud, 10 bits per byte
  if (Serial2.fifo < 0.0) Serial2.fifo = 0.0;
}
inline void delay(unsigned long ms) { passTime(static_cast<double>(ms)); }
inline void delayMicroseconds(unsigned int us) { passTime(us / 1000.0); }
template <typename T> T constrain(T v, T low, T high) { return v < low ? low : (v > high ? high : v); }
"""

GPIO_STUB = r"""
#pragma once
typedef int gpio_num_t;
#define GPIO_PULLDOWN_ONLY 1
extern bool fakePulledDown;
inline int gpio_set_pull_mode(gpio_num_t pin, int mode) { fakePulledDown = (pin == 32 && mode == GPIO_PULLDOWN_ONLY); return 0; }
"""

LINK_HARNESS = r"""
#undef NDEBUG
#include <assert.h>
#include <string.h>

#include <Arduino.h>
#include "dwin_link.h"

double fakeMs = 1000.0;
bool fakeWire = false;
bool fakePulledDown = false;
int fakePinMode[40] = {};
HardwareSerial Serial, Serial2;

static orbitscan::ScreenPage page;
static constexpr uint8_t GREET = 0x00, CLEAR = 0x01, LIGHT = 0x30, UPDATE = 0x3D;

static void run(double ms, bool starting = false) {
  for (double t = 0.0; t < ms; t += 0.5) {
    dwinLinkService(page, starting);
    passTime(0.5);
  }
}

static int count(int code, double sinceMs = 0.0) {  // -1 counts everything except greetings
  int n = 0;
  for (const auto& c : Serial2.commands) {
    if (c.ms >= sinceMs && (code < 0 ? c.code != GREET : c.code == code)) n++;
  }
  return n;
}

static bool logged(const char* text) { return Serial.log.find(text) != std::string::npos; }

static void plugIn(bool answers) {  // A screen with power, and a page that does not change by itself
  orbitscan::screenSetStatus(page, "Scan Complete!", "96 photos saved");
  dwinLinkStart();
  fakeWire = true;
  Serial2.answers = answers;
}

static void showPage(bool answers) {
  plugIn(answers);
  run(15000.0);
  assert(dwinLinkIsReady() && dwinLinkHasAnswered() == answers);
  Serial.log.clear();
}

static void noScreen() {
  // Compact 28BYJ-48 build: the link is never started, so the pins stay with the motor
  run(2000.0);
  assert(!Serial2.open && Serial2.sent.empty() && fakePinMode[32] == 0 && fakePinMode[33] == 0);

  // NEMA 17 build without a screen: listens, sends nothing and leaves GPIO 33 alone
  dwinLinkStart();
  assert(fakePinMode[32] == INPUT_PULLDOWN && fakePinMode[33] == 0);
  run(60000.0);
  for (int i = 0; i < 20; i++) {  // A few spikes on the wire are not a screen
    fakeWire = true;
    run(40.0);
    fakeWire = false;
    run(100.0);
  }
  assert(!Serial2.open && Serial2.sent.empty() && fakePinMode[33] == 0 && !dwinLinkIsReady());
}

static void startsWithTheShow() {
  plugIn(true);
  const double pluggedIn = fakeMs;
  run(50.0);
  assert(!Serial2.open);
  run(150.0);
  assert(Serial2.open && fakePulledDown && dwinLinkHasAnswered() && logged("it answered"));
  run(1500.0, true);
  run(8500.0);

  // The busy animation must not keep the greetings waiting, or the rig thinks that the screen is gone
  double last = pluggedIn;
  for (const auto& c : Serial2.commands) {
    if (c.code != GREET) continue;
    assert(c.ms - last < 1100.0);
    last = c.ms;
  }
  assert(!logged("stopped answering"));
  assert(count(CLEAR) == 2);  // One for the animation and one for the page, which is not drawn twice

  // Nothing changes, so nothing is sent except one greeting per second
  const double quiet = fakeMs;
  run(60000.0);
  assert(count(-1, quiet) == 0 && count(GREET, quiet) >= 58 && count(GREET, quiet) <= 61);

  // Only once after power-up: when the motor type is changed and changed back, the page comes at once
  dwinLinkStop();
  assert(!Serial2.open && fakePinMode[33] == INPUT);
  const double stopped = fakeMs;
  run(5000.0);
  assert(count(GREET, stopped) + count(-1, stopped) == 0 && !dwinLinkIsReady());
  dwinLinkStart();
  run(1000.0);
  assert(count(CLEAR, stopped) == 1 && count(UPDATE, stopped) == 1);
}

static void theShowMakesWay() {  // For a message that comes just before the main loop is blocked
  plugIn(true);
  run(1000.0, true);
  assert(count(UPDATE) > 5);
  orbitscan::screenSetStatus(page, "Signed OTA...", "0.3.1");
  const double before = fakeMs;
  dwinLinkFlush(page, 40UL);
  assert(fakeMs - before <= 41.0 && Serial2.commands.back().code == UPDATE && count(CLEAR, before) == 1);
  run(1000.0);
  assert(count(CLEAR, before) == 1);  // The rest of the page follows, and the show does not come back
  assert(count(UPDATE, before) <= 14);
}

static void beforeAMotion() {
  showPage(true);
  orbitscan::screenSetStatus(page, "Ring 1/4  12/96", "TT:45d  Arm:30d");
  const double before = fakeMs;
  dwinLinkFlush(page, 40UL);
  assert(fakeMs - before <= 41.0 && Serial2.commands.back().code == UPDATE);

  // While the motor moves the link is not serviced. That is not a loose wire, and nothing has to be drawn again.
  run(500.0);
  const double moving = fakeMs;
  passTime(25000.0);
  run(5000.0);
  assert(Serial.log.empty() && count(CLEAR, moving) == 0);

  // The backlight command is sent only when the light changes
  dwinLinkSetBacklight(false);
  run(500.0);
  dwinLinkSetBacklight(true);
  run(500.0);
  assert(count(LIGHT) == 2);
}

static void looseWire() {
  showPage(true);

  // One answer got lost, so commands may have been lost as well: draw everything again, once
  double from = fakeMs;
  Serial2.answers = false;
  run(1000.0);
  Serial2.answers = true;
  run(5000.0);
  assert(count(CLEAR, from) == 1 && Serial.log.empty());

  // Longer than that: say which wire to look at
  Serial2.answers = false;
  run(5000.0);
  assert(logged("stopped answering. Check the wire on GPIO 33") && !dwinLinkHasAnswered() && dwinLinkIsReady());
  Serial.log.clear();
  from = fakeMs;
  Serial2.answers = true;
  run(5000.0);
  assert(logged("The color screen answers") && count(CLEAR, from) == 1 && dwinLinkHasAnswered());
  Serial2.answers = false;
  fakeWire = false;
  run(5000.0);
  assert(logged("stopped answering. Check the wire on GPIO 32") && !dwinLinkIsReady());
}

static void aCopyThatNeverAnswers() {
  plugIn(false);
  run(2500.0);
  assert(Serial2.open && !dwinLinkIsReady() && count(-1) == 0 && count(GREET) >= 20);
  run(12500.0);
  assert(logged("no answer, drawing anyway") && dwinLinkIsReady() && !dwinLinkHasAnswered());
  const double from = fakeMs;
  run(60000.0);
  assert(count(CLEAR, from) == 2);  // Nobody tells us what got lost, so draw everything again now and then
  assert(!logged("stopped answering"));
}

static void aScreenThatMustBeThere() {  // Built with ORBITSCAN_COLOR_SCREEN=1, and the wire from DOUT is broken
  orbitscan::screenSetStatus(page, "Ready", "Press to scan");
  dwinLinkStart();
  run(1400.0);
  assert(!Serial2.open);
  run(1000.0);
  assert(Serial2.open && dwinLinkIsReady() && !dwinLinkHasAnswered() && count(CLEAR) == 1);
}

static void noScreenWanted() {  // Built with ORBITSCAN_COLOR_SCREEN=2
  plugIn(true);
  run(10000.0);
  assert(!Serial2.open && Serial2.sent.empty() && fakePinMode[32] == 0 && !dwinLinkIsReady());
}

int main(int argc, char** argv) {
  const struct { const char* name; void (*play)(); } SCENARIOS[] = {
      {"no screen", noScreen},
      {"starts with the show", startsWithTheShow},
      {"the show makes way", theShowMakesWay},
      {"before a motion", beforeAMotion},
      {"loose wire", looseWire},
      {"a copy that never answers", aCopyThatNeverAnswers},
      {"a screen that must be there", aScreenThatMustBeThere},
      {"no screen wanted", noScreenWanted},
  };
  for (const auto& s : SCENARIOS) {
    if (argc != 2 || strcmp(argv[1], s.name) != 0) continue;
    s.play();
    assert(!Serial2.overrun);  // Would have made the main loop wait
    puts("ok");
    return 0;
  }
  return 1;
}
"""


WIRE_STUB = r"""
#pragma once
#include <Arduino.h>
#include <string.h>
// A 1602 LCD behind a PCF8574A: P0 = RS, P2 = enable, P4..P7 = data, two halves per byte
struct TwoWire {
  char text[2][17] = {"                ", "                "};
  int row = 0, column = 0, half = -1;
  bool wide = true, enabled = false;
  uint8_t address = 0;
  void begin(int, int) {}
  void setClock(uint32_t) {}
  void setTimeOut(uint16_t) {}
  void beginTransmission(uint8_t to) { address = to; }
  uint8_t endTransmission() { return address == 0x3F ? 0 : 2; }
  void write(uint8_t v) {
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

PRIVACY_HARNESS = r"""
#undef NDEBUG
#include <assert.h>
#include <string.h>

#include <Arduino.h>
#include <Wire.h>
#include "dwin_link.h"
#include "http_api.h"
#include "lcd_ui.h"
#include "motion_controller.h"

double fakeMs = 1000.0;
bool fakeWire = false;
bool fakePulledDown = false;
int fakePinMode[40] = {};
HardwareSerial Serial, Serial2;
TwoWire Wire;

// The rest of the firmware, as far as the displays need it
static const char* const SECRETS[] = {"HomeNet", "172.16.9", "Casey", "5EC4E7"};
enum Secret { NETWORK, ADDRESS, RIG_NAME, PASSWORD };
static bool apMode = false, connected = false, moving = false;
orbitscan::RigInterlockState g_interlock = {};
float g_armDeg = 30.0f;
bool isMotionActive() { return moving; }
float currentTurntableDeg() { return 45.0f; }
bool httpApiIsApMode() { return apMode; }
int httpApiWifiRssi() { return connected ? -50 : 0; }
String httpApiWifiSsid() { return "HomeNet 5G"; }
String httpApiCurrentIpString() { return apMode ? "192.168.4.1" : "172.16.9.77"; }
String httpApiRigName() { return "Casey's rig"; }
const char* httpApiSetupPassword() { return "OrbitScan-5EC4E7AA"; }

// The texts that can be seen on the color screen right now
struct Seen { std::string text; int x0, y0, x1, y1; };
static std::vector<Seen> seen;
static size_t looked = 0;
static void look() {
  const std::vector<uint8_t>& s = Serial2.sent;
  static const uint8_t TAIL[] = {0xCC, 0x33, 0xC3, 0x3C};
  while (looked < s.size()) {
    size_t end = looked;
    while (memcmp(&s[end], TAIL, 4) != 0) { end++; assert(end + 4 <= s.size()); }
    const uint8_t* f = &s[looked];
    auto word = [&](int i) { return f[i] * 256 + f[i + 1]; };
    if (f[1] == 0x01) seen.clear();
    if (f[1] == 0x05) {
      for (size_t i = seen.size(); i-- > 0;) {
        const Seen& t = seen[i];
        if (word(5) <= t.x0 && word(7) <= t.y0 && word(9) >= t.x1 && word(11) >= t.y1) seen.erase(seen.begin() + i);
      }
    }
    if (f[1] == 0x11) {
      const std::string text(f + 11, f + (end - looked));
      const int w = orbitscan::screenFontWidth(static_cast<orbitscan::ScreenFont>(f[2] & 0x0F));
      seen.push_back({text, word(7), word(9), word(7) + w * static_cast<int>(text.size()) - 1, word(9) + 2 * w - 1});
    }
    looked = end + 4;
  }
}
static bool onScreen(const char* text) {
  look();
  for (const Seen& t : seen) if (t.text.find(text) != std::string::npos) return true;
  return false;
}
static bool onLcd(const char* text) { return strstr(Wire.text[0], text) != nullptr || strstr(Wire.text[1], text) != nullptr; }
static bool anySecret() {
  for (const char* secret : SECRETS) if (onScreen(secret) || onLcd(secret)) return true;
  return false;
}
static bool everSent(const char* text) {
  const std::string all(Serial2.sent.begin(), Serial2.sent.end());
  return all.find(text) != std::string::npos;
}

static bool secretsAllowed = false;
static void run(double ms) {  // The main loop
  for (double t = 0.0; t < ms; t += 0.5) {
    if (!moving) lcdService(apMode, connected, httpApiCurrentIpString().c_str(), httpApiWifiSsid().c_str());
    passTime(0.5);
    if (!secretsAllowed) assert(!anySecret());
  }
}

int main() {
  assert(lcdPrivacy());  // On unless someone turned it off
  lcdInit("OrbitScan Rig");
  dwinLinkStart();
  Serial2.answers = true;

  // Power-up, connecting, and a long time idle: nothing private, not even for a moment
  for (int i = 0; i < 1500; i++) {
    fakeWire = i > 300;
    lcdServiceWhileConnecting(httpApiWifiSsid().c_str());
    passTime(2.0);
    assert(!anySecret());
  }
  connected = true;
  run(30000.0);
  assert(lcdIsDetected() && dwinLinkHasAnswered());
  assert(onScreen("OrbitScan Rig") && onScreen("Wi-Fi connected") && onScreen("Press twice to show"));
  assert(onLcd("Tap 2x: Show IP") && onLcd("Tap Btn: Start"));
  for (const char* secret : SECRETS) assert(!everSent(secret));

  // Two presses show the details for 20 seconds
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  assert(onScreen("HomeNet 5G") && onScreen("172.16.9.77") && onScreen("Casey's rig") && !onScreen("Press twice"));
  assert(onLcd("172.16.9.77") && !everSent(SECRETS[PASSWORD]));
  run(18500.0);
  assert(onScreen("172.16.9.77") && onLcd("172.16.9.77"));
  run(1500.0);
  secretsAllowed = false;
  run(5000.0);

  // Two more presses hide them early
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  assert(onScreen("172.16.9.77"));
  lcdToggleDetails();
  run(500.0);
  secretsAllowed = false;
  run(5000.0);

  // Nothing is drawn while a motor moves, so the details have to be gone before it starts
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  const double before = fakeMs;
  lcdPrepareForMotion();
  assert(!anySecret() && fakeMs - before < 100.0);
  moving = true;
  lcdToggleDetails();  // Has no effect now
  run(30000.0);
  moving = false;
  secretsAllowed = false;
  run(5000.0);

  // The same when the firmware shows a message and then blocks the main loop, as for an update
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  lcdShowImmediate("Signed OTA...", "0.3.1");
  assert(!anySecret() && onScreen("OTA") && onLcd("Signed OTA..."));
  secretsAllowed = false;

  // A text from Studio stays, and makes room on the small display only while the details are shown
  char clean[2][17];
  lcdSetOverride("Scan Complete!", "96 photos saved", true, 0.0f, clean[0], clean[1]);
  run(5000.0);
  assert(onLcd("Scan Complete!"));
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  assert(onLcd("172.16.9.77") && onScreen("96 photos saved"));
  run(20000.0);
  secretsAllowed = false;
  run(1000.0);
  assert(onLcd("Scan Complete!"));
  lcdTriggerBanner("", "", 1UL, true);

  // Without Wi-Fi the name of the network stays hidden too
  connected = false;
  run(5000.0);
  assert(onScreen("No Wi-Fi") && onLcd("Check Router"));

  // Wi-Fi setup: every rig has the same network name and address there, but the password is private
  apMode = true;
  run(5000.0);
  assert(onScreen("OrbitScan-Rig-Setup") && onScreen("192.168.4.1") && onScreen("Press twice to show"));
  assert(!everSent(SECRETS[PASSWORD]));
  lcdToggleDetails();
  secretsAllowed = true;
  run(1000.0);
  assert(onScreen("OrbitScan-5EC4E7AA"));
  run(55000.0);
  assert(onScreen("OrbitScan-5EC4E7AA"));  // A minute, because someone is typing it into a phone
  run(5000.0);
  secretsAllowed = false;
  run(5000.0);

  // Turned off, everything is always visible, and two presses change nothing
  lcdSetPrivacy(false);
  secretsAllowed = true;
  run(1000.0);
  assert(onScreen("OrbitScan-5EC4E7AA"));
  apMode = false;
  connected = true;
  lcdToggleDetails();
  run(60000.0);
  assert(onScreen("HomeNet 5G") && onScreen("172.16.9.77") && onScreen("Casey's rig") && onLcd("172.16.9.77"));

  // Turned on again, they disappear at once
  lcdSetPrivacy(true);
  run(500.0);
  secretsAllowed = false;
  run(5000.0);

  assert(!Serial2.overrun);
  puts("ok");
  return 0;
}
"""


def _build(folder: Path, harness: str, sources: list[str], headers: dict[str, str], flags: tuple[str, ...] = ()) -> Path:
    compiler = shutil.which("clang++") or shutil.which("g++")
    if compiler is None:
        pytest.skip("C++ host compiler unavailable")
    for name, text in {"Arduino.h": ARDUINO_STUB, "driver/gpio.h": GPIO_STUB, "main.cpp": harness, **headers}.items():
        path = folder / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
    binary = folder / "display_test"
    built = subprocess.run(
        [
            compiler,
            "-std=gnu++17",
            "-DORBITSCAN_NATIVE_TEST=1",
            '-DORBITSCAN_FW_VERSION="0.3.0"',
            "-DORBITSCAN_FW_VERSION_CODE=300U",
            *flags,
            f"-I{folder}",
            f"-I{SRC_DIR}",
            str(folder / "main.cpp"),
            *(str(SRC_DIR / name) for name in sources),
            "-o",
            str(binary),
        ],
        capture_output=True,
        text=True,
    )
    assert built.returncode == 0, built.stderr
    return binary


def _play(binary: Path, *scenario: str) -> None:
    result = subprocess.run([str(binary), *scenario], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr


SCREEN_SOURCES = ["dwin_link.cpp", "dwin_page.cpp", "dwin_commands.cpp", "dwin_splash.cpp"]


def _config_pins() -> dict[str, int]:
    source = (SRC_DIR / "config.h").read_text(encoding="utf-8")
    return {name: int(pin) for name, pin in re.findall(r"constexpr int (PIN_\w+)\s*=\s*(\d+);", source)}


@pytest.fixture(scope="module")
def link(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build(tmp_path_factory.mktemp("link"), LINK_HARNESS, SCREEN_SOURCES, {})


@pytest.mark.parametrize(
    "scenario",
    [
        "no screen",
        "starts with the show",
        "the show makes way",
        "before a motion",
        "loose wire",
        "a copy that never answers",
    ],
)
def test_link_to_the_screen(link: Path, scenario: str) -> None:
    _play(link, scenario)


@pytest.mark.parametrize(("setting", "scenario"), [(1, "a screen that must be there"), (2, "no screen wanted")])
def test_build_setting_overrules_the_search(tmp_path: Path, setting: int, scenario: str) -> None:
    flags = (f"-DORBITSCAN_COLOR_SCREEN={setting}",)
    _play(_build(tmp_path, LINK_HARNESS, SCREEN_SOURCES, {}, flags), scenario)


def test_private_details_stay_off_both_displays_until_someone_asks(tmp_path: Path) -> None:
    empty = "#pragma once\n"
    headers = {
        "Wire.h": WIRE_STUB,
        "DNSServer.h": empty + "class DNSServer {};\n",
        "WebServer.h": empty + "class WebServer {};\n",
        "IPAddress.h": empty + "class IPAddress {};\n",
    }
    sources = [*SCREEN_SOURCES, "lcd_ui.cpp", "display_privacy.cpp", "safety_interlocks.cpp"]
    _play(_build(tmp_path, PRIVACY_HARNESS, sources, headers))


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

    # Only the ULN2003 shares them, so the link has to let go before the motor pins are set up
    motor_setup = (SRC_DIR / "motion_controller.cpp").read_text(encoding="utf-8")
    motor_setup = motor_setup.split("void configureMotorPins()", 1)[1].split("\n}\n", 1)[0]
    byj48, nema17 = motor_setup.split("if (g_motorType == 0) {", 1)[1].split("} else {", 1)
    assert motor_setup.index("dwinLinkStop();") < motor_setup.index("if (g_motorType == 0) {")
    assert "dwinLinkStart();" not in byj48
    assert "dwinLinkStart();" in nema17


def test_nothing_is_drawn_while_a_motor_moves() -> None:
    lcd_ui = (SRC_DIR / "lcd_ui.cpp").read_text(encoding="utf-8")
    for function, draws in (
        ("void lcdShowImmediate(", "fillPageAndFlush("),
        ("void lcdPrepareForMotion(", "fillPageAndFlush("),
        ("void lcdService(", "serviceColorScreen("),
    ):
        body = lcd_ui.split(function, 1)[1].split("\n}\n", 1)[0]
        assert body.index("if (isMotionActive()") < body.index(draws)

    # Every other way to draw goes through those three, apart from the Wi-Fi wait during start-up
    assert lcd_ui.count("dwinLinkFlush(") == 1 and lcd_ui.count("fillPageAndFlush();") == 2
    assert lcd_ui.count("dwinLinkService(") == 2 and lcd_ui.count("serviceColorScreen(") == 2
    for path in sorted(SRC_DIR.glob("*.cpp")):
        if path.name in {"lcd_ui.cpp", "dwin_link.cpp"}:
            continue
        source = path.read_text(encoding="utf-8")
        assert "dwinLinkService(" not in source and "dwinLinkFlush(" not in source, path.name


def test_setup_password_never_leaves_the_rig_over_the_network() -> None:
    http_api = (SRC_DIR / "http_api.cpp").read_text(encoding="utf-8")
    uses = [line.strip() for line in http_api.splitlines() if "g_apPassword" in line]
    allowed = ("static char", "strlcpy(", "WiFi.softAP(", "SETUP_AP_SSID, g_apPassword", "const char* httpApiSetupPassword()")
    assert uses and all(line.startswith(allowed) for line in uses), uses
    assert "httpApiSetupPassword" not in http_api.replace("const char* httpApiSetupPassword()", "")
