// SPDX-License-Identifier: AGPL-3.0-or-later
#include "safety_interlocks.h"

#include <math.h>

namespace orbitscan {

BootPinDefaults getBootPinDefaults() {
  return BootPinDefaults{
      PIN_TMC_EN,
      true,  // GPIO 23 HIGH => TMC2209 #1 disabled
      PIN_ELEV_EN,
      true,  // GPIO 13 HIGH => TMC2209 #2 disabled
      true   // Photometric LEDs LOW (OFF)
  };
}

void resetToBootSafeState(RigInterlockState& state) {
  BootPinDefaults defaults = getBootPinDefaults();
  state.armHomed = false;
  state.stepperMoving = false;
  state.armMoving = false;
  state.homePhase = HOME_IDLE;
  state.elevProbeActive = false;
  state.elevNetProbeSteps = 0;
  state.tmcEnHigh = defaults.tmcEnHigh;
  state.elevEnHigh = defaults.elevEnHigh;
}

bool isMotorIdle(const RigInterlockState& state) {
  return !(state.stepperMoving || state.armMoving ||
           state.homePhase != HOME_IDLE || state.elevProbeActive);
}

bool isXlRigProfile(const RigInterlockState& state) {
  return (state.elevMode == 1 || state.elevationGearRatio >= 2.0f);
}

TurntableMotionLimits getTurntableMotionLimits(int motorType, bool xlProfile) {
  if (motorType == 0) {
    return TurntableMotionLimits{
        TT_28BYJ_V_MIN_DEG_S,
        TT_28BYJ_V_CRUISE_DEG_S,
        TT_28BYJ_A_MAX_DEG_S2,
        TT_28BYJ_MIN_STEP_US,
    };
  }
  if (xlProfile) {
    return TurntableMotionLimits{
        TT_NEMA_XL_V_MIN_DEG_S,
        TT_NEMA_XL_V_CRUISE_DEG_S,
        TT_NEMA_XL_A_MAX_DEG_S2,
        TT_NEMA_XL_MIN_STEP_US,
    };
  }
  return TurntableMotionLimits{
      TT_NEMA_V_MIN_DEG_S,
      TT_NEMA_V_CRUISE_DEG_S,
      TT_NEMA_A_MAX_DEG_S2,
      TT_NEMA_MIN_STEP_US,
  };
}

float clampElevationGearRatioValue(float ratio, int elevMode) {
  if (!isfinite(ratio)) {
    return (elevMode == 1) ? ELEV_DEFAULT_XL_RATIO : 1.0f;
  }
  if (ratio < ELEV_GEAR_RATIO_MIN) return ELEV_GEAR_RATIO_MIN;
  if (ratio > ELEV_GEAR_RATIO_MAX) return ELEV_GEAR_RATIO_MAX;
  return ratio;
}

float computeElevStepsPerDeg(float gearRatio, int elevMode) {
  // 1.8 deg NEMA 17 (200 full steps/rev) x 1/16 TMC2209 microstepping = 3200 microsteps/motor rev
  return (3200.0f * clampElevationGearRatioValue(gearRatio, elevMode)) / 360.0f;
}

InterlockResult checkMoveRequestCombination(bool wantsArm, bool wantsProbe) {
  if (wantsArm && wantsProbe) {
    return InterlockResult{
        false,
        400,
        "Cannot combine arm_probe_deg and arm_deg in the same request",
    };
  }
  return InterlockResult{true, 200, nullptr};
}

InterlockResult checkArmMoveAllowed(const RigInterlockState& state) {
  if (state.elevMode == 1 && !state.armHomed) {
    return InterlockResult{
        false,
        409,
        "Elevation stepper not homed — run POST /home before moving arm_deg",
    };
  }
  return InterlockResult{true, 200, nullptr};
}

InterlockResult checkArmProbeAllowed(const RigInterlockState& state, float probeDeg) {
  if (state.elevMode != 1) {
    return InterlockResult{
        false,
        400,
        "arm_probe_deg is only supported when elev_mode is stepper",
    };
  }
  if (state.armHomed) {
    return InterlockResult{
        false,
        409,
        "Arm is already homed — use arm_deg instead of arm_probe_deg",
    };
  }
  if (!isfinite(probeDeg) || probeDeg < -ELEV_PROBE_SINGLE_MAX_DEG ||
      probeDeg > ELEV_PROBE_SINGLE_MAX_DEG) {
    return InterlockResult{
        false,
        400,
        "arm_probe_deg must be between -3.0 and +3.0 degrees",
    };
  }
  float spd = computeElevStepsPerDeg(state.elevationGearRatio, state.elevMode);
  if (spd < 1.0f) spd = 1.0f;
  float projectedNetDeg = (static_cast<float>(state.elevNetProbeSteps) / spd) + probeDeg;
  if (fabsf(projectedNetDeg) > (ELEV_PROBE_NET_MAX_DEG + 0.01f)) {
    return InterlockResult{
        false,
        400,
        "Cumulative unhomed probe limit (+/-6.0 deg) exceeded — run POST /home",
    };
  }
  return InterlockResult{true, 200, nullptr};
}

bool isDriveChangeRequested(const RigInterlockState& state,
                            int requestedElevMode,
                            float requestedRatio,
                            bool requestedDirInvert) {
  return (requestedElevMode != state.elevMode) ||
         (fabsf(requestedRatio - state.elevationGearRatio) > 0.001f) ||
         (requestedDirInvert != state.elevDirInvert);
}

InterlockResult checkHardwareConfigChange(const RigInterlockState& state,
                                          int requestedElevMode,
                                          float requestedRatio,
                                          bool requestedDirInvert,
                                          bool confirmHardware) {
  if (!isDriveChangeRequested(state, requestedElevMode, requestedRatio, requestedDirInvert)) {
    return InterlockResult{true, 200, nullptr};
  }
  if (!confirmHardware) {
    return InterlockResult{
        false,
        400,
        "Changing elev_mode, elevation_gear_ratio, or elev_dir_invert requires confirm_hardware:true (verify physical elevation drive & direction match)",
    };
  }
  return InterlockResult{true, 200, nullptr};
}

StopAction applyEmergencyStop(RigInterlockState& state) {
  state.stepperMoving = false;
  state.armMoving = false;
  state.homePhase = HOME_IDLE;
  state.elevProbeActive = false;
  state.tmcEnHigh = true;  // Cut turntable TMC2209 coils (GPIO 23 HIGH)
  // CRITICAL SAFETY INTERLOCK:
  // In XL planetary stepper mode, NEVER raise PIN_ELEV_EN (GPIO 13) on /stop!
  // Holding ELEV_EN LOW keeps holding torque so the 415 mm arm never drops or back-drives.
  bool holdElev = (state.elevMode == 1);
  if (holdElev) {
    state.elevEnHigh = false;
  }
  return StopAction{
      true,      // stopTurntable
      true,      // releaseTurntableCoils
      true,      // stopElevationMotion
      holdElev,  // holdElevationEnable
  };
}

void sanitizeLcdLinePure(const char* src, char dst[17]) {
  size_t outIdx = 0;
  if (src != nullptr) {
    for (size_t i = 0; src[i] != '\0' && outIdx < 16; i++) {
      uint8_t c = static_cast<uint8_t>(src[i]);
      dst[outIdx++] = (c >= 0x20 && c <= 0x7E) ? static_cast<char>(c) : ' ';
    }
  }
  while (outIdx < 16) {
    dst[outIdx++] = ' ';
  }
  dst[16] = '\0';
}

}  // namespace orbitscan
