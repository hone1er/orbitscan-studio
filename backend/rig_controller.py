# SPDX-License-Identifier: AGPL-3.0-or-later
"""ESP32 Motorized Lazy Susan + Servo Elevation Arm Controller (v0.2).

Communicates over LAN Wi-Fi with the ESP32 OrbitScan AutoRig firmware
(http://orbitscan-rig.local or IP) AND includes a built-in virtual rig simulator
(mock://simulator) for dry-run testing without hardware attached.

Features:
- SSRF-hardened URL validation (blocks metadata/link-local IPs & non-HTTP schemes)
- Optional `X-OrbitScan-Token` shared-secret auth header (`ORBITSCAN_RIG_TOKEN`)
- Fast bounded parallel LAN auto-discovery (`discover_rigs`)
- Physical Start Scan push-button support (GPIO 27): receives ESP32 push webhooks
  AND polls `/status` `button_trigger_seq` / `pending_action` with `POST /button/ack`
  and sequence deduplication so one press never triggers twice.
- Pairing a phone with a code on the rig's screen, once the owner of Studio allows it
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import re
import socket
import threading
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
import urllib.parse
import uuid
import weakref

import httpx

from backend.rig_pairing import rig_key_from_status
from backend.security import get_rig_token, validate_outbound_url
from backend.tls_certs import detect_lan_ip

logger = logging.getLogger(__name__)

# What someone can ask Studio for at the rig
_RIG_ACTIONS = ("start_scan", "abort_scan", "pair_phone")
# The rig tells Studio about a press, and Studio also asks the rig, so the same one can arrive twice within seconds. The
# rig numbers them from 1 again when it restarts: remembering them for longer would swallow new ones.
_SAME_PRESS_S = 10.0


def _format_exc_detail(exc: BaseException) -> str:
    msg = str(exc).strip()
    name = type(exc).__name__
    if not msg:
        return name
    return msg if name in msg else f"{name}: {msg}"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _norm_mdns_host(name: Optional[str]) -> str:
    host = str(name or "").strip().lower().rstrip(".")
    if host.endswith(".local"):
        host = host[:-6]
    return host


def _replace_url_host(raw_url: str, new_host: str) -> str:
    parsed = urllib.parse.urlparse(raw_url)
    port = parsed.port
    host_part = f"[{new_host}]" if ":" in new_host and not new_host.startswith("[") else new_host
    netloc = f"{host_part}:{port}" if port is not None else host_part
    return urllib.parse.urlunparse(parsed._replace(netloc=netloc))


async def _resolve_local_ipv4(hostname: str, timeout_s: float = 0.8) -> Optional[str]:
    """Resolve a `.local` mDNS hostname to IPv4 in a daemon thread with a hard timeout."""
    clean_host = str(hostname or "").strip().rstrip(".")
    if not clean_host.lower().endswith(".local"):
        return None
    loop = asyncio.get_running_loop()
    done = asyncio.Event()
    result: Dict[str, Optional[str]] = {"ip": None}

    def _lookup() -> None:
        try:
            infos = socket.getaddrinfo(clean_host, None, socket.AF_INET, socket.SOCK_STREAM)
            for info in infos:
                candidate = info[4][0]
                try:
                    ip_obj = ipaddress.IPv4Address(candidate)
                except ValueError:
                    continue
                if (
                    not ip_obj.is_loopback
                    and not ip_obj.is_link_local
                    and not ip_obj.is_multicast
                    and not ip_obj.is_unspecified
                ):
                    result["ip"] = str(ip_obj)
                    break
        except OSError:
            pass
        finally:
            try:
                loop.call_soon_threadsafe(done.set)
            except RuntimeError:
                pass

    t = threading.Thread(target=_lookup, name="orbitscan-mdns-resolve", daemon=True)
    t.start()
    try:
        await asyncio.wait_for(done.wait(), timeout=max(0.1, float(timeout_s)))
    except asyncio.TimeoutError:
        return None
    return result["ip"]


class RigNotHomedError(RuntimeError):
    """Raised when an arm move is attempted in planetary stepper mode before homing."""


class RigController:
    def __init__(
        self,
        names_path_getter: Optional[Callable[[], Path]] = None,
        state_path_getter: Optional[Callable[[], Path]] = None,
    ) -> None:
        self.url: Optional[str] = None
        self.saved_url: Optional[str] = None
        self.saved_ip: Optional[str] = None
        self.saved_hostname: Optional[str] = None
        self.name: Optional[str] = None
        self.connected: bool = False
        self.is_simulated: bool = False
        self.turntable_deg: float = 0.0
        self.arm_deg: float = 20.0
        self.led_mask: int = 0
        self.busy: bool = False
        self._moves_by_itself: bool = False  # Someone uses the knob at the rig
        self.motor_type: str = "28BYJ-48"
        self.fw_version: str = "0.2.0"
        self.elev_mode: str = "servo"
        self.elevation_gear_ratio: float = 1.0
        self.elev_dir_invert: bool = False
        self.rig_profile: str = "compact"
        self.arm_homed: bool = True
        self.home_switch_triggered: bool = False
        self.hostname: Optional[str] = None
        self.ip: Optional[str] = None
        self.rssi: Optional[int] = None
        self.uptime_s: Optional[int] = None
        self.latency_ms: Optional[float] = None
        self.ap_mode: bool = False
        self.auth_required: bool = False
        self.button_pressed: bool = False
        self.button_trigger_seq: int = 0
        self.pending_action: Optional[str] = None
        self.studio_callback_url: Optional[str] = None
        self.last_button_event: Optional[Dict[str, Any]] = None
        self.last_error: Optional[str] = None
        self.display_detected: bool = False
        self.display_info: Optional[Dict[str, Any]] = None
        self.sweep_active: bool = False
        self.sweep_id: Optional[str] = None
        self.sweep_supported: bool = False
        self.led_sequence_supported: bool = False
        self.led_quadrants: int = 0
        self.shaper_supported: bool = False
        self.input_shaper: Dict[str, Any] = {
            "type": "none",
            "tt_freq_hz": 0.0,
            "elev_freq_hz": 0.0,
            "damping": 0.05,
        }
        self.pairing_key: str = ""  # Of the connected rig, or "" when its software cannot show a pairing code
        self.trusted_pairing_key: Optional[str] = None  # The owner's choice: this key, "" for none, None for not asked yet
        self._status_epoch: str = uuid.uuid4().hex[:8]
        self._status_seq: int = 0

        self._names_path_getter: Optional[Callable[[], Path]] = names_path_getter
        self._state_path_getter: Optional[Callable[[], Path]] = state_path_getter
        self._names_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._user_disconnected: bool = False
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._auth_token: Optional[str] = None
        self._auth_token_host: Optional[str] = None
        self._last_handled_seq: int = 0
        self._recent_btn_seqs: Dict[Tuple[str, int], float] = {}
        self._sim_seq: int = 0
        self._client: Optional[httpx.AsyncClient] = None
        self._motion_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
        self._stop_requested: bool = False
        self._display_in_flight: bool = False
        self._monitor_task: Optional[asyncio.Task] = None
        self._button_listeners: List[Callable[[Dict[str, Any]], Awaitable[None]]] = []
        self._status_listeners: List[Callable[[Dict[str, Any]], Awaitable[None]]] = []

    @staticmethod
    def _sanitize_rig_name(raw: Any) -> str:
        if raw is None or isinstance(raw, bool):
            return ""
        clean = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw))
        clean = re.sub(r"\s+", " ", clean).strip()
        return clean[:40]

    def _names_path(self) -> Path:
        if self._names_path_getter is not None:
            return self._names_path_getter()
        return Path(__file__).resolve().parent.parent / "scans" / "_rig_names.json"

    def _state_path(self) -> Path:
        if self._state_path_getter is not None:
            return self._state_path_getter()
        return Path(__file__).resolve().parent.parent / "scans" / "_rig_state.json"

    def _read_rig_state(self) -> Dict[str, Any]:
        try:
            data = json.loads(self._state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def load_saved_state(self) -> Dict[str, Optional[str]]:
        """Load the last real rig's non-secret endpoint metadata (`url`, `ip`, `hostname`)."""
        with self._state_lock:
            data = self._read_rig_state()
        clean_url = str(data.get("url") or "").strip() or None
        if clean_url and clean_url.startswith("mock://"):
            clean_url = None
        clean_ip = str(data.get("ip") or "").strip() or None
        clean_host = str(data.get("hostname") or "").strip() or None
        if clean_url:
            self.saved_url = clean_url
        if clean_ip:
            self.saved_ip = clean_ip
        if clean_host:
            self.saved_hostname = clean_host
        return {"url": self.saved_url, "ip": self.saved_ip, "hostname": self.saved_hostname}

    def _save_rig_state(self) -> None:
        if self.is_simulated or not (self.url or self.ip):
            return
        if self.url and self.url.startswith("mock://"):
            return
        with self._state_lock:
            path = self._state_path()
            payload = {**self._read_rig_state(), "url": self.url, "ip": self.ip, "hostname": self.hostname}
            if self.trusted_pairing_key is None:
                self.trusted_pairing_key = payload.get("pairing_key")
            else:
                payload["pairing_key"] = self.trusted_pairing_key
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.parent / f".rig_state.{uuid.uuid4().hex[:8]}.tmp"
                tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
                os.replace(tmp, path)
            except Exception:
                pass

    def _load_rig_names(self) -> Dict[str, str]:
        path = self._names_path()
        try:
            if not path.is_file():
                return {}
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {}
            out: Dict[str, str] = {}
            for k, v in data.items():
                if isinstance(k, str) and isinstance(v, str):
                    clean_v = self._sanitize_rig_name(v)
                    if clean_v:
                        out[k] = clean_v
            return out
        except Exception:
            return {}

    def _save_rig_names(self, names: Dict[str, str]) -> None:
        path = self._names_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.parent / f".rig_names.{uuid.uuid4().hex[:8]}.tmp"
            tmp.write_text(json.dumps(names, indent=2, sort_keys=True), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            pass

    @classmethod
    def _rig_identity_keys(
        cls,
        *,
        url: Optional[str] = None,
        hostname: Optional[str] = None,
        ip: Optional[str] = None,
        is_simulated: bool = False,
    ) -> List[str]:
        if is_simulated or (url and url.startswith("mock://")):
            return ["simulator"]
        keys: List[str] = []
        if hostname:
            h = _norm_mdns_host(hostname)
            if h:
                keys.append(f"hostname:{h}")
        if url:
            clean_u = str(url).strip().rstrip("/").lower()
            if clean_u:
                keys.append(f"url:{clean_u}")
        if ip:
            clean_ip = str(ip).strip().lower()
            if clean_ip:
                keys.append(f"ip:{clean_ip}")
        return keys or ["default"]

    def _lookup_saved_rig_name(
        self,
        *,
        url: Optional[str] = None,
        hostname: Optional[str] = None,
        ip: Optional[str] = None,
        is_simulated: bool = False,
    ) -> Optional[str]:
        with self._names_lock:
            names = self._load_rig_names()
        for key in self._rig_identity_keys(url=url, hostname=hostname, ip=ip, is_simulated=is_simulated):
            if key in names:
                return names[key]
        return None

    def add_button_listener(self, cb: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        if cb not in self._button_listeners:
            self._button_listeners.append(cb)

    def add_status_listener(self, cb: Callable[[Dict[str, Any]], Awaitable[None]]) -> None:
        if cb not in self._status_listeners:
            self._status_listeners.append(cb)

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._motion_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._motion_locks[loop] = lock
        return lock

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            limits = httpx.Limits(max_connections=8, max_keepalive_connections=0)
            self._client = httpx.AsyncClient(timeout=10.0, limits=limits)
        return self._client

    async def _close_client(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    @staticmethod
    def _origin_key(raw_url: Optional[str]) -> Optional[Tuple[str, str, int]]:
        if not raw_url or raw_url.startswith("mock://"):
            return None
        try:
            p = urllib.parse.urlparse(raw_url)
            if p.scheme not in ("http", "https") or not p.hostname:
                return None
            port = p.port or (443 if p.scheme == "https" else 80)
            return (p.scheme.lower(), p.hostname.lower(), port)
        except ValueError:
            return None

    @staticmethod
    def _is_valid_rig_status(data: Any) -> bool:
        if not isinstance(data, dict):
            return False
        return bool(
            data.get("online") is True
            or ("turntable_deg" in data and "arm_deg" in data)
        )

    def _is_trusted_rig_url(self, target_url: Optional[str]) -> bool:
        key = self._origin_key(target_url)
        if key is None:
            return False
        trusted_keys = {
            k
            for k in (self._origin_key(self.url), self._origin_key(self.saved_url))
            if k is not None
        }
        return key in trusted_keys

    @staticmethod
    def _matches_configured_rig_host(target_url: Optional[str]) -> bool:
        """Return True only when target_url's hostname matches ORBITSCAN_RIG_HOST."""
        if not target_url or target_url.startswith("mock://"):
            return False
        try:
            target_host = (urllib.parse.urlparse(target_url).hostname or "").strip().lower()
        except ValueError:
            return False
        if not target_host:
            return False
        cfg_raw = os.environ.get("ORBITSCAN_RIG_HOST", "orbitscan-rig.local").strip() or "orbitscan-rig.local"
        if "://" not in cfg_raw:
            cfg_raw = f"http://{cfg_raw}"
        try:
            cfg_host = (urllib.parse.urlparse(cfg_raw).hostname or "").strip().lower()
        except ValueError:
            return False
        return bool(cfg_host) and target_host == cfg_host

    def _headers(self, target_url: Optional[str] = None) -> Dict[str, str]:
        """Return rig auth header ONLY for a verified connected/saved rig whose host matches the token's bound host."""
        effective_url = target_url if target_url is not None else self.url
        if not self._is_trusted_rig_url(effective_url):
            return {}
        target_host: Optional[str] = None
        if effective_url and not effective_url.startswith("mock://"):
            try:
                target_host = (urllib.parse.urlparse(effective_url).hostname or "").strip().lower() or None
            except ValueError:
                target_host = None
        if self._auth_token and self._auth_token_host and target_host == self._auth_token_host:
            return {"X-OrbitScan-Token": self._auth_token}
        env_token = get_rig_token()
        if env_token and self._matches_configured_rig_host(effective_url):
            return {"X-OrbitScan-Token": env_token}
        return {}

    def status_dict(self) -> Dict[str, Any]:
        self._status_seq += 1
        return {
            "status_epoch": self._status_epoch,
            "status_seq": self._status_seq,
            "connected": self.connected,
            "url": self.url,
            "name": self.name,
            "is_simulated": self.is_simulated,
            "turntable_deg": round(self.turntable_deg, 2),
            "arm_deg": round(self.arm_deg, 1),
            "led_mask": self.led_mask,
            "busy": self.busy,
            "motor_type": self.motor_type,
            "fw_version": self.fw_version,
            "elev_mode": self.elev_mode,
            "elevation_gear_ratio": round(self.elevation_gear_ratio, 2),
            "elev_dir_invert": self.elev_dir_invert,
            "rig_profile": self.rig_profile,
            "arm_homed": self.arm_homed,
            "home_switch_triggered": self.home_switch_triggered,
            "hostname": self.hostname,
            "ip": self.ip,
            "rssi": self.rssi,
            "uptime_s": self.uptime_s,
            "latency_ms": self.latency_ms,
            "ap_mode": self.ap_mode,
            "auth_required": self.auth_required,
            "button_ready": bool(self.connected),
            "button_pressed": self.button_pressed,
            "button_trigger_seq": self.button_trigger_seq,
            "last_button_event": self.last_button_event,
            "last_error": self.last_error,
            "display_detected": self.display_detected,
            "display_info": dict(self.display_info) if isinstance(self.display_info, dict) else None,
            "sweep_active": self.sweep_active,
            "sweep_id": self.sweep_id,
            "sweep_supported": self.sweep_supported,
            "led_sequence_supported": self.led_sequence_supported,
            "led_quadrants": 4 if (self.led_quadrants >= 4 or self.led_sequence_supported) else int(self.led_quadrants),
            "shaper_supported": self.shaper_supported,
            "input_shaper": dict(self.input_shaper),
            "pairing_allowed": self.pairing_allowed,
            "capabilities": {
                "led_quadrants": bool(self.led_quadrants >= 4 or self.led_sequence_supported),
                "led_sequence_supported": bool(self.led_sequence_supported),
                "sweep_supported": bool(self.sweep_supported),
                "shaper_supported": bool(self.shaper_supported),
            },
        }

    def _normalize_rig_url(self, raw_url: str) -> str:
        clean = str(raw_url or "").strip().rstrip("/")
        if not clean:
            default_host = os.environ.get("ORBITSCAN_RIG_HOST", "orbitscan-rig.local").strip() or "orbitscan-rig.local"
            clean = default_host
        if clean.startswith("mock://"):
            return "mock://simulator"
        if "://" not in clean:
            clean = f"http://{clean}"
        return validate_outbound_url(clean, allow_mock=True, allow_loopback=True).rstrip("/")

    async def _emit_status_update(self) -> None:
        st = self.status_dict()
        for cb in list(self._status_listeners):
            try:
                await cb(st)
            except Exception:
                pass

    async def connect(
        self,
        url: str,
        *,
        token: Optional[str] = None,
        studio_callback_url: Optional[str] = None,
        ack_stale_pending: bool = True,
    ) -> Dict[str, Any]:
        self.last_error = None
        clean = self._normalize_rig_url(url)
        target_host: Optional[str] = None
        if not clean.startswith("mock://"):
            try:
                target_host = (urllib.parse.urlparse(clean).hostname or "").strip().lower() or None
            except ValueError:
                target_host = None

        # Strictly bind any interactive rig token to its target host so Host A's token can NEVER leak to Host B!
        if token is not None:
            clean_tok = str(token).strip() or None
            self._auth_token = clean_tok
            self._auth_token_host = target_host if clean_tok else None
        elif target_host != self._auth_token_host:
            self._auth_token = None
            self._auth_token_host = None

        if clean.startswith("mock://"):
            self.url = "mock://simulator"
            self.saved_url = self.url
            self.connected = True
            self.is_simulated = True
            self.turntable_deg = 0.0
            self.arm_deg = 20.0
            self.busy = False
            self.motor_type = "SIMULATED-28BYJ-48"
            self.fw_version = "0.2.0-sim"
            self.hostname = "orbitscan-rig-sim.local"
            self.ip = "127.0.0.1"
            self.rssi = -42
            self.uptime_s = 120
            self.latency_ms = 1.0
            self.ap_mode = False
            self.auth_required = False
            self.button_pressed = False
            self.pending_action = None
            self.display_detected = False
            self.display_info = None
            self.sweep_active = False
            self.sweep_id = None
            self.sweep_supported = False
            self.led_sequence_supported = False
            self.led_quadrants = 0
            self.shaper_supported = True
            self.input_shaper = {
                "type": "none",
                "tt_freq_hz": 0.0,
                "elev_freq_hz": 0.0,
                "damping": 0.05,
            }
            self.pairing_key = ""
            self.name = self._lookup_saved_rig_name(is_simulated=True)
            await self._emit_status_update()
            return self.status_dict()

        try:
            client = self._get_client()
            parsed_target = urllib.parse.urlparse(clean)
            target_port = parsed_target.port
            is_local_mdns = bool(target_host and target_host.rstrip(".").endswith(".local"))

            async def _fetch_status(candidate_url: str) -> Tuple[Dict[str, Any], float]:
                t0 = time.perf_counter()
                # Probe GET /status unauthenticated first so we never send ORBITSCAN_RIG_TOKEN
                # to an unverified host before confirming it is a genuine OrbitScan ESP32 rig.
                resp = await client.get(f"{candidate_url}/status", timeout=4.0)
                resp.raise_for_status()
                lat = round((time.perf_counter() - t0) * 1000.0, 1)
                payload = resp.json()
                if not self._is_valid_rig_status(payload):
                    raise RuntimeError("Host did not return a valid OrbitScan ESP32 rig status payload")
                return payload, lat

            probe_url = clean
            data: Optional[Dict[str, Any]] = None
            latency_ms = 0.0
            first_exc: Optional[Exception] = None

            if is_local_mdns:
                resolved_ip = await _resolve_local_ipv4(target_host or "", timeout_s=0.8)
                if resolved_ip:
                    probe_url = self._normalize_rig_url(_replace_url_host(clean, resolved_ip))
                    try:
                        data, latency_ms = await _fetch_status(probe_url)
                    except Exception as exc:
                        first_exc = exc
                else:
                    first_exc = RuntimeError(f"Could not resolve mDNS hostname {target_host}")
            else:
                data, latency_ms = await _fetch_status(probe_url)

            if data is None:
                can_fallback = (
                    is_local_mdns
                    and parsed_target.scheme == "http"
                    and target_port in (None, 80)
                )
                if not can_fallback:
                    assert first_exc is not None
                    raise first_exc
                want_host = _norm_mdns_host(target_host)
                disc = await self.discover_rigs(scan_lan=True, timeout_s=0.65, include_mdns=False)
                matched = next(
                    (
                        r
                        for r in (disc.get("rigs") or [])
                        if _norm_mdns_host(r.get("hostname")) == want_host
                    ),
                    None,
                )
                if not matched or not matched.get("url"):
                    assert first_exc is not None
                    raise first_exc
                fallback_url = self._normalize_rig_url(str(matched["url"]))
                fb_data, fb_latency = await _fetch_status(fallback_url)
                if _norm_mdns_host(fb_data.get("hostname")) != want_host:
                    raise RuntimeError(
                        f"Discovered rig at {fallback_url} reported hostname {fb_data.get('hostname')!r}, "
                        f"expected {target_host!r}"
                    )
                probe_url = fallback_url
                data = fb_data
                latency_ms = fb_latency

            clean = probe_url
            resolved_host = (urllib.parse.urlparse(clean).hostname or "").strip().lower() or None
            if token is not None and self._auth_token:
                self._auth_token_host = resolved_host

            self.latency_ms = latency_ms
            self.url = clean
            self.saved_url = clean
            self.connected = True
            self.is_simulated = False
            self._user_disconnected = False
            self._stop_requested = False
            self.display_detected = False
            self.display_info = None
            self.sweep_active = False
            self.sweep_id = None
            self.sweep_supported = False
            self.led_sequence_supported = False
            self.led_quadrants = 0
            self.shaper_supported = False
            self.input_shaper = {
                "type": "none",
                "tt_freq_hz": 0.0,
                "elev_freq_hz": 0.0,
                "damping": 0.05,
            }
            self.pairing_key = ""
            self.name = None
            self._apply_remote_status(data)
            self.saved_url = clean
            self.saved_ip = self.ip
            self.saved_hostname = self.hostname
            self._save_rig_state()
            saved_name = self._lookup_saved_rig_name(
                url=self.url,
                hostname=self.hostname,
                ip=self.ip,
                is_simulated=False,
            )
            if saved_name:
                self.name = saved_name
            # Initialize sequence baseline to avoid firing stale historical presses on fresh connect
            if self.button_trigger_seq > self._last_handled_seq:
                self._last_handled_seq = self.button_trigger_seq
            if ack_stale_pending and self.pending_action is not None:
                stale_seq = self.button_trigger_seq
                if stale_seq > 0:
                    try:
                        await self.ack_button(stale_seq)
                    except Exception:
                        pass
                self.pending_action = None

            # Best-effort configure ESP32 outbound push callback URL for instant GPIO 27 button triggers
            if studio_callback_url:
                try:
                    cfg_payload: Dict[str, Any] = {"studio_callback_url": studio_callback_url}
                    if self._auth_token and self._auth_token_host and resolved_host == self._auth_token_host:
                        cfg_payload["auth_token"] = self._auth_token
                    cfg_resp = await client.post(
                        f"{clean}/config",
                        json=cfg_payload,
                        headers=self._headers(clean),
                        timeout=3.0,
                    )
                    if cfg_resp.status_code == 200:
                        self.studio_callback_url = studio_callback_url
                except Exception:
                    pass

            await self._emit_status_update()
            return self.status_dict()
        except Exception as exc:
            self.connected = False
            self.last_error = f"Could not reach ESP32 at {clean}: {exc}"
            raise RuntimeError(self.last_error) from exc

    async def disconnect(self, *, user_initiated: bool = False) -> Dict[str, Any]:
        self._user_disconnected = bool(user_initiated)
        self.connected = False
        self.url = None
        self.is_simulated = False
        self.busy = False
        self.button_pressed = False
        self.pending_action = None
        self.latency_ms = None
        self.display_detected = False
        self.display_info = None
        self.sweep_active = False
        self.sweep_id = None
        self.sweep_supported = False
        self.led_sequence_supported = False
        self.led_quadrants = 0
        self.shaper_supported = False
        self.input_shaper = {
            "type": "none",
            "tt_freq_hz": 0.0,
            "elev_freq_hz": 0.0,
            "damping": 0.05,
        }
        self.pairing_key = ""
        self._stop_requested = True
        await self._close_client()
        await self._emit_status_update()
        return self.status_dict()

    async def auto_reconnect_saved(
        self,
        studio_callback_url: Optional[str] = None,
        timeout_s: float = 2.5,
    ) -> Optional[Dict[str, Any]]:
        """Best-effort reconnect to the last real rig saved in `_rig_state.json`."""
        if self._user_disconnected or self.connected:
            return self.status_dict() if self.connected else None
        candidates: List[str] = []
        if self.saved_url and not str(self.saved_url).startswith("mock://"):
            candidates.append(str(self.saved_url).strip())
        if self.saved_ip:
            ip_url = f"http://{str(self.saved_ip).strip()}"
            if ip_url not in candidates:
                candidates.append(ip_url)
        if not candidates:
            return None
        for cand in candidates:
            try:
                return await asyncio.wait_for(
                    self.connect(cand, studio_callback_url=studio_callback_url, ack_stale_pending=True),
                    timeout=max(0.5, float(timeout_s)),
                )
            except Exception:
                continue
        return None

    def _apply_remote_status(self, data: Dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        if "turntable_deg" in data and data["turntable_deg"] is not None:
            self.turntable_deg = float(data["turntable_deg"])
        if "arm_deg" in data and data["arm_deg"] is not None:
            self.arm_deg = float(data["arm_deg"])
        if "busy" in data:
            self.busy = self._moves_by_itself = bool(data["busy"])
        if "motor_type" in data and data["motor_type"] is not None:
            self.motor_type = str(data["motor_type"])
        if "fw_version" in data and data["fw_version"] is not None:
            self.fw_version = str(data["fw_version"])
        if "elev_mode" in data and data["elev_mode"] in ("servo", "stepper"):
            self.elev_mode = str(data["elev_mode"])
        if "elevation_gear_ratio" in data and data["elevation_gear_ratio"] is not None:
            try:
                ratio = max(1.0, min(27.0, float(data["elevation_gear_ratio"])))
                self.elevation_gear_ratio = round(ratio, 3)
            except (TypeError, ValueError):
                pass
        if "rig_profile" in data and data["rig_profile"] in ("compact", "xl_450"):
            self.rig_profile = str(data["rig_profile"])
        else:
            self.rig_profile = "xl_450" if (self.elev_mode == "stepper" or self.elevation_gear_ratio >= 2.0) else "compact"
        if "arm_homed" in data:
            self.arm_homed = bool(data["arm_homed"])
        if "elev_dir_invert" in data:
            self.elev_dir_invert = bool(data["elev_dir_invert"])
        if "home_switch_triggered" in data:
            self.home_switch_triggered = bool(data["home_switch_triggered"])
        if "led_mask" in data and data["led_mask"] is not None:
            self.led_mask = int(data["led_mask"])
        if "hostname" in data:
            self.hostname = str(data["hostname"]) if data["hostname"] else None
        if "rig_name" in data:
            remote_name = self._sanitize_rig_name(data.get("rig_name"))
            if remote_name:
                self.name = remote_name
        if "ip" in data:
            self.ip = str(data["ip"]) if data["ip"] else None
        if "rssi" in data and data["rssi"] is not None:
            try:
                self.rssi = int(data["rssi"])
            except (TypeError, ValueError):
                pass
        if "uptime_s" in data and data["uptime_s"] is not None:
            try:
                self.uptime_s = int(data["uptime_s"])
            except (TypeError, ValueError):
                pass
        if "ap_mode" in data:
            self.ap_mode = bool(data["ap_mode"])
        if "auth_required" in data:
            self.auth_required = bool(data["auth_required"])
        if "button_pressed" in data:
            self.button_pressed = bool(data["button_pressed"])
        if "button_trigger_seq" in data and data["button_trigger_seq"] is not None:
            try:
                self.button_trigger_seq = int(data["button_trigger_seq"])
            except (TypeError, ValueError):
                pass
        if "pending_action" in data:
            pa = data["pending_action"]
            self.pending_action = str(pa) if pa in _RIG_ACTIONS else None
        if "pairing_key" in data:
            self.pairing_key = rig_key_from_status(data)
        if "studio_callback_url" in data and data["studio_callback_url"]:
            self.studio_callback_url = str(data["studio_callback_url"])
        if "sweep_active" in data:
            self.sweep_active = bool(data["sweep_active"])
        if "sweep_id" in data:
            raw_sid = data.get("sweep_id")
            self.sweep_id = str(raw_sid).strip()[:64] if isinstance(raw_sid, str) and raw_sid.strip() else None
        if "sweep_supported" in data:
            self.sweep_supported = bool(data["sweep_supported"])
        if "shaper_supported" in data:
            self.shaper_supported = bool(data["shaper_supported"])
        if isinstance(data.get("input_shaper"), dict):
            sh = data["input_shaper"]
            raw_type = str(sh.get("type") or "none").strip().lower()
            stype = raw_type if raw_type in ("none", "zv", "zvd", "ei") else "none"
            try:
                tt_hz = float(sh.get("tt_freq_hz") or 0.0)
                if not math.isfinite(tt_hz) or tt_hz < 0.0:
                    tt_hz = 0.0
            except (TypeError, ValueError):
                tt_hz = 0.0
            try:
                el_hz = float(sh.get("elev_freq_hz") or 0.0)
                if not math.isfinite(el_hz) or el_hz < 0.0:
                    el_hz = 0.0
            except (TypeError, ValueError):
                el_hz = 0.0
            try:
                damp = float(sh.get("damping") if sh.get("damping") is not None else 0.05)
                if not math.isfinite(damp):
                    damp = 0.05
                damp = max(0.01, min(0.35, damp))
            except (TypeError, ValueError):
                damp = 0.05
            self.input_shaper = {
                "type": stype,
                "tt_freq_hz": round(min(60.0, tt_hz), 2),
                "elev_freq_hz": round(min(60.0, el_hz), 2),
                "damping": round(damp, 3),
            }
        if "led_sequence_supported" in data:
            self.led_sequence_supported = bool(data["led_sequence_supported"])
        if "led_quadrants" in data and data["led_quadrants"] is not None:
            raw_quads = data["led_quadrants"]
            if isinstance(raw_quads, bool):
                self.led_quadrants = 4 if raw_quads else 0
            else:
                try:
                    self.led_quadrants = max(0, min(4, int(raw_quads)))
                except (TypeError, ValueError):
                    pass
        elif self.led_sequence_supported and self.led_quadrants == 0:
            self.led_quadrants = 4
        if "display" in data:
            disp = data["display"]
            if isinstance(disp, dict):
                detected = bool(disp.get("detected", False))
                raw_type = disp.get("type")
                disp_type = str(raw_type).strip() if isinstance(raw_type, str) and raw_type.strip() else (
                    "lcd1602_i2c" if detected else "none"
                )
                raw_addr = disp.get("address")
                address = (
                    str(raw_addr).strip().lower()
                    if isinstance(raw_addr, str) and raw_addr.strip()
                    else None
                )
                sda_pin: Optional[int] = None
                scl_pin: Optional[int] = None
                try:
                    if disp.get("sda_pin") is not None:
                        sda_pin = int(disp["sda_pin"])
                except (TypeError, ValueError):
                    sda_pin = None
                try:
                    if disp.get("scl_pin") is not None:
                        scl_pin = int(disp["scl_pin"])
                except (TypeError, ValueError):
                    scl_pin = None
                self.display_detected = detected
                self.display_info = {
                    "detected": detected,
                    "type": disp_type,
                    "address": address,
                    "sda_pin": sda_pin,
                    "scl_pin": scl_pin,
                }
                # Newer rig software: which screen was chosen, and which one was found
                for key, kind in (("screen", str), ("title", str), ("answered", bool), ("privacy_mode", bool)):
                    if isinstance(disp.get(key), kind):
                        self.display_info[key] = disp[key]
            else:
                self.display_detected = False
                self.display_info = None

    def _screen_settings_url(self, path: str) -> str:
        """Address of the rig, if its software lets the user choose a screen."""
        if not self.connected or not self.url or self.is_simulated:
            raise ValueError("Connect a rig first.")
        if "screen" not in (self.display_info or {}):
            raise ValueError("The software on this rig is too old to choose a screen. Update the rig first.")
        return f"{self.url}{path}"

    async def list_screens(self) -> Dict[str, Any]:
        """The screens this rig knows, as `{"screen": "auto", "screens": [{"id": ..., "title": ...}]}`."""
        url = self._screen_settings_url("/screens")
        resp = await self._get_client().get(url, headers=self._headers(self.url), timeout=3.0)
        resp.raise_for_status()
        data = resp.json()
        found = data.get("screens") if isinstance(data, dict) else None
        screens = [
            {"id": one["id"][:40], "title": one["title"][:80]}
            for one in (found if isinstance(found, list) else [])
            if isinstance(one, dict) and isinstance(one.get("id"), str) and isinstance(one.get("title"), str)
        ]
        return {"screen": str((self.display_info or {}).get("screen", "auto")), "screens": screens}

    async def set_screen(self, *, screen: Optional[str] = None, privacy_mode: Optional[bool] = None) -> Dict[str, Any]:
        """Choose the screen ("auto", "off" or its id), or whether it hides network details. The rig remembers both."""
        change: Dict[str, Any] = {}
        if screen is not None:
            if not re.fullmatch(r"[a-z0-9-]{1,31}", screen):
                raise ValueError("screen must be 'auto', 'off' or the id of a screen")
            change["screen"] = screen
        if privacy_mode is not None:
            change["privacy_mode"] = privacy_mode
        if not change:
            raise ValueError("Provide 'screen' or 'privacy_mode'.")
        url = self._screen_settings_url("/config")
        resp = await self._get_client().post(url, json=change, headers=self._headers(self.url), timeout=5.0)
        if resp.status_code == 400:
            raise ValueError("This rig does not know that screen.")
        resp.raise_for_status()
        self._apply_remote_status(resp.json())
        await self._emit_status_update()
        return self.status_dict()

    @property
    def pairing_allowed(self) -> Optional[bool]:
        """Whether a phone can be paired at the connected rig. None when its software cannot do that."""
        return self.pairing_key == self.trusted_pairing_key if self.pairing_key else None

    def allow_pairing(self, allow: bool) -> None:
        """The owner's choice, for this one rig. Another rig, or somebody who pretends to be this one, has another key."""
        if not self.pairing_key:
            raise ValueError("Connect a rig that can show a pairing code first. Older rig software cannot.")
        self.trusted_pairing_key = self.pairing_key if allow else ""
        self._save_rig_state()

    async def answer_pairing_request(self, request: int, answer: Dict[str, Any]) -> None:
        """What the rig shows after someone chose "Pair phone" there: a sealed code, or two lines about why there is none."""
        body = {"request": request, **answer}
        resp = await self._get_client().post(f"{self.url}/pairing-code", json=body, headers=self._headers(self.url), timeout=3.0)
        resp.raise_for_status()

    async def rename(self, name: str) -> Dict[str, Any]:
        """Set or clear a friendly display name (persisted in Studio and pushed best-effort to ESP32 NVS)."""
        clean = self._sanitize_rig_name(name)
        self.name = clean or None
        keys = self._rig_identity_keys(
            url=self.url if self.connected else None,
            hostname=self.hostname if self.connected else None,
            ip=self.ip if self.connected else None,
            is_simulated=self.is_simulated if self.connected else False,
        )
        with self._names_lock:
            names = self._load_rig_names()
            for k in keys:
                if clean:
                    names[k] = clean
                else:
                    names.pop(k, None)
            self._save_rig_names(names)

        if self.connected and self.url and not self.is_simulated:
            try:
                client = self._get_client()
                await client.post(
                    f"{self.url}/config",
                    json={"rig_name": clean},
                    headers=self._headers(self.url),
                    timeout=3.0,
                )
            except Exception:
                pass

        await self._emit_status_update()
        return self.status_dict()

    async def update_config(
        self,
        *,
        elevation_gear_ratio: Optional[float] = None,
        rig_profile: Optional[str] = None,
        elev_mode: Optional[str] = None,
        elev_dir_invert: Optional[bool] = None,
        confirm_hardware: bool = False,
    ) -> Dict[str, Any]:
        """Update rig configuration (`rig_profile` / `elev_mode` / `elevation_gear_ratio` / `elev_dir_invert`) with mandatory hardware confirmation."""
        if (
            elevation_gear_ratio is None
            and rig_profile is None
            and elev_mode is None
            and elev_dir_invert is None
        ):
            raise ValueError(
                "Provide rig_profile ('compact' | 'xl_450'), elev_mode ('servo' | 'stepper'), "
                "elevation_gear_ratio (1.0..27.0), or elev_dir_invert (bool)"
            )

        parsed_ratio: Optional[float] = None
        if elevation_gear_ratio is not None:
            try:
                val = float(elevation_gear_ratio)
            except (TypeError, ValueError) as exc:
                raise ValueError("elevation_gear_ratio must be a number") from exc
            if not (1.0 <= val <= 27.0):
                raise ValueError("elevation_gear_ratio must be between 1.0 and 27.0")
            parsed_ratio = round(val, 3)

        parsed_profile: Optional[str] = None
        if rig_profile is not None:
            prof = str(rig_profile).strip().lower()
            if prof not in ("compact", "xl_450"):
                raise ValueError("rig_profile must be 'compact' or 'xl_450'")
            parsed_profile = prof

        parsed_mode: Optional[str] = None
        if elev_mode is not None:
            em = str(elev_mode).strip().lower()
            if em not in ("servo", "stepper"):
                raise ValueError("elev_mode must be 'servo' or 'stepper'")
            parsed_mode = em

        parsed_invert: Optional[bool] = None
        if elev_dir_invert is not None:
            if not isinstance(elev_dir_invert, bool):
                raise ValueError("elev_dir_invert must be a boolean")
            parsed_invert = elev_dir_invert

        if confirm_hardware is not True:
            raise ValueError(
                "Hardware confirmation required (confirm_hardware: true): switching elevation drive mode, "
                "gear ratio, or direction on a mismatched rig can damage hardware or slam the phone arm into the frame."
            )

        # Resolve consistent (profile, mode, ratio, invert) quadruple
        if parsed_profile == "xl_450":
            mode = parsed_mode or "stepper"
            ratio = parsed_ratio if parsed_ratio is not None else (10.0 if mode == "stepper" else 3.0)
            profile = "xl_450"
        elif parsed_profile == "compact":
            mode = parsed_mode or "servo"
            ratio = parsed_ratio if parsed_ratio is not None else 1.0
            profile = "compact"
        elif parsed_mode == "stepper":
            mode = "stepper"
            ratio = parsed_ratio if parsed_ratio is not None else (self.elevation_gear_ratio if self.elevation_gear_ratio >= 2.0 else 10.0)
            profile = "xl_450"
        elif parsed_mode == "servo":
            mode = "servo"
            ratio = parsed_ratio if parsed_ratio is not None else 1.0
            profile = "compact" if ratio < 2.0 else "xl_450"
        elif parsed_ratio is not None:
            ratio = parsed_ratio
            mode = "stepper" if ratio >= 2.0 else "servo"
            profile = "xl_450" if ratio >= 2.0 else "compact"
        else:
            # Only elev_dir_invert changed — preserve existing mode/ratio/profile
            mode = self.elev_mode
            ratio = self.elevation_gear_ratio
            profile = self.rig_profile

        invert = parsed_invert if parsed_invert is not None else self.elev_dir_invert

        if self.connected and self.url and not self.is_simulated:
            client = self._get_client()
            resp = await client.post(
                f"{self.url}/config",
                json={
                    "rig_profile": profile,
                    "elev_mode": mode,
                    "elevation_gear_ratio": ratio,
                    "elev_dir_invert": invert,
                    "confirm_hardware": True,
                },
                headers=self._headers(self.url),
                timeout=5.0,
            )
            resp.raise_for_status()
            data = resp.json()
            self._apply_remote_status(data)
            if "elev_mode" not in data:
                self.elev_mode = mode
            if "elevation_gear_ratio" not in data:
                self.elevation_gear_ratio = ratio
            if "rig_profile" not in data:
                self.rig_profile = profile
            if "elev_dir_invert" not in data:
                self.elev_dir_invert = invert
            if "arm_homed" not in data and mode == "stepper":
                self.arm_homed = False
        else:
            changed_stepper_cfg = (mode == "stepper") and (
                self.elev_mode != "stepper"
                or abs(self.elevation_gear_ratio - ratio) > 1e-3
                or self.elev_dir_invert != invert
            )
            self.elev_mode = mode
            self.elevation_gear_ratio = ratio
            self.rig_profile = profile
            self.elev_dir_invert = invert
            if changed_stepper_cfg:
                self.arm_homed = False
            elif mode == "servo":
                self.arm_homed = True

        await self._emit_status_update()
        return self.status_dict()

    async def set_input_shaper(
        self,
        *,
        shaper_type: str,
        tt_freq_hz: float = 0.0,
        elev_freq_hz: float = 0.0,
        damping: float = 0.05,
    ) -> Dict[str, Any]:
        """Configure ESP32 Klipper-style Input Shaper (`POST /config` with `input_shaper`)."""
        if not self.connected or not self.url:
            raise RuntimeError("ESP32 rig is not connected")
        clean_type = str(shaper_type or "").strip().lower()
        if clean_type == "off":
            clean_type = "none"
        if clean_type not in ("none", "zv", "zvd", "ei"):
            raise ValueError("shaper_type must be 'none', 'zv', 'zvd', or 'ei'")

        def _val_freq(raw: Any, label: str) -> float:
            if isinstance(raw, bool):
                raise ValueError(f"{label} must be 0 or between 1.0 and 60.0 Hz")
            try:
                v = float(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{label} must be 0 or between 1.0 and 60.0 Hz") from exc
            if not math.isfinite(v) or not (v == 0.0 or 1.0 <= v <= 60.0):
                raise ValueError(f"{label} must be 0 or between 1.0 and 60.0 Hz")
            return round(v, 2)

        if isinstance(damping, bool):
            raise ValueError("damping must be between 0.01 and 0.35")
        try:
            clean_damp = float(damping)
        except (TypeError, ValueError) as exc:
            raise ValueError("damping must be between 0.01 and 0.35") from exc
        if not math.isfinite(clean_damp) or not (0.01 <= clean_damp <= 0.35):
            raise ValueError("damping must be between 0.01 and 0.35")

        payload = {
            "type": clean_type,
            "tt_freq_hz": _val_freq(tt_freq_hz, "tt_freq_hz"),
            "elev_freq_hz": _val_freq(elev_freq_hz, "elev_freq_hz"),
            "damping": round(clean_damp, 3),
        }

        if self.is_simulated:
            self.input_shaper = dict(payload)
            await self._emit_status_update()
            return self.status_dict()

        if not self.shaper_supported:
            raise ValueError(
                "Rig firmware does not support Input Shaping yet — flash v0.3.1+ firmware to enable on-rig shaping."
            )

        client = self._get_client()
        resp = await client.post(
            f"{self.url}/config",
            json={"input_shaper": payload},
            headers=self._headers(self.url),
            timeout=5.0,
        )
        if resp.status_code == 409:
            raise RuntimeError("Cannot update input_shaper while the rig motors are moving.")
        if resp.status_code == 400:
            detail = "Invalid input_shaper configuration rejected by rig."
            try:
                err_body = resp.json()
                if isinstance(err_body, dict) and err_body.get("error"):
                    detail = str(err_body["error"])
            except Exception:
                pass
            raise ValueError(detail)
        resp.raise_for_status()
        self._apply_remote_status(resp.json())
        await self._emit_status_update()
        return self.status_dict()

    async def handle_button_trigger(
        self,
        action: str,
        *,
        seq: Optional[int] = None,
        press_ms: int = 0,
        source: str = "esp32_push",
        hostname: Optional[str] = None,
        ip: Optional[str] = None,
        fw_version: Optional[str] = None,
        photos: Any = None,
    ) -> Tuple[bool, Dict[str, Any]]:
        """Process a physical (or simulated) Start Scan button event with sequence deduplication.

        `photos` is the number set in the menu of the rig, if it has one. Only a real rig can ask for a pairing code.
        """
        clean_action = str(action or "").strip().lower()
        if clean_action not in _RIG_ACTIONS or (clean_action == "pair_phone" and source == "simulated"):
            raise ValueError("action must be 'start_scan' or 'abort_scan'")

        if source == "simulated":
            self._sim_seq += 1
            eff_seq = int(seq) if seq is not None else self._sim_seq
        else:
            now_mono = time.monotonic()
            # Prune expired entries from rolling dedupe window (max 64 entries)
            self._recent_btn_seqs = {
                k: ts for k, ts in self._recent_btn_seqs.items() if (now_mono - ts) < _SAME_PRESS_S
            }
            eff_seq = int(seq) if seq is not None else (self._last_handled_seq + 1)
            dedupe_key = (clean_action, eff_seq)
            # SAFETY (H3): NEVER de-duplicate emergency abort_scan presses!
            # A rig reboot resetting seq=1 within that time must NEVER drop a real physical abort.
            if clean_action != "abort_scan" and seq is not None and eff_seq > 0 and dedupe_key in self._recent_btn_seqs:
                existing = self.last_button_event or {
                    "event_id": f"btn_dup_{eff_seq}",
                    "action": clean_action,
                    "seq": eff_seq,
                    "press_ms": int(press_ms or 0),
                    "source": source,
                    "hostname": hostname or self.hostname,
                    "ip": ip or self.ip,
                    "fw_version": fw_version or self.fw_version,
                    "timestamp": _now_iso(),
                }
                return True, existing
            if clean_action != "abort_scan" and eff_seq > 0:
                if len(self._recent_btn_seqs) >= 64:
                    oldest = min(self._recent_btn_seqs, key=lambda k: self._recent_btn_seqs[k])
                    self._recent_btn_seqs.pop(oldest, None)
                self._recent_btn_seqs[dedupe_key] = now_mono
            self._last_handled_seq = eff_seq
            self.button_trigger_seq = eff_seq

        event = {
            "event_id": f"btn_{uuid.uuid4().hex[:8]}",
            "action": clean_action,
            "seq": eff_seq,
            "press_ms": max(0, int(press_ms or 0)),
            "source": source,
            "hostname": hostname or self.hostname,
            "ip": ip or self.ip,
            "fw_version": fw_version or self.fw_version,
            "timestamp": _now_iso(),
        }
        if clean_action == "start_scan" and type(photos) is int and photos > 0:
            event["photos"] = photos
        self.last_button_event = event
        self.pending_action = None

        if source == "esp32_push" and self.connected and not self.is_simulated and eff_seq > 0:
            try:
                loop = asyncio.get_running_loop()
                ack_task = loop.create_task(self.ack_button(eff_seq))
                self._bg_tasks.add(ack_task)
                ack_task.add_done_callback(self._bg_tasks.discard)
            except RuntimeError:
                pass

        for cb in list(self._button_listeners):
            try:
                await cb(event)
            except Exception:
                pass
        return False, event

    async def ack_button(self, seq: int) -> None:
        """Acknowledge a physical button trigger back to the ESP32 (`POST /button/ack`)."""
        if not self.connected or not self.url or self.is_simulated:
            return
        try:
            url_host = (urllib.parse.urlparse(self.url).hostname or "").strip().lower()
            if url_host in ("testclient", "testserver"):
                return
        except ValueError:
            return
        try:
            client = self._get_client()
            await client.post(
                f"{self.url}/button/ack",
                json={"seq": int(seq)},
                headers=self._headers(),
                timeout=1.5,
            )
        except Exception:
            pass

    async def poll_once(self) -> Optional[Dict[str, Any]]:
        """Poll connected real ESP32 `/status` for health telemetry and pending physical button presses."""
        if not self.connected or not self.url or self.is_simulated:
            return None
        # Studio watches its own motions. When the rig moves by itself, only asking again shows that it is done.
        if self._get_lock().locked() or (self.busy and not self._moves_by_itself):
            return None
        try:
            prev_tt = self.turntable_deg
            prev_arm = self.arm_deg
            prev_busy = self.busy
            client = self._get_client()
            t0 = time.perf_counter()
            resp = await client.get(f"{self.url}/status", headers=self._headers(), timeout=3.0)
            resp.raise_for_status()
            self.latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            data = resp.json()
            self._apply_remote_status(data)
            self.last_error = None
            if (
                abs(self.turntable_deg - prev_tt) >= 0.15
                or abs(self.arm_deg - prev_arm) >= 0.15
                or self.busy != prev_busy
            ):
                await self._emit_status_update()

            if self.pending_action and self.button_trigger_seq > self._last_handled_seq:
                seq = self.button_trigger_seq
                action = self.pending_action
                deduped, event = await self.handle_button_trigger(
                    action,
                    seq=seq,
                    source="esp32_poll",
                    hostname=self.hostname,
                    ip=self.ip,
                    fw_version=self.fw_version,
                    photos=data.get("scan_photos"),
                )
                await self.ack_button(seq)
                if not deduped:
                    return event
        except Exception as exc:
            self.last_error = f"Rig poll error: {_format_exc_detail(exc)}"
        return None

    def start_monitor(
        self,
        poll_interval_s: Optional[float] = None,
        *,
        studio_callback_url_getter: Optional[Callable[[], str]] = None,
        on_reconnected: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        reconnect_interval_s: float = 15.0,
    ) -> asyncio.Task:
        """Start background health, physical button polling, and gentle saved-rig reconnect loop."""
        if self._monitor_task is not None and not self._monitor_task.done():
            return self._monitor_task

        if poll_interval_s is None:
            try:
                poll_interval_s = float(os.environ.get("ORBITSCAN_RIG_POLL_SECONDS", "1.5"))
            except ValueError:
                poll_interval_s = 1.5
        interval = max(0.4, min(30.0, float(poll_interval_s)))
        recon_gap = max(2.0, float(reconnect_interval_s))

        async def _loop() -> None:
            last_reconnect_attempt = 0.0
            while True:
                try:
                    if self.connected and not self.is_simulated:
                        await self.poll_once()
                    elif (
                        not self.connected
                        and not self._user_disconnected
                        and (self.saved_url or self.saved_ip)
                    ):
                        now = time.monotonic()
                        if (now - last_reconnect_attempt) >= recon_gap:
                            last_reconnect_attempt = now
                            cb_url = studio_callback_url_getter() if studio_callback_url_getter else None
                            st = await self.auto_reconnect_saved(studio_callback_url=cb_url, timeout_s=2.5)
                            if st is not None and on_reconnected is not None:
                                try:
                                    await on_reconnected(st)
                                except Exception:
                                    pass
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass
                await asyncio.sleep(interval)

        self._monitor_task = asyncio.create_task(_loop(), name="orbitscan-rig-monitor")
        return self._monitor_task

    async def stop_monitor(self) -> None:
        task = self._monitor_task
        self._monitor_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def discover_rigs(
        self,
        *,
        extra_urls: Optional[List[str]] = None,
        scan_lan: bool = True,
        timeout_s: float = 0.55,
        include_mdns: bool = True,
    ) -> Dict[str, Any]:
        """Auto-discover OrbitScan ESP32 rigs on the local network (saved URL, mDNS, + bounded /24 scan)."""
        t_start = time.perf_counter()
        timeout_s = max(0.15, min(3.0, float(timeout_s)))

        if extra_urls is not None and len(extra_urls) > 16:
            raise ValueError("extra_urls may contain at most 16 URLs")

        candidates: List[str] = []
        seen_urls: set[str] = set()

        def _add_candidate(raw: Optional[str]) -> None:
            if not raw:
                return
            try:
                norm = self._normalize_rig_url(raw)
            except ValueError:
                return
            if norm.startswith("mock://") or norm in seen_urls:
                return
            if not include_mdns:
                host = (urllib.parse.urlparse(norm).hostname or "").strip().lower().rstrip(".")
                if host.endswith(".local"):
                    return
            seen_urls.add(norm)
            candidates.append(norm)

        if self.url and not self.is_simulated:
            _add_candidate(self.url)
        if self.saved_url and not self.saved_url.startswith("mock://"):
            _add_candidate(self.saved_url)
        if include_mdns:
            _add_candidate(os.environ.get("ORBITSCAN_RIG_HOST", "orbitscan-rig.local"))
            _add_candidate("http://orbitscan-rig.local")
        for u in extra_urls or []:
            _add_candidate(u)

        if scan_lan:
            lan_ip = detect_lan_ip()
            try:
                ip_obj = ipaddress.IPv4Address(lan_ip)
                if ip_obj.is_private and not ip_obj.is_loopback and not ip_obj.is_link_local:
                    net = ipaddress.IPv4Network(f"{lan_ip}/24", strict=False)
                    for host_ip in net.hosts():
                        if str(host_ip) == lan_ip:
                            continue
                        cand = f"http://{host_ip}"
                        if cand not in seen_urls:
                            seen_urls.add(cand)
                            candidates.append(cand)
            except ValueError:
                pass

        sem = asyncio.Semaphore(48)
        discovered: List[Dict[str, Any]] = []

        async def _probe(client: httpx.AsyncClient, base_url: str) -> None:
            async with sem:
                probe_url = base_url
                try:
                    p = urllib.parse.urlparse(base_url)
                    host = (p.hostname or "").strip().lower().rstrip(".")
                    if host.endswith(".local"):
                        resolved_ip = await _resolve_local_ipv4(host, timeout_s=min(timeout_s, 0.5))
                        if not resolved_ip:
                            return
                        probe_url = self._normalize_rig_url(_replace_url_host(base_url, resolved_ip))
                except ValueError:
                    return
                t0 = time.perf_counter()
                try:
                    # Never send X-OrbitScan-Token during LAN discovery sweeps!
                    resp = await asyncio.wait_for(
                        client.get(f"{probe_url}/status", timeout=timeout_s),
                        timeout=timeout_s + 0.2,
                    )
                    if resp.status_code != 200:
                        return
                    data = resp.json()
                    if not self._is_valid_rig_status(data):
                        return
                    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    discovered.append({
                        "url": probe_url,
                        "name": self._sanitize_rig_name(data.get("rig_name")) or self._lookup_saved_rig_name(
                            url=probe_url,
                            hostname=data.get("hostname"),
                            ip=data.get("ip"),
                            is_simulated=False,
                        ),
                        "hostname": data.get("hostname") or "orbitscan-rig.local",
                        "ip": data.get("ip"),
                        "fw_version": str(data.get("fw_version") or "unknown"),
                        "motor_type": str(data.get("motor_type") or "28BYJ-48"),
                        "rssi": data.get("rssi"),
                        "latency_ms": latency_ms,
                        "button_ready": bool(
                            "button_trigger_seq" in data
                            or "button_pressed" in data
                            or str(data.get("fw_version") or "").startswith("3.")
                        ),
                        "ap_mode": bool(data.get("ap_mode", False)),
                        "auth_required": bool(data.get("auth_required", False)),
                    })
                except Exception:
                    return

        limits = httpx.Limits(max_connections=56, max_keepalive_connections=0)
        async with httpx.AsyncClient(timeout=timeout_s, limits=limits) as client:
            await asyncio.gather(*(_probe(client, u) for u in candidates))

        # Deduplicate rigs reachable via both mDNS hostname and IPv4 address (preferring faster/mDNS)
        deduped_rigs: List[Dict[str, Any]] = []
        seen_keys: set[str] = set()
        for rig in sorted(discovered, key=lambda r: (r["latency_ms"], r["url"])):
            dedupe_id = str(rig.get("ip") or rig["url"])
            if dedupe_id in seen_keys:
                continue
            seen_keys.add(dedupe_id)
            deduped_rigs.append(rig)

        elapsed_ms = int(round((time.perf_counter() - t_start) * 1000.0))
        return {
            "scanned_count": len(candidates),
            "elapsed_ms": elapsed_ms,
            "rigs": deduped_rigs,
        }

    async def set_leds(
        self,
        mask: Optional[int] = None,
        index: Optional[int] = None,
        all_on: Optional[bool] = None,
    ) -> Dict[str, Any]:
        if not self.connected or not self.url:
            raise RuntimeError("ESP32 rig is not connected")
        if mask is not None:
            new_mask = int(mask) & 0x0F
        elif index is not None:
            new_mask = (1 << int(index)) if 0 <= int(index) < 4 else 0
        elif all_on is not None:
            new_mask = 0x0F if all_on else 0x00
        else:
            new_mask = self.led_mask

        if self.is_simulated:
            self.led_mask = new_mask
            return self.status_dict()

        client = self._get_client()
        resp = await client.post(
            f"{self.url}/leds",
            json={"mask": new_mask},
            headers=self._headers(),
            timeout=5.0,
        )
        resp.raise_for_status()
        self._apply_remote_status(resp.json())
        return self.status_dict()

    async def start_led_sequence(
        self,
        *,
        masks: List[int],
        dwell_ms: int = 150,
        settle_ms: int = 30,
        repeat: int = 1,
        one_hot: bool = True,
    ) -> Dict[str, Any]:
        """Run a bounded photometric LED quadrant sequence (`POST /leds/sequence`, 1..16 masks, <= 10 s total).

        When `one_hot=True` (default), every mask must have popcount <= 1 (`0, 1, 2, 4, 8`) to protect
        the 5 V / USB power rail from simultaneous multi-quadrant current spikes.
        """
        if not self.connected or not self.url:
            raise RuntimeError("ESP32 rig is not connected")
        if not isinstance(one_hot, bool):
            raise ValueError("one_hot must be a boolean")
        if not isinstance(masks, list) or not (1 <= len(masks) <= 16):
            raise ValueError("masks must be a list of 1..16 integers (0..15)")
        clean_masks: List[int] = []
        for m in masks:
            if isinstance(m, bool) or not isinstance(m, int) or not (0 <= m <= 15):
                raise ValueError("Each LED mask must be an integer between 0 and 15")
            if one_hot and m.bit_count() > 1:
                raise ValueError(
                    f"LED mask {m} violates one_hot=True safety constraint (allowed: 0, 1, 2, 4, 8)"
                )
            clean_masks.append(int(m))
        if isinstance(dwell_ms, bool) or not isinstance(dwell_ms, int) or not (10 <= dwell_ms <= 10_000):
            raise ValueError("dwell_ms must be an integer between 10 and 10000")
        if isinstance(settle_ms, bool) or not isinstance(settle_ms, int) or not (0 <= settle_ms <= 5_000):
            raise ValueError("settle_ms must be an integer between 0 and 5000")
        if isinstance(repeat, bool) or not isinstance(repeat, int) or not (1 <= repeat <= 100):
            raise ValueError("repeat must be an integer between 1 and 100")
        total_ms = len(clean_masks) * (dwell_ms + settle_ms) * repeat
        if total_ms > 10_000:
            raise ValueError(f"LED sequence total duration ({total_ms} ms) exceeds 10000 ms safety limit")

        if self.is_simulated:
            self.led_mask = clean_masks[-1]
            return self.status_dict()

        client = self._get_client()
        resp = await client.post(
            f"{self.url}/leds/sequence",
            json={
                "masks": clean_masks,
                "dwell_ms": int(dwell_ms),
                "settle_ms": int(settle_ms),
                "repeat": int(repeat),
                "one_hot": bool(one_hot),
            },
            headers=self._headers(self.url),
            timeout=max(5.0, (total_ms / 1000.0) + 4.0),
        )
        resp.raise_for_status()
        self._apply_remote_status(resp.json())
        return self.status_dict()

    async def start_sweep(
        self,
        *,
        sweep_id: str,
        target_deg: float = 360.0,
        speed_deg_s: float = 30.0,
        accel_deg_s2: float = 120.0,
        arm_deg: Optional[float] = None,
        udp_port: Optional[int] = None,
        udp_host: Optional[str] = None,
        wait_until_idle: bool = True,
    ) -> Dict[str, Any]:
        """Execute a bounded continuous turntable sweep (`POST /sweep`, never retries HTTP 409)."""
        if not self.connected or not self.url:
            raise RuntimeError("ESP32 rig is not connected")
        clean_sid = str(sweep_id or "").strip()
        if not clean_sid or len(clean_sid) > 64 or any(ord(ch) < 32 or ord(ch) > 126 for ch in clean_sid):
            raise ValueError("sweep_id must be a non-empty printable ASCII string (<= 64 chars)")

        def _val_float(raw: Any, name: str, lo: float, hi: float) -> float:
            if isinstance(raw, bool):
                raise ValueError(f"{name} must be a finite number between {lo} and {hi}")
            try:
                v = float(raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{name} must be a finite number between {lo} and {hi}") from exc
            if not math.isfinite(v) or not (lo <= v <= hi):
                raise ValueError(f"{name} must be between {lo} and {hi}")
            return v

        speed = _val_float(speed_deg_s, "speed_deg_s", 5.0, 90.0)
        accel = _val_float(accel_deg_s2, "accel_deg_s2", 20.0, 360.0)
        target = _val_float(target_deg, "target_deg", -720.0, 720.0)

        clean_port: Optional[int] = None
        if udp_port is not None:
            if isinstance(udp_port, bool) or not isinstance(udp_port, int) or not (1024 <= udp_port <= 65535):
                raise ValueError("udp_port must be an integer between 1024 and 65535")
            clean_port = int(udp_port)

        if arm_deg is not None and self.elev_mode == "stepper" and not self.arm_homed:
            raise RigNotHomedError(
                "Planetary elevation stepper is not homed. Run Home first before starting a sweep."
            )

        async with self._get_lock():
            if self._stop_requested:
                raise RuntimeError("Rig sweep aborted because an emergency stop was requested.")
            self.busy = True
            self.sweep_active = True
            self.sweep_id = clean_sid
            try:
                if self.is_simulated:
                    end_arm = max(15.0, min(85.0, float(arm_deg))) if arm_deg is not None else None
                    end_tt = round(self.turntable_deg + target, 2)
                    await self._simulate_smooth_motion(target_tt=end_tt, target_arm=end_arm, duration_s=0.12, steps=4)
                    self.sweep_active = False
                    self.sweep_id = None
                    return self.status_dict()

                # ESP32 firmware strictly reads `delta_tt_deg` (or `target_tt_deg`) and targets
                # `server.client().remoteIP()` only for SSRF safety — never send `udp_host`.
                _ = udp_host
                payload: Dict[str, Any] = {
                    "sweep_id": clean_sid,
                    "delta_tt_deg": round(target, 2),
                    "speed_deg_s": round(speed, 2),
                    "accel_deg_s2": round(accel, 2),
                }
                if arm_deg is not None:
                    payload["arm_deg"] = round(max(15.0, min(85.0, float(arm_deg))), 1)
                if clean_port is not None:
                    payload["udp_port"] = clean_port

                sweep_timeout = max(25.0, min(180.0, abs(target) / speed + 20.0))
                client = self._get_client()
                # _post_motion_with_retry returns immediately on ANY HTTP response (never retries HTTP 409!)
                resp = await self._post_motion_with_retry(
                    client,
                    "/sweep",
                    payload,
                    timeout_s=10.0,
                    max_attempts=3,
                )
                if resp.status_code == 409:
                    self.arm_homed = False
                    detail = "Elevation stepper is not homed. Run Home first before starting a sweep."
                    try:
                        err_body = resp.json()
                        if isinstance(err_body, dict) and err_body.get("error"):
                            detail = str(err_body["error"])
                    except Exception:
                        pass
                    raise RigNotHomedError(detail)
                resp.raise_for_status()
                self._apply_remote_status(resp.json())
                await self._emit_status_update()
                if wait_until_idle:
                    await self._wait_until_idle(client, timeout_s=sweep_timeout)
                return self.status_dict()
            finally:
                self.busy = False
                self.sweep_active = False
                self.sweep_id = None
                await self._emit_status_update()

    @staticmethod
    def _sanitize_display_line(text: Any) -> str:
        """Clamp to 16 printable ASCII characters (0x20..0x7E) for HD44780 1602 LCDs."""
        if text is None:
            return ""
        raw = str(text)
        cleaned = "".join(ch if 0x20 <= ord(ch) <= 0x7E else " " for ch in raw)

        def cuts_a_number(line: str) -> bool:
            return re.fullmatch(r"[\d/]{2}", line[15:17]) is not None

        if cuts_a_number(cleaned):
            # "Ring 1/4  100/240" is one too long; cut there, the count would read "100/24"
            cleaned = re.sub(r" {2,}", " ", cleaned)
        if cuts_a_number(cleaned):
            # Still too long: rather no count than one with its last digits missing
            return re.sub(r"[\d/]+$", "", cleaned[:16]).rstrip()
        return cleaned[:16]

    async def set_display(
        self,
        line1: str,
        line2: str = "",
        *,
        backlight: bool = True,
        ttl_s: float = 0.0,
    ) -> bool:
        """Best-effort non-blocking update for optional 1602 I2C LCD (`POST /display`).

        Silently returns False when simulated, disconnected, display not detected,
        on older firmware (HTTP 404), or on any transient network/timeout error so it
        NEVER slows down or interrupts a scan.
        """
        if not self.connected or not self.url or self.is_simulated or not self.display_detected:
            return False
        if self.busy or self._display_in_flight:
            return False
        clean1 = self._sanitize_display_line(line1)
        clean2 = self._sanitize_display_line(line2)
        try:
            ttl_val = float(ttl_s)
        except (TypeError, ValueError):
            ttl_val = 0.0
        if not math.isfinite(ttl_val) or ttl_val < 0.0:
            ttl_val = 0.0
        ttl_val = min(3600.0, ttl_val)
        payload: Dict[str, Any] = {
            "line1": clean1,
            "line2": clean2,
            "backlight": bool(backlight),
            "ttl_s": round(ttl_val, 2),
        }
        self._display_in_flight = True
        try:
            client = self._get_client()
            resp = await client.post(
                f"{self.url}/display",
                json=payload,
                headers=self._headers(self.url),
                timeout=1.5,
            )
            if resp.status_code == 404 or resp.status_code != 200:
                return False
            try:
                body = resp.json()
                if isinstance(body, dict) and body.get("detected") is False:
                    self.display_detected = False
                    return False
            except Exception:
                pass
            return True
        except Exception:
            return False
        finally:
            self._display_in_flight = False

    async def _post_motion_with_retry(
        self,
        client: httpx.AsyncClient,
        endpoint: str,
        payload: Dict[str, Any],
        *,
        timeout_s: float = 10.0,
        max_attempts: int = 3,
    ) -> httpx.Response:
        """POST an idempotent motion command (`/move` absolute or `/home`) with transient transport retries.

        Returns immediately on any HTTP response so `409 RigNotHomedError` and `4xx`/`5xx` are never retried.
        """
        attempts = max(1, int(max_attempts))
        for attempt in range(1, attempts + 1):
            if self._stop_requested:
                raise RuntimeError("Rig motion aborted because an emergency stop was requested.")
            try:
                return await client.post(
                    f"{self.url}{endpoint}",
                    json=payload,
                    headers=self._headers(self.url),
                    timeout=timeout_s,
                )
            except (httpx.TimeoutException, httpx.TransportError, OSError) as exc:
                detail = _format_exc_detail(exc)
                logger.warning(
                    "Transient ESP32 error on POST %s (attempt %d/%d): %s",
                    endpoint,
                    attempt,
                    attempts,
                    detail,
                )
                if attempt < attempts and not self._stop_requested:
                    await asyncio.sleep(0.25 * attempt)
                    continue
                raise RuntimeError(
                    f"ESP32 rig communication failed on POST {endpoint} after {attempts} attempts ({detail})"
                ) from exc
        raise RuntimeError(f"ESP32 rig communication failed on POST {endpoint}")

    async def _simulate_smooth_motion(
        self,
        *,
        target_tt: Optional[float] = None,
        target_arm: Optional[float] = None,
        duration_s: float = 0.12,
        steps: int = 4,
    ) -> None:
        """Emit live intermediate status ticks during simulated moves so 3D viewports animate in real time."""
        start_tt = float(self.turntable_deg)
        start_arm = float(self.arm_deg)
        end_tt = float(target_tt) if target_tt is not None else start_tt
        end_arm = float(target_arm) if target_arm is not None else start_arm
        n_steps = max(1, int(steps))
        step_sleep = max(0.01, float(duration_s) / n_steps)
        await self._emit_status_update()
        for idx in range(1, n_steps + 1):
            if self._stop_requested:
                break
            await asyncio.sleep(step_sleep)
            if self._stop_requested:
                break
            frac = idx / n_steps
            if target_tt is not None:
                self.turntable_deg = round(start_tt + (end_tt - start_tt) * frac, 2)
            if target_arm is not None:
                self.arm_deg = round(start_arm + (end_arm - start_arm) * frac, 2)
                self.home_switch_triggered = self.arm_deg <= 15.1
            await self._emit_status_update()

    async def _wait_until_idle(
        self,
        client: httpx.AsyncClient,
        timeout_s: float = 90.0,
        max_consecutive_errors: int = 6,
    ) -> None:
        """Poll ESP32 GET /status cooperatively while non-blocking motion finishes (keeps /stop instant!)
        and stream live intermediate turntable/arm pose updates to connected UI listeners."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        consecutive_errors = 0
        last_emit_t = loop.time()
        last_emit_tt = self.turntable_deg
        last_emit_arm = self.arm_deg
        last_emit_busy = self.busy
        while self.busy and not self._stop_requested and loop.time() < deadline:
            await asyncio.sleep(0.05)
            if self._stop_requested or not self.connected or not self.url:
                break
            try:
                resp = await client.get(f"{self.url}/status", headers=self._headers(), timeout=5.0)
                resp.raise_for_status()
                self._apply_remote_status(resp.json())
                consecutive_errors = 0
                now = loop.time()
                pose_moved = (
                    abs(self.turntable_deg - last_emit_tt) >= 0.15
                    or abs(self.arm_deg - last_emit_arm) >= 0.15
                )
                if self.busy != last_emit_busy or (pose_moved and (now - last_emit_t) >= 0.05):
                    last_emit_t = now
                    last_emit_tt = self.turntable_deg
                    last_emit_arm = self.arm_deg
                    last_emit_busy = self.busy
                    await self._emit_status_update()
            except (httpx.TimeoutException, httpx.TransportError, OSError) as exc:
                consecutive_errors += 1
                detail = _format_exc_detail(exc)
                logger.warning(
                    "Transient ESP32 status poll error while waiting for motion (%d/%d): %s",
                    consecutive_errors,
                    max_consecutive_errors,
                    detail,
                )
                if consecutive_errors >= max_consecutive_errors or loop.time() >= deadline:
                    raise RuntimeError(
                        f"Lost connection to ESP32 rig while waiting for motion to finish after "
                        f"{consecutive_errors} retries ({detail})"
                    ) from exc
                await asyncio.sleep(min(0.25, 0.1 * consecutive_errors))
                if self._stop_requested:
                    break
        if self.busy and not self._stop_requested:
            raise TimeoutError(f"ESP32 rig still busy after {timeout_s:.0f}s")

    async def move(
        self,
        turntable_deg: Optional[float] = None,
        arm_deg: Optional[float] = None,
    ) -> Dict[str, Any]:
        if not self.connected or not self.url:
            raise RuntimeError("ESP32 rig is not connected")
        if arm_deg is not None and self.elev_mode == "stepper" and not self.arm_homed:
            raise RigNotHomedError(
                "Planetary elevation stepper is not homed. Run Home first before moving the arm."
            )

        async with self._get_lock():
            if self._stop_requested:
                raise RuntimeError("Rig motion aborted because an emergency stop was requested.")
            self.busy = True
            try:
                if self.is_simulated:
                    end_arm = max(15.0, min(85.0, float(arm_deg))) if arm_deg is not None else None
                    end_tt = float(turntable_deg) if turntable_deg is not None else None
                    await self._simulate_smooth_motion(target_tt=end_tt, target_arm=end_arm, duration_s=0.10, steps=4)
                    return self.status_dict()

                payload: Dict[str, float] = {}
                if turntable_deg is not None:
                    payload["turntable_deg"] = float(turntable_deg)
                if arm_deg is not None:
                    payload["arm_deg"] = max(15.0, min(85.0, float(arm_deg)))

                delta_deg = abs(float(turntable_deg) - self.turntable_deg) if turntable_deg is not None else 0.0
                move_timeout = max(45.0, min(120.0, delta_deg / 6.0 + 20.0))
                client = self._get_client()
                resp = await self._post_motion_with_retry(
                    client,
                    "/move",
                    payload,
                    timeout_s=10.0,
                    max_attempts=3,
                )
                if resp.status_code == 409:
                    self.arm_homed = False
                    detail = "Elevation stepper is not homed. Run Home first before moving the arm."
                    try:
                        err_body = resp.json()
                        if isinstance(err_body, dict) and err_body.get("error"):
                            detail = str(err_body["error"])
                    except Exception:
                        pass
                    raise RigNotHomedError(detail)
                resp.raise_for_status()
                self._apply_remote_status(resp.json())
                await self._emit_status_update()
                await self._wait_until_idle(client, timeout_s=move_timeout)
                return self.status_dict()
            finally:
                self.busy = False
                await self._emit_status_update()

    async def probe_arm(self, arm_probe_deg: float) -> Dict[str, Any]:
        """Safe bounded pre-home direction probe (-3.0..+3.0 deg) for planetary stepper verification without marking arm_homed."""
        if not self.connected or not self.url:
            raise RuntimeError("ESP32 rig is not connected")
        try:
            delta = float(arm_probe_deg)
        except (TypeError, ValueError) as exc:
            raise ValueError("arm_probe_deg must be a finite number between -3.0 and +3.0") from exc
        if not (-3.0 <= delta <= 3.0) or abs(delta) < 1e-6:
            raise ValueError("arm_probe_deg must be non-zero and between -3.0 and +3.0 degrees")
        if self.elev_mode != "stepper":
            raise ValueError("arm_probe_deg is only available in planetary stepper mode (elev_mode='stepper')")

        async with self._get_lock():
            if self._stop_requested:
                raise RuntimeError("Rig motion aborted because an emergency stop was requested.")
            self.busy = True
            try:
                if self.is_simulated:
                    end_arm = max(15.0, min(65.0, round(self.arm_deg + delta, 2)))
                    await self._simulate_smooth_motion(target_arm=end_arm, duration_s=0.06, steps=3)
                    # Never set arm_homed=True from a pre-home direction probe!
                    return self.status_dict()

                client = self._get_client()
                resp = await client.post(
                    f"{self.url}/move",
                    json={"arm_probe_deg": round(delta, 2)},
                    headers=self._headers(self.url),
                    timeout=10.0,
                )
                resp.raise_for_status()
                self._apply_remote_status(resp.json())
                await self._emit_status_update()
                await self._wait_until_idle(client, timeout_s=20.0)
                return self.status_dict()
            finally:
                self.busy = False
                await self._emit_status_update()

    async def step(self, delta_deg: float) -> Dict[str, Any]:
        return await self.move(turntable_deg=self.turntable_deg + float(delta_deg))

    async def home(self) -> Dict[str, Any]:
        if not self.connected or not self.url:
            raise RuntimeError("ESP32 rig is not connected")
        async with self._get_lock():
            if self._stop_requested:
                raise RuntimeError("Rig motion aborted because an emergency stop was requested.")
            self.busy = True
            try:
                if self.is_simulated:
                    await self._simulate_smooth_motion(target_tt=0.0, target_arm=20.0, duration_s=0.08, steps=4)
                    self.arm_homed = True
                    self.home_switch_triggered = False
                    return self.status_dict()

                client = self._get_client()
                resp = await self._post_motion_with_retry(
                    client,
                    "/home",
                    {},
                    timeout_s=10.0,
                    max_attempts=3,
                )
                resp.raise_for_status()
                self._apply_remote_status(resp.json())
                await self._emit_status_update()
                await self._wait_until_idle(client)
                return self.status_dict()
            finally:
                self.busy = False
                await self._emit_status_update()

    async def stop(self, timeout_s: float = 2.0) -> Dict[str, Any]:
        self._stop_requested = True
        if not self.connected or not self.url:
            self.busy = False
            return self.status_dict()
        if self.is_simulated:
            self.busy = False
            self.last_error = None
            await self._emit_status_update()
            return self.status_dict()
        try:
            client = self._get_client()
            resp = await client.post(
                f"{self.url}/stop",
                json={},
                headers=self._headers(self.url),
                timeout=max(0.5, float(timeout_s)),
            )
            if resp.status_code != 200:
                detail = (resp.text or f"HTTP {resp.status_code}").strip()[:200]
                self.last_error = f"ESP32 emergency stop failed (HTTP {resp.status_code}): {detail}"
                raise RuntimeError(self.last_error)
            self._apply_remote_status(resp.json())
            self.busy = False
            self.last_error = None
            await self._emit_status_update()
            return self.status_dict()
        except Exception as exc:
            self.last_error = f"ESP32 emergency stop failed: {_format_exc_detail(exc)}"
            raise RuntimeError(self.last_error) from exc
