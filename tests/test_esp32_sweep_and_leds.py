# SPDX-License-Identifier: AGPL-3.0-or-later
"""Contract & native-C++ execution tests for ESP32 POST /sweep, 100 Hz UDP beacons, and POST /leds/sequence."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FW_DIR = ROOT / "firmware" / "esp32_orbitscan_rig"
SRC_DIR = FW_DIR / "src"


def test_firmware_sweep_and_led_sources_have_spdx_and_safety_interlocks() -> None:
    """Verify new sweep/LED sources have SPDX headers and preserve all hardware safety interlocks."""
    sweep_h = SRC_DIR / "sweep_controller.h"
    sweep_cpp = SRC_DIR / "sweep_controller.cpp"
    http_cpp = SRC_DIR / "http_api.cpp"
    motion_cpp = SRC_DIR / "motion_controller.cpp"
    main_cpp = SRC_DIR / "main.cpp"

    for p in (sweep_h, sweep_cpp, http_cpp, motion_cpp, main_cpp):
        assert p.is_file(), f"Missing firmware file: {p}"
        assert p.read_text(encoding="utf-8").splitlines()[0].strip() == "// SPDX-License-Identifier: AGPL-3.0-or-later"

    http_src = http_cpp.read_text(encoding="utf-8")
    motion_src = motion_cpp.read_text(encoding="utf-8")
    sweep_src = sweep_cpp.read_text(encoding="utf-8")

    # Routes & /status capability flags
    assert 'server.on("/sweep", HTTP_POST, handleSweep);' in http_src
    assert 'server.on("/leds/sequence", HTTP_POST, handleLedsSequence);' in http_src
    assert 'doc["sweep_active"]' in http_src
    assert 'doc["sweep_id"]' in http_src
    assert 'doc["sweep_supported"] = true;' in http_src
    assert 'doc["led_sequence_supported"] = true;' in http_src

    # Security: UDP beacons target authenticated caller IP only — never accept arbitrary udp_host
    assert "server.client().remoteIP()" in http_src
    assert 'doc["udp_host"]' not in http_src

    # Constant-time auth gate preserved on both endpoints
    sweep_fn = http_src.split("static void handleSweep()", 1)[1].split("static void", 1)[0]
    leds_fn = http_src.split("static void handleLedsSequence()", 1)[1].split("static void", 1)[0]
    assert "if (!requireAuth()) return;" in sweep_fn
    assert "if (!requireJsonContentType()) return;" in sweep_fn
    assert "if (!requireAuth()) return;" in leds_fn
    assert "if (!requireJsonContentType()) return;" in leds_fn
    assert 'doc["one_hot"]' in leds_fn
    assert "isOneHotLedMask" in sweep_src

    # Unhomed stepper lock (HTTP 409) & busy lock (HTTP 409)
    assert "interlock.elevMode == 1 && !interlock.armHomed" in sweep_src
    assert "409" in sweep_src

    # Emergency /stop halts sweep, drives all 4 LEDs LOW, and holds ELEV_EN LOW in XL mode
    stop_fn = motion_src.split("void emergencyStopImmediate()", 1)[1].split("void emergencyStopAndHomeServo()", 1)[0]
    assert "sendSweepBeaconPacket(false);" in stop_fn
    assert "stopLedSequenceAndLedsOff();" in stop_fn
    assert "digitalWrite(PIN_ELEV_EN, LOW);" in stop_fn


def test_native_cpp_sweep_and_led_sequence_behavior() -> None:
    """Compile and execute pure-C++ sweep_controller + safety_interlocks directly on the host."""
    compiler = shutil.which("clang++") or shutil.which("g++")
    if compiler is None:
        pytest.skip("C++ host compiler unavailable")

    harness = r"""
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "config.h"
#include "safety_interlocks.h"
#include "sweep_controller.h"

using namespace orbitscan;

int main() {
  // 1. Boot pin safety unchanged
  BootPinDefaults pins = getBootPinDefaults();
  assert(pins.tmcEnPin == 23 && pins.tmcEnHigh);
  assert(pins.elevEnPin == 13 && pins.elevEnHigh);
  assert(pins.ledsOff);

  // 2. Unhomed XL stepper returns HTTP 409 on POST /sweep
  RigInterlockState st{};
  resetToBootSafeState(st);
  st.elevMode = 1;
  st.armHomed = false;

  SweepRequest req{};
  req.sweepId = "live_ring_01";
  req.hasDeltaTt = true;
  req.deltaTtDeg = 360.0f;
  req.hasArmDeg = true;
  req.armDeg = 40.0f;
  req.hasSpeed = true;
  req.speedDegS = 36.0f;
  req.hasAccel = true;
  req.accelDegS2 = 144.0f;
  req.hasUdpPort = true;
  req.udpPort = 18888;

  SweepPlan plan{};
  InterlockResult r409 = validateAndPlanSweep(st, false, req, 0.0f, 1, &plan);
  assert(!r409.allowed && r409.httpStatus == 409);

  // 3. Homed & idle succeeds with exact plan
  st.armHomed = true;
  InterlockResult rOk = validateAndPlanSweep(st, false, req, 15.0f, 1, &plan);
  assert(rOk.allowed && rOk.httpStatus == 200);
  assert(fabsf(plan.targetTtDeg - 375.0f) < 0.01f);
  assert(plan.udpPort == 18888);

  // 4. Busy lock returns 409
  InterlockResult rBusy = validateAndPlanSweep(st, true, req, 15.0f, 1, &plan);
  assert(!rBusy.allowed && rBusy.httpStatus == 409);

  // 5. Invalid sweep_id, delta > 720, udp_port < 1024 rejected with 400
  SweepRequest bad = req;
  bad.sweepId = "bad id!";
  assert(validateAndPlanSweep(st, false, bad, 0.0f, 1, nullptr).httpStatus == 400);
  bad = req;
  bad.deltaTtDeg = -725.0f;
  assert(validateAndPlanSweep(st, false, bad, 0.0f, 1, nullptr).httpStatus == 400);
  bad = req;
  bad.udpPort = 512;
  assert(validateAndPlanSweep(st, false, bad, 0.0f, 1, nullptr).httpStatus == 400);

  // 6. Beacon JSON parses cleanly and stays <= 512 bytes
  char buf[SWEEP_BEACON_MAX_BYTES + 1];
  size_t n = formatSweepBeaconJson(buf, sizeof(buf), "live_ring_01", 7U, 10070U, 90.5f, 40.0f, 36.0f, true);
  assert(n > 0 && n <= SWEEP_BEACON_MAX_BYTES);
  printf("BEACON_ACTIVE:%s\n", buf);
  size_t n2 = formatSweepBeaconJson(buf, sizeof(buf), "live_ring_01", 8U, 10080U, 360.0f, 40.0f, 36.0f, false);
  assert(n2 > 0 && n2 <= SWEEP_BEACON_MAX_BYTES);
  printf("BEACON_DONE:%s\n", buf);

  // 7. LED sequence total duration > 10000 ms rejected; valid sequence terminates at 0x00
  LedSequenceRequest lreq{};
  lreq.masks[0] = 1; lreq.masks[1] = 2; lreq.masks[2] = 4; lreq.masks[3] = 8;
  lreq.maskCount = 4;
  lreq.dwellMs = 2000;
  lreq.settleMs = 500;
  lreq.repeat = 2;  // 4 * 2 * 2500 = 20000 ms > 10000 ms
  assert(validateAndStartLedSequence(lreq, 0U, nullptr, nullptr).httpStatus == 400);

  lreq.dwellMs = 100;
  lreq.settleMs = 20;
  lreq.repeat = 1;  // 480 ms total
  LedSequenceState lst{};
  uint8_t curMask = 0xFF;
  assert(validateAndStartLedSequence(lreq, 1000U, &lst, &curMask).allowed);
  assert(curMask == 1);
  bool changed = false;
  assert(stepLedSequence(lst, 1100U, &curMask, &changed) && changed && curMask == 0);
  assert(stepLedSequence(lst, 1120U, &curMask, &changed) && changed && curMask == 2);
  // Jump to end (1000 + 480 = 1480) -> fails safe to 0x00 and IDLE
  assert(!stepLedSequence(lst, 1480U, &curMask, &changed) && changed && curMask == 0);
  assert(lst.phase == LED_SEQ_IDLE);

  // 7b. Contract W3-A: one_hot defaults to true and rejects multi-LED masks with HTTP 400
  LedSequenceRequest oh{};
  assert(oh.oneHot);
  oh.masks[0] = 0; oh.masks[1] = 1; oh.masks[2] = 2; oh.masks[3] = 4; oh.masks[4] = 8;
  oh.maskCount = 5;
  oh.dwellMs = 40;
  oh.settleMs = 10;
  oh.repeat = 1;
  assert(validateAndStartLedSequence(oh, 0U, nullptr, nullptr).allowed);
  const uint8_t badMulti[] = {3, 5, 6, 7, 9, 12, 15};
  for (size_t i = 0; i < sizeof(badMulti); i++) {
    LedSequenceRequest ohBad = oh;
    ohBad.masks[1] = badMulti[i];
    InterlockResult rBad = validateAndStartLedSequence(ohBad, 0U, nullptr, nullptr);
    assert(!rBad.allowed && rBad.httpStatus == 400);
  }
  LedSequenceRequest multiOk = oh;
  multiOk.oneHot = false;
  multiOk.masks[0] = 3;
  multiOk.masks[1] = 15;
  multiOk.maskCount = 2;
  assert(validateAndStartLedSequence(multiOk, 0U, nullptr, nullptr).allowed);

  // 8. Emergency stop preserves ELEV_EN hold in XL mode
  st.stepperMoving = true;
  st.armMoving = true;
  st.elevEnHigh = false;
  StopAction act = applyEmergencyStop(st);
  assert(act.releaseTurntableCoils && act.holdElevationEnable && !st.elevEnHigh);
  return 0;
}
"""
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        harness_cpp = td_path / "harness.cpp"
        bin_path = td_path / "harness"
        harness_cpp.write_text(harness, encoding="utf-8")

        cmd = [
            compiler,
            "-std=c++17",
            "-DORBITSCAN_NATIVE_TEST=1",
            "-DORBITSCAN_FW_VERSION=\"0.2.0\"",
            "-DORBITSCAN_FW_VERSION_CODE=200U",
            f"-I{SRC_DIR}",
            str(harness_cpp),
            str(SRC_DIR / "safety_interlocks.cpp"),
            str(SRC_DIR / "sweep_controller.cpp"),
            "-lm",
            "-o",
            str(bin_path),
        ]
        comp = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        assert comp.returncode == 0, f"Native C++ compile failed:\n{comp.stderr}"

        run = subprocess.run([str(bin_path)], capture_output=True, text=True, timeout=15)
        assert run.returncode == 0, f"Native C++ harness failed:\n{run.stdout}\n{run.stderr}"

        lines = dict(line.split(":", 1) for line in run.stdout.splitlines() if ":" in line)
        b_active = json.loads(lines["BEACON_ACTIVE"])
        b_done = json.loads(lines["BEACON_DONE"])
        assert b_active == {
            "v": 1,
            "sweep_id": "live_ring_01",
            "seq": 7,
            "t_ms": 10070,
            "tt_deg": 90.5,
            "arm_deg": 40.0,
            "vel_deg_s": 36.0,
            "active": True,
        }
        assert b_done["active"] is False
        assert b_done["vel_deg_s"] == 0.0
