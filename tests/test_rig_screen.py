# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rig's displays: which screen is used, what it is told to show, and keeping private details off it.

The firmware runs here with a pretend screen, 1602 LCD, knob, motors, network and clock (tests/rig_screen).
How a real screen draws the page is tested in the OrbitScan Screens library: https://github.com/hone1er/orbitscan-screens
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware" / "esp32_orbitscan_rig"
SRC_DIR = FIRMWARE / "src"
PRETEND_RIG = ROOT / "tests" / "rig_screen"


def _pinned_library() -> tuple[str, str]:
    settings = (FIRMWARE / "platformio.ini").read_text(encoding="utf-8")
    found = re.search(r"^\s*(https://github\.com/\S+/orbitscan-screens\.git)#(v[\d.]+)$", settings, re.MULTILINE)
    assert found, "platformio.ini must name one released version of the screens library"
    return found[1], found[2]


@pytest.fixture(scope="session")
def screens_library(pytestconfig: pytest.Config) -> Path:
    """The library in the version that the firmware uses, or a local copy named by ORBITSCAN_SCREENS_DIR."""
    if local := os.environ.get("ORBITSCAN_SCREENS_DIR"):
        return Path(local).expanduser()
    url, version = _pinned_library()
    folder = Path(pytestconfig.cache.mkdir("orbitscan-screens")) / version
    if not (folder / "library.json").is_file():
        shutil.rmtree(folder, ignore_errors=True)
        command = ["git", "clone", "--quiet", "--depth", "1", "--branch", version, url, str(folder)]
        try:
            got = subprocess.run(command, capture_output=True, text=True, timeout=60, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
            problem = got.stderr if got.returncode else ""
        except (OSError, subprocess.TimeoutExpired) as error:
            problem = str(error)
        if problem and not os.environ.get("CI"):
            pytest.skip(f"cannot download the screens library: {problem}")
        assert not problem, problem
    return folder


@pytest.fixture(scope="session")
def displays(screens_library: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    compiler = shutil.which("clang++") or shutil.which("g++")
    if compiler is None:
        pytest.skip("C++ host compiler unavailable")
    library = screens_library / "src"
    sources = [*PRETEND_RIG.glob("*.cpp"), library / "screens.cpp", library / "screen_page.cpp"]
    ours = ("main", "motion_controller", "sweep_controller", "lcd_ui", "knob", "rig_menu", "display_privacy", "safety_interlocks")
    sources += [SRC_DIR / f"{name}.cpp" for name in ours]
    flags = ["-std=gnu++17", "-Wall", "-Wextra", "-Werror", "-DORBITSCAN_NATIVE_TEST=1", '-DORBITSCAN_FW_VERSION="0.3.0"', "-DORBITSCAN_FW_VERSION_CODE=300U"]
    includes = [f"-I{path}" for path in (PRETEND_RIG / "stubs", SRC_DIR, library)]
    binary = tmp_path_factory.mktemp("displays") / "displays"
    built = subprocess.run([compiler, *flags, *includes, *map(str, sources), "-o", str(binary)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    return binary


SCENARIOS = ("privacy", "page", "choice", "small motor", "menu", "settings", "presses", "motors", "stop", "servo", "menu limits", "anything")


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_displays(displays: Path, scenario: str) -> None:
    result = subprocess.run([str(displays), scenario], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0 and result.stdout.strip() == "ok", result.stderr


def test_studio_stops_the_rig_as_in_the_scenarios() -> None:
    """studioStops() in tests/rig_screen/pretend_rig.cpp takes the place of the network code."""
    http_api = (SRC_DIR / "http_api.cpp").read_text(encoding="utf-8")
    stop = http_api.split("static void handleStop() {", 1)[1].split("sendCorsHeaders", 1)[0]
    pretend = (PRETEND_RIG / "pretend_rig.cpp").read_text(encoding="utf-8").split("void studioStops() {", 1)[1].split("\n}\n", 1)[0]
    calls = re.findall(r"^ +(\w.*;)$", stop, re.MULTILINE)
    assert calls and calls == re.findall(r"^ +(\w.*;)$", pretend, re.MULTILINE)


def _config_pins() -> dict[str, int]:
    source = (SRC_DIR / "config.h").read_text(encoding="utf-8")
    return {name: int(pin) for name, pin in re.findall(r"constexpr int (PIN_\w+)\s*=\s*(\d+);", source)}


def test_screen_pins_are_free_on_a_nema_17_build() -> None:
    pins = _config_pins()
    uln2003 = {"PIN_IN1", "PIN_IN2", "PIN_IN3", "PIN_IN4"}
    screen = {"PIN_SCREEN_TX", "PIN_SCREEN_RX"}
    assert screen <= pins.keys() and uln2003 <= pins.keys()
    for name in screen:
        assert pins[name] < 34, "GPIO 34-39 can only be inputs and have no pull-down"
        assert pins[name] not in {0, 2, 5, 12, 15}, "These pins decide how the ESP32 starts"
        clashes = {other for other, pin in pins.items() if pin == pins[name] and other != name}
        assert clashes <= uln2003, f"{name} is also {clashes}"

    # Only the ULN2003 shares them, so the screen has to let go before the motor pins are set up
    motor_setup = (SRC_DIR / "motion_controller.cpp").read_text(encoding="utf-8")
    motor_setup = motor_setup.split("void configureMotorPins()", 1)[1].split("\n}\n", 1)[0]
    pins_set = motor_setup.index("if (g_motorType == 0) {")
    assert motor_setup.index("lcdStopScreen();") < pins_set < motor_setup.index("lcdStartScreen(g_motorType == 1);")


def test_the_knob_is_served_while_a_motor_moves_but_the_displays_are_not() -> None:
    """Turns that the screen cannot answer would otherwise count when the motor stops (tests/rig_screen/menu.cpp)."""
    main = (SRC_DIR / "main.cpp").read_text(encoding="utf-8")
    loop = main.split("void loop() {", 1)[1]
    assert loop.index("knobService();") < loop.index("if (!motionActive) {") < loop.index("lcdService(")


def test_only_the_display_code_draws() -> None:
    for path in sorted(SRC_DIR.glob("*.cpp")):
        source = path.read_text(encoding="utf-8")
        drawing = re.findall(r"\.driver\(\)|g_screens|orbitscan::Screens\b", source)
        assert path.name == "lcd_ui.cpp" or not drawing, path.name


def test_the_chosen_screen_is_saved_and_can_be_changed() -> None:
    http_api = (SRC_DIR / "http_api.cpp").read_text(encoding="utf-8")
    assert 'lcdSetScreen(prefs.getString("screen", "auto").c_str());' in http_api
    assert 'prefs.putString("screen", lcdScreen());' in http_api
    config = http_api.split("static void handleConfig()", 1)[1].split("\n}\n", 1)[0]
    first_change = config.index("lockState();")
    assert config.index('doc["screen"].is<const char*>()') < first_change, "refuse a wrong screen before changing anything"
    setup_page = http_api.split("static void handleSetupPage()", 1)[1].split("\n}\n", 1)[0]
    assert "<select name='screen'>" in setup_page and "orbitscan::SCREENS[i].title" in setup_page


def test_setup_password_never_leaves_the_rig_over_the_network() -> None:
    http_api = (SRC_DIR / "http_api.cpp").read_text(encoding="utf-8")
    uses = [line.strip() for line in http_api.splitlines() if "g_apPassword" in line]
    allowed = ("static char", "strlcpy(", "WiFi.softAP(", "SETUP_AP_SSID, g_apPassword", "const char* httpApiSetupPassword()")
    assert uses and all(line.startswith(allowed) for line in uses), uses
    assert "httpApiSetupPassword" not in http_api.replace("const char* httpApiSetupPassword()", "")
