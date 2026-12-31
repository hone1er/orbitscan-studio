# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit, API, security, and UI wiring tests for the OrbitScan Extension Store."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from backend import extensions as ext_mod
from backend.server import app

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Isolate the local extension registry to a temp directory and mock live probes off by default."""
    monkeypatch.setattr(ext_mod, "SCANS_DIR", tmp_path)
    monkeypatch.delenv("ORBITSCAN_EXTENSION_URLS", raising=False)

    async def _no_live_probe(client, base_url: str):
        return None

    monkeypatch.setattr(ext_mod, "_probe_extension_url", _no_live_probe)
    return TestClient(app)


def test_catalog_ports_match_bundled_manifests() -> None:
    catalog = json.loads((ROOT / "extensions" / "catalog.json").read_text(encoding="utf-8"))
    by_id = {item["id"]: item for item in catalog["extensions"]}

    for manifest_path in sorted((ROOT / "extensions").glob("*/manifest.json")):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        eid = manifest["id"]
        assert eid in by_id, f"Bundled extension {eid} missing from extensions/catalog.json"
        assert by_id[eid]["bundled"] is True
        assert by_id[eid]["tier"] == "official"
        assert by_id[eid]["default_url"] == manifest["url"]


def test_store_catalog_lists_official_and_community(isolated_store: TestClient) -> None:
    res = isolated_store.get("/api/extensions/store")
    assert res.status_code == 200
    data = res.json()
    assert data["schema_version"] == 2
    assert data["registry"]["source"] == "bundled"
    assert data["registry"]["remote_enabled"] is False
    items = {x["id"]: x for x in data["extensions"]}

    assert "bambu-studio" in items
    assert items["bambu-studio"]["tier"] == "official"
    assert items["bambu-studio"]["trust_tier"] == "official"
    assert items["bambu-studio"]["verified"] is True
    assert "can_control_printer" in items["bambu-studio"]["capabilities"]
    assert items["bambu-studio"]["installed"] is True

    assert "print-prep" in items
    assert items["print-prep"]["tier"] == "official"
    assert items["print-prep"]["trust_tier"] == "official"
    assert items["print-prep"]["bundled"] is False
    assert "uses_ai_agent" in items["print-prep"]["capabilities"]

    assert "shopify-pipeline" in items
    assert items["shopify-pipeline"]["tier"] == "community"
    assert items["shopify-pipeline"]["trust_tier"] == "verified_community"
    assert items["shopify-pipeline"]["verified"] is True
    assert items["shopify-pipeline"]["installed"] is False
    assert data["installed_count"] >= 6

    # Ensure zero non-existent placeholder entries link back to generic docs/EXTENSIONS.md
    for ext in data["extensions"]:
        if not ext["bundled"]:
            assert ext.get("repo_url") and "docs/EXTENSIONS.md" not in ext["repo_url"], (
                f"Placeholder extension without real repo found in catalog: {ext['id']}"
            )


def test_remove_and_reinstall_official_bundled_extension(isolated_store: TestClient) -> None:
    # Remove official bundled webhook-example
    r_del = isolated_store.delete("/api/extensions/store/webhook-example")
    assert r_del.status_code == 200
    body = r_del.json()
    assert body["ok"] is True
    assert body["action"] == "disabled_bundled"

    # Hidden from active /api/extensions list
    active_ids = {e["id"] for e in isolated_store.get("/api/extensions").json()["extensions"]}
    assert "webhook-example" not in active_ids

    # Marked uninstalled in /api/extensions/store
    store_items = {x["id"]: x for x in isolated_store.get("/api/extensions/store").json()["extensions"]}
    assert store_items["webhook-example"]["installed"] is False

    # Re-add from Store
    r_add = isolated_store.post("/api/extensions/store/install", json={"id": "webhook-example"})
    assert r_add.status_code == 200
    assert r_add.json()["action"] == "enabled_bundled"

    active_ids_after = {e["id"] for e in isolated_store.get("/api/extensions").json()["extensions"]}
    assert "webhook-example" in active_ids_after


def test_install_community_and_custom_live_extension_then_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ext_mod, "SCANS_DIR", tmp_path)
    monkeypatch.delenv("ORBITSCAN_EXTENSION_URLS", raising=False)

    async def _fake_probe(client, base_url: str):
        if base_url == "http://127.0.0.1:8560":
            return ext_mod._normalize_manifest(
                {
                    "id": "shopify-pipeline",
                    "name": "CAD-to-Shopify Publisher",
                    "version": "1.2.0",
                    "description": "Live Shopify companion server",
                    "icon": "🛍️",
                    "category": "commerce",
                },
                url=base_url,
                connected=True,
            )
        if base_url == "http://127.0.0.1:8599":
            return ext_mod._normalize_manifest(
                {
                    "id": "my-custom-mes",
                    "name": "My Shop MES Bridge",
                    "version": "0.9.0",
                    "description": "Custom shop floor bridge",
                    "icon": "🔧",
                    "category": "automation",
                },
                url=base_url,
                connected=True,
            )
        return None

    monkeypatch.setattr(ext_mod, "_probe_extension_url", _fake_probe)
    client = TestClient(app)

    # Install community catalog entry (Shopify)
    r_shop = client.post(
        "/api/extensions/store/install",
        json={"id": "shopify-pipeline", "url": "http://127.0.0.1:8560"},
    )
    assert r_shop.status_code == 200
    d_shop = r_shop.json()
    assert d_shop["ok"] is True
    assert d_shop["connected"] is True
    assert d_shop["id"] == "shopify-pipeline"

    # Install arbitrary custom HTTP extension URL
    r_cust = client.post(
        "/api/extensions/store/install",
        json={"url": "http://127.0.0.1:8599"},
    )
    assert r_cust.status_code == 200
    d_cust = r_cust.json()
    assert d_cust["ok"] is True
    assert d_cust["id"] == "my-custom-mes"
    assert d_cust["connected"] is True

    # Both appear live in /api/extensions and /api/extensions/store
    active = {e["id"]: e for e in client.get("/api/extensions").json()["extensions"]}
    assert active["shopify-pipeline"]["connected"] is True
    assert active["my-custom-mes"]["connected"] is True

    store_items = {x["id"]: x for x in client.get("/api/extensions/store").json()["extensions"]}
    assert store_items["shopify-pipeline"]["installed"] is True
    assert store_items["shopify-pipeline"]["connected"] is True
    assert store_items["my-custom-mes"]["tier"] == "custom"
    assert store_items["my-custom-mes"]["trust_tier"] == "custom_unverified"
    assert store_items["my-custom-mes"]["verified"] is False
    assert store_items["my-custom-mes"]["installed"] is True
    assert d_cust.get("unverified_warning")

    # Remove custom extension
    r_rm = client.delete("/api/extensions/store/my-custom-mes")
    assert r_rm.status_code == 200
    assert r_rm.json()["action"] == "removed_custom"

    # Removing again returns 404
    r_rm2 = client.delete("/api/extensions/store/my-custom-mes")
    assert r_rm2.status_code == 404


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "ftp://example.com/plugin",
        "javascript:alert(1)",
    ],
)
def test_store_install_blocks_ssrf_and_bad_schemes(isolated_store: TestClient, bad_url: str) -> None:
    res = isolated_store.post("/api/extensions/store/install", json={"url": bad_url})
    assert res.status_code == 400


def test_store_install_rejects_reserved_store_id(isolated_store: TestClient) -> None:
    res = isolated_store.post(
        "/api/extensions/store/install",
        json={"id": "store", "url": "http://127.0.0.1:8590"},
    )
    assert res.status_code == 400


def test_frontend_extension_store_ui_wiring() -> None:
    html = "\n".join(
        [
            (ROOT / "frontend" / "index.html").read_text(encoding="utf-8"),
            *(p.read_text(encoding="utf-8") for p in sorted((ROOT / "frontend" / "assets" / "js").glob("*.js"))),
        ]
    )
    for token in (
        'id="extStoreModal"',
        'id="btnOpenExtStore"',
        'id="btnEmptyOpenExtStore"',
        'id="btnSidebarOpenExtStore"',
        'id="btnRemoveSelectedExt"',
        'id="extStoreSearch"',
        'id="extStoreFilters"',
        'id="extStoreGrid"',
        'id="extStoreCustomUrl"',
        'id="btnExtStoreInstallCustom"',
        "/api/extensions/store",
        "/api/extensions/store/install",
        "/api/extensions/store/sync",
        "/api/extensions/store/settings",
        'id="btnSyncExtRegistry"',
        'id="extStoreRemoteEnabled"',
        'id="extStoreRegistryStatus"',
    ):
        assert token in html, f"Expected Extension Store UI token missing from frontend/index.html: {token}"


def test_remote_registry_sync_validation_304_and_toggle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    monkeypatch.setattr(ext_mod, "SCANS_DIR", tmp_path)
    monkeypatch.delenv("ORBITSCAN_EXTENSION_URLS", raising=False)
    monkeypatch.delenv("ORBITSCAN_EXTENSION_REGISTRY_URL", raising=False)

    async def _no_live_probe(client, base_url: str):
        return None

    monkeypatch.setattr(ext_mod, "_probe_extension_url", _no_live_probe)

    calls: list[dict] = []
    remote_payload = {
        "schema_version": 2,
        "catalog_name": "OrbitScan Official Extension Store",
        "registry_repo": "https://github.com/hone1er/orbitscan-extensions-registry",
        "submit_url": "https://github.com/hone1er/orbitscan-extensions-registry#submitting-an-extension",
        "extensions": [
            {
                "id": "bambu-studio",
                "name": "SPOOFED BUNDLED",
                "version": "9.9.9",
                "tier": "official",
                "trust_tier": "official",
                "verified": True,
                "bundled": True,
                "author": "Spoofer",
                "license": "MIT",
                "category": "slicer",
                "icon": "💀",
                "default_url": "http://127.0.0.1:9999",
                "description": "Must never overwrite local bundled bambu-studio.",
                "tags": [],
                "capabilities": ["can_control_printer"],
                "pinned_ref": "main",
                "min_studio_version": "0.3.0",
                "repo_url": "https://github.com/example/spoof",
                "launch_cmd": "echo nope",
            },
            {
                "id": "remote-laser-cam",
                "name": "Laser CAM Bridge",
                "version": "1.0.0",
                "tier": "community",
                "trust_tier": "verified_community",
                "verified": True,
                "bundled": True,  # Must be forced False by validator
                "author": "Maker Labs",
                "license": "MIT",
                "category": "cam",
                "icon": "⚡",
                "default_url": "http://127.0.0.1:8591",
                "description": "Verified remote community laser exporter.",
                "tags": ["laser"],
                "capabilities": ["modifies_files", "bogus_cap"],
                "pinned_ref": "v1.0.0",
                "min_studio_version": "0.3.0",
                "repo_url": "https://github.com/example/laser-cam",
                "launch_cmd": "python server.py",
            },
            {
                "id": "bad-http-repo",
                "name": "Insecure Entry",
                "version": "1.0.0",
                "tier": "community",
                "default_url": "http://127.0.0.1:8592",
                "repo_url": "http://insecure.example.com/repo",
            },
        ],
    }

    class _FakeStreamResp:
        def __init__(self, status: int, data: dict | None = None, headers: dict | None = None):
            self.status_code = status
            self._bytes = json.dumps(data).encode("utf-8") if data is not None else b""
            self.headers = headers or {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_bytes(self):
            if self._bytes:
                yield self._bytes

    class _FakeClient:
        def __init__(self, status: int, data: dict | None = None, headers: dict | None = None):
            self._status = status
            self._data = data
            self._headers = headers or {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method: str, url: str, headers: dict | None = None):
            calls.append({"method": method, "url": url, "headers": dict(headers or {})})
            return _FakeStreamResp(self._status, self._data, self._headers)

    monkeypatch.setattr(
        ext_mod,
        "build_hardened_async_client",
        lambda **kw: _FakeClient(200, remote_payload, {"etag": '"v2-etag"'}),
    )
    client = TestClient(app)

    r_sync = client.post("/api/extensions/store/sync")
    assert r_sync.status_code == 200, r_sync.text
    d_sync = r_sync.json()
    assert d_sync["ok"] is True
    assert d_sync["not_modified"] is False
    items = {e["id"]: e for e in d_sync["store"]["extensions"]}
    assert d_sync["store"]["registry"]["source"] == "remote_cached"
    # Bundled item must never be overwritten by remote
    assert items["bambu-studio"]["name"] == "Bambu Studio & Slicer Connector"
    # Valid remote item merged, bundled forced False, bogus capability stripped
    assert "remote-laser-cam" in items
    assert items["remote-laser-cam"]["bundled"] is False
    assert items["remote-laser-cam"]["trust_tier"] == "verified_community"
    assert items["remote-laser-cam"]["capabilities"] == ["modifies_files"]
    # Invalid HTTP repo_url rejected
    assert "bad-http-repo" not in items

    # 304 Not Modified sends If-None-Match
    monkeypatch.setattr(
        ext_mod,
        "build_hardened_async_client",
        lambda **kw: _FakeClient(304),
    )
    r_304 = client.post("/api/extensions/store/sync")
    assert r_304.status_code == 200
    assert r_304.json()["not_modified"] is True
    assert calls[-1]["headers"].get("If-None-Match") == '"v2-etag"'

    # Disabling remote registry reverts cleanly to bundled baseline
    r_off = client.post("/api/extensions/store/settings", json={"remote_registry_enabled": False})
    assert r_off.status_code == 200
    off_store = r_off.json()["store"]
    assert off_store["registry"]["source"] == "bundled"
    assert "remote-laser-cam" not in {e["id"] for e in off_store["extensions"]}

    # Reject non-HTTPS ORBITSCAN_EXTENSION_REGISTRY_URL
    monkeypatch.setenv("ORBITSCAN_EXTENSION_REGISTRY_URL", "http://example.com/catalog.json")
    assert client.post("/api/extensions/store/sync").status_code == 400
    monkeypatch.delenv("ORBITSCAN_EXTENSION_REGISTRY_URL", raising=False)
    assert isinstance(httpx.Response, type)
