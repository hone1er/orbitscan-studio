// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Pure C++ Continuous Sweep Planner, 100 Hz UDP Angle Beacon Formatter, and
 * Non-Blocking 4-LED Photometric Strobe State Machine (zero Arduino dependencies).
 *
 * Compiled identically into both [env:esp32dev] and [env:native] host unit tests.
 */

#pragma once

#include <stddef.h>
#include <stdint.h>

#include "config.h"
#include "safety_interlocks.h"

namespace orbitscan {

static constexpr size_t SWEEP_ID_MAX_LEN = 48U;
static constexpr float SWEEP_DELTA_MIN_DEG = -720.0f;
static constexpr float SWEEP_DELTA_MAX_DEG = 720.0f;
static constexpr float SWEEP_SPEED_MIN_DEG_S = 5.0f;
static constexpr float SWEEP_SPEED_MAX_DEG_S = 90.0f;
static constexpr float SWEEP_ACCEL_MIN_DEG_S2 = 20.0f;
static constexpr float SWEEP_ACCEL_MAX_DEG_S2 = 360.0f;
static constexpr uint16_t SWEEP_UDP_PORT_MIN = 1024U;
static constexpr uint16_t SWEEP_UDP_PORT_MAX = 65535U;
static constexpr uint32_t SWEEP_BEACON_PERIOD_MS = 10U;  // 100 Hz
static constexpr size_t SWEEP_BEACON_MAX_BYTES = 512U;

static constexpr size_t LED_SEQ_MAX_MASKS = 16U;
static constexpr uint32_t LED_SEQ_DWELL_MIN_MS = 15U;
static constexpr uint32_t LED_SEQ_DWELL_MAX_MS = 2000U;
static constexpr uint32_t LED_SEQ_SETTLE_MAX_MS = 500U;
static constexpr uint8_t LED_SEQ_REPEAT_MIN = 1U;
static constexpr uint8_t LED_SEQ_REPEAT_MAX = 4U;
static constexpr uint32_t LED_SEQ_MAX_TOTAL_MS = 10000U;

enum SweepPhase : uint8_t {
  SWEEP_IDLE = 0,
  SWEEP_POSITIONING_ARM = 1,
  SWEEP_RUNNING = 2
};

struct SweepRequest {
  const char* sweepId = nullptr;
  bool hasTargetTt = false;
  float targetTtDeg = 0.0f;
  bool hasDeltaTt = false;
  float deltaTtDeg = 0.0f;
  bool hasArmDeg = false;
  float armDeg = ARM_PARK_DEG;
  bool hasSpeed = false;
  float speedDegS = 30.0f;
  bool hasAccel = false;
  float accelDegS2 = 120.0f;
  bool hasUdpPort = false;
  int32_t udpPort = 0;
};

struct SweepPlan {
  char sweepId[SWEEP_ID_MAX_LEN + 1] = {0};
  float startTtDeg = 0.0f;
  float targetTtDeg = 0.0f;
  float deltaTtDeg = 0.0f;
  bool moveArm = false;
  float targetArmDeg = ARM_PARK_DEG;
  float speedDegS = 30.0f;
  float accelDegS2 = 120.0f;
  uint16_t udpPort = 0;
};

struct SweepRuntimeState {
  SweepPhase phase = SWEEP_IDLE;
  SweepPlan plan = {};
  uint32_t beaconSeq = 0;
  uint32_t lastBeaconMs = 0;
  uint32_t startMs = 0;
  float currentVelDegS = 0.0f;
};

struct SweepStepProfile {
  uint32_t stepIntervalUs;
  float velDegS;
};

enum LedSeqPhase : uint8_t {
  LED_SEQ_IDLE = 0,
  LED_SEQ_DWELL = 1,
  LED_SEQ_SETTLE = 2
};

struct LedSequenceRequest {
  uint8_t masks[LED_SEQ_MAX_MASKS] = {0};
  size_t maskCount = 0;
  int32_t dwellMs = 100;
  int32_t settleMs = 0;
  int32_t repeat = 1;
  bool oneHot = true;
};

inline bool isOneHotLedMask(uint8_t mask) {
  return mask <= 15U && ((mask & static_cast<uint8_t>(mask - 1U)) == 0U);
}

struct LedSequenceState {
  LedSeqPhase phase = LED_SEQ_IDLE;
  uint8_t masks[LED_SEQ_MAX_MASKS] = {0};
  uint8_t maskCount = 0;
  uint32_t dwellMs = 0;
  uint32_t settleMs = 0;
  uint8_t repeat = 1;
  uint8_t currentRepeat = 0;
  uint8_t currentStep = 0;
  uint32_t startMs = 0;
  uint32_t phaseStartMs = 0;
  uint32_t maxTotalMs = 0;
};

bool isValidSweepId(const char* sweepId);

InterlockResult validateAndPlanSweep(const RigInterlockState& interlock,
                                     bool sweepAlreadyActive,
                                     const SweepRequest& req,
                                     float currentTtDeg,
                                     int motorType,
                                     SweepPlan* planOut);

SweepStepProfile computeSweepStepProfile(long doneSteps,
                                         long remSteps,
                                         long totalSteps,
                                         float cruiseDegS,
                                         float accelDegS2,
                                         float stepsPerDeg,
                                         int motorType,
                                         int dirSign);

bool shouldEmitSweepBeacon(uint32_t lastBeaconMs, uint32_t nowMs);

size_t formatSweepBeaconJson(char* outBuf,
                             size_t outBufSize,
                             const char* sweepId,
                             uint32_t seq,
                             uint32_t tMs,
                             float ttDeg,
                             float armDeg,
                             float velDegS,
                             bool active);

InterlockResult validateAndStartLedSequence(const LedSequenceRequest& req,
                                            uint32_t nowMs,
                                            LedSequenceState* stateOut,
                                            uint8_t* initialMaskOut);

bool stepLedSequence(LedSequenceState& state,
                     uint32_t nowMs,
                     uint8_t* maskOut,
                     bool* maskChangedOut);

uint8_t abortLedSequence(LedSequenceState& state);

}  // namespace orbitscan
