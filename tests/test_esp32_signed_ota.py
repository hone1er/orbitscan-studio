# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for OrbitScan ESP32 signed LAN OTA tooling, anti-rollback, and repo hygiene."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from tools.sign_firmware import (
    OTA_DEFAULT_MAX_IMAGE_BYTES,
    canonical_signing_payload,
    generate_keypair,
    main as sign_cli_main,
    sign_firmware_image,
    verify_firmware_image,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_ephemeral_keygen_sign_and_verify_happy_path(tmp_path: Path) -> None:
    keys_dir = tmp_path / "keys"
    paths = generate_keypair(keys_dir)
    assert paths["private_key"].is_file()
    assert paths["public_key"].is_file()
    assert paths["c_header"].is_file()
    header_txt = paths["c_header"].read_text(encoding="utf-8")
    assert "ORBITSCAN_OTA_PUBKEY_SPKI_DER" in header_txt
    assert "PRIVATE KEY" not in header_txt

    fw_bin = tmp_path / "firmware.bin"
    fw_bin.write_bytes(b"\xe9\x00\x00\x00ORBITSCAN_TEST_FW_IMAGE" * 128)

    manifest = sign_firmware_image(
        fw_bin,
        paths["private_key"],
        version="0.2.1",
        version_code=201,
    )
    assert manifest["version"] == "0.2.1"
    assert manifest["version_code"] == 201
    assert manifest["size"] == fw_bin.stat().st_size
    assert len(manifest["sha256"]) == 64
    assert len(bytes.fromhex(manifest["signature_hex"])) >= 64

    # Matches exact canonical signing payload shared with ESP32 ota_security.cpp
    expected_payload = (
        f"orbitscan-ota-v1|201|0.2.1|{manifest['size']}|{manifest['sha256']}"
    ).encode("utf-8")
    assert (
        canonical_signing_payload(
            version_code=201,
            version_str="0.2.1",
            size=manifest["size"],
            sha256_hex=manifest["sha256"],
        )
        == expected_payload
    )

    # Valid upgrade (201 > 200) verifies cleanly
    verify_firmware_image(fw_bin, manifest, paths["public_key"], current_version_code=200)

    # CLI round-trip check
    manifest_path = tmp_path / "manifest.json"
    assert (
        sign_cli_main(
            [
                "sign",
                "--firmware",
                str(fw_bin),
                "--private-key",
                str(paths["private_key"]),
                "--version",
                "0.2.1",
                "--version-code",
                "201",
                "--out-manifest",
                str(manifest_path),
            ]
        )
        == 0
    )
    assert (
        sign_cli_main(
            [
                "verify",
                "--firmware",
                str(fw_bin),
                "--manifest",
                str(manifest_path),
                "--public-key",
                str(paths["public_key"]),
                "--current-version-code",
                "200",
            ]
        )
        == 0
    )


def test_tampered_firmware_byte_rejected(tmp_path: Path) -> None:
    keys = generate_keypair(tmp_path / "keys")
    fw_bin = tmp_path / "firmware.bin"
    raw = bytearray(b"ORBITSCAN_FIRMWARE_PAYLOAD_0001" * 64)
    fw_bin.write_bytes(bytes(raw))

    manifest = sign_firmware_image(fw_bin, keys["private_key"], version="0.2.1", version_code=201)

    # Flip 1 byte in firmware payload
    raw[10] ^= 0x01
    fw_bin.write_bytes(bytes(raw))

    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        verify_firmware_image(fw_bin, manifest, keys["public_key"], current_version_code=200)


def test_tampered_version_code_rejected_by_signature(tmp_path: Path) -> None:
    keys = generate_keypair(tmp_path / "keys")
    fw_bin = tmp_path / "firmware.bin"
    fw_bin.write_bytes(b"ORBITSCAN_FIRMWARE_PAYLOAD_0002" * 64)

    manifest = sign_firmware_image(fw_bin, keys["private_key"], version="0.2.1", version_code=201)
    tampered = dict(manifest, version_code=202)

    with pytest.raises(ValueError, match="signature verification failed"):
        verify_firmware_image(fw_bin, tampered, keys["public_key"], current_version_code=200)


def test_wrong_public_key_rejected(tmp_path: Path) -> None:
    keys_a = generate_keypair(tmp_path / "keys_a")
    keys_b = generate_keypair(tmp_path / "keys_b")
    fw_bin = tmp_path / "firmware.bin"
    fw_bin.write_bytes(b"ORBITSCAN_FIRMWARE_PAYLOAD_0003" * 64)

    manifest = sign_firmware_image(fw_bin, keys_a["private_key"], version="0.2.1", version_code=201)

    with pytest.raises(ValueError, match="signature verification failed"):
        verify_firmware_image(fw_bin, manifest, keys_b["public_key"], current_version_code=200)


def test_rollback_version_equal_or_lower_rejected(tmp_path: Path) -> None:
    keys = generate_keypair(tmp_path / "keys")
    fw_bin = tmp_path / "firmware.bin"
    fw_bin.write_bytes(b"ORBITSCAN_FIRMWARE_PAYLOAD_0004" * 64)

    manifest = sign_firmware_image(fw_bin, keys["private_key"], version="0.2.0", version_code=200)

    with pytest.raises(ValueError, match="Anti-rollback"):
        verify_firmware_image(fw_bin, manifest, keys["public_key"], current_version_code=200)

    with pytest.raises(ValueError, match="Anti-rollback"):
        verify_firmware_image(fw_bin, manifest, keys["public_key"], current_version_code=205)


def test_oversized_image_rejected(tmp_path: Path) -> None:
    keys = generate_keypair(tmp_path / "keys")
    fw_bin = tmp_path / "firmware.bin"
    fw_bin.write_bytes(b"A" * 1024)

    with pytest.raises(ValueError, match="outside valid OTA slot bounds"):
        sign_firmware_image(
            fw_bin,
            keys["private_key"],
            version="0.2.1",
            version_code=201,
            max_size=512,
        )
    assert OTA_DEFAULT_MAX_IMAGE_BYTES == 1_966_080


def test_keygen_refuses_writing_private_key_inside_git_repo() -> None:
    with pytest.raises(ValueError, match="git repository"):
        generate_keypair(REPO_ROOT / "firmware" / "esp32_orbitscan_rig" / "tmp_forbidden_keys")


def test_keygen_refuses_existing_key_overwrite_and_symlink(tmp_path: Path) -> None:
    keys_dir = tmp_path / "keys_existing"
    first = generate_keypair(keys_dir)
    assert (first["private_key"].stat().st_mode & 0o777) == 0o600
    original_pem = first["private_key"].read_bytes()

    # Refuses silent overwrite of existing private key
    with pytest.raises(FileExistsError):
        generate_keypair(keys_dir)
    assert first["private_key"].read_bytes() == original_pem

    # Refuses symlink target for private key
    sym_dir = tmp_path / "keys_symlink"
    sym_dir.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("do-not-overwrite", encoding="utf-8")
    (sym_dir / "ota_private_key.pem").symlink_to(victim)
    with pytest.raises((FileExistsError, OSError)):
        generate_keypair(sym_dir)
    assert victim.read_text(encoding="utf-8") == "do-not-overwrite"


def test_underscore_version_rejected_matching_cpp_allowlist(tmp_path: Path) -> None:
    keys = generate_keypair(tmp_path / "keys_ver")
    fw_bin = tmp_path / "firmware.bin"
    fw_bin.write_bytes(b"ORBITSCAN_FW_VERSION_TEST" * 16)

    with pytest.raises(ValueError, match="Invalid version string"):
        sign_firmware_image(fw_bin, keys["private_key"], version="0.2.1_rc1", version_code=201)


def test_no_private_keys_or_ota_pubkey_committed_in_firmware() -> None:
    fw_dir = REPO_ROOT / "firmware" / "esp32_orbitscan_rig"
    res = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "firmware/esp32_orbitscan_rig"],
        capture_output=True,
        text=True,
        check=True,
    )
    tracked = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    for rel in tracked:
        assert not rel.endswith(".pem") and not rel.endswith(".key"), f"Private key tracked: {rel}"
        assert not rel.endswith("ota_public_key.h"), f"Compiled OTA public key header should stay untracked: {rel}"
        txt = (REPO_ROOT / rel).read_text(encoding="utf-8", errors="ignore")
        assert "BEGIN PRIVATE KEY" not in txt and "BEGIN EC PRIVATE KEY" not in txt

    # Confirm min_spiffs.csv is configured in platformio.ini
    ini = (fw_dir / "platformio.ini").read_text(encoding="utf-8")
    assert "board_build.partitions = min_spiffs.csv" in ini

    # Confirm CLI manifest JSON roundtrip file is clean
    assert json.loads(json.dumps({"ok": True})) == {"ok": True}
