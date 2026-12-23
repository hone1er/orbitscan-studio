// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Host Unit Tests for OrbitScan AutoRig Hardware Safety Interlocks ([env:native]).
 */

#include <math.h>
#include <string.h>
#include <unity.h>

#include "config.h"
#include "safety_interlocks.h"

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
  return UNITY_END();
}
