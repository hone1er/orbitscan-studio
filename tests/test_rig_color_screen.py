# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rig's optional Ender 3 V2 color screen: finding it, talking to it, and staying out of the motors' way.

`dwin_link.cpp` runs here against a pretend serial port. What the page looks like is tested in
`firmware/esp32_orbitscan_rig/test/test_dwin_page`.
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
  std::string log;
  void begin(unsigned long baud, uint32_t, int rx, int tx) { open = (baud == 115200UL && rx == 32 && tx == 33); }
  void end() { open = false; fifo = 0.0; }
  int available() { return static_cast<int>(inbox.size()); }
  int read() { int v = inbox.front(); inbox.erase(inbox.begin()); return v; }
  int availableForWrite() { return static_cast<int>(128.0 - fifo); }
  size_t write(const uint8_t* data, size_t len) {
    if (!open || len > static_cast<size_t>(availableForWrite())) overrun = true;  // Would make the main loop wait
    fifo += static_cast<double>(len);
    sent.insert(sent.end(), data, data + len);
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
"""

GPIO_STUB = r"""
#pragma once
typedef int gpio_num_t;
#define GPIO_PULLDOWN_ONLY 1
extern bool fakePulledDown;
inline int gpio_set_pull_mode(gpio_num_t pin, int mode) { fakePulledDown = (pin == 32 && mode == GPIO_PULLDOWN_ONLY); return 0; }
"""

HARNESS = r"""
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

static void run(double ms) {
  for (double t = 0.0; t < ms; t += 0.5) {
    dwinLinkService(page);
    passTime(0.5);
  }
}

static int count(uint8_t command) {  // How many commands of this kind were sent
  int n = 0;
  for (size_t i = 0; i + 1 < Serial2.sent.size(); i++) {
    const bool start = i == 0 || (i >= 4 && Serial2.sent[i - 1] == 0x3C && Serial2.sent[i - 2] == 0xC3);
    if (start && Serial2.sent[i] == 0xAA && Serial2.sent[i + 1] == command) n++;
  }
  return n;
}

static void plugIn(bool answers) {
  Serial2.sent.clear();
  fakeWire = true;
  run(400.0);
  assert(!Serial2.open && Serial2.sent.empty());  // Must stay high for half a second first
  run(200.0);
  assert(Serial2.open && fakePulledDown && count(0x00) >= 1 && count(0x01) == 0);
  if (answers) {
    const uint8_t answer[] = {0xAA, 0x00, 'O', 'K', 0xCC, 0x33, 0xC3, 0x3C};
    Serial2.inbox.assign(answer, answer + sizeof(answer));
    run(5.0);
  } else {
    assert(!dwinLinkIsReady());
    run(3000.0);
  }
  assert(dwinLinkIsReady() && dwinLinkHasAnswered() == answers);
}

int main() {
  orbitscan::screenSetStatus(page, "Ready", "Press to scan");

  // Compact 28BYJ-48 build: the link is never started, so the pins stay with the motor
  run(2000.0);
  assert(!Serial2.open && Serial2.sent.empty() && fakePinMode[32] == 0 && fakePinMode[33] == 0);

  // NEMA 17 build without a screen: listens, sends nothing and leaves GPIO 33 alone
  dwinLinkStart();
  assert(fakePinMode[32] == INPUT_PULLDOWN && fakePinMode[33] == 0);
  run(60000.0);
  assert(!Serial2.open && Serial2.sent.empty() && !dwinLinkIsReady());

  // A short spike on the wire is not a screen
  fakeWire = true;
  run(300.0);
  fakeWire = false;
  run(300.0);
  fakeWire = true;
  run(300.0);
  fakeWire = false;
  run(1000.0);
  assert(!Serial2.open && Serial2.sent.empty());

  // A screen that answers: one page, one more after three seconds, then silence
  plugIn(true);
  assert(Serial.log.find("it answered") != std::string::npos);
  run(1000.0);
  assert(count(0x01) == 1 && count(0x3D) == 1);
  run(3000.0);
  assert(count(0x01) == 2 && count(0x3D) == 2);
  const size_t quiet = Serial2.sent.size();
  run(60000.0);
  assert(Serial2.sent.size() == quiet);

  // A new status before a motor starts goes out at once, within its time limit
  orbitscan::screenSetStatus(page, "Turntable Move", "TT +30.0 deg");
  const double before = fakeMs;
  dwinLinkFlush(page, 40UL);
  assert(count(0x3D) == 3 && fakeMs - before <= 41.0);

  // Backlight commands only when it changes
  dwinLinkSetBacklight(false);
  run(500.0);
  dwinLinkSetBacklight(true);
  run(500.0);
  assert(count(0x30) == 2);

  // A short low pulse is data; half a second low means the plug was pulled
  fakeWire = false;
  run(300.0);
  assert(dwinLinkIsReady());
  run(400.0);
  assert(!dwinLinkIsReady() && !Serial2.open && fakePinMode[33] == INPUT);

  // Plugged in again, this time a copy that does not answer: draws anyway
  Serial.log.clear();
  plugIn(false);
  assert(Serial.log.find("drawing anyway") != std::string::npos);
  run(4000.0);
  assert(count(0x01) == 2 && count(0x3D) == 2);

  // Changing the motor type gives the pins back
  dwinLinkStop();
  Serial2.sent.clear();
  run(5000.0);
  assert(!Serial2.open && Serial2.sent.empty() && fakePinMode[33] == INPUT);

  assert(!Serial2.overrun);
  puts("link ok");
  return 0;
}
"""


def _config_pins() -> dict[str, int]:
    source = (SRC_DIR / "config.h").read_text(encoding="utf-8")
    return {name: int(pin) for name, pin in re.findall(r"constexpr int (PIN_\w+)\s*=\s*(\d+);", source)}


def test_link_finds_the_screen_and_never_makes_the_main_loop_wait(tmp_path: Path) -> None:
    compiler = shutil.which("clang++") or shutil.which("g++")
    if compiler is None:
        pytest.skip("C++ host compiler unavailable")
    (tmp_path / "driver").mkdir()
    (tmp_path / "Arduino.h").write_text(ARDUINO_STUB, encoding="utf-8")
    (tmp_path / "driver" / "gpio.h").write_text(GPIO_STUB, encoding="utf-8")
    (tmp_path / "main.cpp").write_text(HARNESS, encoding="utf-8")
    binary = tmp_path / "link_test"
    built = subprocess.run(
        [
            compiler,
            "-std=gnu++17",
            "-DORBITSCAN_NATIVE_TEST=1",
            '-DORBITSCAN_FW_VERSION="0.3.0"',
            "-DORBITSCAN_FW_VERSION_CODE=300U",
            f"-I{tmp_path}",
            f"-I{SRC_DIR}",
            str(tmp_path / "main.cpp"),
            str(SRC_DIR / "dwin_link.cpp"),
            str(SRC_DIR / "dwin_page.cpp"),
            "-o",
            str(binary),
        ],
        capture_output=True,
        text=True,
    )
    assert built.returncode == 0, built.stderr
    result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "link ok"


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
    for function, draws in (("void lcdShowImmediate(", "dwinLinkFlush("), ("void lcdService(", "serviceColorScreen(")):
        body = lcd_ui.split(function, 1)[1].split("\n}\n", 1)[0]
        assert body.index("if (isMotionActive()) return;") < body.index(draws)

    # Apart from the Wi-Fi wait during start-up, only lcd_ui.cpp draws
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
