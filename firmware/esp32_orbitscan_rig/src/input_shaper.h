// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Pure C++ Input Shaper (ZV / ZVD / EI) & Raised-Cosine S-Curve Motion Planner.
 *
 * Zero Arduino/ESP-IDF dependencies so host unit tests ([env:native]) compile
 * and verify the exact same math that drives the ESP32 steppers.
 */

#pragma once

#include <stdint.h>

namespace orbitscan {

enum ShaperType : uint8_t {
  SHAPER_NONE = 0,
  SHAPER_ZV = 1,
  SHAPER_ZVD = 2,
  SHAPER_EI = 3
};

static constexpr float SHAPER_FREQ_MIN_HZ = 1.0f;
static constexpr float SHAPER_FREQ_MAX_HZ = 60.0f;
static constexpr float SHAPER_DAMPING_MIN = 0.01f;
static constexpr float SHAPER_DAMPING_MAX = 0.35f;
static constexpr float SHAPER_DEFAULT_DAMPING = 0.05f;

struct InputShaperConfig {
  ShaperType type = SHAPER_NONE;
  float ttFreqHz = 0.0f;
  float elevFreqHz = 0.0f;
  float damping = SHAPER_DEFAULT_DAMPING;
};

struct ShaperKernel {
  uint8_t count = 1;
  float amp[3] = {1.0f, 0.0f, 0.0f};
  float delayS[3] = {0.0f, 0.0f, 0.0f};
};

struct ShapedMovePlan {
  long totalSteps = 0;
  float stepsPerDeg = 1.0f;
  float vPeakDegS = 0.0f;
  float tAccelS = 0.0f;
  float tCruiseS = 0.0f;
  float baseDurationS = 0.0f;
  float totalDurationS = 0.0f;
  ShaperKernel kernel = {};
  bool valid = false;
};

const char* shaperTypeToString(ShaperType type);
bool parseShaperType(const char* raw, ShaperType* out);
bool isValidShaperFreqHz(float freqHz);
void sanitizeShaperConfig(InputShaperConfig& cfg);

ShaperKernel computeShaperKernel(ShaperType type, float freqHz, float damping);

ShapedMovePlan planShapedMove(long totalSteps,
                              float stepsPerDeg,
                              float vCruiseDegS,
                              float aMaxDegS2,
                              const ShaperKernel& kernel);

float evaluateBasePositionDeg(const ShapedMovePlan& plan, float tS);
float evaluateShapedSteps(const ShapedMovePlan& plan, float tS);

}  // namespace orbitscan
