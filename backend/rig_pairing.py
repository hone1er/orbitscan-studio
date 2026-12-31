# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pairing a phone at the rig: the one-time link of OrbitScan Studio, sealed so that only this one rig can read it.

The link lets a phone into Studio, and it travels to the rig over plain HTTP, so it is encrypted for a key that only
the rig has. Studio keeps the public half of that key from the moment its owner connects the rig, so nobody can put
another key in its place later. The other side of this is firmware/esp32_orbitscan_rig/src/code_page.cpp.
"""

from __future__ import annotations

import hashlib
import re

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

_SEAL_NAME = b"orbitscan-pairing-v1"


def rig_key_from_status(status: dict) -> str:
    """The public key that a rig names in /status, or "" for a rig without one."""
    key = str(status.get("pairing_key") or "")
    return key if re.fullmatch(r"[0-9a-f]{64}", key) else ""


def seal_for_rig(link: str, rig_key: str, request: int) -> tuple[str, str]:
    """Returns Studio's one-time public key and the sealed link, both in hex. It only fits this request of the rig."""
    studio_secret = X25519PrivateKey.generate()
    studio_key = studio_secret.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    rig_key_bytes = bytes.fromhex(rig_key)
    shared = studio_secret.exchange(X25519PublicKey.from_public_bytes(rig_key_bytes))
    key = hashlib.sha256(_SEAL_NAME + request.to_bytes(4, "big") + shared + studio_key + rig_key_bytes).digest()
    once = bytes(12)  # This key is never used again
    return studio_key.hex(), ChaCha20Poly1305(key).encrypt(once, link.encode("ascii"), None).hex()
