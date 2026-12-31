// SPDX-License-Identifier: AGPL-3.0-or-later
/** The real code of the knob, with a note of everything that it makes the rig do. */
#include "pretend_rig.h"

static void note(const std::string& what) { rig.done.push_back(what); }
static std::string to(float deg) { return " to " + std::to_string(lroundf(deg)); }

// Only Studio may start a motion on top of another one
static void watchedTableMove(float deg, bool followsKnob = false) {
  assert(!isMotionActive());
  rig.knobStarts = true;
  startTurntableMove(deg, followsKnob);
  rig.knobStarts = false;
  note("table" + to(deg));
}
static bool watchedArmMove(float deg, float degPerSec = ARM_SPEED_DEG_S, bool followsKnob = false) {
  assert(!isMotionActive());
  rig.knobStarts = true;
  const bool allowed = startArmMove(deg, degPerSec, followsKnob);
  rig.knobStarts = false;
  if (allowed) note("arm" + to(g_armTargetDeg));
  return allowed;
}
static void watchedStart() {
  assert(!isMotionActive());
  goToStart();
  note("start position");
}
static void watchedDrive(int mode, float ratio, bool invert) {
  assert(!isMotionActive());  // It lets go of the arm
  changeElevationDrive(mode, ratio, invert);
  note(invert ? "arm reversed" : "arm normal");
}
static void watchedScan(uint32_t pressMs) {
  startScanAtRig(pressMs);
  note("scan");
}
static void watchedStop(uint32_t pressMs) {
  stopAtRig(pressMs);
  note("stop");
}
static void watchedRestart(bool intoSetup) {
  assert(!isMotionActive());
  httpApiRestart(intoSetup);
  note(intoSetup ? "restart into setup" : "restart");
}

#define startTurntableMove watchedTableMove
#define startArmMove watchedArmMove
#define goToStart watchedStart
#define changeElevationDrive watchedDrive
#define startScanAtRig watchedScan
#define stopAtRig watchedStop
#define httpApiRestart watchedRestart
#include "knob_ui.cpp"
