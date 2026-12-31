// SPDX-License-Identifier: AGPL-3.0-or-later
#include "input_shaper.h"

#include <ctype.h>
#include <math.h>
#include <string.h>

namespace orbitscan {

namespace {

static constexpr float kPi = 3.14159265358979323846f;

float clampFloat(float v, float lo, float hi) {
  if (v < lo) return lo;
  if (v > hi) return hi;
  return v;
}

bool eqIgnoreCase(const char* a, const char* b) {
  if (a == nullptr || b == nullptr) return false;
  while (*a != '\0' && *b != '\0') {
    if (tolower(static_cast<unsigned char>(*a)) != tolower(static_cast<unsigned char>(*b))) {
      return false;
    }
    ++a;
    ++b;
  }
  return *a == '\0' && *b == '\0';
}

}  // namespace

const char* shaperTypeToString(ShaperType type) {
  switch (type) {
    case SHAPER_ZV:
      return "zv";
    case SHAPER_ZVD:
      return "zvd";
    case SHAPER_EI:
      return "ei";
    case SHAPER_NONE:
    default:
      return "none";
  }
}

bool parseShaperType(const char* raw, ShaperType* out) {
  if (raw == nullptr || out == nullptr) return false;
  if (eqIgnoreCase(raw, "none") || eqIgnoreCase(raw, "off")) {
    *out = SHAPER_NONE;
    return true;
  }
  if (eqIgnoreCase(raw, "zv")) {
    *out = SHAPER_ZV;
    return true;
  }
  if (eqIgnoreCase(raw, "zvd")) {
    *out = SHAPER_ZVD;
    return true;
  }
  if (eqIgnoreCase(raw, "ei")) {
    *out = SHAPER_EI;
    return true;
  }
  return false;
}

bool isValidShaperFreqHz(float freqHz) {
  if (!isfinite(freqHz)) return false;
  return (freqHz == 0.0f) || (freqHz >= SHAPER_FREQ_MIN_HZ && freqHz <= SHAPER_FREQ_MAX_HZ);
}

void sanitizeShaperConfig(InputShaperConfig& cfg) {
  if (static_cast<uint8_t>(cfg.type) > static_cast<uint8_t>(SHAPER_EI)) {
    cfg.type = SHAPER_NONE;
  }
  if (!isfinite(cfg.damping)) {
    cfg.damping = SHAPER_DEFAULT_DAMPING;
  } else {
    cfg.damping = clampFloat(cfg.damping, SHAPER_DAMPING_MIN, SHAPER_DAMPING_MAX);
  }
  if (!isfinite(cfg.ttFreqHz) || cfg.ttFreqHz < SHAPER_FREQ_MIN_HZ) {
    cfg.ttFreqHz = 0.0f;
  } else if (cfg.ttFreqHz > SHAPER_FREQ_MAX_HZ) {
    cfg.ttFreqHz = SHAPER_FREQ_MAX_HZ;
  }
  if (!isfinite(cfg.elevFreqHz) || cfg.elevFreqHz < SHAPER_FREQ_MIN_HZ) {
    cfg.elevFreqHz = 0.0f;
  } else if (cfg.elevFreqHz > SHAPER_FREQ_MAX_HZ) {
    cfg.elevFreqHz = SHAPER_FREQ_MAX_HZ;
  }
}

ShaperKernel computeShaperKernel(ShaperType type, float freqHz, float damping) {
  ShaperKernel kernel = {};
  kernel.count = 1;
  kernel.amp[0] = 1.0f;
  kernel.delayS[0] = 0.0f;

  if (type == SHAPER_NONE || !isfinite(freqHz) || freqHz < SHAPER_FREQ_MIN_HZ) {
    return kernel;
  }

  float f = clampFloat(freqHz, SHAPER_FREQ_MIN_HZ, SHAPER_FREQ_MAX_HZ);
  float z = isfinite(damping) ? clampFloat(damping, SHAPER_DAMPING_MIN, SHAPER_DAMPING_MAX)
                              : SHAPER_DEFAULT_DAMPING;
  float s = sqrtf(1.0f - z * z);
  float td = 1.0f / (f * s);
  float k = expf((-z * kPi) / s);

  if (type == SHAPER_ZV) {
    float denom = 1.0f + k;
    kernel.count = 2;
    kernel.amp[0] = 1.0f / denom;
    kernel.amp[1] = k / denom;
    kernel.delayS[0] = 0.0f;
    kernel.delayS[1] = 0.5f * td;
    return kernel;
  }

  if (type == SHAPER_ZVD) {
    float denom = (1.0f + k) * (1.0f + k);
    kernel.count = 3;
    kernel.amp[0] = 1.0f / denom;
    kernel.amp[1] = (2.0f * k) / denom;
    kernel.amp[2] = (k * k) / denom;
    kernel.delayS[0] = 0.0f;
    kernel.delayS[1] = 0.5f * td;
    kernel.delayS[2] = td;
    return kernel;
  }

  // SHAPER_EI (Singer & Seering 3-impulse Extra-Insensitive shaper, V = 0.05)
  static constexpr float V = 0.05f;
  float z2 = z * z;
  float z3 = z2 * z;
  float v2 = V * V;

  float a1 = 0.24968f + 0.24962f * V + 0.80008f * z + 1.23328f * V * z +
             0.49599f * z2 + 3.17316f * V * z2;
  float a3 = 0.25149f + 0.21474f * V - 0.83249f * z + 1.41498f * V * z +
             0.85181f * z2 - 4.90094f * V * z2;
  float a2 = 1.0f - a1 - a3;

  if (a1 < 0.0f) a1 = 0.0f;
  if (a2 < 0.0f) a2 = 0.0f;
  if (a3 < 0.0f) a3 = 0.0f;
  float sum = a1 + a2 + a3;
  if (sum <= 1e-6f) {
    return kernel;
  }
  a1 /= sum;
  a2 /= sum;
  a3 /= sum;

  float t2Factor = 0.49990f + 0.46159f * V * z + 4.26169f * V * z2 + 1.75601f * V * z3 +
                   8.57843f * v2 * z - 108.644f * v2 * z2 + 336.989f * v2 * z3;
  float t2 = clampFloat(t2Factor, 0.2f, 0.8f) * td;

  kernel.count = 3;
  kernel.amp[0] = a1;
  kernel.amp[1] = a2;
  kernel.amp[2] = a3;
  kernel.delayS[0] = 0.0f;
  kernel.delayS[1] = t2;
  kernel.delayS[2] = td;
  return kernel;
}

ShapedMovePlan planShapedMove(long totalSteps,
                              float stepsPerDeg,
                              float vCruiseDegS,
                              float aMaxDegS2,
                              const ShaperKernel& kernel) {
  ShapedMovePlan plan = {};
  if (totalSteps <= 0L || !isfinite(stepsPerDeg) || stepsPerDeg <= 0.0f ||
      !isfinite(vCruiseDegS) || vCruiseDegS <= 0.0f ||
      !isfinite(aMaxDegS2) || aMaxDegS2 <= 0.0f) {
    return plan;
  }

  ShaperKernel safeKernel = kernel;
  if (safeKernel.count < 1 || safeKernel.count > 3) {
    safeKernel.count = 1;
    safeKernel.amp[0] = 1.0f;
    safeKernel.delayS[0] = 0.0f;
  }

  float distDeg = static_cast<float>(totalSteps) / stepsPerDeg;
  float tAFull = (kPi * 0.5f) * vCruiseDegS / aMaxDegS2;

  float vPeak = vCruiseDegS;
  float tAccel = tAFull;
  float tCruise = 0.0f;
  if (vCruiseDegS * tAFull <= distDeg) {
    tCruise = (distDeg - vCruiseDegS * tAFull) / vCruiseDegS;
  } else {
    tAccel = sqrtf((kPi * 0.5f) * distDeg / aMaxDegS2);
    if (tAccel < 1e-4f) tAccel = 1e-4f;
    vPeak = distDeg / tAccel;
    tCruise = 0.0f;
  }

  plan.totalSteps = totalSteps;
  plan.stepsPerDeg = stepsPerDeg;
  plan.vPeakDegS = vPeak;
  plan.tAccelS = tAccel;
  plan.tCruiseS = tCruise;
  plan.baseDurationS = 2.0f * tAccel + tCruise;
  plan.kernel = safeKernel;
  float maxDelay = safeKernel.delayS[safeKernel.count - 1];
  if (!isfinite(maxDelay) || maxDelay < 0.0f) maxDelay = 0.0f;
  plan.totalDurationS = plan.baseDurationS + maxDelay;
  plan.valid = isfinite(plan.baseDurationS) && isfinite(plan.totalDurationS) &&
               plan.totalDurationS > 0.0f;
  return plan;
}

float evaluateBasePositionDeg(const ShapedMovePlan& plan, float tS) {
  if (!plan.valid || tS <= 0.0f) return 0.0f;
  float distDeg = static_cast<float>(plan.totalSteps) / plan.stepsPerDeg;
  if (tS >= plan.baseDurationS) return distDeg;

  float tA = plan.tAccelS;
  float tC = plan.tCruiseS;
  float vP = plan.vPeakDegS;

  if (tS < tA) {
    return 0.5f * vP * (tS - (tA / kPi) * sinf((kPi * tS) / tA));
  }
  if (tS < tA + tC) {
    return 0.5f * vP * tA + vP * (tS - tA);
  }
  float u = plan.baseDurationS - tS;
  float decelPos = 0.5f * vP * (u - (tA / kPi) * sinf((kPi * u) / tA));
  return clampFloat(distDeg - decelPos, 0.0f, distDeg);
}

float evaluateShapedSteps(const ShapedMovePlan& plan, float tS) {
  if (!plan.valid || tS <= 0.0f) return 0.0f;
  float maxSteps = static_cast<float>(plan.totalSteps);
  if (tS >= plan.totalDurationS) return maxSteps;

  float posDeg = 0.0f;
  for (uint8_t i = 0; i < plan.kernel.count; ++i) {
    posDeg += plan.kernel.amp[i] * evaluateBasePositionDeg(plan, tS - plan.kernel.delayS[i]);
  }
  return clampFloat(posDeg * plan.stepsPerDeg, 0.0f, maxSteps);
}

}  // namespace orbitscan
