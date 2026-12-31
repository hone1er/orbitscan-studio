# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rig's displays: which screen is used, what it is told to show, and keeping private details off it.

The firmware runs here with a pretend screen, 1602 LCD, knob, motors, network and clock (tests/rig_screen).
How a real screen draws the page is tested in the OrbitScan Screens library: https://github.com/hone1er/orbitscan-screens
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from backend.rig_pairing import seal_for_rig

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
    ours = ("main", "motion_controller", "input_shaper", "sweep_controller", "lcd_ui", "knob", "rig_home", "rig_menu", "code_page", "display_privacy", "safety_interlocks")
    sources += [SRC_DIR / f"{name}.cpp" for name in ours]
    flags = ["-std=gnu++17", "-O1", "-Wall", "-Wextra", "-Werror", "-DORBITSCAN_NATIVE_TEST=1", '-DORBITSCAN_FW_VERSION="0.3.0"', "-DORBITSCAN_FW_VERSION_CODE=300U"]
    includes = [f"-I{path}" for path in (PRETEND_RIG / "stubs", SRC_DIR, library)]
    binary = tmp_path_factory.mktemp("displays") / "displays"
    built = subprocess.run([compiler, *flags, *includes, *map(str, sources), "-o", str(binary)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    return binary


def _answer(question: str) -> str:
    """The rig decrypts what Studio has sealed. The cryptography is the real thing, and so is Studio's part."""
    what, *rest = question.split()
    if what == "studio":
        request, rig_key, link = rest
        return " ".join(seal_for_rig(link, rig_key, int(request)))
    given = [bytes.fromhex(text) for text in rest]
    if what == "public":
        return X25519PrivateKey.from_private_bytes(given[0]).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
    if what == "sha256":
        return hashlib.sha256(given[0]).hexdigest()
    try:
        if what == "shared":
            return X25519PrivateKey.from_private_bytes(given[0]).exchange(X25519PublicKey.from_public_bytes(given[1])).hex()
        assert what == "open", question
        return ChaCha20Poly1305(given[0]).decrypt(given[1], given[2], None).hex()
    except (InvalidTag, ValueError):
        return "no"


def play(displays: Path, scenario: str) -> tuple[bool, str]:
    """Whether the scenario went well, and what the pretend rig says about it."""
    with subprocess.Popen([str(displays), scenario], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1) as rig:
        limit = threading.Timer(120, rig.kill)
        limit.start()
        for line in rig.stdout:
            if line.strip() == "ok":
                break
            rig.stdin.write(_answer(line) + "\n")
        said = rig.stderr.read()
        limit.cancel()
    return rig.returncode == 0, said


SCENARIOS = ("privacy", "small display", "page", "choice", "small motor", "home", "menu", "settings", "presses", "motors", "take over",
             "homing", "stop", "servo", "menu limits", "code", "anything")


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_displays(displays: Path, scenario: str) -> None:
    went_well, said = play(displays, scenario)
    assert went_well, said


def test_the_network_code_does_the_same_as_in_the_scenarios() -> None:
    """tests/rig_screen/pretend_rig.cpp takes its place there."""
    http_api = (SRC_DIR / "http_api.cpp").read_text(encoding="utf-8")
    pretend = (PRETEND_RIG / "pretend_rig.cpp").read_text(encoding="utf-8")

    def lines_of(source: str, start: str, end: str) -> list[str]:
        return re.findall(r"^ +(\w.*;)$", source.split(start, 1)[1].split(end, 1)[0], re.MULTILINE)

    stops = lines_of(http_api, "static void handleStop() {", "sendCorsHeaders")
    assert stops and stops == lines_of(pretend, "void studioStops() {", "\n}\n")
    restarts = lines_of(pretend, "void httpApiRestart(bool) {", "\n}\n")
    assert restarts and restarts == lines_of(http_api, "void httpApiRestart(bool intoSetup) {", "\n}\n")[:1]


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


def test_the_displays_wait_while_a_motor_moves_but_the_stop_button_does_not() -> None:
    main = (SRC_DIR / "main.cpp").read_text(encoding="utf-8")
    loop = main.split("void loop() {", 1)[1]
    order = [loop.index(call) for call in ("updateButton();", "if (!motionActive) {", "knobService();", "lcdService(")]
    assert order == sorted(order)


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
