# SPDX-License-Identifier: AGPL-3.0-or-later
"""Zero-dependency Bonjour / mDNS advertisement for OrbitScan Studio (`_orbitscan._tcp`)."""

from __future__ import annotations

import atexit
import os
import re
import shutil
import socket
import subprocess
import threading
from typing import List, Optional

from backend import process_launcher

_SERVICE_TYPE = "_orbitscan._tcp"
_DOMAIN = "local"
_PK_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_TXT_VAL_RE = re.compile(r"[^A-Za-z0-9._:-]+")
_SAFE_DISPLAY_NAME_RE = re.compile(r"[^A-Za-z0-9 ._()-]+")


def _sanitize_display_name(raw: Optional[str]) -> str:
    """Return a clean ASCII Bonjour display name (<= 63 bytes, never empty)."""
    text = str(raw or "").strip()
    if text.lower().endswith(".local"):
        text = text[:-6]
    text = _SAFE_DISPLAY_NAME_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        text = "OrbitScan Studio"
    return text[:63].strip() or "OrbitScan Studio"


def _sanitize_txt_value(raw: Optional[str], max_len: int = 128) -> str:
    text = _SAFE_TXT_VAL_RE.sub("", str(raw or "").strip())
    return text[:max_len]


class BonjourAdvertiser:
    """Advertise OrbitScan Studio over local mDNS via macOS `dns-sd -R`.

    Automatically no-ops when `ORBITSCAN_DISABLE_BONJOUR=1`, under pytest, or when
    `dns-sd` is unavailable on the host. Never places tokens, secrets, or UDIDs in
    TXT records.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._argv: Optional[List[str]] = None
        self._atexit_registered = False

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    @property
    def last_argv(self) -> Optional[List[str]]:
        with self._lock:
            return list(self._argv) if self._argv is not None else None

    @staticmethod
    def build_argv(
        *,
        port: int,
        protocol: str = "https",
        version: str = "0.2.0",
        auth_required: bool = False,
        public_key_sha256: Optional[str] = None,
        hostname: Optional[str] = None,
        service_name: Optional[str] = None,
        dns_sd_bin: str = "dns-sd",
    ) -> List[str]:
        """Construct the `dns-sd -R` argv list with sanitized ASCII metadata only."""
        port_num = max(1, min(65535, int(port)))
        proto = "https" if str(protocol or "").strip().lower() == "https" else "http"
        ver = _sanitize_txt_value(version, max_len=32) or "0.2.0"
        auth_flag = "1" if auth_required else "0"

        raw_host = str(hostname or "").strip()
        if not raw_host:
            sys_host = socket.gethostname().strip()
            raw_host = sys_host if sys_host.endswith(".local") else f"{sys_host}.local"
        host_val = _sanitize_txt_value(raw_host, max_len=96) or "localhost"

        display_source = service_name or f"OrbitScan Studio ({raw_host.removesuffix('.local')})"
        name = _sanitize_display_name(display_source)

        argv: List[str] = [
            dns_sd_bin,
            "-R",
            name,
            _SERVICE_TYPE,
            _DOMAIN,
            str(port_num),
            f"ver={ver}",
            f"auth={auth_flag}",
        ]
        pk_norm = str(public_key_sha256 or "").strip().lower()
        if proto == "https" and _PK_HEX_RE.fullmatch(pk_norm):
            argv.append(f"pk={pk_norm}")
        argv.append(f"host={host_val}")
        argv.append(f"proto={proto}")
        return argv

    def start(
        self,
        *,
        port: int,
        protocol: str = "https",
        version: str = "0.2.0",
        auth_required: bool = False,
        public_key_sha256: Optional[str] = None,
        hostname: Optional[str] = None,
        service_name: Optional[str] = None,
    ) -> bool:
        """Start advertising `_orbitscan._tcp` if enabled and `dns-sd` is present."""
        if os.environ.get("ORBITSCAN_DISABLE_BONJOUR") == "1":
            return False
        if "PYTEST_CURRENT_TEST" in os.environ:
            return False
        dns_sd_bin = shutil.which("dns-sd")
        if not dns_sd_bin:
            return False

        argv = self.build_argv(
            port=port,
            protocol=protocol,
            version=version,
            auth_required=auth_required,
            public_key_sha256=public_key_sha256,
            hostname=hostname,
            service_name=service_name,
            dns_sd_bin=dns_sd_bin,
        )

        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                if self._argv == argv:
                    return True
                self._terminate_locked()
            try:
                self._proc = process_launcher.popen_cmd(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self._argv = argv
            except OSError:
                self._proc = None
                self._argv = None
                return False
            if not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True
            return True

    def _terminate_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
        except OSError:
            pass

    def stop(self) -> None:
        """Terminate any active `dns-sd` advertisement subprocess cleanly."""
        with self._lock:
            self._terminate_locked()
