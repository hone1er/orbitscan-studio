# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the rig joins the Wi-Fi and stays reachable."""

from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "firmware" / "esp32_orbitscan_rig" / "src"


def test_wifi_power_saving_is_off_before_the_rig_connects() -> None:
    """The chip sleeps between beacons by default, so every message to the rig would have to wait for it."""
    source = (SRC / "http_api.cpp").read_text(encoding="utf-8")
    assert "WiFi.setSleep(true)" not in source
    after_every_station_start = source.split("WiFi.mode(WIFI_STA);")[1:]
    assert after_every_station_start
    for rest in after_every_station_start:
        assert rest.index("WiFi.setSleep(false);") < rest.index("WiFi.begin(")


def test_the_loop_rests_while_nothing_moves_but_never_while_a_motor_steps() -> None:
    """Without the rest a real rig answered 22 of 140 pings, with it 440 of 440, on the same board and network."""
    source = (SRC / "main.cpp").read_text(encoding="utf-8")
    loop = source[source.index("void loop() {") :]
    assert loop.rstrip().endswith("if (!isMotionActive()) delay(IDLE_PAUSE_MS);\n}")
    assert loop.count("delay(") == 1
    assert "IDLE_PAUSE_MS = 1U;" in source


def test_the_displays_are_not_served_in_every_round() -> None:
    """They are most of the work of the loop, and that work is what disturbs the radio."""
    source = (SRC / "main.cpp").read_text(encoding="utf-8")
    loop = source[source.index("void loop() {") :]
    before_display = loop[: loop.index("lcdService(")]
    assert "millis() - lastDisplayMs) >= DISPLAY_SERVICE_MS" in before_display
