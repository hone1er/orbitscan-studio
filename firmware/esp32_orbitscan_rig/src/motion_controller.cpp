// SPDX-License-Identifier: AGPL-3.0-or-later
#include "motion_controller.h"

#include <ArduinoJson.h>
#include <ESP32Servo.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <WiFiUdp.h>
#include <math.h>
#include <string.h>

#include "http_api.h"
#include "knob_ui.h"
#include "lcd_ui.h"

static Servo armServo;
static SemaphoreHandle_t g_stateMutex = nullptr;

SharedState g_shared = {{0}, {0}, {0}, {0}};
orbitscan::RigInterlockState g_interlock = {};
orbitscan::InputShaperConfig g_inputShaper = {};

int     g_motorType = ORBITSCAN_DEFAULT_MOTOR_TYPE;
uint8_t g_ledMask = 0x00;
float   g_armDeg = ARM_PARK_DEG;
float   g_armTargetDeg = ARM_PARK_DEG;
long    g_currSteps = 0;
long    g_targetSteps = 0;
long    g_elevCurrSteps = 0;
long    g_elevTargetSteps = 0;
bool    g_elevFirstHomePending = true;
std::atomic<uint32_t> g_buttonTriggerSeq{0};
bool    g_buttonStableState = true;

// Internal motion / debounce / blink runtime state
static bool          g_servoAttached = false;
static long          g_moveStartSteps = 0;
static unsigned long g_lastStepUs = 0;
static unsigned long g_ttNextStepIntervalUs = 1500UL;
static orbitscan::ShapedMovePlan g_ttShapedPlan = {};
static unsigned long g_ttMoveStartUs = 0;
static bool          g_followsKnob = false;  // The motion that goes on, or the last one
static bool          g_ttCoilHoldPending = false;
static unsigned long g_ttCoilReleaseAtMs = 0;

static float         g_armStartDeg = ARM_PARK_DEG;
static unsigned long g_armMoveStartMs = 0;
static unsigned long g_armMoveDurMs = 0;
static unsigned long g_lastServoWriteMs = 0;

static long          g_elevMoveStartSteps = 0;
static unsigned long g_elevLastStepUs = 0;
static orbitscan::ShapedMovePlan g_elevShapedPlan = {};
static unsigned long g_elevMoveStartUs = 0;
static long          g_homeStepsTaken = 0;
static long          g_homeMaxSteps = 0;
static long          g_homeBackoffTarget = 0;

static long          g_elevProbeStepsRemaining = 0;
static int           g_elevProbeDir = 0;

static bool          g_homeSwRawLast = true;
static bool          g_homeSwStable = true;
static unsigned long g_homeSwLastChangeMs = 0;

static bool          g_buttonRawLast = true;
static unsigned long g_buttonLastDebounceMs = 0;

static int           g_blinkTogglesRemaining = 0;
static unsigned long g_blinkIntervalMs = 120UL;
static unsigned long g_blinkLastMs = 0;
static bool          g_blinkPinState = false;

// Continuous sweep & 100 Hz UDP beacon + non-blocking 4-LED strobe state
static WiFiUDP                      g_sweepUdp;
static IPAddress                    g_sweepDestIp(0, 0, 0, 0);
static orbitscan::SweepRuntimeState g_sweep = {};
static orbitscan::LedSequenceState  g_ledSeq = {};

static const uint8_t HALF_STEP_SEQ[8][4] = {
    {1, 0, 0, 0}, {1, 1, 0, 0}, {0, 1, 0, 0}, {0, 1, 1, 0},
    {0, 0, 1, 0}, {0, 0, 1, 1}, {0, 0, 0, 1}, {1, 0, 0, 1},
};

struct CallbackPayload {
  char url[256];
  char token[96];
  char body[384];
};

void initStateMutex() {
  if (g_stateMutex == nullptr) {
    g_stateMutex = xSemaphoreCreateMutex();
  }
}

void lockState() {
  if (g_stateMutex != nullptr) {
    xSemaphoreTake(g_stateMutex, portMAX_DELAY);
  }
}

void unlockState() {
  if (g_stateMutex != nullptr) {
    xSemaphoreGive(g_stateMutex);
  }
}

float stepsPerRev() {
  return (g_motorType == 0) ? STEPS_PER_REV_28BYJ : STEPS_PER_REV_NEMA17;
}

float currentTurntableDeg() {
  return (static_cast<float>(g_currSteps) / stepsPerRev()) * 360.0f;
}

const char* motorTypeName() {
  return (g_motorType == 0) ? "28BYJ-48" : "NEMA17";
}

const char* elevModeName() {
  return (g_interlock.elevMode == 1) ? "stepper" : "servo";
}

const char* rigProfileName() {
  return (g_interlock.elevMode == 1 || g_interlock.elevationGearRatio >= 2.0f) ? "xl_450" : "compact";
}

float clampElevationGearRatio(float ratio) {
  return orbitscan::clampElevationGearRatioValue(ratio, g_interlock.elevMode);
}

float elevStepsPerDeg() {
  return orbitscan::computeElevStepsPerDeg(g_interlock.elevationGearRatio, g_interlock.elevMode);
}

long elevMaxSteps() {
  return max(1L, lroundf((ARM_MAX_DEG - ARM_MIN_DEG) * elevStepsPerDeg()));
}

int elevDirPinLevel(bool movingUp) {
  bool upLevel = g_interlock.elevDirInvert ? !ELEV_DIR_UP_IS_HIGH : ELEV_DIR_UP_IS_HIGH;
  return movingUp ? (upLevel ? HIGH : LOW) : (upLevel ? LOW : HIGH);
}

bool isHomeSwitchTriggered() {
  return !g_homeSwStable;  // Active-LOW (COM -> GND, NO -> GPIO 14)
}

bool isMotionActive() {
  return !orbitscan::isMotorIdle(g_interlock) || (g_sweep.phase != orbitscan::SWEEP_IDLE);
}

bool motorFollowsKnob() { return g_followsKnob; }

bool isSweepActive() {
  return g_sweep.phase != orbitscan::SWEEP_IDLE;
}

const char* currentSweepId() {
  return (g_sweep.phase != orbitscan::SWEEP_IDLE && g_sweep.plan.sweepId[0] != '\0')
      ? g_sweep.plan.sweepId
      : nullptr;
}

bool isLedSequenceActive() {
  return g_ledSeq.phase != orbitscan::LED_SEQ_IDLE;
}

void stopLedSequenceAndLedsOff() {
  uint8_t safeMask = orbitscan::abortLedSequence(g_ledSeq);
  applyLedMask(safeMask);
}

static void sendSweepBeaconPacket(bool active) {
  if (g_sweep.plan.udpPort == 0 || g_sweep.plan.sweepId[0] == '\0') {
    return;
  }
  if (g_sweepDestIp == IPAddress(0, 0, 0, 0)) {
    return;
  }
  if (!httpApiIsApMode() && WiFi.status() != WL_CONNECTED) {
    return;
  }
  char payload[orbitscan::SWEEP_BEACON_MAX_BYTES + 1];
  uint32_t nowMs = static_cast<uint32_t>(millis());
  g_sweep.beaconSeq++;
  size_t len = orbitscan::formatSweepBeaconJson(
      payload,
      sizeof(payload),
      g_sweep.plan.sweepId,
      g_sweep.beaconSeq,
      nowMs,
      currentTurntableDeg(),
      g_armDeg,
      active ? g_sweep.currentVelDegS : 0.0f,
      active);
  if (len > 0U) {
    if (g_sweepUdp.beginPacket(g_sweepDestIp, g_sweep.plan.udpPort) == 1) {
      g_sweepUdp.write(reinterpret_cast<const uint8_t*>(payload), len);
      g_sweepUdp.endPacket();
    }
  }
  g_sweep.lastBeaconMs = nowMs;
}

// The table is where it should be. A NEMA 17 holds it for a moment, until it has settled.
static void turntableArrived() {
  g_interlock.stepperMoving = false;
  if (g_sweep.phase == orbitscan::SWEEP_RUNNING) {
    g_sweep.currentVelDegS = 0.0f;
    sendSweepBeaconPacket(false);
    g_sweep.phase = orbitscan::SWEEP_IDLE;
  }
  if (g_motorType == 1) {
    g_ttCoilHoldPending = true;
    g_ttCoilReleaseAtMs = millis() + TT_NEMA_COIL_HOLD_MS;
  } else {
    releaseStepperCoils();
  }
}

// Before every motion, because the screen cannot change while a motor moves
static void prepareForMotion(const char* line1, const char* line2, bool followsKnob = false) {
  if (g_followsKnob && isMotionActive()) {
    // Studio takes over. What the knob has started ends here, so that the screen can show "Stop" before the motors go on.
    if (g_interlock.stepperMoving) turntableArrived();
    g_interlock.armMoving = false;
  }
  g_followsKnob = followsKnob;
  lcdPrepareForMotion(line1, line2);
}

static void beginSweepTurntableMotion() {
  long tgt = lroundf((g_sweep.plan.targetTtDeg / 360.0f) * stepsPerRev());
  long totalSteps = labs(tgt - g_currSteps);
  if (totalSteps == 0L) {
    g_sweep.currentVelDegS = 0.0f;
    sendSweepBeaconPacket(false);
    g_sweep.phase = orbitscan::SWEEP_IDLE;
    g_interlock.stepperMoving = false;
    return;
  }
  int dirSign = (tgt > g_currSteps) ? 1 : -1;
  float spd = stepsPerRev() / 360.0f;
  orbitscan::SweepStepProfile prof = orbitscan::computeSweepStepProfile(
      0L, totalSteps, totalSteps,
      g_sweep.plan.speedDegS, g_sweep.plan.accelDegS2, spd, g_motorType, dirSign);

  g_ttCoilHoldPending = false;
  g_moveStartSteps = g_currSteps;
  g_targetSteps = tgt;
  g_ttNextStepIntervalUs = prof.stepIntervalUs;
  g_sweep.currentVelDegS = prof.velDegS;
  g_lastStepUs = micros();
  g_interlock.stepperMoving = true;
  if (g_motorType == 1) {
    digitalWrite(PIN_DIR, (g_targetSteps > g_currSteps) ? HIGH : LOW);
    digitalWrite(PIN_TMC_EN, LOW);  // Active-low enable on dedicated GPIO 23
    g_interlock.tmcEnHigh = false;
  }
  g_sweep.phase = orbitscan::SWEEP_RUNNING;
  sendSweepBeaconPacket(true);
}

orbitscan::InterlockResult startContinuousSweep(const orbitscan::SweepRequest& req,
                                                IPAddress callerIp,
                                                orbitscan::SweepPlan* planOut) {
  orbitscan::SweepPlan plan = {};
  orbitscan::InterlockResult check = orbitscan::validateAndPlanSweep(
      g_interlock, isSweepActive(), req, currentTurntableDeg(), g_motorType, &plan);
  if (!check.allowed) {
    return check;
  }
  prepareForMotion("Turntable Move", "Continuous");

  g_sweep = orbitscan::SweepRuntimeState{};
  g_sweep.plan = plan;
  g_sweep.startMs = static_cast<uint32_t>(millis());
  g_sweep.lastBeaconMs = g_sweep.startMs;
  g_sweep.beaconSeq = 0;
  g_sweep.currentVelDegS = 0.0f;
  g_sweepDestIp = callerIp;

  if (planOut != nullptr) {
    *planOut = plan;
  }

  if (plan.moveArm && fabsf(plan.targetArmDeg - g_armDeg) >= 0.2f) {
    if (!startArmMove(plan.targetArmDeg)) {
      g_sweep.phase = orbitscan::SWEEP_IDLE;
      return {false, 409, "Failed to start elevation arm move before sweep"};
    }
    g_sweep.phase = orbitscan::SWEEP_POSITIONING_ARM;
    sendSweepBeaconPacket(true);
    return {true, 200, nullptr};
  }

  beginSweepTurntableMotion();
  return {true, 200, nullptr};
}

orbitscan::InterlockResult startLedSequence(const orbitscan::LedSequenceRequest& req) {
  uint8_t firstMask = 0x00U;
  orbitscan::LedSequenceState nextState = {};
  uint32_t nowMs = static_cast<uint32_t>(millis());
  orbitscan::InterlockResult res = orbitscan::validateAndStartLedSequence(
      req, nowMs, &nextState, &firstMask);
  if (!res.allowed) {
    return res;
  }
  g_ledSeq = nextState;
  applyLedMask(firstMask);
  return {true, 200, nullptr};
}

void initBootSafePins() {
  // P0 HARDWARE SAFETY: Drive BOTH TMC2209 EN pins HIGH (disabled) FIRST before anything else!
  orbitscan::BootPinDefaults defaults = orbitscan::getBootPinDefaults();
  orbitscan::resetToBootSafeState(g_interlock);

  pinMode(defaults.tmcEnPin, OUTPUT);
  digitalWrite(defaults.tmcEnPin, defaults.tmcEnHigh ? HIGH : LOW);
  pinMode(defaults.elevEnPin, OUTPUT);
  digitalWrite(defaults.elevEnPin, defaults.elevEnHigh ? HIGH : LOW);

  // Immediately keep photometric LED ring pins LOW (OFF) so 1W LEDs never overload the 5V rail on boot
  for (int i = 0; i < 4; i++) {
    pinMode(PIN_LEDS[i], OUTPUT);
    digitalWrite(PIN_LEDS[i], defaults.ledsOff ? LOW : HIGH);
  }

  pinMode(PIN_STATUS_LED, OUTPUT);
  digitalWrite(PIN_STATUS_LED, LOW);
  pinMode(PIN_START_BUTTON, INPUT_PULLUP);
  pinMode(PIN_ELEV_HOME, INPUT_PULLUP);
  g_homeSwRawLast = (digitalRead(PIN_ELEV_HOME) != LOW);
  g_homeSwStable = g_homeSwRawLast;
}

void updateHomeSwitch() {
  bool raw = (digitalRead(PIN_ELEV_HOME) != LOW);  // true = open/HIGH, false = triggered/LOW
  unsigned long now = millis();
  if (raw != g_homeSwRawLast) {
    g_homeSwRawLast = raw;
    g_homeSwLastChangeMs = now;
  }
  if (static_cast<unsigned long>(now - g_homeSwLastChangeMs) >= HOME_SWITCH_DEBOUNCE_MS) {
    g_homeSwStable = raw;
  }
}

void triggerStatusBlink(int flashes, unsigned long intervalMs) {
  g_blinkTogglesRemaining = flashes * 2;
  g_blinkIntervalMs = intervalMs;
  g_blinkLastMs = millis();
  g_blinkPinState = true;
  digitalWrite(PIN_STATUS_LED, HIGH);
}

void updateStatusBlink() {
  if (g_blinkTogglesRemaining <= 0) return;
  unsigned long now = millis();
  if (static_cast<unsigned long>(now - g_blinkLastMs) >= g_blinkIntervalMs) {
    g_blinkLastMs = now;
    g_blinkTogglesRemaining--;
    if (g_blinkTogglesRemaining <= 0) {
      g_blinkPinState = false;
      digitalWrite(PIN_STATUS_LED, LOW);
    } else {
      g_blinkPinState = !g_blinkPinState;
      digitalWrite(PIN_STATUS_LED, g_blinkPinState ? HIGH : LOW);
    }
  }
}

void applyLedMask(uint8_t mask) {
  g_ledMask = mask & 0x0F;
  for (int i = 0; i < 4; i++) {
    digitalWrite(PIN_LEDS[i], (g_ledMask & (1 << i)) ? HIGH : LOW);
  }
}

void configureMotorPins() {
  // Always keep dedicated TMC2209 EN pin configured and HIGH (disabled) regardless of motor_type
  pinMode(PIN_TMC_EN, OUTPUT);
  digitalWrite(PIN_TMC_EN, HIGH);
  g_interlock.tmcEnHigh = true;

  lcdStopScreen();  // The ULN2003 needs two of its pins
  if (g_motorType == 0) {
    pinMode(PIN_IN1, OUTPUT);
    pinMode(PIN_IN2, OUTPUT);
    pinMode(PIN_IN3, OUTPUT);
    pinMode(PIN_IN4, OUTPUT);
  } else {
    pinMode(PIN_STEP, OUTPUT);
    pinMode(PIN_DIR, OUTPUT);
    digitalWrite(PIN_STEP, LOW);
    digitalWrite(PIN_DIR, LOW);
  }
  lcdStartScreen(g_motorType == 1);
  releaseStepperCoils();
}

void configureElevationPins() {
  // Always keep XL elevation TMC2209 EN pin HIGH (disabled) on boot/reconfigure
  pinMode(PIN_ELEV_EN, OUTPUT);
  digitalWrite(PIN_ELEV_EN, HIGH);
  g_interlock.elevEnHigh = true;
  pinMode(PIN_ELEV_HOME, INPUT_PULLUP);

  // Detach servo if active before switching pin role on GPIO 18
  if (g_servoAttached) {
    armServo.detach();
    g_servoAttached = false;
  }
  g_interlock.armMoving = false;
  g_interlock.homePhase = orbitscan::HOME_IDLE;
  g_interlock.elevProbeActive = false;
  g_elevProbeStepsRemaining = 0;
  g_interlock.elevNetProbeSteps = 0;
  g_elevFirstHomePending = true;

  if (g_interlock.elevMode == 1) {
    pinMode(PIN_ELEV_STEP, OUTPUT);
    pinMode(PIN_ELEV_DIR, OUTPUT);
    digitalWrite(PIN_ELEV_STEP, LOW);
    digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(true));
    g_interlock.armHomed = false;
    g_elevCurrSteps = 0;
    g_elevTargetSteps = 0;
  }
}

void changeElevationDrive(int elevMode, float gearRatio, bool dirInvert) {
  // Safety interlock: immediately stop arm, disable outputs (servo detach + ELEV_EN HIGH), and require explicit re-home!
  g_interlock.elevMode = elevMode;
  g_interlock.elevationGearRatio = gearRatio;
  g_interlock.elevDirInvert = dirInvert;
  g_interlock.armHomed = false;
  g_elevFirstHomePending = true;
  g_armDeg = ARM_PARK_DEG;
  g_armTargetDeg = ARM_PARK_DEG;
  configureElevationPins();
}

void releaseStepperCoils() {
  // Cancel any pending NEMA 17 inter-stop hold and disable turntable TMC2209 immediately on GPIO 23.
  // NOTE: Intentionally does NOT release XL PIN_ELEV_EN so the 415 mm arm never drops or back-drives!
  g_ttCoilHoldPending = false;
  digitalWrite(PIN_TMC_EN, HIGH);
  g_interlock.tmcEnHigh = true;
  if (g_motorType == 0) {
    digitalWrite(PIN_IN1, LOW);
    digitalWrite(PIN_IN2, LOW);
    digitalWrite(PIN_IN3, LOW);
    digitalWrite(PIN_IN4, LOW);
  }
}

static int armDegToMicros(float logicalDeg) {
  logicalDeg = constrain(logicalDeg, ARM_MIN_DEG, ARM_MAX_DEG);
  float ratio = clampElevationGearRatio(g_interlock.elevationGearRatio);
  float servoDeg = 0.0f;
  if (ratio > 1.5f) {
    float deltaServo = (logicalDeg - ARM_MIN_DEG) * ratio;
    float baseServo = 40.0f;
    bool effInverted = !SERVO_INVERTED;
    servoDeg = effInverted
        ? (SERVO_TRAVEL_DEG - baseServo - deltaServo)
        : (baseServo + deltaServo);
  } else {
    servoDeg = SERVO_INVERTED
        ? (SERVO_TRAVEL_DEG - SERVO_ZERO_OFFSET_DEG - logicalDeg)
        : (SERVO_ZERO_OFFSET_DEG + logicalDeg);
  }
  servoDeg = constrain(servoDeg, 0.0f, SERVO_TRAVEL_DEG);
  float frac = servoDeg / SERVO_TRAVEL_DEG;
  return static_cast<int>(lroundf(SERVO_MIN_US + frac * (SERVO_MAX_US - SERVO_MIN_US)));
}

static void ensureServoAttached() {
  if (g_interlock.elevMode != 0) return;
  if (!g_servoAttached) {
    armServo.setPeriodHertz(50);
    // Attach first, then immediately writeMicroseconds() (in ESP32Servo, write before attach is a no-op)
    armServo.attach(PIN_SERVO_ARM, SERVO_MIN_US, SERVO_MAX_US);
    armServo.writeMicroseconds(armDegToMicros(g_armDeg));
    g_servoAttached = true;
    g_interlock.armHomed = true;
  }
}

void startElevationHoming() {
  if (g_interlock.elevMode == 0) {
    startArmMove(ARM_PARK_DEG);
    return;
  }
  // Already looking for the switch. Starting again would also start the 60 degrees again, and the switch may be broken.
  if (g_interlock.homePhase != orbitscan::HOME_IDLE) return;
  prepareForMotion("Homing Arm...", "Seeking 15 deg");
  // AutoRig XL Planetary NEMA 17 Homing Routine via KW11-3Z 15.0° microswitch on GPIO 14
  g_interlock.elevProbeActive = false;
  g_elevProbeStepsRemaining = 0;
  g_interlock.elevNetProbeSteps = 0;
  g_interlock.armMoving = true;
  g_interlock.armHomed = false;
  g_homeStepsTaken = 0;
  g_elevLastStepUs = micros();
  digitalWrite(PIN_ELEV_EN, LOW);  // Enable TMC2209 #2 holding & stepping
  g_interlock.elevEnHigh = false;

  float spd = elevStepsPerDeg();
  bool pressedNow = (digitalRead(PIN_ELEV_HOME) == LOW);
  if (pressedNow || isHomeSwitchTriggered()) {
    g_interlock.homePhase = orbitscan::HOME_BACKOFF;
    g_homeBackoffTarget = max(10L, lroundf(ELEV_HOME_BACKOFF_DEG * spd));
    g_homeMaxSteps = max(20L, lroundf(10.0f * spd));
    digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(true));
    Serial.println("[Elev] Home switch already triggered -> backing off before fine seek...");
  } else {
    g_interlock.homePhase = orbitscan::HOME_SEEK_SWITCH;
    // Cap homing travel strictly to full 50° mechanical range + 10° safety margin (60° max)
    g_homeMaxSteps = max(20L, lroundf(ELEV_HOME_MAX_SEEK_DEG * spd));
    digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(false));
    Serial.printf("[Elev] Homing planetary NEMA 17 (ratio=%.2f, inv=%d, speed=%.1f deg/s, max_steps=%ld)...\n",
                  g_interlock.elevationGearRatio, g_interlock.elevDirInvert ? 1 : 0,
                  g_elevFirstHomePending ? 3.0f : 10.0f, g_homeMaxSteps);
  }
}

void goToStart() {
  float rem = fmodf(currentTurntableDeg(), 360.0f);
  if (rem > 180.0f) rem -= 360.0f;
  if (rem < -180.0f) rem += 360.0f;
  startTurntableMove(currentTurntableDeg() - rem);
  startElevationHoming();
}

bool startArmProbe(float deltaDeg) {
  if (!orbitscan::checkArmProbeAllowed(g_interlock, deltaDeg).allowed) return false;
  deltaDeg = constrain(deltaDeg, -ELEV_PROBE_SINGLE_MAX_DEG, ELEV_PROBE_SINGLE_MAX_DEG);
  long steps = labs(lroundf(deltaDeg * elevStepsPerDeg()));
  g_interlock.homePhase = orbitscan::HOME_IDLE;
  if (steps == 0) {
    g_interlock.elevProbeActive = false;
    g_elevProbeStepsRemaining = 0;
    g_interlock.armMoving = false;
    return true;
  }
  char probeBuf[17];
  snprintf(probeBuf, sizeof(probeBuf), "%+.1f deg @3d/s", deltaDeg);
  prepareForMotion("Arm Dir Probe", probeBuf);
  bool movingUp = (deltaDeg > 0.0f);
  g_elevProbeDir = movingUp ? 1 : -1;
  g_elevProbeStepsRemaining = steps;
  g_interlock.elevProbeActive = true;
  g_elevLastStepUs = micros();
  digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(movingUp));
  digitalWrite(PIN_ELEV_EN, LOW);  // Enable TMC2209 #2 holding & stepping
  g_interlock.elevEnHigh = false;
  g_interlock.armMoving = true;
  Serial.printf("[Elev] Safe pre-home direction probe: %+.2f deg (%ld steps @ 3.0 deg/s, inv=%d)\n",
                deltaDeg, steps, g_interlock.elevDirInvert ? 1 : 0);
  return true;
}

bool startArmMove(float targetDeg, float degPerSec, bool followsKnob) {
  if (!isfinite(targetDeg)) return false;
  targetDeg = constrain(targetDeg, ARM_MIN_DEG, ARM_MAX_DEG);
  char armBuf[17];
  snprintf(armBuf, sizeof(armBuf), "Arm %.1f deg", targetDeg);

  if (g_interlock.elevMode == 1) {
    // SAFETY INTERLOCK: Refuse unhomed stepper arm moves so a 3+ N·m planetary never crashes a hard stop!
    if (!orbitscan::checkArmMoveAllowed(g_interlock).allowed) {
      return false;
    }
    g_interlock.homePhase = orbitscan::HOME_IDLE;
    long maxSteps = elevMaxSteps();
    long tgtSteps = constrain(lroundf((targetDeg - ARM_MIN_DEG) * elevStepsPerDeg()), 0L, maxSteps);
    if (tgtSteps == g_elevCurrSteps) {
      g_armDeg = ARM_MIN_DEG + (static_cast<float>(g_elevCurrSteps) / elevStepsPerDeg());
      g_armTargetDeg = g_armDeg;
      g_interlock.armMoving = false;
      return true;
    }
    prepareForMotion("Elevation Move", armBuf, followsKnob);
    float spd = elevStepsPerDeg();
    long totalSteps = labs(tgtSteps - g_elevCurrSteps);
    float elevFreq = (g_inputShaper.elevFreqHz >= orbitscan::SHAPER_FREQ_MIN_HZ)
                         ? g_inputShaper.elevFreqHz
                         : g_inputShaper.ttFreqHz;
    orbitscan::ShaperKernel elevKernel =
        orbitscan::computeShaperKernel(g_inputShaper.type, elevFreq, g_inputShaper.damping);
    g_elevShapedPlan = orbitscan::planShapedMove(
        totalSteps, spd, ELEV_XL_V_CRUISE_DEG_S, ELEV_XL_A_MAX_DEG_S2, elevKernel);
    g_elevMoveStartSteps = g_elevCurrSteps;
    g_elevTargetSteps = tgtSteps;
    g_armStartDeg = g_armDeg;
    g_armTargetDeg = ARM_MIN_DEG + (static_cast<float>(tgtSteps) / spd);
    g_elevMoveStartUs = micros();
    g_elevLastStepUs = g_elevMoveStartUs;
    digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(g_elevTargetSteps > g_elevCurrSteps));
    digitalWrite(PIN_ELEV_EN, LOW);  // Keep TMC2209 #2 enabled & holding
    g_interlock.elevEnHigh = false;
    g_interlock.elevProbeActive = false;
    g_elevProbeStepsRemaining = 0;
    g_interlock.armMoving = true;
    return true;
  }

  float delta = fabsf(targetDeg - g_armDeg);
  if (delta < 0.2f && g_servoAttached) {
    g_interlock.armMoving = false;
    return true;
  }
  prepareForMotion("Elevation Move", armBuf, followsKnob);
  ensureServoAttached();  // Which already moves it, if someone has tilted the arm by hand
  g_armStartDeg = g_armDeg;
  g_armTargetDeg = targetDeg;
  g_armMoveStartMs = millis();
  g_armMoveDurMs = max(180UL, static_cast<unsigned long>((delta / max(5.0f, degPerSec)) * 1000.0f));
  g_interlock.armMoving = true;
  return true;
}

void startTurntableMove(float targetDeg, bool followsKnob) {
  if (!isfinite(targetDeg)) return;
  float clamped = constrain(targetDeg, TURNTABLE_MIN_DEG, TURNTABLE_MAX_DEG);
  long tgt = lroundf((clamped / 360.0f) * stepsPerRev());
  if (tgt == g_currSteps) {
    g_interlock.stepperMoving = false;
    return;
  }
  char ttBuf[17];
  snprintf(ttBuf, sizeof(ttBuf), "TT %+.1f deg", clamped);
  prepareForMotion("Turntable Move", ttBuf, followsKnob);
  long totalSteps = labs(tgt - g_currSteps);
  float spd = stepsPerRev() / 360.0f;
  orbitscan::TurntableMotionLimits limits = orbitscan::getTurntableMotionLimits(
      g_motorType, orbitscan::isXlRigProfile(g_interlock));
  orbitscan::ShaperKernel ttKernel =
      orbitscan::computeShaperKernel(g_inputShaper.type, g_inputShaper.ttFreqHz, g_inputShaper.damping);
  g_ttShapedPlan = orbitscan::planShapedMove(
      totalSteps, spd, limits.vCruiseDegS, limits.aMaxDegS2, ttKernel);
  g_ttCoilHoldPending = false;
  g_moveStartSteps = g_currSteps;
  g_targetSteps = tgt;
  g_ttMoveStartUs = micros();
  g_lastStepUs = g_ttMoveStartUs;
  g_ttNextStepIntervalUs = limits.minStepIntervalUs;
  g_interlock.stepperMoving = true;
  if (g_motorType == 1) {
    digitalWrite(PIN_DIR, (g_targetSteps > g_currSteps) ? HIGH : LOW);
    digitalWrite(PIN_TMC_EN, LOW);  // Active-low enable on dedicated GPIO 23
    g_interlock.tmcEnHigh = false;
  }
}

void emergencyStopImmediate() {
  // Halt any active sweep & send final active:false UDP beacon, and force all 4 LEDs LOW!
  bool wasSweep = (g_sweep.phase != orbitscan::SWEEP_IDLE);
  g_sweep.currentVelDegS = 0.0f;
  if (wasSweep) {
    sendSweepBeaconPacket(false);
    g_sweep.phase = orbitscan::SWEEP_IDLE;
  }
  stopLedSequenceAndLedsOff();
  knobForget();  // Clicks that still wait for the motor must not start it again

  // Uses shared safety_interlocks state machine: releases turntable coils, holds ELEV_EN in XL mode!
  orbitscan::StopAction act = orbitscan::applyEmergencyStop(g_interlock);
  g_elevProbeStepsRemaining = 0;
  g_ttShapedPlan.valid = false;
  g_elevShapedPlan.valid = false;
  g_targetSteps = g_currSteps;
  g_elevTargetSteps = g_elevCurrSteps;
  g_armTargetDeg = g_armDeg;
  if (act.releaseTurntableCoils) {
    releaseStepperCoils();
  }
  if (act.holdElevationEnable) {
    digitalWrite(PIN_ELEV_EN, LOW);
  }
}

void zeroTurntablePosition() {
  g_interlock.stepperMoving = false;
  releaseStepperCoils();
  g_currSteps = 0;
  g_targetSteps = 0;
}

static inline void pulseElevationStep() {
  digitalWrite(PIN_ELEV_STEP, HIGH);
  delayMicroseconds(10);
  digitalWrite(PIN_ELEV_STEP, LOW);
}

void updateMotion() {
  // 0. Non-blocking millis() 4-LED photometric strobe state machine (fails safe to 0x00 on finish/timeout)
  if (g_ledSeq.phase != orbitscan::LED_SEQ_IDLE) {
    uint8_t nextLedMask = 0x00U;
    bool maskChanged = false;
    orbitscan::stepLedSequence(g_ledSeq, static_cast<uint32_t>(millis()), &nextLedMask, &maskChanged);
    if (maskChanged) {
      applyLedMask(nextLedMask);
    }
  }

  // 1. Elevation Arm Motion (Compact Servo S-curve OR AutoRig XL Planetary NEMA 17 + TMC2209 #2)
  if (g_interlock.elevMode == 1) {
    if (g_interlock.elevProbeActive) {
      // Safe bounded pre-home direction probe ([-3..+3] deg at gentle 3.0 deg/s; NEVER sets armHomed!)
      if (g_elevProbeStepsRemaining <= 0 || (g_elevProbeDir < 0 && isHomeSwitchTriggered())) {
        g_interlock.elevProbeActive = false;
        g_elevProbeStepsRemaining = 0;
        g_interlock.armMoving = false;
      } else {
        float spd = elevStepsPerDeg();
        unsigned long stepUs = constrain(static_cast<unsigned long>(1000000.0f / max(1.0f, 3.0f * spd)), 400UL, 8000UL);
        unsigned long nowUs = micros();
        if (static_cast<unsigned long>(nowUs - g_elevLastStepUs) >= stepUs) {
          g_elevLastStepUs = nowUs;
          pulseElevationStep();
          g_interlock.elevNetProbeSteps += g_elevProbeDir;
          g_elevProbeStepsRemaining--;
          if (g_elevProbeStepsRemaining <= 0) {
            g_interlock.elevProbeActive = false;
            g_interlock.armMoving = false;
          }
        }
      }
    } else if (g_interlock.homePhase != orbitscan::HOME_IDLE) {
      float spd = elevStepsPerDeg();
      float seekSpeed = g_elevFirstHomePending ? 3.0f : 10.0f;
      float targetDegPerSec = (g_interlock.homePhase == orbitscan::HOME_FINE_SEEK)
          ? 3.5f
          : ((g_interlock.homePhase == orbitscan::HOME_BACKOFF) ? 8.0f : seekSpeed);
      unsigned long stepUs = constrain(static_cast<unsigned long>(1000000.0f / max(1.0f, targetDegPerSec * spd)), 320UL, 8000UL);
      unsigned long nowUs = micros();
      if (static_cast<unsigned long>(nowUs - g_elevLastStepUs) >= stepUs) {
        g_elevLastStepUs = nowUs;

        if (g_interlock.homePhase == orbitscan::HOME_SEEK_SWITCH) {
          if (isHomeSwitchTriggered()) {
            g_interlock.homePhase = orbitscan::HOME_BACKOFF;
            g_homeStepsTaken = 0;
            g_homeBackoffTarget = max(10L, lroundf(ELEV_HOME_BACKOFF_DEG * spd));
            g_homeMaxSteps = max(20L, lroundf(10.0f * spd));
            digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(true));
          } else if (g_homeStepsTaken >= g_homeMaxSteps) {
            g_interlock.homePhase = orbitscan::HOME_IDLE;
            g_interlock.armMoving = false;
            g_interlock.armHomed = false;
            Serial.println("[Elev] ERROR: Homing timeout (60 deg limit) — check KW11-3Z switch on GPIO 14!");
          } else {
            pulseElevationStep();
            g_homeStepsTaken++;
          }
        } else if (g_interlock.homePhase == orbitscan::HOME_BACKOFF) {
          if (!isHomeSwitchTriggered() && g_homeStepsTaken >= g_homeBackoffTarget) {
            g_interlock.homePhase = orbitscan::HOME_FINE_SEEK;
            g_homeStepsTaken = 0;
            g_homeMaxSteps = max(20L, lroundf(ELEV_HOME_FINE_MAX_DEG * spd));
            digitalWrite(PIN_ELEV_DIR, elevDirPinLevel(false));
          } else if (g_homeStepsTaken >= g_homeMaxSteps) {
            g_interlock.homePhase = orbitscan::HOME_IDLE;
            g_interlock.armMoving = false;
            g_interlock.armHomed = false;
            Serial.println("[Elev] ERROR: Home switch stuck LOW during backoff!");
          } else {
            pulseElevationStep();
            g_homeStepsTaken++;
          }
        } else if (g_interlock.homePhase == orbitscan::HOME_FINE_SEEK) {
          if (isHomeSwitchTriggered()) {
            g_elevCurrSteps = 0;
            g_elevTargetSteps = 0;
            g_armDeg = ARM_MIN_DEG;
            g_armTargetDeg = ARM_MIN_DEG;
            g_interlock.armHomed = true;
            g_elevFirstHomePending = false;
            g_interlock.homePhase = orbitscan::HOME_IDLE;
            g_interlock.armMoving = false;
            Serial.println("[Elev] Homed cleanly at 15.0 deg -> parking at 20.0 deg.");
            startArmMove(ARM_PARK_DEG);
          } else if (g_homeStepsTaken >= g_homeMaxSteps) {
            g_interlock.homePhase = orbitscan::HOME_IDLE;
            g_interlock.armMoving = false;
            g_interlock.armHomed = false;
            Serial.println("[Elev] ERROR: Fine homing seek timeout!");
          } else {
            pulseElevationStep();
            g_homeStepsTaken++;
          }
        }
      }
    } else if (g_interlock.armMoving) {
      long total = labs(g_elevTargetSteps - g_elevMoveStartSteps);
      long done = labs(g_elevCurrSteps - g_elevMoveStartSteps);
      long rem = labs(g_elevTargetSteps - g_elevCurrSteps);

      if (rem == 0) {
        g_interlock.armMoving = false;
        g_armDeg = ARM_MIN_DEG + (static_cast<float>(g_elevCurrSteps) / elevStepsPerDeg());
      } else {
        int dir = (g_elevTargetSteps > g_elevCurrSteps) ? 1 : -1;
        if (dir < 0 && isHomeSwitchTriggered()) {
          g_elevCurrSteps = 0;
          g_elevTargetSteps = 0;
          g_armDeg = ARM_MIN_DEG;
          g_armTargetDeg = ARM_MIN_DEG;
          g_interlock.armMoving = false;
        } else {
          float spd = elevStepsPerDeg();
          unsigned long minDelayUs = constrain(static_cast<unsigned long>(1000000.0f / max(1.0f, ELEV_XL_V_CRUISE_DEG_S * spd)), 220UL, 2500UL);
          unsigned long nowUs = micros();
          bool shouldStep = false;
          if (g_elevShapedPlan.valid) {
            float tS = static_cast<float>(static_cast<unsigned long>(nowUs - g_elevMoveStartUs)) * 1e-6f;
            long targetDone = lroundf(orbitscan::evaluateShapedSteps(g_elevShapedPlan, tS));
            shouldStep = (static_cast<unsigned long>(nowUs - g_elevLastStepUs) >= minDelayUs) &&
                         (done < targetDone || tS >= g_elevShapedPlan.totalDurationS);
          } else {
            unsigned long maxDelayUs = minDelayUs * 3UL;
            long ramp = min(total / 3L, max(12L, lroundf(4.0f * spd)));
            unsigned long stepIntervalUs = minDelayUs;
            if (done < ramp) {
              float t = static_cast<float>(done) / static_cast<float>(max(1L, ramp));
              float ease = 0.5f + 0.5f * cosf(t * PI);
              stepIntervalUs = minDelayUs + static_cast<unsigned long>(ease * static_cast<float>(maxDelayUs - minDelayUs));
            } else if (rem < ramp) {
              float t = static_cast<float>(rem) / static_cast<float>(max(1L, ramp));
              float ease = 0.5f + 0.5f * cosf(t * PI);
              stepIntervalUs = minDelayUs + static_cast<unsigned long>(ease * static_cast<float>(maxDelayUs - minDelayUs));
            }
            shouldStep = static_cast<unsigned long>(nowUs - g_elevLastStepUs) >= stepIntervalUs;
          }

          if (shouldStep) {
            g_elevLastStepUs = nowUs;
            long nextSteps = g_elevCurrSteps + dir;
            long maxSteps = elevMaxSteps();
            if (nextSteps < 0L || nextSteps > maxSteps) {
              g_interlock.armMoving = false;
              g_elevTargetSteps = g_elevCurrSteps;
            } else {
              pulseElevationStep();
              g_elevCurrSteps = nextSteps;
              g_armDeg = ARM_MIN_DEG + (static_cast<float>(g_elevCurrSteps) / spd);
              if (g_elevCurrSteps == g_elevTargetSteps) {
                g_interlock.armMoving = false;
              }
            }
          }
        }
      }
    }
  } else if (g_interlock.armMoving) {
    // Compact mode: non-blocking cosine S-curve servo ramp (rate-limited to 50Hz / 20ms)
    unsigned long nowMs = millis();
    unsigned long elapsed = nowMs - g_armMoveStartMs;
    if (elapsed >= g_armMoveDurMs) {
      g_armDeg = g_armTargetDeg;
      armServo.writeMicroseconds(armDegToMicros(g_armDeg));
      g_lastServoWriteMs = nowMs;
      g_interlock.armMoving = false;
    } else if (static_cast<unsigned long>(nowMs - g_lastServoWriteMs) >= 20UL) {
      g_lastServoWriteMs = nowMs;
      float t = static_cast<float>(elapsed) / static_cast<float>(g_armMoveDurMs);
      float eased = 0.5f - 0.5f * cosf(t * PI);
      g_armDeg = g_armStartDeg + (g_armTargetDeg - g_armStartDeg) * eased;
      armServo.writeMicroseconds(armDegToMicros(g_armDeg));
    }
  }

  // 1b. Transition continuous sweep from arm positioning -> turntable sweep once arm settles
  if (g_sweep.phase == orbitscan::SWEEP_POSITIONING_ARM) {
    if (!g_interlock.armMoving) {
      beginSweepTurntableMotion();
    } else if (orbitscan::shouldEmitSweepBeacon(g_sweep.lastBeaconMs, static_cast<uint32_t>(millis()))) {
      sendSweepBeaconPacket(true);
    }
  }

  // 2. Non-blocking zero-jerk cosine-v^2 S-curve turntable advance (or continuous sweep ramp)
  if (g_interlock.stepperMoving) {
    long total = labs(g_targetSteps - g_moveStartSteps);
    long done = labs(g_currSteps - g_moveStartSteps);
    long rem = labs(g_targetSteps - g_currSteps);

    if (rem == 0) {
      turntableArrived();
      return;
    }

    unsigned long nowUs = micros();
    bool emitStep = false;
    if (g_sweep.phase == orbitscan::SWEEP_RUNNING) {
      emitStep = static_cast<unsigned long>(nowUs - g_lastStepUs) >= g_ttNextStepIntervalUs;
    } else if (g_ttShapedPlan.valid) {
      orbitscan::TurntableMotionLimits limits = orbitscan::getTurntableMotionLimits(
          g_motorType, orbitscan::isXlRigProfile(g_interlock));
      float tS = static_cast<float>(static_cast<unsigned long>(nowUs - g_ttMoveStartUs)) * 1e-6f;
      long targetDone = lroundf(orbitscan::evaluateShapedSteps(g_ttShapedPlan, tS));
      emitStep = (static_cast<unsigned long>(nowUs - g_lastStepUs) >= limits.minStepIntervalUs) &&
                 (done < targetDone || tS >= g_ttShapedPlan.totalDurationS);
    } else {
      emitStep = static_cast<unsigned long>(nowUs - g_lastStepUs) >= g_ttNextStepIntervalUs;
    }

    if (emitStep) {
      g_lastStepUs = nowUs;
      int dir = (g_targetSteps > g_currSteps) ? 1 : -1;
      g_currSteps += dir;
      if (g_motorType == 0) {
        int phase = static_cast<int>(((g_currSteps % 8) + 8) % 8);
        digitalWrite(PIN_IN1, HALF_STEP_SEQ[phase][0]);
        digitalWrite(PIN_IN2, HALF_STEP_SEQ[phase][1]);
        digitalWrite(PIN_IN3, HALF_STEP_SEQ[phase][2]);
        digitalWrite(PIN_IN4, HALF_STEP_SEQ[phase][3]);
      } else {
        digitalWrite(PIN_STEP, HIGH);
        delayMicroseconds(4);  // 40x TMC2209 100 ns t_STEP requirement
        digitalWrite(PIN_STEP, LOW);
      }
      if (g_currSteps == g_targetSteps) {
        turntableArrived();
      } else if (g_sweep.phase == orbitscan::SWEEP_RUNNING) {
        float spd = stepsPerRev() / 360.0f;
        orbitscan::SweepStepProfile prof = orbitscan::computeSweepStepProfile(
            done + 1L, rem - 1L, total,
            g_sweep.plan.speedDegS, g_sweep.plan.accelDegS2, spd, g_motorType, dir);
        g_ttNextStepIntervalUs = prof.stepIntervalUs;
        g_sweep.currentVelDegS = prof.velDegS;
      }
    }

    // Emit 100 Hz non-blocking UDP angle beacons while continuous sweep is running
    if (g_sweep.phase == orbitscan::SWEEP_RUNNING &&
        orbitscan::shouldEmitSweepBeacon(g_sweep.lastBeaconMs, static_cast<uint32_t>(millis()))) {
      sendSweepBeaconPacket(true);
    }
  } else if (g_ttCoilHoldPending && static_cast<long>(millis() - g_ttCoilReleaseAtMs) >= 0) {
    g_ttCoilHoldPending = false;
    releaseStepperCoils();
  }
}

// ===================== NON-BLOCKING BUTTON WEBHOOK TASK =====================
static void buttonCallbackTask(void* arg) {
  CallbackPayload* payload = static_cast<CallbackPayload*>(arg);
  if (payload != nullptr && WiFi.status() == WL_CONNECTED) {
    HTTPClient http;
    http.setConnectTimeout(2500);
    http.setTimeout(3500);
    bool began = false;
    WiFiClient plainClient;
    WiFiClientSecure tlsClient;

    if (strncmp(payload->url, "https://", 8) == 0) {
      // Local LAN Studio server uses a self-signed TLS cert by default
      tlsClient.setInsecure();
      began = http.begin(tlsClient, payload->url);
    } else {
      began = http.begin(plainClient, payload->url);
    }

    if (began) {
      http.addHeader("Content-Type", "application/json");
      if (payload->token[0] != '\0') {
        http.addHeader("X-OrbitScan-Token", payload->token);
      }
      int code = http.POST(reinterpret_cast<uint8_t*>(payload->body), strlen(payload->body));
      Serial.printf("[Button] Webhook POST %s -> HTTP %d\n", payload->url, code);
      http.end();
    } else {
      Serial.printf("[Button] Failed to init HTTP client for %s\n", payload->url);
    }
  }
  delete payload;
  vTaskDelete(nullptr);
}

// Tells OrbitScan Studio what was chosen at the rig. Studio also asks the rig, in case this message does not arrive.
static uint32_t tellStudio(const char* action, uint32_t pressMs) {
  uint32_t seq = g_buttonTriggerSeq.fetch_add(1) + 1;

  char cbUrl[sizeof(g_shared.studioCallbackUrl)];
  char token[sizeof(g_shared.authToken)];

  lockState();
  strlcpy(g_shared.pendingAction, action, sizeof(g_shared.pendingAction));
  strlcpy(cbUrl, g_shared.studioCallbackUrl, sizeof(cbUrl));
  strlcpy(token, g_shared.authToken, sizeof(token));
  unlockState();

  Serial.printf("[Button] Trigger #%lu: action=%s press_ms=%lu\n",
                static_cast<unsigned long>(seq), action, static_cast<unsigned long>(pressMs));

  if (cbUrl[0] != '\0' && !httpApiIsApMode() && WiFi.status() == WL_CONNECTED) {
    JsonDocument doc;
    doc["action"] = action;
    doc["seq"] = seq;
    doc["press_ms"] = pressMs;
    if (g_menuSettings.photos > 0) doc["photos"] = g_menuSettings.photos;
    doc["hostname"] = httpApiFullHostname();
    doc["rig_name"] = httpApiRigName();
    doc["ip"] = httpApiCurrentIpString();
    doc["fw_version"] = FW_VERSION;

    String body;
    serializeJson(doc, body);

    CallbackPayload* payload = new CallbackPayload();
    if (payload != nullptr) {
      strlcpy(payload->url, cbUrl, sizeof(payload->url));
      strlcpy(payload->token, token, sizeof(payload->token));
      strlcpy(payload->body, body.c_str(), sizeof(payload->body));
      // Pin to Core 0 (Wi-Fi core) with 8 KB stack so Core 1 stepper timing is never delayed
      BaseType_t ok = xTaskCreatePinnedToCore(
          buttonCallbackTask, "btn_cb", 8192, payload, 1, nullptr, 0);
      if (ok != pdPASS) {
        delete payload;
      }
    }
  }
  return seq;
}

void startScanAtRig(uint32_t pressMs) {
  triggerStatusBlink(2, 110UL);
  lcdTriggerBanner("Button Pressed", "Starting Scan...", 3000UL, !lcdOverrideHasExpiry());
  tellStudio("start_scan", pressMs);
}

void stopAtRig(uint32_t pressMs) {
  emergencyStopImmediate();
  triggerStatusBlink(4, 70UL);
  lcdTriggerBanner("STOPPED!", "Btn Abort Scan", 4000UL, true);
  tellStudio("abort_scan", pressMs);
}

uint32_t askForPairingCode() { return tellStudio("pair_phone", 0U); }

void withdrawRequest(uint32_t number) {
  lockState();
  if (number == g_buttonTriggerSeq.load()) g_shared.pendingAction[0] = '\0';
  unlockState();
}

bool studioIsKnown() {
  lockState();
  const bool known = g_shared.studioCallbackUrl[0] != '\0';
  unlockState();
  return known;
}

void updateButton() {
  bool raw = digitalRead(PIN_START_BUTTON);  // HIGH = released, LOW = pressed
  unsigned long now = millis();

  if (raw != g_buttonRawLast) {
    g_buttonLastDebounceMs = now;
    g_buttonRawLast = raw;
  }

  if (static_cast<unsigned long>(now - g_buttonLastDebounceMs) >= BTN_DEBOUNCE_MS) {
    g_buttonStableState = raw;
  }

  knobButton(!g_buttonStableState);
}
