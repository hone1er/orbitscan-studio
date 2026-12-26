# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comprehensive tests for the strictly allowlisted In-App Guides Hub API."""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient
import pytest

import backend.auth_matrix as auth_matrix
import backend.guides as guides
import backend.server as server

_EXPECTED_KIT_IDS = {
    "compact_manual_zero_hw",
    "compact_motorized",
    "compact_upgrade",
    "lazy_susan_bearing",
    "lazy_susan_zero_hw",
    "xl_manual_zero_hw",
    "xl_motorized",
    "xl_upgrade",
}


def _client_open(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    return TestClient(server.app, client=("127.0.0.1", 50123))


def test_every_allowlisted_guide_viewer_and_media_exists_on_disk() -> None:
    """Zero broken entries across GUIDE_CATALOG, INTERACTIVE_VIEWERS, and MEDIA_ALLOWLIST."""
    repo_root = guides.REPO_ROOT.resolve()
    assert len(guides.GUIDE_CATALOG) == len(guides.GUIDES_BY_ID)
    assert len(guides.INTERACTIVE_VIEWERS) == 3
    assert len(guides.MEDIA_ALLOWLIST) >= 52  # 20 wiring diagrams + 32 xl_manual PNGs (+ studio renders)

    for entry in guides.GUIDE_CATALOG:
        resolved = guides._resolve_allowlisted_path(entry.rel_path)
        assert resolved.is_file()
        assert resolved.is_relative_to(repo_root)
        assert not resolved.is_symlink()
        if entry.svg_key is not None:
            assert entry.svg_key in guides.MEDIA_ALLOWLIST
        if entry.png_key is not None:
            assert entry.png_key in guides.MEDIA_ALLOWLIST
        if entry.interactive_slug is not None:
            assert entry.interactive_slug in guides.INTERACTIVE_VIEWERS

    for slug, rel_path in guides.INTERACTIVE_VIEWERS.items():
        resolved = guides._resolve_allowlisted_path(rel_path)
        assert resolved.is_file(), f"Missing viewer {slug}: {rel_path}"
        assert resolved.suffix.lower() == ".html"

    for key, rel_path in guides.MEDIA_ALLOWLIST.items():
        resolved = guides._resolve_allowlisted_path(rel_path)
        assert resolved.is_file(), f"Missing media {key}: {rel_path}"
        assert resolved.suffix.lower() in (".svg", ".png")


def test_catalog_structure_categories_and_print_kits_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client_open(monkeypatch)
    r = client.get("/api/guides")
    assert r.status_code == 200, r.text
    body = r.json()

    categories = body["categories"]
    items = body["guides"]
    assert [c["id"] for c in categories] == ["wiring", "viewers", "bom", "print_kits", "setup"]
    assert sum(c["count"] for c in categories) == len(items) == len(guides.GUIDE_CATALOG)

    # Every catalog entry carries the full contract shape without embedding raw markdown
    required_fields = {
        "id",
        "title",
        "category",
        "kind",
        "summary",
        "kit_id",
        "rig_profile",
        "hardware_wip_notice",
        "search_text",
        "svg_url",
        "png_url",
        "interactive_url",
    }
    for item in items:
        assert required_fields.issubset(item.keys())
        assert "content_markdown" not in item

    # Print Kits category covers README.md + all 8 variant PRINT_GUIDE.md files + lazy_susan master guide
    print_kit_entries = [e for e in guides.GUIDE_CATALOG if e.category == "print_kits"]
    assert len(print_kit_entries) == 10
    for entry in print_kit_entries:
        assert entry.rel_path.endswith(("PRINT_GUIDE.md", "README.md"))
    found_kit_ids = {e.kit_id for e in print_kit_entries if e.kit_id}
    assert _EXPECTED_KIT_IDS.issubset(found_kit_ids)

    # Motorized guides truthfully report hardware bench-test status per rig
    for entry in guides.GUIDE_CATALOG:
        if entry.kit_id in ("compact_motorized", "compact_upgrade"):
            assert entry.hardware_wip_notice
            assert "not yet physically bench-tested" in entry.hardware_wip_notice.lower()
        elif entry.kit_id in ("xl_motorized", "xl_upgrade"):
            assert entry.hardware_wip_notice
            low = entry.hardware_wip_notice.lower()
            assert "physically built & bench-tested" in low
            assert "not yet physically bench-tested" in low


def test_markdown_guides_rewrite_images_to_live_media_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client_open(monkeypatch)
    seen_media_urls: set[str] = set()
    seen_viewer_urls: set[str] = set()
    img_re = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")
    rewritten_re = re.compile(r"\((/guides/(?:media|interactive)/[^)\s]+)\)")

    for entry in guides.GUIDE_CATALOG:
        r = client.get(f"/api/guides/{entry.id}")
        assert r.status_code == 200, f"{entry.id}: {r.text}"
        detail = r.json()
        assert detail["id"] == entry.id

        if entry.kind == "markdown":
            md = detail["content_markdown"]
            assert isinstance(md, str) and len(md) > 20
            # Every inline markdown image must have been rewritten to /guides/media/... (or external URL)
            for img_target in img_re.findall(md):
                assert img_target.startswith(("/guides/media/", "http://", "https://")), (
                    f"Unrewritten relative image {img_target!r} in guide {entry.id}"
                )
            for url in rewritten_re.findall(md):
                if url.startswith("/guides/media/"):
                    seen_media_urls.add(url)
                elif url.startswith("/guides/interactive/"):
                    seen_viewer_urls.add(url)
        else:
            assert detail["content_markdown"] is None

    # Verify rewritten URLs were actually found across wiring + XL assembly + XL BOM guides
    assert "/guides/media/beginner_wiring_xl_dual_stepper.png" in seen_media_urls
    assert "/guides/media/xl_manual_1.png" in seen_media_urls
    assert "/guides/media/xl_manual_4-3-markers.png" in seen_media_urls
    assert "/guides/media/autorig_xl_studio_front.png" in seen_media_urls
    assert "/guides/interactive/wiring-viewer" in seen_viewer_urls

    # Every rewritten URL returns HTTP 200
    for url in sorted(seen_media_urls | seen_viewer_urls):
        resp = client.get(url)
        assert resp.status_code == 200, f"Rewritten URL {url} returned {resp.status_code}"


def test_interactive_viewers_and_media_headers_and_mime_types(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client_open(monkeypatch)

    for slug in guides.INTERACTIVE_VIEWERS:
        r = client.get(f"/guides/interactive/{slug}")
        assert r.status_code == 200, f"Viewer {slug} failed"
        assert r.headers["content-type"].startswith("text/html")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "no-referrer"
        csp = r.headers.get("content-security-policy", "")
        assert "default-src 'none'" in csp
        assert "connect-src 'none'" in csp
        assert "<html" in r.text.lower() or "<!doctype html" in r.text.lower()

    r_svg = client.get("/guides/media/visual_esp32_pinout_map.svg")
    assert r_svg.status_code == 200
    assert r_svg.headers["content-type"].startswith("image/svg+xml")
    assert r_svg.headers["x-content-type-options"] == "nosniff"
    assert r_svg.headers["cache-control"] == "public, max-age=300"
    svg_csp = r_svg.headers.get("content-security-policy", "")
    assert "sandbox" in svg_csp
    assert "default-src 'none'" in svg_csp
    assert "<svg" in r_svg.text

    for png_key in ("visual_esp32_pinout_map.png", "xl_manual_1.png"):
        r_png = client.get(f"/guides/media/{png_key}")
        assert r_png.status_code == 200
        assert r_png.headers["content-type"].startswith("image/png")
        assert r_png.headers["x-content-type-options"] == "nosniff"
        assert r_png.headers["cache-control"] == "public, max-age=300"
        assert r_png.content.startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.parametrize(
    "probe",
    [
        "../.env",
        "%2e%2e%2f.env",
        "%2e%2e%5c.env",
        "generate_diagrams.py",
        "../../backend/server.py",
        ".env",
        "visual_esp32_pinout_map.png%00.txt",
        "..%2F..%2Fpyproject.toml",
        "unknown-nonexistent-key",
    ],
)
def test_traversal_hidden_file_and_unknown_probes_rejected(
    monkeypatch: pytest.MonkeyPatch,
    probe: str,
) -> None:
    client = _client_open(monkeypatch)
    for prefix in ("/api/guides/", "/guides/interactive/", "/guides/media/"):
        r = client.get(f"{prefix}{probe}")
        assert r.status_code in (400, 404), f"Probe {prefix}{probe} returned {r.status_code}"
        assert "ORBITSCAN_API_TOKEN" not in r.text


def test_symlink_target_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP_SECRET_DATA", encoding="utf-8")

    fake_repo = tmp_path / "repo"
    (fake_repo / "docs" / "wiring").mkdir(parents=True)
    link = fake_repo / "docs" / "wiring" / "visual_esp32_pinout_map.png"
    link.symlink_to(outside)

    monkeypatch.setattr(guides, "REPO_ROOT", fake_repo)
    client = _client_open(monkeypatch)
    r = client.get("/guides/media/visual_esp32_pinout_map.png")
    assert r.status_code == 404
    assert "TOP_SECRET_DATA" not in r.text


def test_guides_api_auth_matrix_paired_device_enforcement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert auth_matrix.policy_tier_for_request("/api/guides", "GET") == auth_matrix.TIER_PAIRED_DEVICE
    assert auth_matrix.policy_tier_for_request("/api/guides/wiring-assembly-guide", "GET") == auth_matrix.TIER_PAIRED_DEVICE

    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "_PAIRED_DEVICES_CACHE", None)
    master_tok = "guides-hub-master-secret-token"
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", master_tok)

    client = TestClient(server.app, client=("127.0.0.1", 50124))

    # Unauthenticated requests are rejected with 401
    assert client.get("/api/guides").status_code == 401
    assert client.get("/api/guides/wiring-assembly-guide").status_code == 401

    # Master token succeeds
    master_hdr = {"X-OrbitScan-Token": master_tok}
    assert client.get("/api/guides", headers=master_hdr).status_code == 200
    assert client.get("/api/guides/wiring-assembly-guide", headers=master_hdr).status_code == 200

    # Paired device token also succeeds (paired_device tier)
    code = client.post("/api/auth/pair-code", headers=master_hdr, json={}).json()["code"]
    dev_tok = client.post("/api/auth/pair-exchange", json={"code": code, "device_name": "Workshop iPad"}).json()[
        "device_token"
    ]
    dev_hdr = {"X-OrbitScan-Token": dev_tok}
    assert client.get("/api/guides", headers=dev_hdr).status_code == 200
    assert client.get("/api/guides/wiring-assembly-guide", headers=dev_hdr).status_code == 200
