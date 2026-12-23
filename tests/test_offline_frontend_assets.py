# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web pages must load all of their code from this Mac, so they work with no internet."""

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.server import app

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
VENDOR = FRONTEND / "assets" / "vendor" / "three"
VENDOR_URL = "/assets/vendor/three/"
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
PAGES = ("index.html", "phone.html")

_CDN_HOSTS = re.compile(r"esm\.sh|unpkg\.com|jsdelivr|cdnjs|skypack|esm\.run|ga\.jspm\.io|fonts\.(?:googleapis|gstatic)\.com", re.I)
_EXTERNAL_TAG = re.compile(
    r"<(?:script|link|iframe|img|source|video|audio)\b[^>]*?\b(?:src|href)\s*=\s*[\"']?\s*(?:https?:)?//[^>]*>", re.I
)
_EXTERNAL_CSS = re.compile(r"(?:url\(\s*[\"']?|@import\s+[\"'])(?:https?:)?//", re.I)
# import("x"), import "x", import {..} from "x", export {..} from "x"
_IMPORT = re.compile(r"(?:\bimport\s*\(\s*|\bimport\s*|[\s}*]from\s*)[\"']([^\"'\n]+)[\"']")


def _page(name: str) -> str:
    return (FRONTEND / name).read_text(encoding="utf-8")


def _import_map(html: str) -> dict[str, str]:
    found = re.findall(r'<script type="importmap">(.*?)</script>', html, re.S)
    assert len(found) <= 1, "older browsers accept only one import map"
    return json.loads(found[0])["imports"] if found else {}


def _page_imports(html: str) -> set[str]:
    scripts = re.findall(r"<script(?![^>]*importmap)[^>]*>(.*?)</script>", html, re.S)
    inline_specs = {spec for body in scripts for spec in _IMPORT.findall(body)}
    module_srcs = {
        src.split("?", 1)[0]
        for src in re.findall(r'<script\b[^>]*type=["\']module["\'][^>]*\bsrc=["\']([^"\']+)["\']', html, re.I)
    }
    return inline_specs | module_srcs


def _resolve(spec: str, imports: dict[str, str], base_url: str = "/") -> str:
    """Resolve an import the way a browser does: exact name, then longest folder prefix, then a path."""
    if spec in imports:
        return imports[spec]
    for prefix in sorted((k for k in imports if k.endswith("/")), key=len, reverse=True):
        if spec.startswith(prefix):
            return imports[prefix] + spec[len(prefix):]
    if spec.startswith("/") and not spec.startswith("//"):
        return spec
    assert spec.startswith(("./", "../")), f"{spec!r} is not in the import map, so a browser cannot load it"
    return "/" + (Path(base_url).parent / spec).resolve().relative_to("/").as_posix()


def _loaded_urls(html: str) -> set[str]:
    """Every module the page loads, including what those modules import."""
    imports = _import_map(html)
    todo = [_resolve(spec, imports) for spec in _page_imports(html)]
    seen: set[str] = set()
    while todo:
        url = todo.pop()
        if url in seen:
            continue
        seen.add(url)
        path = FRONTEND / url.lstrip("/")
        assert path.is_file(), f"{url} is imported but missing on disk"
        todo += [_resolve(spec, imports, url) for spec in _IMPORT.findall(path.read_text(encoding="utf-8"))]
    return seen


@pytest.mark.parametrize("name", PAGES)
def test_pages_load_nothing_from_other_sites(name: str) -> None:
    html = _page(name)
    assert not _CDN_HOSTS.findall(html)
    # A normal link the user clicks is <a>, which is fine. These tags load by themselves.
    assert not _EXTERNAL_TAG.findall(html)
    assert not _EXTERNAL_CSS.findall(html)
    external = [s for s in _page_imports(html) | set(_import_map(html).values()) if re.match(r"(?:https?:)?//", s)]
    assert not external


@pytest.mark.parametrize("name", PAGES)
def test_every_vendor_path_named_in_a_page_exists(name: str) -> None:
    for url in re.findall(r"/assets/vendor/[\w./-]+", _page(name)):
        path = FRONTEND / url.lstrip("/")
        assert path.is_dir() if url.endswith("/") else path.is_file(), f"{url} is missing"


def test_three_modules_and_their_own_imports_are_all_bundled() -> None:
    html = _page("index.html")
    assert html.index('type="importmap"') < html.index('type="module"'), "the import map must come first"
    urls = _loaded_urls(html)
    vendor_urls = {u for u in urls if u.startswith(VENDOR_URL)}
    assert vendor_urls == {
        VENDOR_URL + "three.module.min.js",
        VENDOR_URL + "addons/controls/OrbitControls.js",
        VENDOR_URL + "addons/loaders/STLLoader.js",
    }
    on_disk = {VENDOR_URL + p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*.js")}
    assert on_disk == vendor_urls, "do not ship three.js files the page never loads"
    js_urls = {u for u in urls if u.startswith("/assets/js/")}
    assert "/assets/js/app.js" in js_urls and "/assets/js/viewport3d.js" in js_urls


def test_server_serves_every_bundled_module_as_javascript(monkeypatch: pytest.MonkeyPatch) -> None:
    """Browsers refuse a module that is missing or has the wrong type, which blanks every 3D view."""
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    client = TestClient(app)
    for url in sorted(_loaded_urls(_page("index.html"))):
        res = client.get(url)
        assert res.status_code == 200, f"{url} returned {res.status_code}"
        assert res.headers["content-type"].split(";")[0] in ("text/javascript", "application/javascript")
        assert res.content == (FRONTEND / url.lstrip("/")).read_bytes()


def test_vendor_files_match_the_notice_and_hold_no_personal_paths() -> None:
    notice = NOTICES.read_text(encoding="utf-8")
    listed = dict(re.findall(r"^\| `([^`]+)` \| `[^`]+` \| `([0-9a-f]{64})` \|$", notice, re.M))
    files = {p.relative_to(VENDOR).as_posix(): p.read_bytes() for p in VENDOR.rglob("*") if p.is_file()}
    assert {name: hashlib.sha256(data).hexdigest() for name, data in files.items()} == listed
    assert b"The MIT License" in files["LICENSE"]
    home_path = re.compile(rb"/" + rb"(?:Users|home)/[A-Za-z0-9._-]+/")
    assert not [name for name, data in files.items() if home_path.search(data)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_bundled_three_runs_with_no_network(tmp_path: Path) -> None:
    """Import the bundled files in Node and use them: read an STL and check every THREE name the page uses."""
    package = tmp_path / "node_modules" / "three"
    shutil.copytree(VENDOR, package)
    (package / "package.json").write_text(
        json.dumps({"type": "module", "exports": {".": "./three.module.min.js", "./addons/*": "./addons/*"}})
    )
    js_sources = [_page("index.html")] + [
        p.read_text(encoding="utf-8") for p in sorted((FRONTEND / "assets" / "js").glob("*.js"))
    ]
    used = sorted(set(re.findall(r"\bTHREE\.([A-Z]\w+)", "\n".join(js_sources))))
    assert "WebGLRenderer" in used
    script = tmp_path / "check.mjs"
    script.write_text(
        """
globalThis.fetch = () => { throw new Error("network used"); };
const THREE = await import("three");
const { OrbitControls } = await import("three/addons/controls/OrbitControls.js");
const { STLLoader } = await import("three/addons/loaders/STLLoader.js");
const stl = "solid t\\nfacet normal 0 0 1\\nouter loop\\nvertex 0 0 0\\nvertex 2 0 0\\nvertex 0 3 0\\nendloop\\nendfacet\\nendsolid t\\n";
const geom = new STLLoader().parse(stl);
geom.computeBoundingBox();
const controls = new OrbitControls(new THREE.PerspectiveCamera(), null);
console.log(JSON.stringify({
  revision: THREE.REVISION,
  missing: USED.filter(n => !(n in THREE)),
  size: geom.boundingBox.getSize(new THREE.Vector3()).toArray(),
  sameThree: geom instanceof THREE.BufferGeometry && controls.target instanceof THREE.Vector3,
}));
""".replace("USED", json.dumps(used))
    )
    res = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == {"revision": "170", "missing": [], "size": [2, 3, 0], "sameThree": True}
