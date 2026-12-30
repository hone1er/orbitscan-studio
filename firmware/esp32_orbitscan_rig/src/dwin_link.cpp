// SPDX-License-Identifier: AGPL-3.0-or-later
#include "dwin_link.h"

#include <Arduino.h>
#include <driver/gpio.h>

#include "config.h"

using orbitscan::SCREEN_FRAME_MAX;
using orbitscan::ScreenPage;

enum LinkState : uint8_t { LINK_OFF, LINK_WAITING, LINK_GREETING, LINK_READY };

static constexpr unsigned long LINK_STEADY_MS = 500UL;     // DOUT must be high this long to count as a screen
static constexpr unsigned long LINK_LOST_MS = 500UL;       // DOUT low this long means it was unplugged
static constexpr unsigned long LINK_HELLO_EVERY_MS = 500UL;
static constexpr unsigned long LINK_HELLO_MAX_MS = 3000UL;  // Not every copy answers, so go on without
static constexpr unsigned long LINK_REPAINT_MS = 3000UL;   // Draw once more in case it was still starting up
static constexpr uint8_t LINK_BRIGHT = 0xFF;
static constexpr uint8_t LINK_DIM = 0x0A;

static LinkState                      g_link = LINK_OFF;
static orbitscan::ScreenPainter       g_painter;
static orbitscan::ScreenAnswerScanner g_answers;
static bool                           g_answered = false;
static unsigned long                  g_sinceMs = 0UL;
static unsigned long                  g_lastHelloMs = 0UL;
static bool                           g_wireLow = false;
static unsigned long                  g_wireLowSinceMs = 0UL;
static bool                           g_repaintDue = false;
static bool                           g_backlight = true;
static bool                           g_backlightSent = true;

static bool screenWireHigh() { return digitalRead(PIN_SCREEN_RX) == HIGH; }

static void openPort() {
  Serial2.begin(SCREEN_BAUD, SERIAL_8N1, PIN_SCREEN_RX, PIN_SCREEN_TX);
  // begin() pulls the input up; pull it down again so an unplugged screen still reads low
  gpio_set_pull_mode(static_cast<gpio_num_t>(PIN_SCREEN_RX), GPIO_PULLDOWN_ONLY);
}

static void readAnswers() {
  for (int n = 0; n < 64 && Serial2.available() > 0; n++) {
    if (g_answers.feed(static_cast<uint8_t>(Serial2.read()))) g_answered = true;
  }
}

static bool roomForCommand() { return Serial2.availableForWrite() >= static_cast<int>(SCREEN_FRAME_MAX); }

// Sends the next command if there is room. Returns false once the screen shows the whole page.
static bool sendNext(const ScreenPage& page) {
  if (!roomForCommand()) return true;
  uint8_t frame[SCREEN_FRAME_MAX];
  size_t len = 0;
  if (g_backlight != g_backlightSent) {
    g_backlightSent = g_backlight;
    len = orbitscan::screenBrightness(g_backlight ? LINK_BRIGHT : LINK_DIM, frame, sizeof(frame));
  } else {
    len = g_painter.next(page, frame, sizeof(frame));
  }
  if (len == 0) return false;
  Serial2.write(frame, len);
  return true;
}

void dwinLinkStop() {
  if (g_link == LINK_GREETING || g_link == LINK_READY) {
    Serial2.end();
    pinMode(PIN_SCREEN_TX, INPUT);
  }
  g_link = LINK_OFF;
}

void dwinLinkStart() {
  dwinLinkStop();
  if (ORBITSCAN_COLOR_SCREEN == 2) return;
  pinMode(PIN_SCREEN_RX, INPUT_PULLDOWN);
  g_link = LINK_WAITING;
  g_sinceMs = millis();
}

void dwinLinkService(const ScreenPage& page) {
  static constexpr bool ALWAYS_ON = (ORBITSCAN_COLOR_SCREEN == 1);
  const unsigned long now = millis();

  if (g_link == LINK_WAITING) {
    if (!ALWAYS_ON && !screenWireHigh()) {
      g_sinceMs = now;
      return;
    }
    if (static_cast<unsigned long>(now - g_sinceMs) < LINK_STEADY_MS) return;
    openPort();
    g_link = LINK_GREETING;
    g_sinceMs = now;
    g_lastHelloMs = now - LINK_HELLO_EVERY_MS;
    g_answered = false;
    return;
  }

  if (g_link == LINK_GREETING) {
    readAnswers();
    if (g_answered || static_cast<unsigned long>(now - g_sinceMs) >= LINK_HELLO_MAX_MS) {
      g_link = LINK_READY;
      g_sinceMs = now;
      g_wireLow = false;
      g_repaintDue = true;
      g_backlightSent = true;
      g_painter.reset();
      Serial.printf("[Screen] Color screen found on GPIO %d/%d (%s).\n", PIN_SCREEN_TX, PIN_SCREEN_RX,
                    g_answered ? "it answered" : "no answer, drawing anyway");
      return;
    }
    if (static_cast<unsigned long>(now - g_lastHelloMs) >= LINK_HELLO_EVERY_MS && roomForCommand()) {
      g_lastHelloMs = now;
      uint8_t frame[SCREEN_FRAME_MAX];
      Serial2.write(frame, orbitscan::screenHandshake(frame, sizeof(frame)));
    }
    return;
  }

  if (g_link != LINK_READY) return;
  readAnswers();
  if (!ALWAYS_ON) {
    const bool low = !screenWireHigh();
    if (low && !g_wireLow) g_wireLowSinceMs = now;
    g_wireLow = low;
    if (low && static_cast<unsigned long>(now - g_wireLowSinceMs) >= LINK_LOST_MS) {
      Serial.println("[Screen] Color screen unplugged.");
      dwinLinkStart();
      return;
    }
  }
  if (g_repaintDue && static_cast<unsigned long>(now - g_sinceMs) >= LINK_REPAINT_MS) {
    g_repaintDue = false;
    g_painter.reset();
  }
  sendNext(page);
}

void dwinLinkFlush(const ScreenPage& page, unsigned long maxMs) {
  if (g_link != LINK_READY) return;
  const unsigned long t0 = millis();
  while (sendNext(page) && static_cast<unsigned long>(millis() - t0) < maxMs) {
    if (!roomForCommand()) delay(1);
  }
}

void dwinLinkSetBacklight(bool on) { g_backlight = on; }

bool dwinLinkIsReady() { return g_link == LINK_READY; }
bool dwinLinkHasAnswered() { return g_link == LINK_READY && g_answered; }
