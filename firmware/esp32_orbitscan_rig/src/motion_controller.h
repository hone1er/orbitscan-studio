// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Motion Controller, Hardware Pin Safety, Homing, S-Curve Ramping & Physical Button.
 */

#pragma once

#include <Arduino.h>
#include <IPAddress.h>
#include <atomic>
#include <stdint.h>

#include "config.h"
#include "safety_interlocks.h"
#include "sweep_controller.h"

// Shared state protected by FreeRTOS mutex (fixed char buffers -> zero heap churn under lock)
struct SharedState {
  char pendingAction[24];
  char authToken[96];
  char studioCallbackUrl[256];
  char studioOrigin[128];
};

extern SharedState g_shared;
extern orbitscan::RigInterlockState g_interlock;
extern int g_motorType;
extern uint8_t g_ledMask;
extern float g_armDeg;
extern float g_armTargetDeg;
extern long g_currSteps;
extern long g_targetSteps;
extern long g_elevCurrSteps;
extern long g_elevTargetSteps;
extern bool g_elevFirstHomePending;
extern std::atomic<uint32_t> g_buttonTriggerSeq;
extern bool g_buttonStableState;

void initStateMutex();
void lockState();
void unlockState();

float stepsPerRev();
float currentTurntableDeg();
const char* motorTypeName();
const char* elevModeName();
const char* rigProfileName();
float clampElevationGearRatio(float ratio);
float elevStepsPerDeg();
long elevMaxSteps();
int elevDirPinLevel(bool movingUp);
bool isHomeSwitchTriggered();
bool isMotionActive();

void initBootSafePins();
void applyLedMask(uint8_t mask);
void configureMotorPins();
void configureElevationPins();
void releaseStepperCoils();

void triggerStatusBlink(int flashes, unsigned long intervalMs = 110UL);
void updateStatusBlink();
void updateHomeSwitch();
void updateButton();
void updateMotion();

void startElevationHoming();
bool startArmProbe(float deltaDeg);
bool startArmMove(float targetDeg, float degPerSec = 24.0f);
void startTurntableMove(float targetDeg);
bool isSweepActive();
const char* currentSweepId();
bool isLedSequenceActive();
orbitscan::InterlockResult startContinuousSweep(const orbitscan::SweepRequest& req,
                                                IPAddress callerIp,
                                                orbitscan::SweepPlan* planOut = nullptr);
orbitscan::InterlockResult startLedSequence(const orbitscan::LedSequenceRequest& req);
void stopLedSequenceAndLedsOff();
void emergencyStopAndHomeServo();
void emergencyStopImmediate();
void zeroTurntablePosition();
