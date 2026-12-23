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
    items = {x["id"]: x for x in data["extensions"]}

    assert "bambu-studio" in items
    assert items["bambu-studio"]["tier"] == "official"
    assert items["bambu-studio"]["installed"] is True

    assert "shopify-pipeline" in items
    assert items["shopify-pipeline"]["tier"] == "community"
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
    assert store_items["my-custom-mes"]["installed"] is True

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
    ):
        assert token in html, f"Expected Extension Store UI token missing from frontend/index.html: {token}"
