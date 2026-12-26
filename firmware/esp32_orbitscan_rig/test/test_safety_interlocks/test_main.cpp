// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Host Unit Tests for OrbitScan AutoRig Hardware Safety Interlocks ([env:native]).
 */

#include <math.h>
#include <string.h>
#include <unity.h>

#include "config.h"
#include "safety_interlocks.h"
#include "sweep_controller.h"

using namespace orbitscan;

void setUp() {}
void tearDown() {}

void test_boot_en_pins_default_high() {
  BootPinDefaults defaults = getBootPinDefaults();
  TEST_ASSERT_EQUAL_INT(23, defaults.tmcEnPin);
  TEST_ASSERT_TRUE(defaults.tmcEnHigh);
  TEST_ASSERT_EQUAL_INT(13, defaults.elevEnPin);
  TEST_ASSERT_TRUE(defaults.elevEnHigh);
  TEST_ASSERT_TRUE(defaults.ledsOff);

  RigInterlockState state{};
  state.armHomed = true;
  state.stepperMoving = true;
  state.armMoving = true;
  state.homePhase = HOME_SEEK_SWITCH;
  state.elevProbeActive = true;
  state.tmcEnHigh = false;
  state.elevEnHigh = false;

  resetToBootSafeState(state);
  TEST_ASSERT_TRUE(state.tmcEnHigh);
  TEST_ASSERT_TRUE(state.elevEnHigh);
  TEST_ASSERT_FALSE(state.armHomed);
  TEST_ASSERT_TRUE(isMotorIdle(state));
}

void test_unhomed_stepper_returns_409() {
  RigInterlockState state{};
  resetToBootSafeState(state);
  state.elevMode = 1;  // AutoRig XL planetary stepper
  state.elevationGearRatio = 20.0f;
  state.armHomed = false;

  InterlockResult blocked = checkArmMoveAllowed(state);
  TEST_ASSERT_FALSE(blocked.allowed);
  TEST_ASSERT_EQUAL_INT(409, blocked.httpStatus);
  TEST_ASSERT_NOT_NULL(blocked.error);

  // Once homed, arm_deg moves are permitted
  state.armHomed = true;
  InterlockResult ok = checkArmMoveAllowed(state);
  TEST_ASSERT_TRUE(ok.allowed);
  TEST_ASSERT_EQUAL_INT(200, ok.httpStatus);

  // Compact servo mode (elevMode=0) does not require stepper homing lock
  state.elevMode = 0;
  state.armHomed = false;
  InterlockResult servoOk = checkArmMoveAllowed(state);
  TEST_ASSERT_TRUE(servoOk.allowed);
  TEST_ASSERT_EQUAL_INT(200, servoOk.httpStatus);
}

void test_hardware_config_requires_confirm_hardware() {
  RigInterlockState state{};
  resetToBootSafeState(state);
  state.elevMode = 0;
  state.elevationGearRatio = 1.0f;
  state.elevDirInvert = false;

  // Reject missing/false confirm_hardware when switching to XL stepper mode
  InterlockResult noConfirm = checkHardwareConfigChange(state, 1, 20.0f, false, false);
  TEST_ASSERT_FALSE(noConfirm.allowed);
  TEST_ASSERT_EQUAL_INT(400, noConfirm.httpStatus);
  TEST_ASSERT_NOT_NULL(noConfirm.error);

  // Reject missing/false confirm_hardware when toggling elev_dir_invert
  InterlockResult noConfirmInvert = checkHardwareConfigChange(state, 0, 1.0f, true, false);
  TEST_ASSERT_FALSE(noConfirmInvert.allowed);
  TEST_ASSERT_EQUAL_INT(400, noConfirmInvert.httpStatus);

  // Allow when confirm_hardware == true
  InterlockResult confirmed = checkHardwareConfigChange(state, 1, 20.0f, true, true);
  TEST_ASSERT_TRUE(confirmed.allowed);
  TEST_ASSERT_EQUAL_INT(200, confirmed.httpStatus);

  // No-op (identical drive settings) allowed even when confirm_hardware == false
  InterlockResult noop = checkHardwareConfigChange(state, 0, 1.0f, false, false);
  TEST_ASSERT_TRUE(noop.allowed);
  TEST_ASSERT_EQUAL_INT(200, noop.httpStatus);
}

void test_arm_probe_enforces_direction_and_cumulative_limits() {
  RigInterlockState state{};
  resetToBootSafeState(state);
  state.elevMode = 1;
  state.elevationGearRatio = 20.0f;
  state.armHomed = false;

  // Cannot combine arm_probe_deg and arm_deg in the same /move request
  InterlockResult combo = checkMoveRequestCombination(true, true);
  TEST_ASSERT_FALSE(combo.allowed);
  TEST_ASSERT_EQUAL_INT(400, combo.httpStatus);

  // Valid -2.0 deg pre-home direction probe passes
  InterlockResult probeNeg2 = checkArmProbeAllowed(state, -2.0f);
  TEST_ASSERT_TRUE(probeNeg2.allowed);
  TEST_ASSERT_EQUAL_INT(200, probeNeg2.httpStatus);

  // Out-of-bounds single probe (> +3.0 or < -3.0 or NaN) rejected
  TEST_ASSERT_FALSE(checkArmProbeAllowed(state, 3.1f).allowed);
  TEST_ASSERT_EQUAL_INT(400, checkArmProbeAllowed(state, 3.1f).httpStatus);
  TEST_ASSERT_FALSE(checkArmProbeAllowed(state, -3.5f).allowed);
  TEST_ASSERT_FALSE(checkArmProbeAllowed(state, NAN).allowed);

  // Cumulative +/-6.0 deg net probe limit enforced
  float spd = computeElevStepsPerDeg(state.elevationGearRatio, state.elevMode);
  state.elevNetProbeSteps = lroundf(5.0f * spd);
  InterlockResult exceedsNet = checkArmProbeAllowed(state, 1.5f);
  TEST_ASSERT_FALSE(exceedsNet.allowed);
  TEST_ASSERT_EQUAL_INT(400, exceedsNet.httpStatus);

  // Moving back toward zero is still allowed
  InterlockResult backTowardZero = checkArmProbeAllowed(state, -2.0f);
  TEST_ASSERT_TRUE(backTowardZero.allowed);

  // Already homed -> 409 Conflict
  state.armHomed = true;
  InterlockResult alreadyHomed = checkArmProbeAllowed(state, -2.0f);
  TEST_ASSERT_FALSE(alreadyHomed.allowed);
  TEST_ASSERT_EQUAL_INT(409, alreadyHomed.httpStatus);

  // Servo mode -> 400 Bad Request
  state.elevMode = 0;
  state.armHomed = false;
  InterlockResult servoProbe = checkArmProbeAllowed(state, -2.0f);
  TEST_ASSERT_FALSE(servoProbe.allowed);
  TEST_ASSERT_EQUAL_INT(400, servoProbe.httpStatus);
}

void test_stop_holds_elev_en_active() {
  RigInterlockState state{};
  resetToBootSafeState(state);
  state.elevMode = 1;  // XL planetary stepper
  state.stepperMoving = true;
  state.armMoving = true;
  state.homePhase = HOME_SEEK_SWITCH;
  state.elevProbeActive = true;
  state.tmcEnHigh = false;
  state.elevEnHigh = false;

  TEST_ASSERT_FALSE(isMotorIdle(state));

  StopAction action = applyEmergencyStop(state);
  TEST_ASSERT_TRUE(action.stopTurntable);
  TEST_ASSERT_TRUE(action.releaseTurntableCoils);
  TEST_ASSERT_TRUE(action.stopElevationMotion);
  // CRITICAL: ELEV_EN MUST remain active (LOW => elevEnHigh == false) so XL arm never drops!
  TEST_ASSERT_TRUE(action.holdElevationEnable);
  TEST_ASSERT_TRUE(state.tmcEnHigh);
  TEST_ASSERT_FALSE(state.elevEnHigh);
  TEST_ASSERT_TRUE(isMotorIdle(state));
}

void test_firmware_version_matches_0_2_0() {
  TEST_ASSERT_EQUAL_STRING("0.2.0", ORBITSCAN_FW_VERSION);
  TEST_ASSERT_EQUAL_STRING("0.2.0", FW_VERSION);
}

void test_lcd_line_sanitizer_ascii_and_length() {
  char buf[17];
  sanitizeLcdLinePure("Arm 20\xC2\xB0\nOK", buf);
  TEST_ASSERT_EQUAL_UINT(16, strlen(buf));
  TEST_ASSERT_EQUAL_STRING("Arm 20   OK     ", buf);

  sanitizeLcdLinePure("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ", buf);
  TEST_ASSERT_EQUAL_STRING("0123456789ABCDEF", buf);
}

void test_sweep_unhomed_stepper_and_busy_return_409() {
  RigInterlockState state{};
  resetToBootSafeState(state);
  state.elevMode = 1;  // AutoRig XL planetary stepper
  state.elevationGearRatio = 20.0f;
  state.armHomed = false;

  SweepRequest req{};
  req.sweepId = "ring1_360";
  req.hasDeltaTt = true;
  req.deltaTtDeg = 360.0f;
  req.hasSpeed = true;
  req.speedDegS = 30.0f;
  req.hasAccel = true;
  req.accelDegS2 = 120.0f;
  req.hasUdpPort = true;
  req.udpPort = 9876;

  SweepPlan plan{};
  // Unhomed XL stepper -> HTTP 409
  InterlockResult unhomed = validateAndPlanSweep(state, false, req, 0.0f, 1, &plan);
  TEST_ASSERT_FALSE(unhomed.allowed);
  TEST_ASSERT_EQUAL_INT(409, unhomed.httpStatus);

  // Homed but already busy -> HTTP 409
  state.armHomed = true;
  state.stepperMoving = true;
  InterlockResult busy = validateAndPlanSweep(state, false, req, 0.0f, 1, &plan);
  TEST_ASSERT_FALSE(busy.allowed);
  TEST_ASSERT_EQUAL_INT(409, busy.httpStatus);

  // Sweep already active -> HTTP 409
  state.stepperMoving = false;
  InterlockResult activeDup = validateAndPlanSweep(state, true, req, 0.0f, 1, &plan);
  TEST_ASSERT_FALSE(activeDup.allowed);
  TEST_ASSERT_EQUAL_INT(409, activeDup.httpStatus);

  // Homed & idle -> HTTP 200 with exact plan
  InterlockResult ok = validateAndPlanSweep(state, false, req, 10.0f, 1, &plan);
  TEST_ASSERT_TRUE(ok.allowed);
  TEST_ASSERT_EQUAL_INT(200, ok.httpStatus);
  TEST_ASSERT_EQUAL_STRING("ring1_360", plan.sweepId);
  TEST_ASSERT_FLOAT_WITHIN(0.01f, 370.0f, plan.targetTtDeg);
  TEST_ASSERT_EQUAL_UINT16(9876, plan.udpPort);
}

void test_sweep_validation_bounds_and_ramp_profile() {
  RigInterlockState state{};
  resetToBootSafeState(state);
  state.elevMode = 1;
  state.armHomed = true;

  SweepRequest base{};
  base.sweepId = "sweep-01_ok";
  base.hasDeltaTt = true;
  base.deltaTtDeg = 360.0f;
  base.hasSpeed = true;
  base.speedDegS = 45.0f;
  base.hasAccel = true;
  base.accelDegS2 = 180.0f;
  base.hasUdpPort = true;
  base.udpPort = 12345;

  // Invalid sweep_id characters (quotes/spaces/slashes rejected)
  SweepRequest badId = base;
  badId.sweepId = "bad\"id";
  TEST_ASSERT_EQUAL_INT(400, validateAndPlanSweep(state, false, badId, 0.0f, 1, nullptr).httpStatus);
  badId.sweepId = "";
  TEST_ASSERT_EQUAL_INT(400, validateAndPlanSweep(state, false, badId, 0.0f, 1, nullptr).httpStatus);

  // Out-of-range delta (>720 deg), NaN, speed (<5 or >90), accel (<20 or >360), udp_port (<1024 or >65535)
  SweepRequest badDelta = base;
  badDelta.deltaTtDeg = 721.0f;
  TEST_ASSERT_EQUAL_INT(400, validateAndPlanSweep(state, false, badDelta, 0.0f, 1, nullptr).httpStatus);
  badDelta.deltaTtDeg = NAN;
  TEST_ASSERT_EQUAL_INT(400, validateAndPlanSweep(state, false, badDelta, 0.0f, 1, nullptr).httpStatus);

  SweepRequest badSpeed = base;
  badSpeed.speedDegS = 4.5f;
  TEST_ASSERT_EQUAL_INT(400, validateAndPlanSweep(state, false, badSpeed, 0.0f, 1, nullptr).httpStatus);
  badSpeed.speedDegS = 95.0f;
  TEST_ASSERT_EQUAL_INT(400, validateAndPlanSweep(state, false, badSpeed, 0.0f, 1, nullptr).httpStatus);

  SweepRequest badAccel = base;
  badAccel.accelDegS2 = 15.0f;
  TEST_ASSERT_EQUAL_INT(400, validateAndPlanSweep(state, false, badAccel, 0.0f, 1, nullptr).httpStatus);
  badAccel.accelDegS2 = 400.0f;
  TEST_ASSERT_EQUAL_INT(400, validateAndPlanSweep(state, false, badAccel, 0.0f, 1, nullptr).httpStatus);

  SweepRequest badPort = base;
  badPort.udpPort = 80;
  TEST_ASSERT_EQUAL_INT(400, validateAndPlanSweep(state, false, badPort, 0.0f, 1, nullptr).httpStatus);
  badPort.udpPort = 70000;
  TEST_ASSERT_EQUAL_INT(400, validateAndPlanSweep(state, false, badPort, 0.0f, 1, nullptr).httpStatus);

  // arm_deg clamped safely to [ARM_MIN_DEG, ARM_MAX_DEG]
  SweepRequest withArm = base;
  withArm.hasArmDeg = true;
  withArm.armDeg = 85.0f;
  SweepPlan plan{};
  TEST_ASSERT_TRUE(validateAndPlanSweep(state, false, withArm, 0.0f, 1, &plan).allowed);
  TEST_ASSERT_TRUE(plan.moveArm);
  TEST_ASSERT_FLOAT_WITHIN(0.01f, ARM_MAX_DEG, plan.targetArmDeg);

  // Smooth cosine/trapezoidal constant-velocity ramp check (NEMA17 45.556 steps/deg, 360 deg = 16400 steps)
  float spd = STEPS_PER_REV_NEMA17 / 360.0f;
  long total = 16400L;
  SweepStepProfile pStart = computeSweepStepProfile(0L, total, total, 45.0f, 180.0f, spd, 1, 1);
  SweepStepProfile pMid = computeSweepStepProfile(total / 2L, total / 2L, total, 45.0f, 180.0f, spd, 1, 1);
  SweepStepProfile pEnd = computeSweepStepProfile(total - 1L, 1L, total, 45.0f, 180.0f, spd, 1, 1);
  TEST_ASSERT_TRUE(pStart.velDegS < pMid.velDegS);
  TEST_ASSERT_FLOAT_WITHIN(0.25f, 45.0f, pMid.velDegS);
  TEST_ASSERT_TRUE(pEnd.velDegS < pMid.velDegS);
  TEST_ASSERT_TRUE(pMid.stepIntervalUs < pStart.stepIntervalUs);

  // 100 Hz UDP beacon formatting (<= 512 bytes)
  TEST_ASSERT_FALSE(shouldEmitSweepBeacon(1000U, 1009U));
  TEST_ASSERT_TRUE(shouldEmitSweepBeacon(1000U, 1010U));

  char beacon[SWEEP_BEACON_MAX_BYTES + 1];
  size_t len = formatSweepBeaconJson(beacon, sizeof(beacon), "sweep-01_ok", 42U, 12345U, 180.25f, 40.0f, 45.0f, true);
  TEST_ASSERT_TRUE(len > 20U && len <= SWEEP_BEACON_MAX_BYTES);
  TEST_ASSERT_NOT_NULL(strstr(beacon, "\"v\":1"));
  TEST_ASSERT_NOT_NULL(strstr(beacon, "\"sweep_id\":\"sweep-01_ok\""));
  TEST_ASSERT_NOT_NULL(strstr(beacon, "\"active\":true"));

  size_t lenEnd = formatSweepBeaconJson(beacon, sizeof(beacon), "sweep-01_ok", 43U, 12355U, 360.0f, 40.0f, 45.0f, false);
  TEST_ASSERT_TRUE(lenEnd > 20U && lenEnd <= SWEEP_BEACON_MAX_BYTES);
  TEST_ASSERT_NOT_NULL(strstr(beacon, "\"vel_deg_s\":0.00"));
  TEST_ASSERT_NOT_NULL(strstr(beacon, "\"active\":false"));
}

void test_led_sequence_validation_and_failsafe_off() {
  LedSequenceRequest req{};
  req.masks[0] = 1;
  req.masks[1] = 2;
  req.masks[2] = 4;
  req.masks[3] = 8;
  req.maskCount = 4;
  req.dwellMs = 100;
  req.settleMs = 25;
  req.repeat = 2;

  // Reject invalid bounds: empty masks, mask > 15, dwell < 15 / > 2000, settle > 500, repeat > 4, total > 10000 ms
  LedSequenceRequest bad = req;
  bad.maskCount = 0;
  TEST_ASSERT_EQUAL_INT(400, validateAndStartLedSequence(bad, 0U, nullptr, nullptr).httpStatus);
  bad = req;
  bad.masks[1] = 16;
  TEST_ASSERT_EQUAL_INT(400, validateAndStartLedSequence(bad, 0U, nullptr, nullptr).httpStatus);
  bad = req;
  bad.dwellMs = 10;
  TEST_ASSERT_EQUAL_INT(400, validateAndStartLedSequence(bad, 0U, nullptr, nullptr).httpStatus);
  bad = req;
  bad.settleMs = 501;
  TEST_ASSERT_EQUAL_INT(400, validateAndStartLedSequence(bad, 0U, nullptr, nullptr).httpStatus);
  bad = req;
  bad.repeat = 5;
  TEST_ASSERT_EQUAL_INT(400, validateAndStartLedSequence(bad, 0U, nullptr, nullptr).httpStatus);
  // Total duration > 10_000 ms (4 masks * 2 repeats * (1200 + 100) = 10400 ms) -> rejected
  bad = req;
  bad.dwellMs = 1200;
  bad.settleMs = 100;
  bad.repeat = 2;
  TEST_ASSERT_EQUAL_INT(400, validateAndStartLedSequence(bad, 0U, nullptr, nullptr).httpStatus);

  // Valid sequence progression + fail-safe 0x00 on finish
  LedSequenceState st{};
  uint8_t mask = 0xFF;
  TEST_ASSERT_TRUE(validateAndStartLedSequence(req, 1000U, &st, &mask).allowed);
  TEST_ASSERT_EQUAL_UINT8(1, mask);
  TEST_ASSERT_EQUAL_UINT8(LED_SEQ_DWELL, st.phase);

  bool changed = false;
  // Mid-dwell: still mask 1
  TEST_ASSERT_TRUE(stepLedSequence(st, 1050U, &mask, &changed));
  TEST_ASSERT_FALSE(changed);
  TEST_ASSERT_EQUAL_UINT8(1, mask);

  // Dwell ends at 1100 -> enters settle (0x00)
  TEST_ASSERT_TRUE(stepLedSequence(st, 1100U, &mask, &changed));
  TEST_ASSERT_TRUE(changed);
  TEST_ASSERT_EQUAL_UINT8(0x00, mask);
  TEST_ASSERT_EQUAL_UINT8(LED_SEQ_SETTLE, st.phase);

  // Settle ends at 1125 -> step 1 mask 2
  TEST_ASSERT_TRUE(stepLedSequence(st, 1125U, &mask, &changed));
  TEST_ASSERT_TRUE(changed);
  TEST_ASSERT_EQUAL_UINT8(2, mask);

  // Hard timeout at startMs + maxTotalMs (1000 + 1000 = 2000) -> immediately IDLE and 0x00!
  TEST_ASSERT_FALSE(stepLedSequence(st, 2000U, &mask, &changed));
  TEST_ASSERT_TRUE(changed);
  TEST_ASSERT_EQUAL_UINT8(0x00, mask);
  TEST_ASSERT_EQUAL_UINT8(LED_SEQ_IDLE, st.phase);

  // Abort on /stop forces 0x00
  TEST_ASSERT_TRUE(validateAndStartLedSequence(req, 5000U, &st, &mask).allowed);
  TEST_ASSERT_EQUAL_UINT8(0x00, abortLedSequence(st));
  TEST_ASSERT_EQUAL_UINT8(LED_SEQ_IDLE, st.phase);
}

void test_led_sequence_one_hot_default_and_override() {
  // Default oneHot == true accepts only popcount <= 1 (0, 1, 2, 4, 8)
  LedSequenceRequest req{};
  TEST_ASSERT_TRUE(req.oneHot);
  req.masks[0] = 0;
  req.masks[1] = 1;
  req.masks[2] = 2;
  req.masks[3] = 4;
  req.masks[4] = 8;
  req.maskCount = 5;
  req.dwellMs = 50;
  req.settleMs = 10;
  req.repeat = 1;
  LedSequenceState st{};
  uint8_t mask = 0xFF;
  TEST_ASSERT_TRUE(validateAndStartLedSequence(req, 100U, &st, &mask).allowed);
  TEST_ASSERT_EQUAL_UINT8(0, mask);

  // Every multi-LED mask (popcount >= 2) returns HTTP 400 when oneHot == true
  const uint8_t multiMasks[] = {3, 5, 6, 7, 9, 10, 11, 12, 13, 14, 15};
  for (size_t i = 0; i < sizeof(multiMasks); i++) {
    LedSequenceRequest bad = req;
    bad.masks[2] = multiMasks[i];
    InterlockResult r = validateAndStartLedSequence(bad, 100U, nullptr, nullptr);
    TEST_ASSERT_FALSE(r.allowed);
    TEST_ASSERT_EQUAL_INT(400, r.httpStatus);
  }

  // Explicit oneHot == false permits multi-LED masks within 0..15 while keeping total duration cap
  LedSequenceRequest multi = req;
  multi.oneHot = false;
  multi.masks[0] = 3;
  multi.masks[1] = 15;
  multi.maskCount = 2;
  TEST_ASSERT_TRUE(validateAndStartLedSequence(multi, 200U, &st, &mask).allowed);
  TEST_ASSERT_EQUAL_UINT8(3, mask);
}

void test_xl_turntable_motion_profile_gentler_than_compact() {
  RigInterlockState compactState{};
  compactState.elevMode = 0;
  compactState.elevationGearRatio = 1.0f;
  TEST_ASSERT_FALSE(isXlRigProfile(compactState));

  RigInterlockState xlStepper{};
  xlStepper.elevMode = 1;
  xlStepper.elevationGearRatio = 1.0f;
  TEST_ASSERT_TRUE(isXlRigProfile(xlStepper));

  RigInterlockState xlRatio{};
  xlRatio.elevMode = 0;
  xlRatio.elevationGearRatio = 20.0f;
  TEST_ASSERT_TRUE(isXlRigProfile(xlRatio));

  TurntableMotionLimits byj = getTurntableMotionLimits(0, true);
  TurntableMotionLimits compact = getTurntableMotionLimits(1, false);
  TurntableMotionLimits xl = getTurntableMotionLimits(1, true);

  TEST_ASSERT_FLOAT_WITHIN(0.01f, TT_28BYJ_V_CRUISE_DEG_S, byj.vCruiseDegS);
  TEST_ASSERT_EQUAL_UINT32(TT_28BYJ_MIN_STEP_US, byj.minStepIntervalUs);

  TEST_ASSERT_FLOAT_WITHIN(0.01f, TT_NEMA_V_CRUISE_DEG_S, compact.vCruiseDegS);
  TEST_ASSERT_FLOAT_WITHIN(0.01f, TT_NEMA_A_MAX_DEG_S2, compact.aMaxDegS2);
  TEST_ASSERT_EQUAL_UINT32(TT_NEMA_MIN_STEP_US, compact.minStepIntervalUs);

  TEST_ASSERT_FLOAT_WITHIN(0.01f, TT_NEMA_XL_V_MIN_DEG_S, xl.vMinDegS);
  TEST_ASSERT_FLOAT_WITHIN(0.01f, TT_NEMA_XL_V_CRUISE_DEG_S, xl.vCruiseDegS);
  TEST_ASSERT_FLOAT_WITHIN(0.01f, TT_NEMA_XL_A_MAX_DEG_S2, xl.aMaxDegS2);
  TEST_ASSERT_EQUAL_UINT32(TT_NEMA_XL_MIN_STEP_US, xl.minStepIntervalUs);

  TEST_ASSERT_TRUE(xl.vCruiseDegS < compact.vCruiseDegS);
  TEST_ASSERT_TRUE(xl.aMaxDegS2 < compact.aMaxDegS2);
  TEST_ASSERT_TRUE(xl.minStepIntervalUs > compact.minStepIntervalUs);
}

int main(int argc, char** argv) {
  (void)argc;
  (void)argv;
  UNITY_BEGIN();
  RUN_TEST(test_boot_en_pins_default_high);
  RUN_TEST(test_unhomed_stepper_returns_409);
  RUN_TEST(test_hardware_config_requires_confirm_hardware);
  RUN_TEST(test_arm_probe_enforces_direction_and_cumulative_limits);
  RUN_TEST(test_stop_holds_elev_en_active);
  RUN_TEST(test_firmware_version_matches_0_2_0);
  RUN_TEST(test_lcd_line_sanitizer_ascii_and_length);
  RUN_TEST(test_sweep_unhomed_stepper_and_busy_return_409);
  RUN_TEST(test_sweep_validation_bounds_and_ramp_profile);
  RUN_TEST(test_led_sequence_validation_and_failsafe_off);
  RUN_TEST(test_led_sequence_one_hot_default_and_override);
  RUN_TEST(test_xl_turntable_motion_profile_gentler_than_compact);
  return UNITY_END();
}
