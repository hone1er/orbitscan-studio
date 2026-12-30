// SPDX-License-Identifier: AGPL-3.0-or-later
#include "dwin_splash.h"

#include <math.h>
#include <string.h>

#include "config.h"
#include "dwin_art.h"

namespace orbitscan {

namespace {

constexpr float PI_F = 3.14159265f;
constexpr float TURN = 2.0f * PI_F;
constexpr uint32_t FRAME_MS = 33;       // Never faster than 30 frames per second
constexpr float SCAN_SECONDS = 2.0f;    // One full look around the nut
constexpr float SLICE_SECONDS = 0.7f;
constexpr float HOLD_SECONDS = 1.3f;    // Shortest time the finished nut turns before the page may come
constexpr float TILT_SECONDS = 0.9f;
constexpr float SIDE_VIEW = 0.42f;      // Sine of the camera height at the start
constexpr float NUT_SIZE = 1.22f;
constexpr float PING_SECONDS = 0.55f;

constexpr uint8_t LETTER_LIT = 2;  // 0 = dark, 1 = flash

constexpr int WORD_X = (SCREEN_W - ART_WORD_WIDTH) / 2;
constexpr int WORD_Y = 300;
constexpr int STATUS_Y = 346;
constexpr int VERSION_Y = 452;

constexpr uint16_t WHITE = screenRgb(241, 245, 249);
constexpr uint16_t CYAN = screenRgb(34, 211, 238);
constexpr uint16_t BLUE = screenRgb(59, 130, 246);
constexpr uint16_t DEEP = screenRgb(30, 64, 140);
constexpr uint16_t DIM = screenRgb(44, 60, 86);
constexpr uint16_t FAINT = screenRgb(22, 32, 48);
constexpr uint16_t MUTED = screenRgb(130, 148, 172);

// The first ones are on the stage and drawn with every frame, the others only once
constexpr int STARS_ON_STAGE = 14;
constexpr int STAR_COUNT = 40;
const int16_t STARS[STAR_COUNT][2] = {
    {22, 66},   {61, 58},   {103, 81},  {150, 60},  {196, 74},  {243, 62},  {258, 96},  {14, 108},  {38, 236},
    {83, 262},  {127, 248}, {171, 270}, {219, 240}, {255, 266}, {18, 14},   {52, 36},   {88, 9},    {121, 30},
    {167, 16},  {205, 41},  {238, 20},  {262, 38},  {12, 392},  {33, 430},  {58, 408},  {74, 462},  {99, 386},
    {117, 424}, {146, 398}, {181, 436}, {202, 404}, {229, 458}, {247, 390}, {262, 428}, {24, 468},  {160, 472},
    {212, 380}, {8, 340},   {264, 352}, {44, 378}};

float wrapTurn(float a) {
  a = fmodf(a, TURN);
  return a < 0.0f ? a + TURN : a;
}

float ease(float t) {
  if (t <= 0.0f) return 0.0f;
  if (t >= 1.0f) return 1.0f;
  return t * t * (3.0f - 2.0f * t);
}

int16_t px(float v) { return static_cast<int16_t>(lroundf(v)); }

}  // namespace

void ScreenSplash::start(uint32_t nowMs) {
  *this = ScreenSplash();
  m_running = true;
  m_lastMs = nowMs;
  m_phone = PI_F * 1.25f;
  m_nut = 0.35f;
  m_nutSpeed = -0.45f;
  m_firstSeen = wrapTurn(m_phone - PI_F / 2.0f - m_nut);
}

void ScreenSplash::setStatus(const char* text) {
  if (text == nullptr) text = "";
  if (strncmp(m_status, text, sizeof(m_status) - 1) == 0) return;
  strncpy(m_status, text, sizeof(m_status) - 1);
  m_status[sizeof(m_status) - 1] = '\0';
  m_statusDirty = true;
}

size_t ScreenSplash::next(uint32_t nowMs, bool ready, uint8_t* out, size_t cap) {
  if (!m_running) return 0;
  if (m_nextCommand >= m_commands) {
    if (m_lastFrame) {
      m_running = false;
      return 0;
    }
    if (m_opening < OPENING_PARTS) {
      buildOpening(m_opening++);
      m_lastMs = nowMs;
    } else if (m_frame > 0 && static_cast<uint32_t>(nowMs - m_lastMs) < FRAME_MS) {
      return 0;
    } else {
      buildFrame(nowMs, ready);
    }
  }
  const size_t size = m_sizes[m_nextCommand];
  if (size > cap) return 0;
  memcpy(out, m_buffer + m_sent, size);
  m_sent += size;
  m_nextCommand++;
  return size;
}

size_t ScreenSplash::left() const {
  if (m_commands >= COMMANDS_MAX) return 0;
  const size_t space = BUFFER_BYTES - m_length;
  return space < SCREEN_FRAME_MAX ? space : SCREEN_FRAME_MAX;
}

void ScreenSplash::add(size_t bytes) {
  if (bytes == 0 || m_commands >= COMMANDS_MAX) return;
  m_sizes[m_commands++] = static_cast<uint8_t>(bytes);
  m_length += bytes;
}

void ScreenSplash::fill(uint16_t color, int x0, int y0, int x1, int y1) {
  add(screenFillRect(color, static_cast<uint16_t>(x0), static_cast<uint16_t>(y0), static_cast<uint16_t>(x1),
                     static_cast<uint16_t>(y1), room(), left()));
}

// Dots of one color and size share a command. x and y are the middle of each dot.
void ScreenSplash::dots(uint16_t color, int w, int h, const int16_t* xy, int count) {
  constexpr int PER_COMMAND = 26;
  for (int from = 0; from < count; from += PER_COMMAND) {
    ScreenCommand c(0x02, room(), left());
    c.word(color);
    c.byte(static_cast<uint8_t>(w));
    c.byte(static_cast<uint8_t>(h));
    for (int i = from; i < count && i < from + PER_COMMAND; i++) {
      c.word(static_cast<uint16_t>(xy[2 * i] - w / 2));
      c.word(static_cast<uint16_t>(xy[2 * i + 1] - h / 2));
    }
    add(c.end());
  }
}

void ScreenSplash::line(uint16_t color, const int16_t* xy, int count) {
  ScreenCommand c(0x03, room(), left());
  c.word(color);
  for (int i = 0; i < 2 * count; i++) c.word(static_cast<uint16_t>(xy[i]));
  add(c.end());
}

// The nut stands on the middle of the orbit. y grows towards the viewer, z grows upwards.
void ScreenSplash::project(float x, float y, float z, int16_t* out) const {
  const float s = sinf(m_nut);
  const float c = cosf(m_nut);
  const float across = x * c - y * s;
  const float depth = x * s + y * c;
  out[0] = px(GAUGE_X + across * m_scale);
  out[1] = px(GAUGE_Y + (depth * m_sin - (z - ART_NUT_HEIGHT * 0.5f) * m_cos) * m_scale);
}

void ScreenSplash::drawRing() {
  int16_t xy[4][2 * GAUGE_DOTS];
  int count[4] = {};
  for (int i = 0; i < GAUGE_DOTS; i++) {
    const float a = TURN * i / GAUGE_DOTS;
    const float behind = wrapTurn(m_phone - a);  // How long ago the phone was here
    int group = 0;
    if (behind < 0.30f) group = 3;
    else if (behind < 0.75f) group = 2;
    else if (behind < 1.50f && behind < m_swept + 0.2f) group = 1;
    if (m_tilt > 0.6f) group = 0;
    xy[group][2 * count[group]] = px(GAUGE_X + GAUGE_RADIUS * sinf(a));
    xy[group][2 * count[group] + 1] = px(GAUGE_Y - GAUGE_RADIUS * m_sin * cosf(a));
    count[group]++;
  }
  dots(DIM, 2, 2, xy[0], count[0]);
  dots(DEEP, 3, 3, xy[1], count[1]);
  dots(BLUE, 3, 3, xy[2], count[2]);
  dots(CYAN, 4, 4, xy[3], count[3]);
}

// A ring runs outwards from the nut at the moment its edges are complete
void ScreenSplash::drawPing() {
  const float t = m_hold / PING_SECONDS;
  if (m_slice < 1.0f || t >= 1.0f) return;
  const float radius = 58.0f + (GAUGE_RADIUS - 58.0f) * (1.0f - (1.0f - t) * (1.0f - t));
  int16_t xy[25][2];
  for (int i = 0; i < 25; i++) {
    const float a = i * TURN / 24.0f;
    xy[i][0] = px(GAUGE_X + radius * cosf(a));
    xy[i][1] = px(GAUGE_Y + ART_NUT_HEIGHT * 0.5f * m_cos + (radius * m_sin) * sinf(a) - 14.0f * t);
  }
  line(screenBlend(CYAN, SCREEN_COLOR_PAGE, static_cast<uint8_t>(t * 235.0f)), &xy[0][0], 25);
}

void ScreenSplash::drawPhone() {
  const float side = sinf(m_phone);
  const float front = -cosf(m_phone);
  const int x = px(GAUGE_X + GAUGE_RADIUS * side);
  const int y = px(GAUGE_Y + GAUGE_RADIUS * m_sin * front);
  if (m_tilt > 0.5f) {  // Seen from the top it is the bright dot of the gauge
    const int16_t xy[2] = {static_cast<int16_t>(x), static_cast<int16_t>(y)};
    dots(WHITE, 7, 5, xy, 1);
    dots(WHITE, 5, 7, xy, 1);
    return;
  }
  const float size = 1.0f + 0.16f * front;  // Bigger when it is closer
  const int w = px(5.0f * size);
  const int h = px(9.5f * size);
  const int up = px(6.0f * m_cos);
  if (m_slice <= 0.0f && m_swept < TURN) {  // What it is looking at
    const int16_t beam[6] = {px(GAUGE_X - 50.0f * front), px(GAUGE_Y - 4.0f + 21.0f * side), static_cast<int16_t>(x),
                             static_cast<int16_t>(y - up), px(GAUGE_X + 50.0f * front), px(GAUGE_Y - 4.0f - 21.0f * side)};
    line(DEEP, beam, 3);
  }
  fill(WHITE, x - w, y - up - h, x + w, y - up + h);
  fill(FAINT, x - w + 2, y - up - h + 2, x + w - 2, y - up + h - 2);
  const int16_t lens[2] = {static_cast<int16_t>(x), static_cast<int16_t>(y - up - h + 5)};
  dots(CYAN, 3, 3, lens, 1);
}

void ScreenSplash::drawCloud() {
  const float level = m_slice * ART_NUT_HEIGHT;
  int16_t fresh[2 * 40];
  int16_t top[2 * ART_POINT_COUNT];
  int16_t front[2 * ART_POINT_COUNT];
  int16_t back[2 * ART_POINT_COUNT];
  int freshCount = 0;
  int topCount = 0;
  int frontCount = 0;
  int backCount = 0;
  for (const ArtPoint& p : ART_POINTS) {
    // How long ago the phone looked straight at this point, in radians of its orbit
    const float age = m_swept - wrapTurn(p.direction * (TURN / 256.0f) - m_firstSeen);
    if (age < 0.0f || (m_slice > 0.0f && p.z <= level)) continue;
    int16_t at[2];
    project(p.x, p.y, p.z, at);
    int16_t* list = back;
    int* count = &backCount;
    if (age < 0.36f && freshCount < 40) {
      list = fresh;
      count = &freshCount;
    } else if (p.z >= ART_NUT_HEIGHT - 0.5f) {
      list = top;
      count = &topCount;
    } else if (p.x * sinf(m_nut) + p.y * cosf(m_nut) > 0.0f) {
      list = front;
      count = &frontCount;
    }
    list[2 * *count] = at[0];
    list[2 * *count + 1] = at[1];
    (*count)++;
  }
  dots(DEEP, 2, 2, back, backCount);
  dots(BLUE, 2, 2, front, frontCount);
  dots(CYAN, 2, 2, top, topCount);
  dots(WHITE, 3, 3, fresh, freshCount);
}

// The nut as clean edges, up to the height the slice has reached. Edges on the far side are left out.
void ScreenSplash::drawEdges() {
  if (m_slice <= 0.0f || m_scale < 0.08f) return;
  const float height = m_slice * ART_NUT_HEIGHT;
  const bool cutting = m_slice < 1.0f;
  int16_t top[7][2];
  int16_t bottom[7][2];
  bool facing[6];
  for (int i = 0; i < 7; i++) {
    const float a = i * PI_F / 3.0f;
    project(ART_NUT_RADIUS * cosf(a), ART_NUT_RADIUS * sinf(a), height, top[i]);
    project(ART_NUT_RADIUS * cosf(a), ART_NUT_RADIUS * sinf(a), 0.0f, bottom[i]);
    if (i < 6) facing[i] = sinf(a + PI_F / 6.0f + m_nut) > 0.02f;
  }
  const uint16_t rim = cutting ? WHITE : CYAN;
  if (m_sin < 0.97f) {
    for (int i = 0; i < 6; i++) {
      if (!facing[i] && !facing[(i + 5) % 6]) continue;
      const int16_t edge[4] = {top[i][0], top[i][1], bottom[i][0], bottom[i][1]};
      line(BLUE, edge, 2);
    }
    for (int i = 0; i < 6; i++) {
      if (!facing[i]) continue;
      const int16_t edge[4] = {bottom[i][0], bottom[i][1], bottom[i + 1][0], bottom[i + 1][1]};
      line(BLUE, edge, 2);
    }
  }
  line(rim, &top[0][0], 7);
  for (int i = 0; i < 7; i++) top[i][1] = static_cast<int16_t>(top[i][1] + 1);
  line(rim, &top[0][0], 7);  // Two pixels thick

  int16_t hole[17][2];
  for (int i = 0; i < 17; i++) {
    const float a = i * TURN / 16.0f;
    project(ART_NUT_HOLE * cosf(a), ART_NUT_HOLE * sinf(a), height, hole[i]);
  }
  line(rim, &hole[0][0], 17);
  if (cutting || m_sin > 0.9f) return;
  int16_t chamfer[19][2];  // The round edge that every real nut has on its top face
  for (int i = 0; i < 19; i++) {
    const float a = i * TURN / 18.0f;
    project(ART_NUT_RADIUS * 0.83f * cosf(a), ART_NUT_RADIUS * 0.83f * sinf(a), height, chamfer[i]);
  }
  line(DEEP, &chamfer[0][0], 19);
}

void ScreenSplash::drawLetter(int index, uint16_t color) {
  const ArtLetter& letter = ART_LETTERS[index];
  const uint16_t shades[4] = {SCREEN_COLOR_PAGE, screenBlend(SCREEN_COLOR_PAGE, color, 88),
                              screenBlend(SCREEN_COLOR_PAGE, color, 170), color};
  const int left0 = WORD_X + letter.x;
  int16_t xy[2 * 32];
  int count = 0;
  for (int i = 0; i < letter.count; i++) {
    const ArtPiece& p = ART_PIECES[letter.first + i];
    if (p.w > 15 || p.h > 15) {
      fill(shades[p.shade], left0 + p.x, WORD_Y + p.y, left0 + p.x + p.w - 1, WORD_Y + p.y + p.h - 1);
      continue;
    }
    xy[2 * count] = static_cast<int16_t>(left0 + p.x + p.w / 2);
    xy[2 * count + 1] = static_cast<int16_t>(WORD_Y + p.y + p.h / 2);
    count++;
    const ArtPiece* after = (i + 1 < letter.count) ? &p + 1 : nullptr;
    if (after != nullptr && after->shade == p.shade && after->w == p.w && after->h == p.h && count < 32) continue;
    dots(shades[p.shade], p.w, p.h, xy, count);
    count = 0;
  }
}

// Dark at first; as the phone gets around, each letter flashes and then takes its color
void ScreenSplash::drawLetters() {
  const float progress = m_swept / TURN * ART_LETTER_COUNT;
  int drawn = 0;
  for (int i = 0; i < ART_LETTER_COUNT && drawn < 2; i++) {
    if (m_letterStep[i] == LETTER_LIT || progress <= i + 0.6f) continue;
    m_letterStep[i]++;
    const uint16_t color = screenBlend(CYAN, BLUE, static_cast<uint8_t>(i * 255 / (ART_LETTER_COUNT - 1)));
    drawLetter(i, m_letterStep[i] == LETTER_LIT ? color : WHITE);
    drawn++;
  }
}

void ScreenSplash::drawStatus() {
  if (!m_statusDirty) return;
  m_statusDirty = false;
  constexpr int FONT_W = 8;
  fill(SCREEN_COLOR_PAGE, 0, STATUS_Y, SCREEN_W - 1, STATUS_Y + 16);  // One row more, for letters with a tail
  const int length = static_cast<int>(strlen(m_status));
  if (length == 0) return;
  const int x = (SCREEN_W - length * FONT_W) / 2;
  add(screenText(SCREEN_FONT_8X16, MUTED, SCREEN_COLOR_PAGE, static_cast<uint16_t>(x), STATUS_Y, m_status, room(),
                 left()));
}

void ScreenSplash::drawStage() {
  const int reach = GAUGE_RADIUS + 14;
  fill(SCREEN_COLOR_PAGE, 0, GAUGE_Y - reach, SCREEN_W - 1, GAUGE_Y + reach);
  if (m_tilt <= 0.0f) dots(FAINT, 2, 2, STARS[0], STARS_ON_STAGE);
  const bool phoneBehind = cosf(m_phone) > 0.0f;
  drawPing();
  drawRing();
  if (phoneBehind) drawPhone();
  if (m_slice < 1.0f) drawCloud();
  drawEdges();
  if (!phoneBehind) drawPhone();
}

void ScreenSplash::clearBuffer() {
  m_length = 0;
  m_sent = 0;
  m_commands = 0;
  m_nextCommand = 0;
}

// The scene before anything moves, in parts that fit in the buffer. None of them ends with an update, so the
// whole scene becomes visible at once, together with the first frame.
void ScreenSplash::buildOpening(int part) {
  clearBuffer();
  if (part > 0) {
    drawLetter(part - 1, DIM);
    return;
  }
  constexpr int BRIGHTER_STARS = (STAR_COUNT - STARS_ON_STAGE) / 3;
  static const char VERSION[] = "v" ORBITSCAN_FW_VERSION;
  add(screenPortrait(room(), left()));
  add(screenClear(SCREEN_COLOR_PAGE, room(), left()));
  add(screenText(SCREEN_FONT_8X16, DIM, SCREEN_COLOR_PAGE,
                 static_cast<uint16_t>((SCREEN_W - (sizeof(VERSION) - 1) * 8) / 2), VERSION_Y, VERSION, room(), left()));
  dots(DIM, 2, 2, STARS[STARS_ON_STAGE], BRIGHTER_STARS);
  dots(FAINT, 2, 2, STARS[STARS_ON_STAGE + BRIGHTER_STARS], STAR_COUNT - STARS_ON_STAGE - BRIGHTER_STARS);
}

void ScreenSplash::buildFrame(uint32_t nowMs, bool ready) {
  float dt = static_cast<float>(static_cast<uint32_t>(nowMs - m_lastMs)) / 1000.0f;
  if (dt > 0.15f) dt = 0.15f;  // After a pause, go on instead of jumping
  m_lastMs = nowMs;
  clearBuffer();
  m_frame++;
  m_time += dt;

  // The phone starts and stops gently; the nut turns slowly while it is scanned and spins when it is done
  const float scanSpeed = TURN / SCAN_SECONDS * 1.12f;
  const float speed = scanSpeed * ease(m_time / 0.5f) * (m_swept < TURN ? 1.0f : 0.62f);
  m_phone = wrapTurn(m_phone + speed * dt);
  const float wantNut = (m_slice >= 1.0f) ? 1.9f : -0.45f;
  m_nutSpeed += (wantNut - m_nutSpeed) * (dt * 5.0f > 1.0f ? 1.0f : dt * 5.0f);
  m_nut += m_nutSpeed * dt;
  if (m_swept < TURN * 1.05f) {
    m_swept += (speed - m_nutSpeed) * dt;  // The nut turns towards the phone
  } else if (m_slice < 1.0f) {
    m_slice += dt / SLICE_SECONDS;
    if (m_slice > 1.0f) m_slice = 1.0f;
  } else if (m_hold < HOLD_SECONDS || !ready) {
    m_hold += dt;
  } else {
    m_tilt += dt / TILT_SECONDS;
  }

  const float t = ease(m_tilt);
  m_sin = SIDE_VIEW + (1.0f - SIDE_VIEW) * t;
  m_cos = sqrtf(1.0f - m_sin * m_sin);
  m_scale = NUT_SIZE * (1.0f - ease((m_tilt - 0.35f) / 0.65f));

  drawStage();
  if (m_tilt <= 0.0f) {
    drawLetters();
    drawStatus();
  } else {
    const int wiped = px(SCREEN_W * ease(m_tilt * 1.6f));  // The lettering makes room for the page
    if (wiped > 0) fill(SCREEN_COLOR_PAGE, 0, WORD_Y - 2, wiped - 1, SCREEN_H - 1);
  }
  add(screenUpdate(room(), left()));
  m_lastFrame = m_tilt >= 1.0f;
}

}  // namespace orbitscan
