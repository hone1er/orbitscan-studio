// SPDX-License-Identifier: AGPL-3.0-or-later
#include "dwin_link.h"

#include <Arduino.h>
#include <driver/gpio.h>

#include "config.h"
#include "dwin_splash.h"

using orbitscan::SCREEN_FRAME_MAX;
using orbitscan::ScreenPage;

enum LinkState : uint8_t { LINK_OFF, LINK_WAITING, LINK_GREETING, LINK_READY };

static constexpr unsigned long LINK_STEADY_MS = 60UL;       // DOUT must be high this long to count as a screen
static constexpr unsigned long LINK_HELLO_FAST_MS = 100UL;  // A screen needs about 0.3 s after power-up
static constexpr unsigned long LINK_HELLO_MAX_MS = 3000UL;  // Not every copy answers, so go on without
static constexpr unsigned long LINK_DEAD_WIRE_MS = 1500UL;  // DOUT still low although a screen must be there
static constexpr unsigned long LINK_HELLO_SLOW_MS = 1000UL;
static constexpr unsigned long LINK_SILENT_MS = 3000UL;     // No answer for this long is worth a line in the log
static constexpr unsigned long LINK_BLIND_REPAINT_MS = 30000UL;  // Without answers nobody tells us what got lost
static constexpr unsigned long LINK_PAUSED_MS = 500UL;      // Not serviced for this long, so a motor was moving
static constexpr unsigned long LINK_LAST_MS = 12UL;         // Kept free at the end of a flush, one full buffer
static constexpr int LINK_COMMANDS_PER_PASS = 8;
static constexpr uint8_t LINK_BRIGHT = 0xFF;
static constexpr uint8_t LINK_DIM = 0x0A;

static LinkState                      g_link = LINK_OFF;
static orbitscan::ScreenPainter       g_painter;
static orbitscan::ScreenSplash        g_splash;
static orbitscan::ScreenAnswerScanner g_answers;
static bool                           g_introShown = false;  // Only once after power-up
static bool                           g_answering = false;
static bool                           g_helloOpen = false;   // Greeted, and no answer yet
static bool                           g_helloMissed = false;
static unsigned long                  g_startedMs = 0UL;
static unsigned long                  g_sinceMs = 0UL;
static unsigned long                  g_lastHelloMs = 0UL;
static unsigned long                  g_lastAnswerMs = 0UL;
static unsigned long                  g_lastServiceMs = 0UL;
static unsigned long                  g_lastRepaintMs = 0UL;
static uint8_t                        g_pending[SCREEN_FRAME_MAX];  // The next command, waiting for room
static size_t                         g_pendingLen = 0;
static bool                           g_backlight = true;
static bool                           g_backlightSent = true;

static bool screenWireHigh() { return digitalRead(PIN_SCREEN_RX) == HIGH; }

static void openPort() {
  Serial2.begin(SCREEN_BAUD, SERIAL_8N1, PIN_SCREEN_RX, PIN_SCREEN_TX);
  // begin() pulls the input up; pull it down again so an unplugged screen still reads low
  gpio_set_pull_mode(static_cast<gpio_num_t>(PIN_SCREEN_RX), GPIO_PULLDOWN_ONLY);
}

static bool sawAnswer() {
  bool seen = false;
  for (int n = 0; n < 64 && Serial2.available() > 0; n++) {
    if (g_answers.feed(static_cast<uint8_t>(Serial2.read()))) seen = true;
  }
  return seen;
}

static bool sendPending() {
  if (g_pendingLen == 0 || Serial2.availableForWrite() < static_cast<int>(g_pendingLen)) return false;
  Serial2.write(g_pending, g_pendingLen);
  g_pendingLen = 0;
  return true;
}

static void prepareGreeting(unsigned long now) {
  g_pendingLen = orbitscan::screenHandshake(g_pending, sizeof(g_pending));
  g_lastHelloMs = now;
  g_helloMissed = g_helloMissed || g_helloOpen;
  g_helloOpen = true;
}

static void repaint(unsigned long now) {
  g_painter.reset();
  g_lastRepaintMs = now;
}

// Sends the next command if there is room. Returns false when the buffer is full or nothing is left to draw.
static bool sendNext(const ScreenPage& page, unsigned long now, bool starting) {
  if (g_pendingLen == 0) {
    // The greeting takes its turn between two drawing commands, or the busy start animation would hold it back
    if (static_cast<unsigned long>(now - g_lastHelloMs) >= LINK_HELLO_SLOW_MS) {
      prepareGreeting(now);
    } else if (!g_splash.done()) {
      g_pendingLen = g_splash.next(now, !starting, g_pending, sizeof(g_pending));
      if (g_splash.done()) repaint(now);
    } else if (g_backlight != g_backlightSent) {
      g_backlightSent = g_backlight;
      g_pendingLen = orbitscan::screenBrightness(g_backlight ? LINK_BRIGHT : LINK_DIM, g_pending, sizeof(g_pending));
    } else {
      g_pendingLen = g_painter.next(page, now, g_pending, sizeof(g_pending));
    }
  }
  return sendPending();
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
  g_startedMs = millis();
  g_sinceMs = g_startedMs;
}

void dwinLinkService(const ScreenPage& page, bool starting) {
  const unsigned long now = millis();
  const bool paused = static_cast<unsigned long>(now - g_lastServiceMs) >= LINK_PAUSED_MS;
  g_lastServiceMs = now;

  if (g_link == LINK_OFF) return;
  if (g_link == LINK_WAITING) {
    if (screenWireHigh()) {
      if (static_cast<unsigned long>(now - g_sinceMs) < LINK_STEADY_MS) return;
    } else {
      g_sinceMs = now;
      const bool waited = static_cast<unsigned long>(now - g_startedMs) >= LINK_DEAD_WIRE_MS;
      if (ORBITSCAN_COLOR_SCREEN != 1 || !waited) return;
    }
    openPort();
    g_link = LINK_GREETING;
    g_sinceMs = now;
    g_lastHelloMs = now - LINK_HELLO_FAST_MS;
    g_answering = false;
    g_helloOpen = false;
    g_helloMissed = false;
    g_pendingLen = 0;
    return;
  }

  const bool answered = sawAnswer();
  if (g_link == LINK_GREETING) {
    const unsigned long patienceMs = screenWireHigh() ? LINK_HELLO_MAX_MS : LINK_HELLO_FAST_MS;
    if (!answered && static_cast<unsigned long>(now - g_sinceMs) < patienceMs) {
      if (g_pendingLen == 0 && static_cast<unsigned long>(now - g_lastHelloMs) >= LINK_HELLO_FAST_MS) prepareGreeting(now);
      sendPending();
      return;
    }
    g_link = LINK_READY;
    g_answering = answered;
    g_lastAnswerMs = now;
    g_helloOpen = false;
    g_helloMissed = false;
    g_backlightSent = true;
    repaint(now);
    if (!g_introShown) g_splash.start(now);
    g_introShown = true;
    Serial.printf("[Screen] Color screen found on GPIO %d/%d (%s).\n", PIN_SCREEN_TX, PIN_SCREEN_RX,
                  answered ? "it answered" : "no answer, drawing anyway");
    return;
  }

  if (paused) {  // Answers from before the break are gone, so do not count them as missing
    g_lastAnswerMs = now;
    g_helloOpen = false;
  }
  if (answered) {
    if (!g_answering) Serial.println("[Screen] The color screen answers.");
    if (!g_answering || g_helloMissed) repaint(now);
    g_answering = true;
    g_lastAnswerMs = now;
    g_helloOpen = false;
    g_helloMissed = false;
  } else if (g_answering && static_cast<unsigned long>(now - g_lastAnswerMs) >= LINK_SILENT_MS) {
    g_answering = false;
    Serial.printf("[Screen] The color screen stopped answering. Check the wire on GPIO %d.\n",
                  screenWireHigh() ? PIN_SCREEN_TX : PIN_SCREEN_RX);
  }
  if (!g_answering && static_cast<unsigned long>(now - g_lastRepaintMs) >= LINK_BLIND_REPAINT_MS) repaint(now);

  for (int n = 0; n < LINK_COMMANDS_PER_PASS && sendNext(page, now, starting); n++) {
  }
}

void dwinLinkFlush(const ScreenPage& page, unsigned long maxMs) {
  if (g_link != LINK_READY) return;
  dwinLinkSkipIntro();
  const unsigned long t0 = millis();
  const unsigned long drawMs = maxMs > LINK_LAST_MS ? maxMs - LINK_LAST_MS : 0UL;
  while (static_cast<unsigned long>(millis() - t0) < drawMs) {
    if (sendNext(page, millis(), false)) continue;
    if (g_pendingLen == 0) return;  // All drawn and visible
    delay(1);
  }
  // Time is up. One more command makes visible what has been drawn so far.
  bool updated = false;
  while (static_cast<unsigned long>(millis() - t0) < maxMs) {
    if (g_pendingLen == 0) {
      if (updated) return;
      updated = true;
      g_pendingLen = orbitscan::screenUpdate(g_pending, sizeof(g_pending));
    }
    if (!sendPending()) delay(1);
  }
}

void dwinLinkSetBacklight(bool on) { g_backlight = on; }
void dwinLinkSetIntroText(const char* text) { g_splash.setStatus(text); }

void dwinLinkSkipIntro() {
  g_introShown = true;
  if (g_splash.done()) return;
  g_splash.stop();
  repaint(millis());
}

bool dwinLinkIsReady() {
  return g_link == LINK_READY && (g_answering || screenWireHigh() || ORBITSCAN_COLOR_SCREEN == 1);
}
bool dwinLinkHasAnswered() { return g_link == LINK_READY && g_answering; }
