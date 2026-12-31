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
#include "input_shaper.h"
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
extern orbitscan::InputShaperConfig g_inputShaper;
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
void goToStart();  // The table to its last full turn, and the arm home
void changeElevationDrive(int elevMode, float gearRatio, bool dirInvert);  // Only after checkHardwareConfigChange()
bool startArmProbe(float deltaDeg);
// followsKnob: someone is setting this angle with the knob, so the screen goes on showing it. For every other motion, the
// screen shows how to stop it. If that one comes while a motor follows the knob, it takes over.
static constexpr float ARM_SPEED_DEG_S = 24.0f;
bool startArmMove(float targetDeg, float degPerSec = ARM_SPEED_DEG_S, bool followsKnob = false);
void startTurntableMove(float targetDeg, bool followsKnob = false);
bool motorFollowsKnob();  // The one that moves, or is just about to
bool isSweepActive();
const char* currentSweepId();
bool isLedSequenceActive();
orbitscan::InterlockResult startContinuousSweep(const orbitscan::SweepRequest& req,
                                                IPAddress callerIp,
                                                orbitscan::SweepPlan* planOut = nullptr);
orbitscan::InterlockResult startLedSequence(const orbitscan::LedSequenceRequest& req);
void stopLedSequenceAndLedsOff();
void startScanAtRig(uint32_t pressMs);  // Asks OrbitScan Studio to start a scan, or to go on with the next ring
void stopAtRig(uint32_t pressMs);       // Stops the motors at once, and tells OrbitScan Studio
uint32_t askForPairingCode();           // Asks OrbitScan Studio, and returns the number of this request
void withdrawRequest(uint32_t number);  // Studio has not seen it yet, and it is not needed any more
bool studioIsKnown();                   // OrbitScan Studio has connected to this rig before
void emergencyStopImmediate();          // Everything stays where it is, and nothing starts again by itself
void zeroTurntablePosition();
