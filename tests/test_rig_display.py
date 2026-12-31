# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for the rig's optional displays in RigController: the 1602 text display and other screens."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import httpx
import pytest

from backend.rig_controller import RigController


class _FakeResponse:
    def __init__(self, status_code: int = 200, payload: Optional[Dict[str, Any]] = None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = str(self._payload)

    def json(self) -> Dict[str, Any]:
        return dict(self._payload)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=httpx.Request("POST", "http://orbitscan-rig.local/display"),
                response=httpx.Response(self.status_code),
            )


class _RecordingClient:
    def __init__(self, response: Optional[_FakeResponse] = None, exc: Optional[Exception] = None) -> None:
        self.is_closed = False
        self.calls: List[Dict[str, Any]] = []
        self._response = response or _FakeResponse(200, {"ok": True, "detected": True})
        self._exc = exc

    async def post(self, url: str, *, json: Any = None, headers: Any = None, timeout: Any = None) -> _FakeResponse:
        self.calls.append({"url": url, "json": json, "headers": dict(headers or {}), "timeout": timeout})
        if self._exc is not None:
            raise self._exc
        return self._response

    async def get(self, url: str, *, headers: Any = None, timeout: Any = None) -> _FakeResponse:
        return await self.post(url, headers=headers, timeout=timeout)

    async def aclose(self) -> None:
        self.is_closed = True


def test_apply_remote_status_parses_detected_and_undetected_display() -> None:
    rig = RigController()
    assert rig.display_detected is False
    assert rig.display_info is None
    assert rig.status_dict()["display_detected"] is False
    assert rig.status_dict()["display_info"] is None

    rig._apply_remote_status(
        {
            "online": True,
            "turntable_deg": 0.0,
            "arm_deg": 20.0,
            "display": {
                "detected": True,
                "type": "lcd1602_i2c",
                "address": "0x3F",
                "sda_pin": 4,
                "scl_pin": 5,
            },
        }
    )
    assert rig.display_detected is True
    assert rig.display_info == {
        "detected": True,
        "type": "lcd1602_i2c",
        "address": "0x3f",
        "sda_pin": 4,
        "scl_pin": 5,
    }
    snap = rig.status_dict()
    assert snap["display_detected"] is True
    assert snap["display_info"]["address"] == "0x3f"

    # Undetected display clears display_detected cleanly
    rig._apply_remote_status(
        {
            "display": {
                "detected": False,
                "type": "none",
                "address": None,
                "sda_pin": 4,
                "scl_pin": 5,
            }
        }
    )
    assert rig.display_detected is False
    assert rig.display_info == {
        "detected": False,
        "type": "none",
        "address": None,
        "sda_pin": 4,
        "scl_pin": 5,
    }

    # Malformed display field resets safely without crashing
    rig._apply_remote_status({"display": "invalid"})
    assert rig.display_detected is False
    assert rig.display_info is None


def test_sanitize_display_line_ascii_and_16_char_clamping() -> None:
    assert RigController._sanitize_display_line(None) == ""
    assert RigController._sanitize_display_line("OrbitScan Ready!") == "OrbitScan Ready!"
    # Truncates strictly at 16 characters
    assert RigController._sanitize_display_line("0123456789ABCDEFGH") == "0123456789ABCDEF"
    assert len(RigController._sanitize_display_line("A very long status line for LCD")) == 16
    # Replaces control chars & non-ASCII with spaces
    sanitized = RigController._sanitize_display_line("Arm 20°\nOK\t\x00\x7f✓")
    assert sanitized == "Arm 20  OK    "
    assert all(0x20 <= ord(ch) <= 0x7E for ch in sanitized)


def test_sanitize_display_line_never_cuts_a_number_short() -> None:
    clean = RigController._sanitize_display_line
    assert clean("Ring 1/4  12/96") == "Ring 1/4  12/96"
    assert clean("Ring 1/4  12/240") == "Ring 1/4  12/240"
    assert clean("Ring 1/4  100/240") == "Ring 1/4 100/240"
    assert clean("Ring 10/12  100/720") == "Ring 10/12"
    assert clean("Ring 1/4  1000/1200") == "Ring 1/4"
    assert clean("4LED R1 Q1 12/384") == "4LED R1 Q1"
    assert clean("Paused  Wait 40s") == "Paused  Wait 40s"


def test_set_display_noops_when_disconnected_simulated_or_undetected() -> None:
    async def _run() -> None:
        rig = RigController()
        fake = _RecordingClient()
        rig._client = fake  # type: ignore[assignment]

        # 1. Disconnected -> False, zero HTTP calls
        assert await rig.set_display("Hello", "World") is False
        assert fake.calls == []

        # 2. Simulated -> False, zero HTTP calls
        await rig.connect("mock://simulator")
        rig._client = fake  # type: ignore[assignment]
        rig.display_detected = True  # even if forced, simulator never hits network
        assert await rig.set_display("Sim", "Test") is False
        assert fake.calls == []

        # 3. Connected real rig, but display_detected=False -> False, zero HTTP calls
        rig.is_simulated = False
        rig.connected = True
        rig.url = "http://orbitscan-rig.local"
        rig.saved_url = rig.url
        rig.display_detected = False
        assert await rig.set_display("Hidden", "Screen") is False
        assert fake.calls == []

        # Disconnect resets display fields
        rig.display_detected = True
        rig.display_info = {"detected": True, "type": "lcd1602_i2c", "address": "0x27", "sda_pin": 4, "scl_pin": 5}
        await rig.disconnect()
        assert rig.display_detected is False
        assert rig.display_info is None

    asyncio.run(_run())


def test_set_display_posts_sanitized_payload_with_auth_and_short_timeout() -> None:
    async def _run() -> None:
        rig = RigController()
        rig.connected = True
        rig.is_simulated = False
        rig.url = "http://orbitscan-rig.local"
        rig.saved_url = rig.url
        rig._auth_token = "secret-rig-token"
        rig._auth_token_host = "orbitscan-rig.local"
        rig.display_detected = True

        fake = _RecordingClient(_FakeResponse(200, {"ok": True, "detected": True, "address": "0x3f"}))
        rig._client = fake  # type: ignore[assignment]

        ok = await rig.set_display(
            "Ring 1 · 05/24 (extra)",
            "Arm 40°\nReady",
            backlight=False,
            ttl_s=9999.0,
        )
        assert ok is True
        assert len(fake.calls) == 1
        call = fake.calls[0]
        assert call["url"] == "http://orbitscan-rig.local/display"
        assert call["timeout"] == pytest.approx(1.5)
        assert call["headers"] == {"X-OrbitScan-Token": "secret-rig-token"}
        assert call["json"] == {
            "line1": "Ring 1   05/24 (",
            "line2": "Arm 40  Ready",
            "backlight": False,
            "ttl_s": 3600.0,
        }
        assert len(call["json"]["line1"]) <= 16
        assert len(call["json"]["line2"]) <= 16

        # Negative / NaN ttl_s clamps safely to 0.0
        assert await rig.set_display("OK", "", ttl_s=-5.0) is True
        assert fake.calls[-1]["json"]["ttl_s"] == 0.0
        assert await rig.set_display("OK", "", ttl_s=float("nan")) is True
        assert fake.calls[-1]["json"]["ttl_s"] == 0.0

    asyncio.run(_run())


def test_set_display_handles_404_undetected_and_timeout_silently() -> None:
    async def _run() -> None:
        rig = RigController()
        rig.connected = True
        rig.is_simulated = False
        rig.url = "http://orbitscan-rig.local"
        rig.saved_url = rig.url
        rig.display_detected = True

        # Older firmware without /display -> HTTP 404 returns False silently
        rig._client = _RecordingClient(_FakeResponse(404, {"error": "Not found"}))  # type: ignore[assignment]
        assert await rig.set_display("Legacy", "FW") is False
        assert rig.last_error is None

        # Timeout / network error -> False silently, does not interrupt scan or set last_error
        rig._client = _RecordingClient(exc=httpx.ReadTimeout("timed out"))  # type: ignore[assignment]
        assert await rig.set_display("Timeout", "Test") is False
        assert rig.last_error is None

        # Firmware reports detected=False -> returns False and caches display_detected=False
        rig._client = _RecordingClient(_FakeResponse(200, {"ok": True, "detected": False}))  # type: ignore[assignment]
        assert await rig.set_display("Unplugged", "LCD") is False
        assert rig.display_detected is False

    asyncio.run(_run())


def test_studio_sees_when_a_rig_that_moves_by_itself_is_done() -> None:
    """Someone turns the table with the knob just when Studio asks how the rig is doing."""

    async def _run() -> None:
        rig = _rig_with_screen(_RecordingClient(_FakeResponse(200, {"busy": True, "turntable_deg": 5.0})))
        await rig.poll_once()
        assert rig.busy is True
        rig._client = _RecordingClient(_FakeResponse(200, {"busy": False, "turntable_deg": 15.0}))  # type: ignore[assignment]
        await rig.poll_once()
        assert (rig.busy, rig.turntable_deg) == (False, 15.0)

    asyncio.run(_run())


def _rig_with_screen(client: _RecordingClient) -> RigController:
    rig = RigController()
    rig.connected = True
    rig.is_simulated = False
    rig.url = rig.saved_url = "http://orbitscan-rig.local"
    rig._client = client  # type: ignore[assignment]
    rig._apply_remote_status({"display": {"detected": True, "type": "ender3-v2", "screen": "auto", "title": "Ender 3 V2"}})
    return rig


def test_screens_the_rig_knows_and_choosing_one() -> None:
    async def _run() -> None:
        known = {"screen": "auto", "screens": [{"id": "ender3-v2", "title": "Ender 3 V2"}, {"id": 7}, "odd"]}
        client = _RecordingClient(_FakeResponse(200, known))
        rig = _rig_with_screen(client)
        assert await rig.list_screens() == {"screen": "auto", "screens": [{"id": "ender3-v2", "title": "Ender 3 V2"}]}

        now = {"detected": True, "type": "ender3-v2", "screen": "ender3-v2", "answered": True, "privacy_mode": False}
        rig._client = client = _RecordingClient(_FakeResponse(200, {"display": now}))  # type: ignore[assignment]
        state = await rig.set_screen(screen="ender3-v2", privacy_mode=False)
        assert client.calls[0]["url"] == "http://orbitscan-rig.local/config"
        assert client.calls[0]["json"] == {"screen": "ender3-v2", "privacy_mode": False}
        assert state["display_info"].items() >= now.items() and "title" not in state["display_info"]

        # Only what changes is sent, and nothing at all for a value that cannot be right
        await rig.set_screen(privacy_mode=True)
        assert client.calls[1]["json"] == {"privacy_mode": True}
        for wrong in ({}, {"screen": ""}, {"screen": "../config"}, {"screen": "x" * 40}):
            with pytest.raises(ValueError):
                await rig.set_screen(**wrong)
        assert len(client.calls) == 2

        rig._client = _RecordingClient(_FakeResponse(400, {"error": "unknown"}))  # type: ignore[assignment]
        with pytest.raises(ValueError, match="does not know that screen"):
            await rig.set_screen(screen="from-the-future")

    asyncio.run(_run())


def test_choosing_a_screen_needs_a_rig_that_can_do_it() -> None:
    async def _run() -> None:
        client = _RecordingClient()
        rig = _rig_with_screen(client)
        rig._apply_remote_status({"display": {"detected": True, "type": "lcd1602_i2c"}})
        with pytest.raises(ValueError, match="too old"):
            await rig.list_screens()
        rig.connected = False
        with pytest.raises(ValueError, match="Connect a rig"):
            await rig.set_screen(screen="off")
        assert client.calls == []

    asyncio.run(_run())
