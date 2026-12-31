# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pairing a phone with a code on the rig's screen: who can allow it, what the rig gets, and what the code opens."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Optional, Set

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient
import httpx
import pytest

from backend import rig_controller, server
from backend.rig_controller import RigController
from backend.rig_pairing import rig_key_from_status, seal_for_rig
from backend.server import hub
from backend.tls_certs import cert_public_key_sha256, ensure_tls_certificate

OWNER = "owner-token-for-the-pairing-tests"
STUDIO_IP = "192.0.2.50"
RIG_IP = "192.0.2.44"
ALLOW_FIRST = ["Allow this first in", "OrbitScan Studio."]
RIG_HTTP = Path(__file__).resolve().parent.parent / "firmware/esp32_orbitscan_rig/src/http_api.cpp"


class _Rig:
    """A rig as Studio sees it on the network. It opens a seal like firmware/esp32_orbitscan_rig/src/code_page.cpp."""

    is_closed = False

    def __init__(self) -> None:
        self._secret = X25519PrivateKey.generate()
        self.key = self._secret.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.status: Dict[str, Any] = {
            "online": True,
            "ip": RIG_IP,
            "hostname": "orbitscan-rig.local",
            "button_trigger_seq": 0,
            "pending_action": None,
            "pairing_key": self.key.hex(),
            "display": {"detected": True, "type": "ender3-v2", "title": "Ender 3 V2", "screen": "auto"},
        }
        self.shows: List[Any] = []  # A link for each code, and two lines for each explanation
        self.shown_for_s: List[int] = []
        self.got: Set[str] = set()  # Names in what Studio has sent
        self.display: List[str] = []
        self.trouble: Optional[str] = None

    async def get(self, url: str, **_kw: Any) -> httpx.Response:
        return httpx.Response(200, json=self.status, request=httpx.Request("GET", url))

    async def post(self, url: str, json: Any = None, **_kw: Any) -> httpx.Response:
        if self.trouble == "off":
            raise httpx.ConnectError("The rig is off")
        if self.trouble == "nobody waits":
            return httpx.Response(409, json={}, request=httpx.Request("POST", url))
        if url.endswith("/pairing-code"):
            assert url == f"http://{RIG_IP}/pairing-code"
            assert json["request"] == self.status["button_trigger_seq"]
            self.got |= json.keys()
            self.shows.append(self.open(json) if "sealed" in json else [json["line1"], json["line2"]])
            if "sealed" in json:
                self.shown_for_s.append(json["expires_in_s"])
        elif url.endswith("/display"):
            self.display.append(json["line1"])
        return httpx.Response(200, json={"ok": True, "detected": True}, request=httpx.Request("POST", url))

    async def aclose(self) -> None:
        pass

    def open(self, answer: Dict[str, Any]) -> str:
        studio_key = bytes.fromhex(answer["key"])
        shared = self._secret.exchange(X25519PublicKey.from_public_bytes(studio_key))
        about = b"orbitscan-pairing-v1" + answer["request"].to_bytes(4, "big") + shared + studio_key + self.key
        seal = ChaCha20Poly1305(hashlib.sha256(about).digest())
        return seal.decrypt(bytes(12), bytes.fromhex(answer["sealed"]), None).decode("ascii")


class _Studio:
    """Studio with a sign-in, and a rig on the network that nobody has connected yet."""

    def __init__(self, page: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        self.page = page
        self.pages_hear: List[Any] = []
        self._monkeypatch = monkeypatch
        monkeypatch.setattr(hub, "clients", {"a_scan": {}})
        monkeypatch.setattr(hub, "broadcast", self._tell_the_pages)
        self.rig = _Rig()
        self.start()

    async def _tell_the_pages(self, session_id: str, message: Dict[str, Any], roles: Any = None) -> None:
        assert session_id == "a_scan"
        if message["type"] == "rig_updated":
            message = {"allowed": message["rig"]["pairing_allowed"]}
        self.pages_hear.append((message, roles))

    def start(self) -> None:
        """Only the files are left from before."""
        control = RigController()
        control.add_button_listener(hub._on_rig_button_event)
        control._client = self.rig  # type: ignore[assignment]
        self._monkeypatch.setattr(hub, "rig", control)

    def call(self, path: str, body: Dict[str, Any], token: Optional[str] = OWNER) -> httpx.Response:
        self.page.cookies.clear()
        return self.page.post(path, json=body, headers={"X-OrbitScan-Token": token} if token else {})

    def connect(self, token: Optional[str] = OWNER, path: str = "/api/rig/connect") -> Optional[bool]:
        """Returns whether pairing at the rig is allowed then."""
        hub.rig._client = self.rig  # type: ignore[assignment]  # Disconnecting closes it
        reply = self.call(path, {"url": f"http://{RIG_IP}"}, token)
        assert reply.status_code == 200, reply.text
        return reply.json().get("rig", reply.json())["pairing_allowed"]

    def allow(self, choice: bool) -> Optional[bool]:
        reply = self.call("/api/rig/pairing", {"allow": choice})
        assert reply.status_code == 200, reply.text
        return reply.json()["pairing_allowed"]

    def choose_pair_phone(self, tells_studio: bool = True) -> Any:
        """Someone chooses "Pair phone" at the rig. Returns what the rig shows then."""
        number = self.rig.status["button_trigger_seq"] + 1
        self.rig.status.update(button_trigger_seq=number, pending_action="pair_phone")
        if tells_studio:
            from_the_rig = TestClient(server.app, client=(RIG_IP, 50000))
            reply = from_the_rig.post("/api/rig/button-trigger", json={"action": "pair_phone", "seq": number})
            assert reply.status_code == 200, reply.text
        else:
            asyncio.run(hub.rig.poll_once())
        return self.rig.shows[-1] if self.rig.shows else None

    def pair(self, code: str, name: str = "My phone") -> httpx.Response:
        return self.call("/api/auth/pair-exchange", {"code": code, "device_name": name}, token=None)


@pytest.fixture()
def studio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Studio]:
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", OWNER)
    monkeypatch.delenv("ORBITSCAN_RIG_TOKEN", raising=False)
    monkeypatch.setattr(server, "CERTS_DIR", tmp_path / "certs")
    monkeypatch.setattr(server, "_PAIR_CODES", {})
    monkeypatch.setattr(server, "_PAIR_EXCHANGE_FAILS", {})
    monkeypatch.setattr(server, "_PAIRED_DEVICES_CACHE", None)
    monkeypatch.setattr(server, "detect_network_interfaces", lambda: {"lan_ip": STUDIO_IP})
    for name, value in (("rig_pair_code", ""), ("protocol", "https"), ("port", 8443), ("lan_ip", "192.0.2.9")):
        monkeypatch.setattr(hub, name, value)  # The address is from before, and Studio has another one now
    for name, value in (("usb_ip", None), ("all_local_ips", []), ("interfaces", []), ("_net_cache_at", None)):
        monkeypatch.setattr(hub, name, value)
    ensure_tls_certificate(server.CERTS_DIR, lan_ip=STUDIO_IP)
    with TestClient(server.app, client=(STUDIO_IP, 50000)) as page:
        yield _Studio(page, monkeypatch)


def _fields(link: str) -> Dict[str, str]:
    return dict(part.split("=", 1) for part in urllib.parse.urlparse(link).fragment.split("&"))


# ===================== WHAT TRAVELS TO THE RIG =====================


def test_what_counts_as_the_key_of_a_rig() -> None:
    key = "0123456789abcdef" * 4
    assert rig_key_from_status({"pairing_key": key}) == key
    for wrong in (None, "", 7, [key], key[:-1], key + "0", key + "\n", key[:-1] + "g", key.upper()):
        assert rig_key_from_status({"pairing_key": wrong}) == "", wrong
    assert rig_key_from_status({}) == ""


def test_only_the_rig_that_asked_can_read_the_code() -> None:
    rig, link = _Rig(), f"https://{STUDIO_IP}:8443/phone#pk={'a' * 64}&pair={'b' * 32}"

    def _seal(request: int) -> Dict[str, Any]:
        key, sealed = seal_for_rig(link, rig.key.hex(), request)
        return {"request": request, "key": key, "sealed": sealed}

    first, again = _seal(7), _seal(7)
    assert rig.open(first) == rig.open(again) == link
    assert first["key"] != again["key"] and first["sealed"] != again["sealed"]
    assert link.encode().hex() not in first["sealed"]

    changed = f"{int(first['sealed'][:2], 16) ^ 1:02x}{first['sealed'][2:]}"
    for reader, answer in (
        (_Rig(), first),
        (rig, {**first, "request": 8}),
        (rig, {**first, "key": again["key"]}),
        (rig, {**first, "sealed": changed}),
    ):
        with pytest.raises(InvalidTag):
            reader.open(answer)


# ===================== FROM THE RIG TO THE PAIRED PHONE =====================


def test_pair_a_phone_with_the_code_on_the_rig(studio: _Studio) -> None:
    assert studio.connect() is True
    studio.pages_hear.clear()
    link = studio.choose_pair_phone()
    assert link.startswith(f"https://{STUDIO_IP}:8443/phone#")
    fields = _fields(link)
    assert fields.keys() == {"pk", "pair"}  # Anything more would make the code too large for a small screen
    assert fields["pk"] == cert_public_key_sha256(server.CERTS_DIR / "orbitscan.crt")
    assert studio.rig.shown_for_s == [117]  # A little shorter than the code works
    assert studio.pages_hear == []

    paired = studio.pair(fields["pair"])
    assert paired.status_code == 200, paired.text
    assert studio.pair(fields["pair"]).status_code == 401  # Once only
    assert studio.pages_hear == [({"type": "paired_at_rig", "device_name": "My phone"}, {"studio"})]
    deadline = time.monotonic() + 2
    while not studio.rig.display and time.monotonic() < deadline:
        time.sleep(0.01)
    assert studio.rig.display == ["Phone Paired!"]

    # The phone is a paired device like any other: it can use Studio, but not let others in
    phone = paired.json()["device_token"]
    assert studio.page.get("/api/rig/status", headers={"X-OrbitScan-Token": phone}).status_code == 200
    assert studio.call("/api/auth/pair-code", {}, phone).status_code == 403
    assert [device["allow_cad_exec"] for device in server._load_paired_devices_locked()] == [False]


def test_one_code_for_each_request_and_only_the_newest_works(studio: _Studio) -> None:
    studio.connect()
    first = studio.choose_pair_phone()
    asyncio.run(hub.rig.poll_once())  # Studio also asks the rig, and finds the same request again
    assert studio.rig.shows == [first]

    second = studio.choose_pair_phone(tells_studio=False)
    assert studio.rig.shows == [first, second]
    assert studio.pair(_fields(first)["pair"]).status_code == 401
    assert studio.pair(_fields(second)["pair"]).status_code == 200


def test_a_code_in_studio_has_nothing_to_do_with_the_rig(studio: _Studio) -> None:
    studio.connect()
    code = studio.call("/api/auth/pair-code", {}).json()["code"]
    at_the_rig = studio.choose_pair_phone()
    assert studio.pair(code).status_code == 200
    assert studio.pair(_fields(at_the_rig)["pair"]).status_code == 200
    time.sleep(0.05)
    assert studio.rig.display == ["Phone Paired!"]


def test_without_a_sign_in_the_code_only_opens_the_page(studio: _Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN")
    assert studio.connect(token=None) is True
    assert _fields(studio.choose_pair_phone()).keys() == {"pk"}


# ===================== WHO CAN ALLOW IT =====================


@pytest.mark.parametrize("way", ["a phone", "a phone looks for it", "studio looks for it", "studio starts", "the rig wakes it"])
def test_only_the_owner_allows_it(studio: _Studio, way: str) -> None:
    code = studio.call("/api/auth/pair-code", {}).json()["code"]
    phone = studio.pair(code).json()["device_token"]
    if way == "a phone":
        assert studio.connect(phone) is False
    elif way == "a phone looks for it":
        assert studio.connect(phone, "/api/rig/auto-connect") is False
    elif way == "studio looks for it":
        assert studio.connect(OWNER, "/api/rig/auto-connect") is False
    elif way == "studio starts":
        asyncio.run(hub.rig.connect(f"http://{RIG_IP}"))
    else:
        hub.rig._state_path().write_text(f'{{"url": "http://{RIG_IP}", "ip": "{RIG_IP}"}}', encoding="utf-8")
    assert studio.choose_pair_phone() == ALLOW_FIRST
    assert hub.rig.pairing_allowed is False
    assert hub.rig_pair_code == ""

    for token, answer in ((None, 401), ("wrong", 401), (phone, 403)):
        assert studio.call("/api/rig/pairing", {"allow": True}, token).status_code == answer
        assert hub.rig.pairing_allowed is False
    assert studio.allow(True) is True
    assert _fields(studio.choose_pair_phone()).keys() == {"pk", "pair"}


def test_switched_off_stays_off_and_on_stays_on(studio: _Studio) -> None:
    assert studio.connect() is True
    studio.pages_hear.clear()
    assert studio.allow(False) is False
    assert studio.pages_hear == [({"allowed": False}, None)]
    assert studio.choose_pair_phone() == ALLOW_FIRST
    assert studio.connect() is False
    studio.start()
    assert studio.connect() is False
    studio.start()
    hub.rig.load_saved_state()
    assert studio.connect() is False
    assert studio.choose_pair_phone() == ALLOW_FIRST

    assert studio.allow(True) is True
    studio.start()
    asyncio.run(hub.rig.connect(hub.rig.load_saved_state()["url"]))
    assert hub.rig.pairing_allowed is True


@pytest.mark.parametrize("and_back", [False, True])
@pytest.mark.parametrize("way", ["switched off", "disconnected"])
def test_switching_it_off_ends_the_code_on_the_screen(studio: _Studio, way: str, and_back: bool) -> None:
    studio.connect()
    code = _fields(studio.choose_pair_phone())["pair"]
    if way == "switched off":
        assert studio.allow(False) is False
        assert not and_back or studio.allow(True) is True
    else:
        assert studio.call("/api/rig/disconnect", {}).status_code == 200
        assert not and_back or studio.connect() is True
    assert studio.pair(code).status_code == 401
    assert server._load_paired_devices_locked() == []


@pytest.mark.parametrize("other", ["another rig", "the simulator"])
def test_a_code_opens_nothing_while_something_else_is_connected(studio: _Studio, other: str) -> None:
    studio.connect()
    code = _fields(studio.choose_pair_phone())["pair"]
    if other == "another rig":
        studio.rig = _Rig()
        assert studio.connect() is False
    else:
        assert studio.call("/api/rig/connect", {"url": "mock://simulator"}).status_code == 200
    assert studio.pair(code).status_code == 401
    assert server._load_paired_devices_locked() == []


def test_somebody_else_with_the_address_of_the_rig_gets_no_code(studio: _Studio) -> None:
    studio.connect()
    studio.rig = _Rig()
    hub.rig._client = studio.rig  # type: ignore[assignment]
    asyncio.run(hub.rig.poll_once())
    assert studio.choose_pair_phone() == ALLOW_FIRST
    assert studio.connect() is False  # Nor after connecting again, until the owner allows this one too
    assert studio.allow(True) is True
    assert "pair" in _fields(studio.choose_pair_phone())


def test_the_rig_reads_what_studio_sends(studio: _Studio) -> None:
    studio.connect()
    studio.choose_pair_phone()
    studio.allow(False)
    studio.choose_pair_phone()
    source = RIG_HTTP.read_text(encoding="utf-8")
    handler = source[source.index("static void handlePairingCode() {") :]
    assert studio.rig.got == set(re.findall(r'doc\["(\w+)"\]', handler[: handler.index("\n}\n")]))
    assert 'server.on("/pairing-code", HTTP_POST, handlePairingCode);' in source
    assert 'doc["pairing_key"] = codePagePublicKey();' in source


def test_the_explanation_fits_the_screen_of_the_rig(studio: _Studio) -> None:
    studio.connect()
    studio.allow(False)
    assert all(0 < len(line) <= 21 for line in studio.choose_pair_phone())


def test_rigs_that_cannot_show_a_code(studio: _Studio) -> None:
    newer, older = studio.rig.status, {k: v for k, v in studio.rig.status.items() if k != "pairing_key"}
    studio.rig.status = older
    assert studio.connect() is None
    for choice in (True, False):
        reply = studio.call("/api/rig/pairing", {"allow": choice})
        assert (reply.status_code, "Older rig software cannot" in reply.text) == (400, True)
    studio.rig.status = newer
    assert studio.connect() is True
    studio.rig.status = older
    assert studio.connect() is None

    for path, body in (("/api/rig/connect", {"url": "mock://simulator"}), ("/api/rig/disconnect", {})):
        studio.rig.status = newer
        assert studio.connect() is True
        assert studio.call(path, body).json()["pairing_allowed"] is None


def test_wrong_requests(studio: _Studio) -> None:
    studio.connect()
    for body in ({}, {"allow": 1}, {"allow": "yes"}, {"allow": None}):
        assert studio.call("/api/rig/pairing", body).status_code == 400, body
    assert hub.rig.pairing_allowed is True
    assert studio.call("/api/rig/simulate-button", {"action": "pair_phone"}).status_code == 400
    for number in (-1, 2**32):  # The rig counts from 1, with 32 bits
        studio.rig.status["button_trigger_seq"] = number - 1
        assert studio.choose_pair_phone() is None


@pytest.mark.parametrize("trouble", ["off", "nobody waits", "a key that fits nothing"])
def test_a_rig_that_does_not_take_the_answer(studio: _Studio, trouble: str, caplog: pytest.LogCaptureFixture) -> None:
    key = studio.rig.status["pairing_key"]
    if trouble == "a key that fits nothing":
        studio.rig.status["pairing_key"] = "0" * 64
    studio.connect()
    studio.rig.trouble = trouble
    assert studio.choose_pair_phone() is None
    assert "The rig did not take the answer to its pairing request" in caplog.text
    assert server._PAIR_CODES == {}  # Nobody can see that code, so it must not work either

    studio.rig.trouble = None
    studio.rig.status["pairing_key"] = key
    studio.connect()
    studio.allow(True)
    assert "pair" in _fields(studio.choose_pair_phone())
    assert len(server._PAIR_CODES) == 1


def test_a_restarted_rig_counts_from_one_again(studio: _Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(rig_controller, "time", SimpleNamespace(monotonic=lambda: now[0], perf_counter=time.perf_counter))
    studio.connect()
    first = studio.choose_pair_phone()
    studio.rig.status["button_trigger_seq"] = 0
    now[0] += 7.0  # The same press can still arrive a second time
    assert studio.choose_pair_phone() == first and len(studio.rig.shows) == 1
    studio.rig.status["button_trigger_seq"] = 0
    now[0] += 4.0
    second = studio.choose_pair_phone()
    assert len(studio.rig.shows) == 2
    assert studio.pair(_fields(second)["pair"]).status_code == 200
