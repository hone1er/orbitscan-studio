// SPDX-License-Identifier: AGPL-3.0-or-later
#include <math.h>
#include <unity.h>

#include "input_shaper.h"

using namespace orbitscan;

namespace {

static constexpr float kPi = 3.14159265358979323846f;

// Simulate a 2nd-order underdamped oscillator driven by the shaped acceleration profile,
// returning normalized residual vibration amplitude after the move completes.
float simulateResidualVibration(const ShapedMovePlan& plan,
                                float modeFreqHz,
                                float modeDamping,
                                float dtS = 0.0005f) {
  float wn = 2.0f * kPi * modeFreqHz;
  float wn2 = wn * wn;
  float twoZetaWn = 2.0f * modeDamping * wn;

  float x = 0.0f;  // deflection relative to base command
  float v = 0.0f;
  float xRefPrev = evaluateShapedSteps(plan, 0.0f) / plan.stepsPerDeg;
  float vRefPrev = 0.0f;

  int nSteps = static_cast<int>(ceilf(plan.totalDurationS / dtS)) + 1;
  for (int i = 1; i <= nSteps; ++i) {
    float t = static_cast<float>(i) * dtS;
    float xRef = evaluateShapedSteps(plan, t) / plan.stepsPerDeg;
    float vRef = (xRef - xRefPrev) / dtS;
    float aRef = (vRef - vRefPrev) / dtS;
    xRefPrev = xRef;
    vRefPrev = vRef;

    // RK2 midpoint step for x'' + 2*zeta*wn*x' + wn^2*x = -aRef
    float a1 = -aRef - twoZetaWn * v - wn2 * x;
    float xMid = x + 0.5f * dtS * v;
    float vMid = v + 0.5f * dtS * a1;
    float a2 = -aRef - twoZetaWn * vMid - wn2 * xMid;
    x += dtS * vMid;
    v += dtS * a2;
  }

  // Exact free-ringing amplitude envelope sqrt(x^2 + ((v + zeta*wn*x)/wd)^2)
  float wd = wn * sqrtf(1.0f - modeDamping * modeDamping);
  float vCorr = (v + modeDamping * wn * x) / wd;
  return sqrtf(x * x + vCorr * vCorr);
}

}  // namespace

void setUp() {}
void tearDown() {}

void test_parse_and_sanitize_shaper_config() {
  ShaperType out = SHAPER_NONE;
  TEST_ASSERT_TRUE(parseShaperType("none", &out));
  TEST_ASSERT_EQUAL(SHAPER_NONE, out);
  TEST_ASSERT_TRUE(parseShaperType("OFF", &out));
  TEST_ASSERT_EQUAL(SHAPER_NONE, out);
  TEST_ASSERT_TRUE(parseShaperType("zv", &out));
  TEST_ASSERT_EQUAL(SHAPER_ZV, out);
  TEST_ASSERT_TRUE(parseShaperType("ZVD", &out));
  TEST_ASSERT_EQUAL(SHAPER_ZVD, out);
  TEST_ASSERT_TRUE(parseShaperType("Ei", &out));
  TEST_ASSERT_EQUAL(SHAPER_EI, out);
  TEST_ASSERT_FALSE(parseShaperType("mzv", &out));
  TEST_ASSERT_FALSE(parseShaperType("", &out));
  TEST_ASSERT_FALSE(parseShaperType(nullptr, &out));

  TEST_ASSERT_TRUE(isValidShaperFreqHz(0.0f));
  TEST_ASSERT_TRUE(isValidShaperFreqHz(4.2f));
  TEST_ASSERT_FALSE(isValidShaperFreqHz(0.5f));
  TEST_ASSERT_FALSE(isValidShaperFreqHz(65.0f));
  TEST_ASSERT_FALSE(isValidShaperFreqHz(NAN));

  InputShaperConfig cfg;
  cfg.type = static_cast<ShaperType>(99);
  cfg.ttFreqHz = 0.2f;
  cfg.elevFreqHz = 120.0f;
  cfg.damping = 0.9f;
  sanitizeShaperConfig(cfg);
  TEST_ASSERT_EQUAL(SHAPER_NONE, cfg.type);
  TEST_ASSERT_FLOAT_WITHIN(0.0001f, 0.0f, cfg.ttFreqHz);
  TEST_ASSERT_FLOAT_WITHIN(0.0001f, SHAPER_FREQ_MAX_HZ, cfg.elevFreqHz);
  TEST_ASSERT_FLOAT_WITHIN(0.0001f, SHAPER_DAMPING_MAX, cfg.damping);
}

void test_kernels_normalized_and_monotonic() {
  const ShaperType types[3] = {SHAPER_ZV, SHAPER_ZVD, SHAPER_EI};
  for (int ti = 0; ti < 3; ++ti) {
    ShaperKernel k = computeShaperKernel(types[ti], 4.0f, 0.05f);
    TEST_ASSERT_TRUE(k.count >= 2 && k.count <= 3);
    float sum = 0.0f;
    for (uint8_t i = 0; i < k.count; ++i) {
      TEST_ASSERT_TRUE(k.amp[i] >= 0.0f);
      sum += k.amp[i];
      if (i > 0) {
        TEST_ASSERT_TRUE(k.delayS[i] > k.delayS[i - 1]);
      }
    }
    TEST_ASSERT_FLOAT_WITHIN(1e-4f, 1.0f, sum);
  }
  ShaperKernel off = computeShaperKernel(SHAPER_NONE, 4.0f, 0.05f);
  TEST_ASSERT_EQUAL_UINT8(1, off.count);
  TEST_ASSERT_FLOAT_WITHIN(1e-5f, 1.0f, off.amp[0]);
  TEST_ASSERT_FLOAT_WITHIN(1e-5f, 0.0f, off.delayS[0]);
}

void test_shaped_move_monotonic_and_conserves_steps() {
  const long totalSteps = 3280L;  // 72 deg on 16,400 usteps/rev turntable
  const float spd = 16400.0f / 360.0f;
  ShaperKernel zvd = computeShaperKernel(SHAPER_ZVD, 4.0f, 0.05f);
  ShapedMovePlan plan = planShapedMove(totalSteps, spd, 35.0f, 65.0f, zvd);
  TEST_ASSERT_TRUE(plan.valid);
  TEST_ASSERT_TRUE(plan.totalDurationS > plan.baseDurationS);

  float prev = 0.0f;
  for (int i = 0; i <= 400; ++i) {
    float t = (plan.totalDurationS * static_cast<float>(i)) / 400.0f;
    float cur = evaluateShapedSteps(plan, t);
    TEST_ASSERT_TRUE(cur >= prev - 1e-3f);
    TEST_ASSERT_TRUE(cur <= static_cast<float>(totalSteps) + 1e-3f);
    prev = cur;
  }
  TEST_ASSERT_FLOAT_WITHIN(1e-2f, static_cast<float>(totalSteps), evaluateShapedSteps(plan, plan.totalDurationS));
}

void test_shapers_suppress_residual_vibration_at_nominal_and_off_frequency() {
  const float f0 = 4.0f;
  const float zeta = 0.05f;
  const long totalSteps = 3280L;
  const float spd = 16400.0f / 360.0f;

  // Shorter crisp ramp excites strong 4 Hz ringing when unshaped
  ShapedMovePlan unshaped = planShapedMove(totalSteps, spd, 90.0f, 900.0f, computeShaperKernel(SHAPER_NONE, 0.0f, zeta));
  ShapedMovePlan zvPlan = planShapedMove(totalSteps, spd, 90.0f, 900.0f, computeShaperKernel(SHAPER_ZV, f0, zeta));
  ShapedMovePlan zvdPlan = planShapedMove(totalSteps, spd, 90.0f, 900.0f, computeShaperKernel(SHAPER_ZVD, f0, zeta));
  ShapedMovePlan eiPlan = planShapedMove(totalSteps, spd, 90.0f, 900.0f, computeShaperKernel(SHAPER_EI, f0, zeta));

  float ampNone = simulateResidualVibration(unshaped, f0, zeta);
  float ampZv = simulateResidualVibration(zvPlan, f0, zeta);
  float ampZvd = simulateResidualVibration(zvdPlan, f0, zeta);
  TEST_ASSERT_TRUE(ampNone > 0.05f);
  TEST_ASSERT_TRUE((ampZv / ampNone) < 0.05f);   // >95% suppression at nominal f0
  TEST_ASSERT_TRUE((ampZvd / ampNone) < 0.05f);  // >95% suppression at nominal f0

  // Robustness test at ±15% frequency mismatch (3.4 Hz and 4.6 Hz)
  float fLo = f0 * 0.85f;
  float fHi = f0 * 1.15f;
  float ampNoneLo = simulateResidualVibration(unshaped, fLo, zeta);
  float ampNoneHi = simulateResidualVibration(unshaped, fHi, zeta);
  TEST_ASSERT_TRUE((simulateResidualVibration(zvdPlan, fLo, zeta) / ampNoneLo) < 0.15f);
  TEST_ASSERT_TRUE((simulateResidualVibration(zvdPlan, fHi, zeta) / ampNoneHi) < 0.15f);
  TEST_ASSERT_TRUE((simulateResidualVibration(eiPlan, fLo, zeta) / ampNoneLo) < 0.15f);
  TEST_ASSERT_TRUE((simulateResidualVibration(eiPlan, fHi, zeta) / ampNoneHi) < 0.15f);
}

int main() {
  UNITY_BEGIN();
  RUN_TEST(test_parse_and_sanitize_shaper_config);
  RUN_TEST(test_kernels_normalized_and_monotonic);
  RUN_TEST(test_shaped_move_monotonic_and_conserves_steps);
  RUN_TEST(test_shapers_suppress_residual_vibration_at_nominal_and_off_frequency);
  return UNITY_END();
}
