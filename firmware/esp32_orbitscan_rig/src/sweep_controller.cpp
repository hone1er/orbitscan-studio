// SPDX-License-Identifier: AGPL-3.0-or-later
#include "sweep_controller.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

namespace orbitscan {

static constexpr float kPiF = 3.14159265358979323846f;

bool isValidSweepId(const char* sweepId) {
  if (sweepId == nullptr) return false;
  size_t len = strlen(sweepId);
  if (len == 0U || len > SWEEP_ID_MAX_LEN) return false;
  for (size_t i = 0; i < len; i++) {
    char c = sweepId[i];
    bool ok = (c >= 'a' && c <= 'z') ||
              (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') ||
              c == '_' || c == '-';
    if (!ok) return false;
  }
  return true;
}

InterlockResult validateAndPlanSweep(const RigInterlockState& interlock,
                                     bool sweepAlreadyActive,
                                     const SweepRequest& req,
                                     float currentTtDeg,
                                     int motorType,
                                     SweepPlan* planOut) {
  // P0 SAFETY: Unhomed stepper lock (HTTP 409) before any sweep motion
  if (interlock.elevMode == 1 && !interlock.armHomed) {
    return {false, 409, "Elevation stepper is not homed — call POST /home before POST /sweep"};
  }
  // Busy lock (HTTP 409)
  if (sweepAlreadyActive || !isMotorIdle(interlock)) {
    return {false, 409, "Rig is busy — wait for active motion/sweep or call POST /stop"};
  }
  if (!isValidSweepId(req.sweepId)) {
    return {false, 400, "sweep_id must be 1..48 alphanumeric/'_'/'-' characters"};
  }
  if (!isfinite(currentTtDeg)) {
    return {false, 400, "Current turntable position is non-finite"};
  }
  if (!req.hasTargetTt && !req.hasDeltaTt) {
    return {false, 400, "Specify target_tt_deg or delta_tt_deg"};
  }
  if (req.hasTargetTt && req.hasDeltaTt) {
    return {false, 400, "Specify only one of target_tt_deg or delta_tt_deg"};
  }

  float deltaDeg = 0.0f;
  float targetDeg = currentTtDeg;
  if (req.hasDeltaTt) {
    if (!isfinite(req.deltaTtDeg)) {
      return {false, 400, "delta_tt_deg must be finite"};
    }
    deltaDeg = req.deltaTtDeg;
    targetDeg = currentTtDeg + deltaDeg;
  } else {
    if (!isfinite(req.targetTtDeg)) {
      return {false, 400, "target_tt_deg must be finite"};
    }
    targetDeg = req.targetTtDeg;
    deltaDeg = targetDeg - currentTtDeg;
  }

  if (deltaDeg < SWEEP_DELTA_MIN_DEG || deltaDeg > SWEEP_DELTA_MAX_DEG) {
    return {false, 400, "Sweep turntable delta must be within [-720, 720] deg"};
  }
  if (fabsf(deltaDeg) < 0.05f) {
    return {false, 400, "Sweep turntable delta must be non-zero (>= 0.05 deg)"};
  }
  if (targetDeg < TURNTABLE_MIN_DEG || targetDeg > TURNTABLE_MAX_DEG) {
    return {false, 400, "Sweep target_tt_deg exceeds turntable bounds"};
  }

  float clampedArmDeg = ARM_PARK_DEG;
  if (req.hasArmDeg) {
    if (!isfinite(req.armDeg)) {
      return {false, 400, "arm_deg must be finite"};
    }
    clampedArmDeg = req.armDeg;
    if (clampedArmDeg < ARM_MIN_DEG) clampedArmDeg = ARM_MIN_DEG;
    if (clampedArmDeg > ARM_MAX_DEG) clampedArmDeg = ARM_MAX_DEG;
  }

  float speedDegS = req.hasSpeed ? req.speedDegS : ((motorType == 0) ? 10.0f : 30.0f);
  if (!isfinite(speedDegS) || speedDegS < SWEEP_SPEED_MIN_DEG_S || speedDegS > SWEEP_SPEED_MAX_DEG_S) {
    return {false, 400, "speed_deg_s must be within [5, 90] deg/s"};
  }

  float accelDegS2 = req.hasAccel ? req.accelDegS2 : ((motorType == 0) ? 35.0f : 120.0f);
  if (!isfinite(accelDegS2) || accelDegS2 < SWEEP_ACCEL_MIN_DEG_S2 || accelDegS2 > SWEEP_ACCEL_MAX_DEG_S2) {
    return {false, 400, "accel_deg_s2 must be within [20, 360] deg/s^2"};
  }

  uint16_t udpPort = 0;
  if (req.hasUdpPort && req.udpPort != 0) {
    if (req.udpPort < static_cast<int32_t>(SWEEP_UDP_PORT_MIN) ||
        req.udpPort > static_cast<int32_t>(SWEEP_UDP_PORT_MAX)) {
      return {false, 400, "udp_port must be within [1024, 65535]"};
    }
    udpPort = static_cast<uint16_t>(req.udpPort);
  }

  if (planOut != nullptr) {
    SweepPlan plan = {};
    size_t idLen = strlen(req.sweepId);
    if (idLen > SWEEP_ID_MAX_LEN) idLen = SWEEP_ID_MAX_LEN;
    memcpy(plan.sweepId, req.sweepId, idLen);
    plan.sweepId[idLen] = '\0';
    plan.startTtDeg = currentTtDeg;
    plan.targetTtDeg = targetDeg;
    plan.deltaTtDeg = deltaDeg;
    plan.moveArm = req.hasArmDeg;
    plan.targetArmDeg = clampedArmDeg;
    plan.speedDegS = speedDegS;
    plan.accelDegS2 = accelDegS2;
    plan.udpPort = udpPort;
    *planOut = plan;
  }

  return {true, 200, nullptr};
}

SweepStepProfile computeSweepStepProfile(long doneSteps,
                                         long remSteps,
                                         long totalSteps,
                                         float cruiseDegS,
                                         float accelDegS2,
                                         float stepsPerDeg,
                                         int motorType,
                                         int dirSign) {
  float safeStepsPerDeg = (stepsPerDeg > 0.1f) ? stepsPerDeg : 45.5556f;
  float maxMotorSpeed = (motorType == 0) ? TT_28BYJ_V_CRUISE_DEG_S : SWEEP_SPEED_MAX_DEG_S;
  float vCruise = cruiseDegS;
  if (vCruise < SWEEP_SPEED_MIN_DEG_S) vCruise = SWEEP_SPEED_MIN_DEG_S;
  if (vCruise > maxMotorSpeed) vCruise = maxMotorSpeed;

  float vMinBase = (motorType == 0) ? TT_28BYJ_V_MIN_DEG_S : 10.0f;
  float vMin = (vCruise < vMinBase) ? vCruise : vMinBase;

  float aMax = accelDegS2;
  if (aMax < SWEEP_ACCEL_MIN_DEG_S2) aMax = SWEEP_ACCEL_MIN_DEG_S2;
  if (aMax > SWEEP_ACCEL_MAX_DEG_S2) aMax = SWEEP_ACCEL_MAX_DEG_S2;
  if (motorType == 0 && aMax > TT_28BYJ_A_MAX_DEG_S2) aMax = TT_28BYJ_A_MAX_DEG_S2;

  float vSq = vCruise * vCruise;
  if (vCruise > vMin && totalSteps > 2L) {
    // Smooth cosine-v^2 ramp reaching exact constant-velocity cruise across the middle plateau
    float rampMaxDeg = (kPiF * 0.25f) * (vCruise * vCruise - vMin * vMin) / aMax;
    long rampMaxSteps = lroundf(rampMaxDeg * safeStepsPerDeg);
    if (rampMaxSteps < 16L) rampMaxSteps = 16L;
    long halfTotal = totalSteps / 2L;
    long ramp = (halfTotal < rampMaxSteps) ? halfTotal : rampMaxSteps;
    float fracPeak = static_cast<float>(ramp) / static_cast<float>(rampMaxSteps);
    float vPeakSq = vMin * vMin + (vCruise * vCruise - vMin * vMin) * fracPeak;

    vSq = vPeakSq;
    if (ramp > 0L && doneSteps < ramp) {
      float u = static_cast<float>(doneSteps) / static_cast<float>(ramp);
      vSq = vMin * vMin + (vPeakSq - vMin * vMin) * (0.5f - 0.5f * cosf(u * kPiF));
    } else if (ramp > 0L && remSteps < ramp) {
      float u = static_cast<float>(remSteps) / static_cast<float>(ramp);
      vSq = vMin * vMin + (vPeakSq - vMin * vMin) * (0.5f - 0.5f * cosf(u * kPiF));
    }
  }

  float vMag = sqrtf(vSq > 0.25f ? vSq : 0.25f);
  float vStepsPerSec = vMag * safeStepsPerDeg;
  if (vStepsPerSec < 1.0f) vStepsPerSec = 1.0f;

  uint32_t intervalUs = static_cast<uint32_t>(1000000.0f / vStepsPerSec);
  uint32_t minUs = (motorType == 0) ? 1350U : 190U;
  uint32_t maxUs = 20000U;
  if (intervalUs < minUs) intervalUs = minUs;
  if (intervalUs > maxUs) intervalUs = maxUs;

  float signedVel = (dirSign < 0) ? -vMag : vMag;
  return {intervalUs, signedVel};
}

bool shouldEmitSweepBeacon(uint32_t lastBeaconMs, uint32_t nowMs) {
  return static_cast<uint32_t>(nowMs - lastBeaconMs) >= SWEEP_BEACON_PERIOD_MS;
}

size_t formatSweepBeaconJson(char* outBuf,
                             size_t outBufSize,
                             const char* sweepId,
                             uint32_t seq,
                             uint32_t tMs,
                             float ttDeg,
                             float armDeg,
                             float velDegS,
                             bool active) {
  if (outBuf == nullptr || outBufSize < 32U || !isValidSweepId(sweepId)) {
    return 0U;
  }
  float safeTt = isfinite(ttDeg) ? ttDeg : 0.0f;
  float safeArm = isfinite(armDeg) ? armDeg : 0.0f;
  float safeVel = (active && isfinite(velDegS)) ? velDegS : 0.0f;

  int n = snprintf(
      outBuf,
      outBufSize,
      "{\"v\":1,\"sweep_id\":\"%s\",\"seq\":%lu,\"t_ms\":%lu,"
      "\"tt_deg\":%.2f,\"arm_deg\":%.2f,\"vel_deg_s\":%.2f,\"active\":%s}",
      sweepId,
      static_cast<unsigned long>(seq),
      static_cast<unsigned long>(tMs),
      static_cast<double>(safeTt),
      static_cast<double>(safeArm),
      static_cast<double>(safeVel),
      active ? "true" : "false");

  if (n <= 0 || static_cast<size_t>(n) >= outBufSize || static_cast<size_t>(n) > SWEEP_BEACON_MAX_BYTES) {
    outBuf[0] = '\0';
    return 0U;
  }
  return static_cast<size_t>(n);
}

InterlockResult validateAndStartLedSequence(const LedSequenceRequest& req,
                                            uint32_t nowMs,
                                            LedSequenceState* stateOut,
                                            uint8_t* initialMaskOut) {
  if (req.maskCount == 0U || req.maskCount > LED_SEQ_MAX_MASKS) {
    return {false, 400, "masks must contain 1..16 entries"};
  }
  for (size_t i = 0; i < req.maskCount; i++) {
    if (req.masks[i] > 15U) {
      return {false, 400, "Each LED mask must be within 0..15"};
    }
    if (req.oneHot && !isOneHotLedMask(req.masks[i])) {
      return {false, 400, "one_hot mode requires popcount(mask) <= 1 (allowed: 0, 1, 2, 4, 8)"};
    }
  }
  if (req.dwellMs < static_cast<int32_t>(LED_SEQ_DWELL_MIN_MS) ||
      req.dwellMs > static_cast<int32_t>(LED_SEQ_DWELL_MAX_MS)) {
    return {false, 400, "dwell_ms must be within [15, 2000]"};
  }
  if (req.settleMs < 0 || req.settleMs > static_cast<int32_t>(LED_SEQ_SETTLE_MAX_MS)) {
    return {false, 400, "settle_ms must be within [0, 500]"};
  }
  if (req.repeat < static_cast<int32_t>(LED_SEQ_REPEAT_MIN) ||
      req.repeat > static_cast<int32_t>(LED_SEQ_REPEAT_MAX)) {
    return {false, 400, "repeat must be within [1, 4]"};
  }

  uint64_t stepMs = static_cast<uint64_t>(req.dwellMs) + static_cast<uint64_t>(req.settleMs);
  uint64_t totalMs = static_cast<uint64_t>(req.maskCount) * static_cast<uint64_t>(req.repeat) * stepMs;
  if (totalMs == 0ULL || totalMs > static_cast<uint64_t>(LED_SEQ_MAX_TOTAL_MS)) {
    return {false, 400, "Total LED sequence duration exceeds 10000 ms limit"};
  }

  if (stateOut != nullptr) {
    LedSequenceState st = {};
    st.phase = LED_SEQ_DWELL;
    st.maskCount = static_cast<uint8_t>(req.maskCount);
    for (size_t i = 0; i < req.maskCount; i++) {
      st.masks[i] = req.masks[i] & 0x0FU;
    }
    st.dwellMs = static_cast<uint32_t>(req.dwellMs);
    st.settleMs = static_cast<uint32_t>(req.settleMs);
    st.repeat = static_cast<uint8_t>(req.repeat);
    st.currentRepeat = 0U;
    st.currentStep = 0U;
    st.startMs = nowMs;
    st.phaseStartMs = nowMs;
    st.maxTotalMs = static_cast<uint32_t>(totalMs);
    *stateOut = st;
  }
  if (initialMaskOut != nullptr) {
    *initialMaskOut = req.masks[0] & 0x0FU;
  }
  return {true, 200, nullptr};
}

bool stepLedSequence(LedSequenceState& state,
                     uint32_t nowMs,
                     uint8_t* maskOut,
                     bool* maskChangedOut) {
  if (maskChangedOut != nullptr) *maskChangedOut = false;
  if (state.phase == LED_SEQ_IDLE) {
    if (maskOut != nullptr) *maskOut = 0x00U;
    return false;
  }

  // Hard safety timeout: never allow LEDs to remain energized beyond maxTotalMs (<= 10000 ms)
  uint32_t totalElapsed = static_cast<uint32_t>(nowMs - state.startMs);
  if (totalElapsed >= state.maxTotalMs || state.maxTotalMs > LED_SEQ_MAX_TOTAL_MS) {
    state.phase = LED_SEQ_IDLE;
    if (maskOut != nullptr) *maskOut = 0x00U;
    if (maskChangedOut != nullptr) *maskChangedOut = true;
    return false;
  }

  uint32_t phaseElapsed = static_cast<uint32_t>(nowMs - state.phaseStartMs);
  if (state.phase == LED_SEQ_DWELL) {
    if (phaseElapsed < state.dwellMs) {
      if (maskOut != nullptr) *maskOut = state.masks[state.currentStep];
      return true;
    }
    if (state.settleMs > 0U) {
      state.phase = LED_SEQ_SETTLE;
      state.phaseStartMs = nowMs;
      if (maskOut != nullptr) *maskOut = 0x00U;
      if (maskChangedOut != nullptr) *maskChangedOut = true;
      return true;
    }
    // No settle period -> advance straight to next mask/repeat
    state.currentStep++;
    if (state.currentStep >= state.maskCount) {
      state.currentStep = 0U;
      state.currentRepeat++;
    }
    if (state.currentRepeat >= state.repeat) {
      state.phase = LED_SEQ_IDLE;
      if (maskOut != nullptr) *maskOut = 0x00U;
      if (maskChangedOut != nullptr) *maskChangedOut = true;
      return false;
    }
    state.phaseStartMs = nowMs;
    if (maskOut != nullptr) *maskOut = state.masks[state.currentStep];
    if (maskChangedOut != nullptr) *maskChangedOut = true;
    return true;
  }

  // LED_SEQ_SETTLE
  if (phaseElapsed < state.settleMs) {
    if (maskOut != nullptr) *maskOut = 0x00U;
    return true;
  }
  state.currentStep++;
  if (state.currentStep >= state.maskCount) {
    state.currentStep = 0U;
    state.currentRepeat++;
  }
  if (state.currentRepeat >= state.repeat) {
    state.phase = LED_SEQ_IDLE;
    if (maskOut != nullptr) *maskOut = 0x00U;
    if (maskChangedOut != nullptr) *maskChangedOut = true;
    return false;
  }
  state.phase = LED_SEQ_DWELL;
  state.phaseStartMs = nowMs;
  if (maskOut != nullptr) *maskOut = state.masks[state.currentStep];
  if (maskChangedOut != nullptr) *maskChangedOut = true;
  return true;
}

uint8_t abortLedSequence(LedSequenceState& state) {
  state.phase = LED_SEQ_IDLE;
  state.maskCount = 0U;
  state.currentRepeat = 0U;
  state.currentStep = 0U;
  return 0x00U;
}

}  // namespace orbitscan
