// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Pure Hardware Safety Interlocks State Machine (zero Arduino/ESP-IDF dependencies).
 *
 * Compiled identically into both the ESP32 firmware ([env:esp32dev]) and
 * PlatformIO host unit tests ([env:native]) so every safety rule is directly verified:
 *  - GPIO 23 (TMC2209 #1 EN) & GPIO 13 (TMC2209 #2 EN) default HIGH (disabled) at boot
 *  - Unhomed stepper elevation moves return HTTP 409 Conflict
 *  - Elevation drive/ratio/direction changes require confirm_hardware: true (HTTP 400 otherwise)
 *  - Pre-home arm_probe_deg enforces [-3.0, +3.0] deg per call and +/-6.0 deg net limits
 *  - Emergency /stop cuts turntable coils but keeps ELEV_EN active (never drops XL arm!)
 *  - Motor-idle gate prevents I2C LCD writes or unsafe transitions while stepping
 */

#pragma once

#include "config.h"

namespace orbitscan {

enum ElevHomePhase : uint8_t {
  HOME_IDLE = 0,
  HOME_SEEK_SWITCH = 1,
  HOME_BACKOFF = 2,
  HOME_FINE_SEEK = 3
};

struct BootPinDefaults {
  int tmcEnPin;
  bool tmcEnHigh;
  int elevEnPin;
  bool elevEnHigh;
  bool ledsOff;
};

struct InterlockResult {
  bool allowed;
  int httpStatus;
  const char* error;
};

struct StopAction {
  bool stopTurntable;
  bool releaseTurntableCoils;
  bool stopElevationMotion;
  bool holdElevationEnable;
};

struct TurntableMotionLimits {
  float vMinDegS;
  float vCruiseDegS;
  float aMaxDegS2;
  unsigned long minStepIntervalUs;
};

struct RigInterlockState {
  int elevMode = ORBITSCAN_DEFAULT_ELEV_MODE;
  float elevationGearRatio = ORBITSCAN_DEFAULT_ELEVATION_GEAR_RATIO;
  bool elevDirInvert = false;
  bool armHomed = false;
  bool stepperMoving = false;
  bool armMoving = false;
  ElevHomePhase homePhase = HOME_IDLE;
  bool elevProbeActive = false;
  long elevNetProbeSteps = 0;
  bool tmcEnHigh = true;   // Active-low enable: true == HIGH (disabled)
  bool elevEnHigh = true;  // Active-low enable: true == HIGH (disabled)
};

BootPinDefaults getBootPinDefaults();
void resetToBootSafeState(RigInterlockState& state);
bool isMotorIdle(const RigInterlockState& state);
bool isXlRigProfile(const RigInterlockState& state);
TurntableMotionLimits getTurntableMotionLimits(int motorType, bool xlProfile);

float clampElevationGearRatioValue(float ratio, int elevMode);
float computeElevStepsPerDeg(float gearRatio, int elevMode);

InterlockResult checkMoveRequestCombination(bool wantsArm, bool wantsProbe);
InterlockResult checkArmMoveAllowed(const RigInterlockState& state);
InterlockResult checkArmProbeAllowed(const RigInterlockState& state, float probeDeg);

bool isDriveChangeRequested(const RigInterlockState& state,
                            int requestedElevMode,
                            float requestedRatio,
                            bool requestedDirInvert);

InterlockResult checkHardwareConfigChange(const RigInterlockState& state,
                                          int requestedElevMode,
                                          float requestedRatio,
                                          bool requestedDirInvert,
                                          bool confirmHardware);

StopAction applyEmergencyStop(RigInterlockState& state);

void sanitizeLcdLinePure(const char* src, char dst[17]);

}  // namespace orbitscan
