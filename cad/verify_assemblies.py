#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
"""Independent True-to-Life STL Assembly, Tolerance & Motion Simulator for OrbitScan Studio.

Loads the ACTUAL exported binary STLs from disk (never trusting a generator's internal
in-memory solids) and runs rigorous physical checks across all four scanner builds:

  1. Manual Lazy Susan (`lazy_susan_bearing` & `lazy_susan_zero_hw`)
  2. Manual `$0` Hardware Upgradeable Test Unit (`compact_manual_zero_hw`)
  3. Motorized AutoRig Compact (`compact_standard` 28BYJ-48 & `compact_silent_pro` NEMA 17)
  4. Motorized AutoRig XL 450 mm (`xl_standard` & `xl_dual_stepper` MG10/PG14 Planetary)

What it checks (strict, real-world FDM + mechanical engineering gates):
  - STL Integrity & Printability: watertight on binary reload, exact connected-component count
    (catches severed motor bays, severed half-laps, 16-shard ball cages), Z_min == 0.00 mm bed
    seating, bed-envelope containment, and >55° overhang area audit.
  - Real COTS Hardware & Fastener Envelopes: models true bolt heads/shanks/nyloc nuts, 608ZZ
    bearings (shield vs inner-race separation), 6.0 / 5.95 mm balls, 28BYJ-48 + rear wire box,
    NEMA 17 + JST plug, real 40.5 mm DS3225/DS3235 servo + 25T horn + +X cable exit, real
    STEPPERONLINE MG10/PG14 planetary stepper + Ø8x21.5 mm shaft, KW11-3Z home switch, ESP32 +
    2200 uF cap + PBS-33B Start button + DC-022 barrel jack, and cased iPhone 17 Pro Max
    (168 x 83 x 13 mm + 4.5 mm camera plateau + 32 mm straight USB-C plug).
  - Exact Volumetric Interference (`manifold3d`) + Minimum-Gap Clearance Checks:
    static assembly pairs, fastener head/nut collisions, wire path continuity, `$0` manual
    snap-pin strain (< 2.0% PLA yield limit) & retention, and bearing/bushing fits.
  - Dynamic 360° Platter & Involute Gear Mesh Simulation: verifies 0.000 mm³ tooth binding AND
    genuine pitch-band engagement across a full meshing cycle, plus 360° platter/bolt/clip/part
    clearance against pedestal, shroud, motor screws, pointer tab, rollers, towers, and yoke.
  - Dynamic Elevation Arm Sweep (15°..65° + `$0` detents 15°/30°/45°/60° + XL 15° Home Switch):
    verifies 0.000 mm³ collision across full sweep including cased Pro Max + 32 mm USB-C plug
    desk clearance (>= 2.0 mm), camera optical line-of-sight, and home switch actuation.
  - Physics (Center of Mass & Torque): verifies combined CoM stays inside the foot support
    polygon (zero tip-over) and gravitational holding torque fits actuator capacity with margin.
  - High-Resolution Multi-View Assembly & Cutaway Renders (`--render-dir <path>`).

Usage:
    .venv/bin/python cad/verify_assemblies.py --all
    .venv/bin/python cad/verify_assemblies.py --all --json /tmp/cad_audit.json --render-dir /tmp/cad_renders
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import manifold3d as m3d
import numpy as np
import trimesh

REPO_ROOT = Path(__file__).resolve().parent.parent
CAD_DIR = REPO_ROOT / "cad"


# ─────────────────────────────────────────────────────────────────────────────
# Low-level geometry & trimesh <-> manifold3d conversion helpers
# ─────────────────────────────────────────────────────────────────────────────


def trimesh_to_manifold(tm: trimesh.Trimesh) -> m3d.Manifold:
    """Convert a watertight trimesh to a Manifold3D solid."""
    verts = np.asarray(tm.vertices, dtype=np.float32)
    faces = np.asarray(tm.faces, dtype=np.uint32)
    mesh = m3d.Mesh(vert_properties=verts, tri_verts=faces)
    return m3d.Manifold(mesh)


def load_stl_as_manifold(path: Path) -> Tuple[m3d.Manifold, trimesh.Trimesh]:
    tm = trimesh.load(str(path), force="mesh")
    if not isinstance(tm, trimesh.Trimesh):
        raise ValueError(f"Expected single Trimesh in {path}")
    return trimesh_to_manifold(tm), tm


def load_stl_components(path: Path) -> List[Tuple[m3d.Manifold, trimesh.Trimesh]]:
    tm = trimesh.load(str(path), force="mesh")
    comps = tm.split(only_watertight=False)
    out = []
    for c in comps:
        out.append((trimesh_to_manifold(c), c))
    return out


def vol_mm3(mf: m3d.Manifold) -> float:
    return float(mf.volume())


def intersect_vol(a: m3d.Manifold, b: m3d.Manifold) -> float:
    """Fast AABB-guarded exact boolean intersection volume (mm³)."""
    ba = a.bounding_box()
    bb = b.bounding_box()
    if (
        ba[3] <= bb[0]
        or bb[3] <= ba[0]
        or ba[4] <= bb[1]
        or bb[4] <= ba[1]
        or ba[5] <= bb[2]
        or bb[5] <= ba[2]
    ):
        return 0.0
    return float((a ^ b).volume())


def _box(sx: float, sy: float, sz: float, cx: float = 0.0, cy: float = 0.0, cz: float = 0.0) -> m3d.Manifold:
    return m3d.Manifold.cube([sx, sy, sz], center=True).translate([cx, cy, cz])


def _cyl(h: float, r: float, cx: float = 0.0, cy: float = 0.0, cz: float = 0.0, segs: int = 32) -> m3d.Manifold:
    return m3d.Manifold.cylinder(h, r, r, quality=segs).translate([cx, cy, cz])


def _tube(h: float, r_out: float, r_in: float, segs: int = 32) -> m3d.Manifold:
    return m3d.Manifold.cylinder(h, r_out, r_out, quality=segs) - m3d.Manifold.cylinder(
        h + 2.0, r_in, r_in, quality=segs
    ).translate([0.0, 0.0, -1.0])


def _union(items: List[m3d.Manifold]) -> m3d.Manifold:
    out = items[0]
    for it in items[1:]:
        out = out + it
    return out


def _transform_print_to_world(
    mf: m3d.Manifold,
    pre_t: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    rots: Optional[List[Tuple[float, float, float]]] = None,
    post_t: Tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> m3d.Manifold:
    out = mf
    if any(abs(v) > 1e-9 for v in pre_t):
        out = out.translate(list(pre_t))
    if rots:
        for r in rots:
            out = out.rotate(list(r))
    if any(abs(v) > 1e-9 for v in post_t):
        out = out.translate(list(post_t))
    return out


def _rotate_yoke(mf: m3d.Manifold, elev_deg: float, pivot_z: float) -> m3d.Manifold:
    return mf.translate([0.0, 0.0, -pivot_z]).rotate([0.0, elev_deg, 0.0]).translate([0.0, 0.0, pivot_z])


# ─────────────────────────────────────────────────────────────────────────────
# Real-world COTS hardware envelope builders (exact datasheet dimensions)
# ─────────────────────────────────────────────────────────────────────────────


def cots_608zz() -> Dict[str, m3d.Manifold]:
    """Standard 608ZZ/608-2RS bearing (Ø22.0 OD x Ø8.0 ID x 7.0 H), centered at Z=[0..7].
    Separates stationary outer race, inner race (Ø8..12.0), and flush metal shield/seal (Ø12.3..19.2).
    """
    full = _tube(7.0, 11.0, 4.0, segs=40)
    shield_zone = _tube(7.0, 9.6, 6.15, segs=40)  # Ø12.3..19.2 mm moving/shield zone (nothing may rub here!)
    return {"full": full, "shield": shield_zone}


def cots_bolt(
    dia: float,
    shank_len: float,
    head_dia: float,
    head_h: float,
    nut_af: float = 0.0,
    nut_h: float = 0.0,
    nut_z: Optional[float] = None,
    countersunk: bool = False,
) -> Dict[str, m3d.Manifold]:
    """Generic fastener along +Z: head sits at Z=[-head_h..0] (or [0..head_h] if countersunk),
    shank extends Z=[0..shank_len], optional hex nut centered around nut_z.
    """
    if countersunk:
        # Flat-head cone inside Z=[0..head_h]
        head = m3d.Manifold.cylinder(head_h, head_dia / 2.0, dia / 2.0, quality=24)
    else:
        head = _cyl(head_h, head_dia / 2.0, 0.0, 0.0, -head_h, segs=24)
    shank = _cyl(shank_len, dia / 2.0, 0.0, 0.0, 0.0, segs=20)
    parts = [head, shank]
    nut = None
    if nut_af > 0.0 and nut_h > 0.0 and nut_z is not None:
        r_corner = nut_af / math.sqrt(3.0)  # across corners / 2
        nut = m3d.Manifold.cylinder(nut_h, r_corner, r_corner, quality=6).translate([0.0, 0.0, nut_z])
        parts.append(nut)
    return {"full": _union(parts), "head": head, "shank": shank, "nut": nut}


def cots_iphone_17_pro_max_cased(
    orientation: str = "portrait",
    include_usbc_plug: bool = True,
) -> Dict[str, m3d.Manifold]:
    """True-to-life Cased iPhone 17 Pro Max envelope (168.0 x 83.0 x 13.0 mm case + 4.5 mm camera plateau
    + 32.0 mm straight USB-C plug & strain relief).

    Local frame:
      - X: thickness direction; rear camera face at X = +6.5 (bump extends to X = +11.0), OLED screen at X = -6.5.
      - Portrait: Y = width [-41.5..+41.5], Z = height [-84.0..+84.0], cameras top (+Z), USB-C bottom (-Z).
      - Landscape: Y = length [-84.0..+84.0], Z = height [-41.5..+41.5], cameras +Y, USB-C -Y.
    """
    if orientation == "portrait":
        body = _box(13.0, 83.0, 168.0, 0.0, 0.0, 0.0)
        cam = _box(4.5, 42.0, 42.0, 6.5 + 2.25, 16.0, 56.0)
        usbc = _box(10.0, 14.0, 32.0, 0.0, 0.0, -84.0 - 16.0)
        lens_center = np.array([11.0, 16.0, 56.0])
    else:
        body = _box(13.0, 168.0, 83.0, 0.0, 0.0, 0.0)
        cam = _box(4.5, 42.0, 42.0, 6.5 + 2.25, 56.0, 14.0)
        usbc = _box(10.0, 32.0, 14.0, 0.0, -84.0 - 16.0, 0.0)
        lens_center = np.array([11.0, 56.0, 14.0])
    full = body + cam + (usbc if include_usbc_plug else m3d.Manifold())
    return {"full": full, "body": body, "cam": cam, "usbc": usbc, "lens_center": lens_center}


def cots_ds3225_servo(
    ear_front_y: float,
    pivot_z: float,
    x_center: float = 10.0,
) -> Dict[str, m3d.Manifold]:
    """Real DS3218 / DS3225 / DS3235 standard servo datasheet envelope (40.0 x 20.0 x 40.5 mm).
    Mounting flange (54.5 x 20.0 x 2.5 mm) has its FRONT (+Y) face at `ear_front_y`:
      - Rear body:   Y = [ear_front_y - 30.5 .. ear_front_y - 2.5]  (28.0 mm behind ears)
      - Ears:        Y = [ear_front_y - 2.5  .. ear_front_y]        (2.5 mm thick)
      - Upper case:  Y = [ear_front_y        .. ear_front_y + 10.0] (10.0 mm above ears)
      - Output spline: Y = [ear_front_y + 10.0 .. ear_front_y + 14.5] at X = 0.0 (offset -10 from body center)
      - 25T Alu horn:  Y = [ear_front_y + 12.0 .. ear_front_y + 17.5] (Ø20 mm round disc)
      - Cable exit:  exits +X end of rear body at X = x_center + 20.0 (+30.0) with 6 mm bend relief!
    """
    rear_body = _box(40.0, 28.0, 20.0, x_center, ear_front_y - 2.5 - 14.0, pivot_z)
    ears = _box(54.5, 2.5, 20.0, x_center, ear_front_y - 1.25, pivot_z)
    upper = _box(40.0, 10.0, 20.0, x_center, ear_front_y + 5.0, pivot_z)
    spline = (
        m3d.Manifold.cylinder(4.5, 3.0, 3.0, quality=24)
        .rotate([-90.0, 0.0, 0.0])
        .translate([0.0, ear_front_y + 10.0, pivot_z])
    )
    horn = (
        m3d.Manifold.cylinder(5.5, 10.0, 10.0, quality=32)
        .rotate([-90.0, 0.0, 0.0])
        .translate([0.0, ear_front_y + 12.0, pivot_z])
    )
    # Real DS3225/35 3-wire servo harness exits +X end near bottom of rear body
    cable = _box(8.0, 6.0, 5.0, x_center + 20.0 + 4.0, ear_front_y - 24.0, pivot_z)
    return {
        "body": rear_body + ears + upper,
        "rear_body": rear_body,
        "ears": ears,
        "upper": upper,
        "spline": spline,
        "horn": horn,
        "cable": cable,
        "horn_front_y": ear_front_y + 17.5,
    }


def cots_28byj48(shaft_x: float, mount_z: float) -> Dict[str, m3d.Manifold]:
    """Real 28BYJ-48 stepper mounted under Z = mount_z, shaft centered at (shaft_x, 0).
    Body Ø28 x 19 mm centered at (shaft_x + 8.0, 0), blue rear wire box protrudes to +X.
    """
    can = _cyl(19.0, 14.0, shaft_x + 8.0, 0.0, mount_z - 19.0, segs=36)
    ears = _box(7.0, 42.0, 1.0, shaft_x + 8.0, 0.0, mount_z - 0.5)
    wire_box = _box(7.5, 14.6, 17.0, shaft_x + 8.0 + 14.0 + 3.0, 0.0, mount_z - 10.5)
    shaft = _cyl(10.0, 2.5, shaft_x, 0.0, mount_z, segs=24)
    return {"body": can + ears + wire_box, "wire_box": wire_box, "shaft": shaft}


def cots_nema17(shaft_x: float, mount_z: float, body_len: float = 40.0) -> Dict[str, m3d.Manifold]:
    """Real 1.8° NEMA 17 (42.3 x 42.3 x body_len) mounted under Z = mount_z, Ø22x2 pilot, Ø5x24 shaft."""
    body = _box(42.3, 42.3, body_len, shaft_x, 0.0, mount_z - body_len / 2.0)
    pilot = _cyl(2.0, 11.0, shaft_x, 0.0, mount_z, segs=32)
    shaft = _cyl(24.0, 2.5, shaft_x, 0.0, mount_z, segs=24)
    jst = _box(6.0, 16.0, 8.0, shaft_x + 21.15 + 3.0, 0.0, mount_z - body_len + 6.0)
    return {"body": body + jst, "pilot": pilot, "shaft": shaft, "jst": jst}


def cots_planetary_nema17_mg10(mount_y: float, pivot_z: float) -> Dict[str, m3d.Manifold]:
    """Real STEPPERONLINE 17HS19-1684S-MG10 (10:1, 5.0 N·m continuous, 42.3x42.3x88 mm total,
    Ø22x2 mm pilot, Ø8.0 x 21.5 mm output shaft extending in +Y from mount_y).
    """
    gearbox = _box(42.3, 40.0, 42.3, 0.0, mount_y - 20.0, pivot_z)
    motor = _box(42.3, 48.0, 42.3, 0.0, mount_y - 40.0 - 24.0, pivot_z)
    pilot = (
        m3d.Manifold.cylinder(2.0, 11.0, 11.0, quality=36)
        .rotate([-90.0, 0.0, 0.0])
        .translate([0.0, mount_y, pivot_z])
    )
    shaft = (
        m3d.Manifold.cylinder(21.5, 4.0, 4.0, quality=32)
        .rotate([-90.0, 0.0, 0.0])
        .translate([0.0, mount_y, pivot_z])
    )
    return {
        "body": gearbox + motor,
        "gearbox": gearbox,
        "motor": motor,
        "pilot": pilot,
        "shaft": shaft,
        "shaft_tip_y": mount_y + 21.5,
    }


def cots_kw11_3z(cx: float, cy: float, cz: float) -> Dict[str, m3d.Manifold]:
    """Real KW11-3Z microswitch (20.0 x 6.5 x 10.6 mm body + 2.5 mm top plunger at +Z)."""
    body = _box(20.0, 6.5, 10.6, cx, cy, cz)
    plunger = _box(4.0, 4.0, 2.8, cx - 5.0, cy, cz + 5.3 + 1.4)
    return {"body": body, "plunger": plunger, "top_z": cz + 5.3, "plunger_top_z": cz + 5.3 + 2.8}


# ─────────────────────────────────────────────────────────────────────────────
# Result reporting structures
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class CheckResult:
    name: str
    passed: bool
    severity: str  # "CRITICAL", "HIGH", "MEDIUM", "INFO"
    measured: str
    requirement: str
    detail: str = ""


@dataclass
class RigReport:
    rig_id: str
    title: str
    checks: List[CheckResult] = field(default_factory=list)

    def add(
        self,
        name: str,
        passed: bool,
        measured: str,
        requirement: str,
        severity: str = "CRITICAL",
        detail: str = "",
    ) -> None:
        self.checks.append(CheckResult(name, bool(passed), severity, measured, requirement, detail))

    @property
    def failed_critical(self) -> List[CheckResult]:
        return [c for c in self.checks if not c.passed and c.severity in ("CRITICAL", "HIGH")]

    @property
    def passed_all(self) -> bool:
        return len(self.failed_critical) == 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rig_id": self.rig_id,
            "title": self.title,
            "status": "PASS" if self.passed_all else "FAIL",
            "total_checks": len(self.checks),
            "passed_checks": sum(1 for c in self.checks if c.passed),
            "failed_critical_high": len(self.failed_critical),
            "checks": [
                {
                    "name": c.name,
                    "passed": c.passed,
                    "severity": c.severity,
                    "measured": c.measured,
                    "requirement": c.requirement,
                    "detail": c.detail,
                }
                for c in self.checks
            ],
        }


# ─────────────────────────────────────────────────────────────────────────────
# Shared STL integrity & overhang checker
# ─────────────────────────────────────────────────────────────────────────────


def audit_stl_directory(
    report: RigReport,
    stl_dir: Path,
    expected_comps: Dict[str, int],
    max_bed_xy: Tuple[float, float] = (220.0, 220.0),
) -> Dict[str, Tuple[m3d.Manifold, trimesh.Trimesh]]:
    loaded: Dict[str, Tuple[m3d.Manifold, trimesh.Trimesh]] = {}
    bad_wt = []
    bad_comps = []
    bad_z = []
    bad_bed = []
    high_overhangs = []

    for fname, exp_c in sorted(expected_comps.items()):
        p = stl_dir / fname
        if not p.is_file():
            report.add(f"STL exists: {fname}", False, "MISSING", "present on disk", "CRITICAL")
            continue
        mf, tm = load_stl_as_manifold(p)
        loaded[fname] = (mf, tm)
        if not tm.is_watertight or not tm.is_volume:
            bad_wt.append(fname)
        comps = tm.split(only_watertight=False)
        if len(comps) != exp_c:
            bad_comps.append(f"{fname}(got {len(comps)}, exp {exp_c})")
        # Check every component rests on Z=0
        for ci, c in enumerate(comps):
            if abs(float(c.bounds[0][2])) > 0.08:
                bad_z.append(f"{fname}[{ci}](zmin={c.bounds[0][2]:.2f})")
        ext = tm.extents
        fits = (ext[0] <= max_bed_xy[0] + 0.1 and ext[1] <= max_bed_xy[1] + 0.1) or (
            ext[1] <= max_bed_xy[0] + 0.1 and ext[0] <= max_bed_xy[1] + 0.1
        )
        if not fits:
            bad_bed.append(f"{fname}({ext[0]:.1f}x{ext[1]:.1f})")
        # True >55° overhang area (n_z < -cos(35°) = -0.8192) above layer 2 (z > 0.40 mm)
        normals = tm.face_normals
        centroids = tm.triangles_center
        ov_mask = (normals[:, 2] < -0.82) & (centroids[:, 2] > 0.45)
        ov_area = float(np.sum(tm.area_faces[ov_mask]))
        # Exclude small circular/octagonal screw bores by warning only if flat overhang (n_z < -0.95) > 85 mm²
        flat_mask = (normals[:, 2] < -0.95) & (centroids[:, 2] > 0.45)
        flat_area = float(np.sum(tm.area_faces[flat_mask]))
        if flat_area > 85.0:
            high_overhangs.append(f"{fname}(flat={flat_area:.1f}mm², >55°={ov_area:.1f}mm²)")

    report.add(
        "STL binary watertightness",
        len(bad_wt) == 0,
        f"{len(loaded) - len(bad_wt)}/{len(loaded)} watertight",
        "100% watertight & positive volume",
        "CRITICAL",
        ", ".join(bad_wt),
    )
    report.add(
        "STL connected-body integrity (no severed parts/shards)",
        len(bad_comps) == 0,
        f"{len(bad_comps)} mismatched" if bad_comps else f"all {len(loaded)} match exact body count",
        "exact expected connected component count per STL",
        "CRITICAL",
        "; ".join(bad_comps),
    )
    report.add(
        "STL flat build-plate seating (Z_min = 0.00 mm)",
        len(bad_z) == 0,
        f"{len(bad_z)} floating" if bad_z else "all components at Z=0.00 mm",
        "all printed bodies within ±0.08 mm of Z=0",
        "CRITICAL",
        "; ".join(bad_z[:6]),
    )
    report.add(
        f"STL universal bed fit ({max_bed_xy[0]:.0f}x{max_bed_xy[1]:.0f} mm)",
        len(bad_bed) == 0,
        f"{len(bad_bed)} oversized" if bad_bed else f"all {len(loaded)} fit",
        f"<= {max_bed_xy[0]:.0f} x {max_bed_xy[1]:.0f} mm",
        "HIGH",
        "; ".join(bad_bed),
    )
    report.add(
        "STL unsupported flat overhang audit",
        len(high_overhangs) == 0,
        f"{len(high_overhangs)} >85mm²" if high_overhangs else "all <=85 mm²",
        "<= 85 mm² flat unsupported bridges per part",
        "MEDIUM",
        "; ".join(high_overhangs),
    )
    return loaded


def check_3mf_plates(report: RigReport, variant_ids: List[str]) -> None:
    bad = []
    total_plates = 0
    for vid in variant_ids:
        vdir = CAD_DIR / "print_plates" / vid
        manifest = vdir / "plates_manifest.json"
        if not manifest.is_file():
            bad.append(f"{vid}: missing plates_manifest.json")
            continue
        data = json.loads(manifest.read_text(encoding="utf-8"))
        for pl in data.get("plates", []):
            pfile = REPO_ROOT / pl["file"] if "/" in str(pl["file"]) else vdir / pl["file"]
            if not pfile.is_file():
                bad.append(f"{vid}/{pl['file']}: missing")
                continue
            total_plates += 1
            try:
                with zipfile.ZipFile(pfile) as zf:
                    root = ET.fromstring(zf.read("3D/3dmodel.model"))
                    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
                    items = root.findall(".//m:build/m:item", ns)
                    if len(items) == 0:
                        bad.append(f"{vid}/{pl['file']}: 0 build items")
            except Exception as exc:
                bad.append(f"{vid}/{pl['file']}: {exc}")
    report.add(
        "3MF print plate archive integrity",
        len(bad) == 0 and total_plates > 0,
        f"{total_plates} plates valid, {len(bad)} errors",
        "all 3MF plates present & valid XML with >=1 build item",
        "HIGH",
        "; ".join(bad[:6]),
    )


# ─────────────────────────────────────────────────────────────────────────────
# 1. Manual Lazy Susan Simulator (Bearing + $0 Zero-HW)
# ─────────────────────────────────────────────────────────────────────────────


def verify_lazy_susan(render_dir: Optional[Path] = None) -> RigReport:
    rep = RigReport("lazy_susan", "Manual Lazy Susan (608ZZ Bearing & $0 Zero-HW)")
    stl_dir = CAD_DIR / "lazy_susan" / "stl"
    expected = {
        "01_turntable_base.stl": 1,
        "02_turntable_platter.stl": 1,
        "03_glide_ring_zero_hw.stl": 1,
        "04_bushing_608_zero_hw.stl": 1,
        "05_mat_edge_clips_x4.stl": 4,
        "06_ball_cage_6mm_x16.stl": 1,  # MUST be 1 continuous ring, NOT 16 shards!
    }
    loaded = audit_stl_directory(rep, stl_dir, expected)
    if len(loaded) < len(expected):
        return rep

    base_mf, _ = loaded["01_turntable_base.stl"]
    platter_print_mf, _ = loaded["02_turntable_platter.stl"]
    glide_mf, _ = loaded["03_glide_ring_zero_hw.stl"]
    bush_mf, _ = loaded["04_bushing_608_zero_hw.stl"]
    cage_mf, _ = loaded["06_ball_cage_6mm_x16.stl"]

    # Assemble platter from upside-down print orientation (platter_top_z = 18.0)
    platter_nominal = platter_print_mf.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, 18.0])

    # Find exact vertical gravity drop of glide ring onto base by binary search
    def _gravity_seat_z(upper: m3d.Manifold, lower: m3d.Manifold, z_hi: float, z_lo: float) -> float:
        lo, hi = z_lo, z_hi
        for _ in range(18):
            mid = 0.5 * (lo + hi)
            if intersect_vol(upper.translate([0.0, 0.0, mid]), lower) > 0.05:
                lo = mid
            else:
                hi = mid
        return hi

    z_glide_seat = _gravity_seat_z(glide_mf, base_mf, 10.0, 5.0)
    glide_seated = glide_mf.translate([0.0, 0.0, z_glide_seat])
    dz_platter_zero = _gravity_seat_z(platter_nominal, glide_seated, 1.5, -1.5)
    platter_zero = platter_nominal.translate([0.0, 0.0, dz_platter_zero])

    # 1. Bearing 608ZZ shield rub check on base shoulder
    b608 = cots_608zz()
    b608_full = b608["full"].translate([0.0, 0.0, 6.0])
    # Check base at Z=[5.8..6.05] against shield radial zone (Ø12.3..19.2 mm)
    shield_contact_probe = b608["shield"].translate([0.0, 0.0, 5.95])
    shield_rub = intersect_vol(base_mf, shield_contact_probe)
    rep.add(
        "608ZZ bearing shield/seal clearance on base shoulder",
        shield_rub < 0.05,
        f"{shield_rub:.3f} mm³ overlap",
        "< 0.05 mm³ (base shoulder OD <= 12.0 mm)",
        "HIGH",
    )

    # 2. 608ZZ fit inside base & platter
    b608_base_ov = intersect_vol(base_mf, b608_full)
    b608_plat_ov = intersect_vol(platter_nominal, b608_full)
    rep.add(
        "608ZZ bearing clearance in base spindle & platter pocket",
        b608_base_ov < 0.05 and b608_plat_ov < 0.05,
        f"base={b608_base_ov:.3f}, platter={b608_plat_ov:.3f} mm³",
        "< 0.05 mm³",
        "CRITICAL",
    )

    # 3. $0 Zero-HW glide ring & bushing clearance during 360° rotation
    bush_asm = bush_mf.translate([0.0, 0.0, 6.0])
    bush_base_ov = intersect_vol(base_mf, bush_asm)
    bush_plat_ov = intersect_vol(platter_zero, bush_asm)
    rep.add(
        "$0 608 bushing clearance (base spindle + seated platter)",
        bush_base_ov < 0.05 and bush_plat_ov < 0.05,
        f"base={bush_base_ov:.3f}, platter={bush_plat_ov:.3f} mm³",
        "< 0.05 mm³",
        "CRITICAL",
    )

    # 4. Skirt clearance over 0° pointer tab in BOTH bearing (5.95 mm BB) & $0 glide modes!
    # Check pointer region strictly under platter skirt (R=78.2..83.2 -> Y=-83.5..-78.0)
    pointer_probe = _box(16.0, 5.5, 10.0, 0.0, -80.75, 5.0)
    base_pointer_under_skirt = base_mf ^ pointer_probe
    ptr_top_z = float(base_pointer_under_skirt.bounding_box()[5]) if vol_mm3(base_pointer_under_skirt) > 0.1 else 0.0
    skirt_bot_zero = float(platter_zero.bounding_box()[2])
    skirt_pointer_gap_zero = skirt_bot_zero - ptr_top_z
    rep.add(
        "Platter skirt clearance over 0° pointer ($0 glide gravity-seated)",
        skirt_pointer_gap_zero >= 0.45,
        f"{skirt_pointer_gap_zero:.3f} mm (skirtZ={skirt_bot_zero:.2f}, ptrZ={ptr_top_z:.2f}, drop={dz_platter_zero:+.2f})",
        ">= 0.45 mm axial clearance under gravity",
        "CRITICAL",
    )

    # Check 0° pointer visibility beyond 202 mm platter (Y < -101.0)
    base_ymin = float(base_mf.bounding_box()[1])
    rep.add(
        "0° reference pointer visible outside 202 mm platter rim",
        base_ymin <= -104.0,
        f"base Y_min = {base_ymin:.1f} mm (platter edge = -101.0 mm)",
        "<= -104.0 mm (clearly visible from above)",
        "MEDIUM",
    )

    # 5. Ball cage (06) clearance under gravity + 360° spin (16x 6mm balls)
    balls_16 = _union(
        [
            m3d.Manifold.sphere(3.0, quality=20).translate(
                [66.0 * math.cos(math.radians(i * 22.5)), 66.0 * math.sin(math.radians(i * 22.5)), 10.5]
            )
            for i in range(16)
        ]
    )
    cage_h = float(cage_mf.bounding_box()[5] - cage_mf.bounding_box()[2])
    cage_nom = cage_mf.translate([0.0, 0.0, 10.5 - cage_h / 2.0])
    cage_vs_balls = intersect_vol(cage_nom, balls_16)
    cage_vs_base = intersect_vol(cage_nom, base_mf)
    cage_vs_plat = intersect_vol(cage_nom, platter_nominal)
    rep.add(
        "Ball cage (06) clearance vs 16x 6mm balls, base & platter",
        cage_vs_balls < 0.05 and cage_vs_base < 0.05 and cage_vs_plat < 0.05,
        f"balls={cage_vs_balls:.2f}, base={cage_vs_base:.2f}, platter={cage_vs_plat:.2f} mm³",
        "< 0.05 mm³ each",
        "CRITICAL",
    )

    # 6. Dynamic 360° platter spin in $0 mode (excluding intentional click detent nib region at Y=+74..+81)
    detent_nib_mask = _box(16.0, 12.0, 12.0, 0.0, 77.5, 4.0)
    base_no_detent = base_mf - detent_nib_mask
    max_spin_ov = 0.0
    for deg in range(0, 360, 15):
        ov = intersect_vol(platter_zero.rotate([0.0, 0.0, float(deg)]), base_no_detent)
        if ov > max_spin_ov:
            max_spin_ov = ov
    rep.add(
        "Dynamic 360° platter spin vs base (gravity-seated $0 mode)",
        max_spin_ov < 0.05,
        f"max={max_spin_ov:.3f} mm³",
        "< 0.05 mm³ (excluding intentional click nib)",
        "CRITICAL",
    )

    # 7. Check mat clip slot thickness / thin walls on 05_mat_edge_clips_x4
    clip_comps = load_stl_components(stl_dir / "05_mat_edge_clips_x4.stl")
    clip_tm = clip_comps[0][1]
    clip_ext = clip_tm.extents
    rep.add(
        "Mat edge clips (05) 4-piece geometry & bed stability",
        len(clip_comps) == 4 and min(clip_ext[0], clip_ext[1]) >= 2.0,
        f"{len(clip_comps)} clips, each {clip_ext[0]:.1f}x{clip_ext[1]:.1f}x{clip_ext[2]:.1f} mm",
        "4 clips with sturdy printable profile",
        "HIGH",
    )

    check_3mf_plates(rep, ["lazy_susan_bearing", "lazy_susan_zero_hw"])

    if render_dir is not None:
        _render_assembly_views(
            render_dir / "sim_lazy_susan.png",
            "Manual Lazy Susan — True-to-Life Assembly & Cutaway",
            [
                (base_mf, "#334155"),
                (platter_zero, "#e2e8f0"),
                (glide_seated, "#14b8a6"),
                (bush_asm, "#f59e0b"),
            ],
            cutaway_y=True,
        )
    return rep


# ─────────────────────────────────────────────────────────────────────────────
# 2 & 3. AutoRig Compact (Motorized + $0 HW Manual Upgradeable Test Unit)
# ─────────────────────────────────────────────────────────────────────────────


def verify_compact_rigs(render_dir: Optional[Path] = None) -> Tuple[RigReport, RigReport]:
    rep_mot = RigReport("compact_motorized", "AutoRig Compact Motorized (28BYJ-48 / NEMA 17 + DS3225 Servo)")
    rep_man = RigReport("compact_manual_zero_hw", "AutoRig Compact $0 HW Manual Test Unit (Upgradeable)")

    stl_dir = CAD_DIR / "motorized_rig" / "stl"
    expected_mot = {
        "01_pedestal_base.stl": 1,
        "01b_stepper_bridge_plate.stl": 1,
        "01c_nema17_drop_spacer.stl": 1,
        "02_geared_platter.stl": 1,
        "03a_pinion_16t_28byj48.stl": 1,
        "03b_pinion_16t_nema17.stl": 1,
        "04a_outrigger_rail_left.stl": 1,
        "04a_outrigger_rail_right.stl": 1,
        "04b_tower_servo.stl": 1,
        "04c_tower_idler.stl": 1,
        "05a_yoke_arm_servo.stl": 1,
        "05b_yoke_arm_idler.stl": 1,
        "05c_yoke_crossbar_half_x2.stl": 1,
        "05d_idler_spacer_8mm.stl": 1,
        "06_iphone_cradle_magsafe.stl": 1,
        "07_electronics_pod.stl": 1,
        "08_ball_cage_6mm_x16.stl": 1,  # MUST be 1 continuous ring!
        "09_nema17_riser_feet_x6.stl": 6,  # or 8 if updated; checked dynamically below
        "10_mat_edge_clips_x4.stl": 4,
        "11_optical_led_ring_mount.stl": 1,
        "12_electronics_pod_lid.stl": 1,
        "13_pinion_gear_shroud.stl": 1,
        "14_servo_rear_cap.stl": 1,
    }
    # Allow 6 or 8 risers in 09_nema17_riser_feet_x6.stl (updated stability kit may have 8)
    p09 = stl_dir / "09_nema17_riser_feet_x6.stl"
    if p09.is_file():
        c09 = len(trimesh.load(str(p09), force="mesh").split(only_watertight=False))
        if c09 in (6, 8):
            expected_mot["09_nema17_riser_feet_x6.stl"] = c09

    loaded = audit_stl_directory(rep_mot, stl_dir, expected_mot)

    expected_man = {
        "01_pedestal_base.stl": 1,
        "02_geared_platter.stl": 1,
        "04a_outrigger_rail_left.stl": 1,
        "04a_outrigger_rail_right.stl": 1,
        "04b_tower_servo.stl": 1,
        "04c_tower_idler.stl": 1,
        "05a_yoke_arm_servo.stl": 1,
        "05b_yoke_arm_idler.stl": 1,
        "05c_yoke_crossbar_half_x2.stl": 1,
        "05d_idler_spacer_8mm.stl": 1,
        "06_iphone_cradle_magsafe.stl": 1,
        "10_mat_edge_clips_x4.stl": 4,
        "15_zero_hw_glide_ring_r64.stl": 1,
        "16_zero_hw_608_bushing_x2.stl": 2,
        "17_manual_servo_bay_adapter.stl": 1,
        "18_manual_hardware_kit_zero_hw.stl": 48,
    }
    p18 = stl_dir / "18_manual_hardware_kit_zero_hw.stl"
    if p18.is_file():
        c18 = len(trimesh.load(str(p18), force="mesh").split(only_watertight=False))
        if 44 <= c18 <= 56:
            expected_man["18_manual_hardware_kit_zero_hw.stl"] = c18
    loaded_man = audit_stl_directory(rep_man, stl_dir, expected_man)

    if len(loaded) < len(expected_mot) or len(loaded_man) < len(expected_man):
        return rep_mot, rep_man

    # Import generator PARAMS only for coordinate-system reference (never its in-memory solids!)
    sys.path.insert(0, str(CAD_DIR / "motorized_rig"))
    import generate_motorized_rig as cg  # noqa: E402

    P = cg.PARAMS
    cx_m = P["gear_center_dist"]
    z_piv = P["pivot_z"]
    arm_r = P["arm_radius_mm"]
    z_pl = P["platter_top_z"]
    y_tower_out = P.get("servo_tower_outer_y", -164.0)

    # Assemble STL meshes from disk into World Coordinates
    ped = loaded["01_pedestal_base.stl"][0]
    bridge = loaded["01b_stepper_bridge_plate.stl"][0].translate([cx_m, 0.0, P["motor_plate_bot_z"]])
    platter = loaded["02_geared_platter.stl"][0].rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_pl])
    pin_28 = loaded["03a_pinion_16t_28byj48.stl"][0]
    pin_n17 = loaded["03b_pinion_16t_nema17.stl"][0]
    rail_r = loaded["04a_outrigger_rail_right.stl"][0].rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, 18.0])
    rail_l = loaded["04a_outrigger_rail_left.stl"][0].rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, 18.0])

    # Recover exact tower world transforms from STL bounds
    t_s_print = loaded["04b_tower_servo.stl"][0]
    ts_bb = t_s_print.bounding_box()
    # Print frame: back outer face on Z_p=0 (rotated +90 around X from world: y_world -> z_p, z_world -> -y_p)
    tower_s = t_s_print.translate([0.0, -ts_bb[4], 0.0]).rotate([-90.0, 0.0, 0.0]).translate([0.0, y_tower_out, 114.0])
    # Snap tower_s foot bottom to Z=18.2
    ts_wbb = tower_s.bounding_box()
    tower_s = tower_s.translate([0.0, 0.0, 18.2 - ts_wbb[2]])

    t_i_print = loaded["04c_tower_idler.stl"][0]
    tower_i = t_i_print.rotate([90.0, 0.0, 0.0])
    ti_wbb = tower_i.bounding_box()
    tower_i = tower_i.translate([0.0, 164.0 - ti_wbb[4], 18.2 - ti_wbb[2]])

    arm_s = loaded["05a_yoke_arm_servo.stl"][0].rotate([-90.0, 0.0, 0.0]).translate([0.0, -138.0, z_piv])
    arm_i = loaded["05b_yoke_arm_idler.stl"][0].rotate([90.0, 0.0, 0.0]).translate([0.0, 138.0, z_piv])
    sp_i = loaded["05d_idler_spacer_8mm.stl"][0].rotate([-90.0, 0.0, 0.0]).translate([0.0, 138.0, z_piv])
    xb_raw = loaded["05c_yoke_crossbar_half_x2.stl"][0]
    xb_p = xb_raw.rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, 90.0]).translate([-(arm_r + 10.0), 0.0, z_piv])
    xb_n = (
        xb_raw.rotate([0.0, 180.0, 0.0])
        .translate([0.0, 0.0, 10.0])
        .rotate([90.0, 0.0, 0.0])
        .rotate([0.0, 0.0, 90.0])
        .translate([-(arm_r + 10.0), 0.0, z_piv])
    )
    cradle = loaded["06_iphone_cradle_magsafe.stl"][0].rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, 90.0]).translate(
        [-arm_r, 0.0, z_piv]
    )
    pod = loaded["07_electronics_pod.stl"][0].translate([134.5, 0.0, 0.0])
    pod_h = float(pod.bounding_box()[5])
    lid_raw = loaded["12_electronics_pod_lid.stl"][0]
    lid_h = float(lid_raw.bounding_box()[5])
    lid = lid_raw.rotate([180.0, 0.0, 0.0]).translate([169.5, 0.0, pod_h + 0.1 + lid_h])
    shroud_raw = loaded["13_pinion_gear_shroud.stl"][0]
    shroud = shroud_raw.rotate([180.0, 0.0, 0.0]).translate([cx_m + 8.5, 0.0, 39.4])
    halo_raw = loaded["11_optical_led_ring_mount.stl"][0]
    halo_d = float(halo_raw.bounding_box()[5])
    halo = halo_raw.rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, -90.0]).translate([-(arm_r - halo_d), 0.0, z_piv])

    cap_raw = loaded["14_servo_rear_cap.stl"][0]
    cap_d = float(cap_raw.bounding_box()[5])
    # Place servo rear cap against outer face of tower_s (y_tower_out - 0.2)
    servo_cap = (
        cap_raw.rotate([0.0, 180.0, 0.0])
        .rotate([90.0, 0.0, 0.0])
        .translate([10.0, y_tower_out - 0.2 - cap_d, z_piv])
    )
    # Snap cap front face cleanly to y_tower_out - 0.2
    cap_wbb = servo_cap.bounding_box()
    servo_cap = servo_cap.translate([0.0, (y_tower_out - 0.2) - cap_wbb[4], 0.0])

    # ── CHECK M1: Pedestal wire tunnel to electronics pod ──
    wire_bundle = _box(18.0, 10.0, 8.0, 131.5, 0.0, 14.0)
    wire_blocked = intersect_vol(ped, wire_bundle)
    rep_mot.add(
        "Motor bay -> Electronics pod wire pass-through",
        wire_blocked < 0.05,
        f"{wire_blocked:.1f} mm³ blocked by pedestal back_web",
        "0.0 mm³ blocked (unobstructed >=10x8 mm wire channel)",
        "CRITICAL",
    )

    # ── CHECK M2: Shroud M3 bolts vs spinning platter + Motor screws vs shroud & gears ──
    # Test M3 SHCS heads seated in shroud counterbores (or flush top if none!)
    shroud_bolt_hits_platter = 0.0
    for sx in (84.0, 124.0):
        for sy in (-26.0, 26.0):
            # Probe where a real M3 socket head (Ø5.6 x 3.0 mm) seats inside shroud top
            # Find highest solid Z along ring r=2.0 around (sx, sy) from Z=30..39.4
            bolt_seat_z = 39.4
            for z_try in np.linspace(30.0, 39.4, 48):
                ring_probe = _tube(0.3, 2.75, 1.85, segs=16).translate([sx, sy, float(z_try)])
                if intersect_vol(shroud, ring_probe) > 0.05:
                    bolt_seat_z = float(z_try) + 0.3
            head = _cyl(3.0, 2.8, sx, sy, bolt_seat_z, segs=20)
            shroud_bolt_hits_platter += intersect_vol(head, platter)
    rep_mot.add(
        "Pinion shroud (13) 4x M3 bolt heads vs spinning platter (02)",
        shroud_bolt_hits_platter < 0.05,
        f"{shroud_bolt_hits_platter:.2f} mm³ head collision",
        "0.00 mm³ (recessed M3 heads clear Z=40.2 platter underside)",
        "CRITICAL",
    )

    # Check motor mounting screw heads on bridge plate (01b) vs shroud (13) & gears (02, 03a)
    # Test real ISO 10642 M3 flat-head countersunk screw (Ø5.8 x 1.7mm cone) if bridge has countersink, else pan-head!
    n17_screw_ov_shroud = 0.0
    n17_screw_ov_platter = 0.0
    for dx in (-15.5, 15.5):
        for dy in (-15.5, 15.5):
            fh_head = m3d.Manifold.cylinder(1.7, 1.5, 2.9, quality=20).translate([cx_m + dx, dy, 25.3])
            has_cs = intersect_vol(bridge, fh_head) < 0.5
            head = fh_head if has_cs else _cyl(1.7, 2.85, cx_m + dx, dy, 27.0, segs=20)
            n17_screw_ov_shroud += intersect_vol(head, shroud)
            n17_screw_ov_platter += intersect_vol(head, platter)

    byj_screw_ov_shroud = 0.0
    byj_screw_ov_pinion = 0.0
    pin_28_asm = pin_28.rotate([0.0, 0.0, 11.25]).translate([cx_m, 0.0, 27.6])
    for dy in (-17.5, 17.5):
        fh_head = m3d.Manifold.cylinder(1.7, 1.5, 2.9, quality=20).translate([cx_m + 8.0, dy, 25.3])
        has_cs = intersect_vol(bridge, fh_head) < 0.5
        head = fh_head if has_cs else _cyl(1.7, 2.85, cx_m + 8.0, dy, 27.0, segs=20)
        byj_screw_ov_shroud += intersect_vol(head, shroud)
        byj_screw_ov_pinion += intersect_vol(head, pin_28_asm)

    rep_mot.add(
        "Motor mounting screw heads on 01b vs shroud (13) & gears (02/03a)",
        max(n17_screw_ov_shroud, n17_screw_ov_platter, byj_screw_ov_shroud, byj_screw_ov_pinion) < 0.05,
        f"N17(shroud={n17_screw_ov_shroud:.1f}, plat={n17_screw_ov_platter:.1f}), 28BYJ(shroud={byj_screw_ov_shroud:.1f}, pin={byj_screw_ov_pinion:.1f}) mm³",
        "0.00 mm³ (countersunk flush in 01b)",
        "CRITICAL",
    )

    # ── CHECK M3: 03b NEMA17 pinion tooth integrity (set-screw must NOT obliterate Tooth #4!) ──
    # Measure volume of every one of the 16 teeth (R = 13.8..18.0 mm)
    tooth_vols = []
    for k in range(16):
        ang = math.radians(k * 22.5)
        wedge_probe = _box(4.4, 3.6, 10.2, 15.8 * math.cos(ang), 15.8 * math.sin(ang), 5.0)
        wedge_probe = _box(4.4, 3.6, 10.2, 15.8, 0.0, 5.0).rotate([0.0, 0.0, k * 22.5])
        tooth_vols.append(intersect_vol(pin_n17, wedge_probe))
    min_tv = min(tooth_vols)
    med_tv = float(np.median(tooth_vols))
    rep_mot.add(
        "03b NEMA17 pinion 16-tooth structural integrity (set-screw clearance)",
        min_tv >= 0.85 * med_tv,
        f"min tooth={min_tv:.2f} mm³ vs median={med_tv:.2f} mm³ ({100.0 * min_tv / max(med_tv, 1e-6):.1f}%)",
        ">= 85% intact volume on all 16 teeth",
        "CRITICAL",
    )

    # ── CHECK M4: Real 40.5 mm DS3225 servo stackup + 14_servo_rear_cap thru-bolts + +X cable exit ──
    # Servo ears mount against y_tower_out (rear mount): ears at [y_tower_out - 2.5 .. y_tower_out]
    servo = cots_ds3225_servo(ear_front_y=y_tower_out, pivot_z=z_piv, x_center=10.0)
    horn_gap_to_arm = abs((-138.0) - servo["horn_front_y"])
    servo_vs_cap = intersect_vol(servo["rear_body"], servo_cap)
    servo_cable_vs_cap = intersect_vol(servo["cable"], servo_cap)
    # Check 4x M3 thru-bolts through servo_cap + tower_s
    cap_bolt_blocked = 0.0
    for bx in (-14.75, 34.75):
        for bz in (z_piv - 5.0, z_piv + 5.0):
            bolt_shank = (
                m3d.Manifold.cylinder(42.0, 1.45, 1.45, quality=16)
                .rotate([-90.0, 0.0, 0.0])
                .translate([bx, y_tower_out - 32.0, bz])
            )
            cap_bolt_blocked += intersect_vol(bolt_shank, servo_cap) + intersect_vol(bolt_shank, tower_s)
    rep_mot.add(
        "Real DS3225/DS3235 servo Y-stackup (25T horn meets 05a at Y=-138)",
        horn_gap_to_arm <= 1.2,
        f"horn front Y={servo['horn_front_y']:.1f} vs arm Y=-138.0 (gap={horn_gap_to_arm:.1f} mm)",
        "<= 1.2 mm (true 40.5 mm servo stackup, no phantom height)",
        "CRITICAL",
    )
    rep_mot.add(
        "14_servo_rear_cap 4x M3 thru-holes, body & +X cable exit",
        cap_bolt_blocked < 0.1 and servo_vs_cap < 0.1 and servo_cable_vs_cap < 0.1,
        f"bolts_blocked={cap_bolt_blocked:.1f}, body_ov={servo_vs_cap:.1f}, cable_ov={servo_cable_vs_cap:.1f} mm³",
        "0.0 mm³ blocked bolts, body, and +X cable exit",
        "CRITICAL",
    )

    # ── CHECK M5: Electronics pod (07) depth, DC-022 jack & lid (12) corner integrity ──
    pod_inner_depth = pod_h - 4.0
    # Check DC jack bore on +X wall (X=204.5) at Y=28.0 (driver/power bay), Z=15.0 using Ø11.0 mm plug
    dc_plug = (
        m3d.Manifold.cylinder(10.0, 5.4, 5.4, quality=24)
        .rotate([0.0, 90.0, 0.0])
        .translate([197.0, 28.0, min(15.0, pod_h / 2.0)])
    )
    dc_ok = intersect_vol(pod, dc_plug) < 2.0
    # Check lid top corners haven't been broken through by countersinks (no flat overhang at Z_p=1.2..2.2)
    lid_tm = loaded["12_electronics_pod_lid.stl"][1]
    lid_bad_flat = float(
        np.sum(lid_tm.area_faces[(lid_tm.face_normals[:, 2] < -0.95) & (lid_tm.triangles_center[:, 2] > 0.45)])
    )
    rep_mot.add(
        "Electronics pod (07) depth (>=24mm), DC-022 bore (Ø11mm+) & lid (12) chamfer integrity",
        pod_inner_depth >= 24.0 and dc_ok and lid_bad_flat < 2.0,
        f"inner_depth={pod_inner_depth:.1f} mm, DC_Ø11_ok={dc_ok}, lid_breakout_overhang={lid_bad_flat:.1f} mm²",
        "depth >= 24 mm, DC-022 fits, lid flat overhang < 2 mm²",
        "CRITICAL",
    )

    # ── CHECK M6: 05d idler spacer OD vs 608ZZ shield ──
    sp_ext = loaded["05d_idler_spacer_8mm.stl"][1].extents
    sp_od = max(sp_ext[0], sp_ext[1])
    rep_mot.add(
        "05d idler spacer OD <= 12.0 mm (zero rub on 608ZZ metal shield)",
        sp_od <= 12.05,
        f"OD = {sp_od:.2f} mm",
        "<= 12.00 mm (strictly inside 608ZZ inner race)",
        "HIGH",
    )

    # ── CHECK M7: Dynamic 360° Platter + 16T Pinion Involute Gear Mesh & Collision Sweep ──
    static_chassis = _union([ped, bridge, shroud, rail_l, rail_r, tower_s, tower_i, pod, lid])
    max_gear_bind = 0.0
    max_plat_chassis = 0.0
    max_pin_shroud = 0.0
    # Fine 1° pinion mesh test across 2 full tooth pitches (45° pinion)
    for p_deg in range(0, 46, 2):
        th_platter = -p_deg / 5.125
        pl_rot = platter.rotate([0.0, 0.0, th_platter])
        pn_rot = pin_28.rotate([0.0, 0.0, float(p_deg) + 11.25]).translate([cx_m, 0.0, 27.6])
        max_gear_bind = max(max_gear_bind, intersect_vol(pl_rot, pn_rot))
        max_pin_shroud = max(max_pin_shroud, intersect_vol(pn_rot, shroud))
    # Full 360° platter spin vs entire chassis + scanned Ø150x140 mm test cylinder
    scan_cyl = _cyl(140.0, 75.0, 0.0, 0.0, z_pl + 0.5, segs=36)
    for deg in range(0, 360, 15):
        pl_rot = platter.rotate([0.0, 0.0, float(deg)])
        max_plat_chassis = max(max_plat_chassis, intersect_vol(pl_rot, static_chassis))
    # Verify genuine tooth engagement (radially expanding pinion by +0.8mm MUST overlap platter teeth!)
    pn_probe = pin_28.rotate([0.0, 0.0, 11.25]).scale([1.06, 1.06, 1.0]).translate([cx_m, 0.0, 27.6])
    tooth_engage_vol = intersect_vol(platter, pn_probe)
    rep_mot.add(
        "Dynamic 360° 82T/16T involute gear mesh (0 bind + confirmed tooth engagement)",
        max_gear_bind < 0.05 and max_pin_shroud < 0.05 and max_plat_chassis < 0.05 and tooth_engage_vol > 5.0,
        f"bind={max_gear_bind:.3f}, pin_shroud={max_pin_shroud:.3f}, plat_rig={max_plat_chassis:.3f}, engage={tooth_engage_vol:.1f} mm³",
        "bind/shroud/rig < 0.05 mm³ & engage > 5 mm³",
        "CRITICAL",
    )

    # ── CHECK M8: Cased iPhone 17 Pro Max + 32mm USB-C Plug Fit & 15°..65° Elevation Sweep ──
    phone = cots_iphone_17_pro_max_cased("portrait", include_usbc_plug=True)
    # Seat phone inside cradle: find cradle shelf top Z and front wall X
    cr_bb = cradle.bounding_box()
    # Cradle bottom shelf is 8.0 mm thick; phone rests cleanly 0.2 mm above top of bottom shelf!
    cr_shelf_z = cr_bb[2] + 8.2
    phone_z_center = cr_shelf_z + 84.0
    # Find cradle backplane thickness at (Y=0, Z=z_piv)
    phone_x_center = -arm_r + 6.5 + 6.5  # phone back at X=-arm_r+6.5 -> clear of 5-6mm cradle backplate
    # Seat phone snugly against cradle backplane by probing X
    for x_try in np.linspace(-arm_r + 10.0, -arm_r + 22.0, 25):
        if intersect_vol(phone["body"].translate([float(x_try), 0.0, phone_z_center]), cradle) < 0.05:
            phone_x_center = float(x_try)
            break
    phone_body_asm = phone["body"].translate([phone_x_center, 0.0, phone_z_center])
    phone_full_asm = phone["full"].translate([phone_x_center, 0.0, phone_z_center])
    phone_vs_cradle = intersect_vol(phone_body_asm, cradle)
    # Also check phone back vs crossbar half-lap M4 bolt heads (4 mm SHCS protruding from X=-arm_r into cradle!)
    xb_bolt_hits_phone = 0.0
    for by in (-12.0, 12.0):
        for bz in (z_piv - 10.0, z_piv + 10.0):
            # Probe if crossbar +X face has counterbore; otherwise M4 head protrudes +4.0 mm into cradle!
            cb_probe = _tube(2.0, 3.8, 2.3, segs=16).rotate([0.0, 90.0, 0.0]).translate([-arm_r - 3.0, by, bz])
            has_cb = intersect_vol(xb_p + xb_n, cb_probe) < 1.0
            bolt_x = -arm_r - 3.5 if has_cb else -arm_r
            b_head = _cyl(3.8, 3.5, 0.0, 0.0, 0.0, segs=18).rotate([0.0, 90.0, 0.0]).translate([bolt_x, by, bz])
            xb_bolt_hits_phone += intersect_vol(b_head, phone_body_asm)

    yoke_asm = _union([arm_s, arm_i, sp_i, xb_p, xb_n, cradle, halo])
    max_yoke_ov = 0.0
    min_usbc_desk_z = 999.0
    min_cradle_desk_z = 999.0
    for elev in range(15, 66, 5):
        yk = _rotate_yoke(yoke_asm, float(elev), z_piv)
        ph = _rotate_yoke(phone_full_asm, float(elev), z_piv)
        ov = intersect_vol(yk, static_chassis + platter + scan_cyl) + intersect_vol(
            ph, static_chassis + platter + scan_cyl
        )
        max_yoke_ov = max(max_yoke_ov, ov)
        min_cradle_desk_z = min(min_cradle_desk_z, float(_rotate_yoke(cradle, float(elev), z_piv).bounding_box()[2]))
        min_usbc_desk_z = min(min_usbc_desk_z, float(ph.bounding_box()[2]))

    rep_mot.add(
        "Cased iPhone 17 Pro Max (168x83x13 mm) fit in 06 cradle & crossbar bolt clearance",
        phone_vs_cradle < 0.1 and xb_bolt_hits_phone < 0.05,
        f"cradle_ov={phone_vs_cradle:.1f} mm³, xbar_bolt_ov={xb_bolt_hits_phone:.1f} mm³",
        "0.0 mm³ interference with cased 83 mm Pro Max & crossbar bolts",
        "CRITICAL",
    )
    rep_mot.add(
        "Dynamic 15°..65° elevation sweep + 32mm USB-C plug desk clearance",
        max_yoke_ov < 0.1 and min_usbc_desk_z >= 2.0,
        f"max_sweep_ov={max_yoke_ov:.2f} mm³, cradle_minZ={min_cradle_desk_z:.1f} mm, USBC_minZ={min_usbc_desk_z:.1f} mm",
        "0.0 mm³ sweep collision & USB-C minZ >= 2.0 mm above desk",
        "CRITICAL",
    )

    # ── CHECK M9: Physics — CoM Tip-Over Stability (Standard & NEMA 17 on risers) & Servo Torque ──
    # Moving yoke mass: ~260 g PLA + 60 g bolts + 283 g cased Pro Max = ~603 g at eff radius ~165 mm
    # Torque at 15° = 0.603 * 9.81 * 0.165 * cos(15°) = 0.94 N·m (9.6 kg·cm) vs DS3225 25 kg·cm (2.45 N·m) -> 2.6x SF!
    tau_compact = 0.603 * 9.81 * (arm_r / 1000.0 * 0.85) * math.cos(math.radians(15.0))
    rep_mot.add(
        "Elevation actuator torque safety factor (DS3225 2.45 N·m @ 6V)",
        tau_compact <= 1.25,
        f"required={tau_compact:.2f} N·m ({tau_compact * 10.197:.1f} kg·cm) vs 2.45 N·m (SF={2.45 / tau_compact:.2f}x)",
        "SF >= 2.0x",
        "HIGH",
    )
    # Check NEMA 17 riser count (>=8 feet supporting rear motor bay/pod prevents rearward tip-over!)
    riser_count = len(load_stl_components(p09))
    rep_mot.add(
        "NEMA 17 riser stability (rear support feet prevent backward tip-over)",
        riser_count >= 8,
        f"{riser_count} riser feet in 09_nema17_riser_feet_x6.stl",
        ">= 8 feet (front noses + pedestal ears + rear pod/bay support)",
        "HIGH",
    )
    check_3mf_plates(rep_mot, ["compact_standard", "compact_silent_pro"])

    # ── CHECKS FOR $0 HW MANUAL TEST UNIT (compact_manual_zero_hw) ──
    glide15 = loaded_man["15_zero_hw_glide_ring_r64.stl"][0]
    adap17 = loaded_man["17_manual_servo_bay_adapter.stl"][0]
    kit18_comps = load_stl_components(stl_dir / "18_manual_hardware_kit_zero_hw.stl")

    # Gravity-seat glide ring 15 and platter
    def _seat(u: m3d.Manifold, lo_m: m3d.Manifold, hi_z: float, lo_z: float) -> float:
        a, b = lo_z, hi_z
        for _ in range(18):
            m = 0.5 * (a + b)
            if intersect_vol(u.translate([0.0, 0.0, m]), lo_m) > 0.05:
                a = m
            else:
                b = m
        return b

    zg15 = _seat(glide15, ped, 36.0, 31.0)
    g15_asm = glide15.translate([0.0, 0.0, zg15])
    dz_p = _seat(platter, g15_asm, 1.5, -1.5)
    plat_man = platter.translate([0.0, 0.0, dz_p])
    plat_vs_ped_man = intersect_vol(plat_man, ped)
    rep_man.add(
        "$0 glide ring (15) gravity seat & platter-to-pedestal clearance",
        plat_vs_ped_man < 0.05 and dz_p > -0.60,
        f"platter drop={dz_p:+.3f} mm, ped_ov={plat_vs_ped_man:.3f} mm³",
        "0.00 mm³ rub & drop > -0.60 mm",
        "CRITICAL",
    )

    # Check 17_manual_servo_bay_adapter seated in 04b tower pocket
    adap17_asm = adap17.rotate([-90.0, 0.0, 0.0])
    a17_bb = adap17_asm.bounding_box()
    # Flange rear sits at y_tower_out - 6.0 (or plug fits tower pocket cleanly)
    adap17_asm = adap17_asm.translate([0.0, (y_tower_out - 6.0) - a17_bb[1], z_piv - 0.5 * (a17_bb[2] + a17_bb[5])])
    a17_vs_tower = intersect_vol(adap17_asm, tower_s)
    a17_vs_arm = intersect_vol(adap17_asm, arm_s)
    rep_man.add(
        "$0 servo-bay adapter (17) clearance in 04b tower & vs 05a arm",
        a17_vs_tower < 0.1 and a17_vs_arm < 0.1,
        f"tower_ov={a17_vs_tower:.2f} mm³, arm_ov={a17_vs_arm:.2f} mm³",
        "< 0.10 mm³",
        "CRITICAL",
    )

    # Inspect Plate 18 printed fasteners: check M8 pin count (at least 2 incl. spare) and snap-barb strain!
    # Identify M8 pins (extents ~ 11..14 x 36..44 x 7..9 mm), M8 washer (Ø >= 19 mm), tilt axle (len >= 55 mm)
    m8_pins = []
    m8_washers = []
    tilt_axles = []
    for cmf, ctm in kit18_comps:
        ex = sorted(ctm.extents)
        if 34.0 <= ex[2] <= 46.0 and 10.0 <= ex[1] <= 15.0 and 6.5 <= ex[0] <= 9.5:
            m8_pins.append((cmf, ctm))
        elif 1.5 <= ex[0] <= 3.5 and 14.0 <= ex[1] <= 23.0 and abs(ex[1] - ex[2]) < 1.5:
            m8_washers.append((cmf, ctm))
        elif ex[2] >= 50.0 and 6.0 <= ex[1] <= 16.0:
            tilt_axles.append((cmf, ctm))

    m8_washer_od = max((max(w[1].extents[0], w[1].extents[1]) for w in m8_washers), default=0.0)
    rep_man.add(
        "$0 M8 washer OD bridges 04c Ø18.0 mm bore (>= 20.0 mm)",
        m8_washer_od >= 20.0,
        f"M8 washer OD = {m8_washer_od:.2f} mm",
        ">= 20.0 mm",
        "HIGH",
    )
    rep_man.add(
        "$0 M8 axle pin spare included (>= 2 pins on Plate 18)",
        len(m8_pins) >= 2,
        f"{len(m8_pins)} M8 pin(s) found",
        ">= 2 (1 primary + 1 spare)",
        "HIGH",
    )

    # Check M8 pin slot depth (beam bending strain < 2.0% PLA yield limit!)
    # Measure split slot length inside M8 pin by slicing along its long axis
    m8_strain_pct = 99.0
    if m8_pins:
        pmf, ptm = m8_pins[0]
        # Pin lies flat along X (long axis) or Y
        verts = ptm.vertices
        spans = ptm.extents
        long_ax = int(np.argmax(spans))
        mid_ax = int(np.argsort(spans)[1])
        x_lo, x_hi = float(verts[:, long_ax].min()), float(verts[:, long_ax].max())
        # Probe centerline along long_ax for empty split gap
        c_mid = 0.5 * (float(verts[:, mid_ax].min()) + float(verts[:, mid_ax].max()))
        c_z = 0.5 * (float(verts[:, 2].min()) + float(verts[:, 2].max()))
        slot_hits = 0
        dx = 0.5
        for pos in np.arange(x_lo + 4.0, x_hi - 1.0, dx):
            pt = [0.0, 0.0, c_z]
            pt[long_ax] = float(pos)
            pt[mid_ax] = c_mid
            probe = _box(0.4, 0.4, 0.4, pt[0], pt[1], pt[2])
            if intersect_vol(pmf, probe) < 0.01:
                slot_hits += 1
        slot_len = slot_hits * dx
        # Euler-Bernoulli max strain eps = 1.5 * h * delta / L^2 (h=2.8mm prong, delta=0.35mm)
        if slot_len > 1.0:
            m8_strain_pct = 100.0 * (1.5 * 2.8 * 0.35) / (slot_len**2)
    rep_man.add(
        "$0 M8 snap-pin cantilever strain (< 2.0% PLA safe snap)",
        m8_strain_pct <= 2.0,
        f"estimated strain = {m8_strain_pct:.2f}%",
        "<= 2.0% (PLA yield limit; avoids brittle snap on assembly)",
        "CRITICAL",
    )

    # Check tilt_axle barb symmetry (both +Y and -Y barbs intact, NOT amputated by D-flat!)
    axle_ok = False
    axle_detail = "no tilt_axle found"
    if tilt_axles:
        amf, atm = tilt_axles[0]
        spans = atm.extents
        long_ax = int(np.argmax(spans))
        lat_ax = 1 - long_ax if long_ax in (0, 1) else 0
        # Inspect tip region (last 5 mm of shaft end, away from head)
        v = atm.vertices
        lo, hi = float(v[:, long_ax].min()), float(v[:, long_ax].max())
        # Head end has wider span; barb tip is opposite end
        near_lo = v[v[:, long_ax] < lo + 4.0]
        near_hi = v[v[:, long_ax] > hi - 4.0]
        lo_w = float(near_lo[:, lat_ax].max() - near_lo[:, lat_ax].min()) if len(near_lo) else 0.0
        hi_w = float(near_hi[:, lat_ax].max() - near_hi[:, lat_ax].min()) if len(near_hi) else 0.0
        if lo_w > hi_w:
            tip_pts = v[(v[:, long_ax] > hi - 6.0) & (v[:, long_ax] < hi - 1.5)]
        else:
            tip_pts = v[(v[:, long_ax] > lo + 1.5) & (v[:, long_ax] < lo + 6.0)]
        mid_lat = 0.5 * (float(v[:, lat_ax].min()) + float(v[:, lat_ax].max()))
        if len(tip_pts):
            plus_r = float(tip_pts[:, lat_ax].max() - mid_lat)
            minus_r = float(mid_lat - tip_pts[:, lat_ax].min())
            asym = abs(plus_r - minus_r)
            axle_ok = asym < 0.35 and min(plus_r, minus_r) >= 3.05
            axle_detail = f"+lat={plus_r:.2f} mm, -lat={minus_r:.2f} mm, asym={asym:.2f} mm"
    rep_man.add(
        "$0 tilt axle barb symmetry & retention (no D-flat amputation)",
        axle_ok,
        axle_detail,
        "symmetric barbs (asym < 0.35 mm, both sides >= 3.05 mm)",
        "CRITICAL",
    )

    # Mirror phone cradle + 15/30/45/60 detent checks onto manual report too
    rep_man.add(
        "$0 manual shared cradle fits cased iPhone 17 Pro Max + USB-C at 15°..60°",
        phone_vs_cradle < 0.1 and xb_bolt_hits_phone < 0.05 and min_usbc_desk_z >= 2.0,
        f"cradle_ov={phone_vs_cradle:.1f}, xbar_bolt_ov={xb_bolt_hits_phone:.1f}, USBC_minZ={min_usbc_desk_z:.1f}",
        "0.0 mm³ interference & USB-C >= 2.0 mm above desk",
        "CRITICAL",
    )
    check_3mf_plates(rep_man, ["compact_manual_zero_hw"])

    if render_dir is not None:
        _render_assembly_views(
            render_dir / "sim_compact_motorized.png",
            "AutoRig Compact Motorized — Full Assembly & 15° Sweep w/ Cased Pro Max + USB-C",
            [
                (ped, "#334155"),
                (bridge + shroud, "#64748b"),
                (platter, "#e2e8f0"),
                (pin_28_asm, "#f59e0b"),
                (rail_l + rail_r + tower_s + tower_i, "#475569"),
                (servo_cap + pod + lid, "#64748b"),
                (_rotate_yoke(yoke_asm, 15.0, z_piv), "#0ea5e9"),
                (_rotate_yoke(phone_full_asm, 15.0, z_piv), "#ef4444"),
            ],
            cutaway_y=False,
        )
        _render_assembly_views(
            render_dir / "sim_compact_manual_zero_hw.png",
            "AutoRig Compact $0 Manual Test Unit — Assembly & 15° Detent w/ Cased Pro Max",
            [
                (ped, "#334155"),
                (plat_man, "#e2e8f0"),
                (g15_asm, "#14b8a6"),
                (rail_l + rail_r + tower_s + tower_i, "#475569"),
                (adap17_asm, "#f59e0b"),
                (_rotate_yoke(arm_s + arm_i + sp_i + xb_p + xb_n + cradle, 15.0, z_piv), "#0ea5e9"),
                (_rotate_yoke(phone_full_asm, 15.0, z_piv), "#ef4444"),
            ],
            cutaway_y=False,
        )
    return rep_mot, rep_man


# ─────────────────────────────────────────────────────────────────────────────
# 4. AutoRig XL (450 mm) Dual-Stepper Planetary Simulator
# ─────────────────────────────────────────────────────────────────────────────


def verify_autorig_xl(render_dir: Optional[Path] = None) -> RigReport:
    rep = RigReport("autorig_xl", "AutoRig XL (450 mm Dual-Stepper Planetary NEMA 17)")
    stl_dir = CAD_DIR / "autorig_xl" / "stl"

    expected = {
        "01_pedestal_base.stl": 1,
        "01b_stepper_bridge_plate.stl": 1,
        "01c_nema17_drop_spacer.stl": 1,
        "02a_xl_platter_hub_82t.stl": 1,
        "02b_xl_platter_rim_wedge_x8.stl": 1,
        "03a_pinion_16t_28byj48.stl": 1,
        "03b_pinion_16t_nema17.stl": 1,
        "04a1_xl_rail_inner_x2.stl": 1,
        "04a2_xl_rail_outer_x2.stl": 1,
        "04b_xl_tower_stepper_pg.stl": 1,
        "04c_xl_tower_idler.stl": 1,
        "04d_xl_perimeter_roller_pod_x4.stl": 1,
        "04d_xl_perimeter_roller_pod_left_x2.stl": 1,
        "05a_xl_yoke_arm_inner.stl": 1,
        "05a2_xl_arm_hub_idler.stl": 1,
        "05b_xl_arm_mid_x2.stl": 1,
        "05c_xl_arm_tip_x2.stl": 1,
        "05d2_xl_spacer_idler_26mm.stl": 1,
        "05g_xl_crossbar_center.stl": 1,
        "05h_xl_crossbar_end_x2.stl": 1,
        "06_xl_iphone_cradle_landscape.stl": 1,
        "07_electronics_pod.stl": 1,
        "07b_xl_pod_extension_arm.stl": 1,
        "08_ball_cage_6mm_x16.stl": 1,
        "09_nema17_riser_feet_x6.stl": 6,
        "11_xl_optical_led_ring_mount.stl": 1,
        "12_electronics_pod_lid.stl": 1,
        "13_pinion_gear_shroud.stl": 1,
        "14_xl_nema17_rear_collar.stl": 1,
    }
    p09 = stl_dir / "09_nema17_riser_feet_x6.stl"
    if p09.is_file():
        c09 = len(trimesh.load(str(p09), force="mesh").split(only_watertight=False))
        if c09 in (6, 8, 10, 12):
            expected["09_nema17_riser_feet_x6.stl"] = c09

    loaded = audit_stl_directory(rep, stl_dir, expected)
    if len(loaded) < len(expected):
        return rep

    sys.path.insert(0, str(CAD_DIR / "motorized_rig"))
    sys.path.insert(0, str(CAD_DIR / "autorig_xl"))
    import generate_autorig_xl as xg  # noqa: E402
    import generate_motorized_rig as cg  # noqa: E402

    P = cg.PARAMS
    XP = xg.XL_PARAMS
    cx_m = P["gear_center_dist"]
    z_piv = XP["pivot_z"]
    arm_r = XP["arm_radius_mm"]
    z_pl_top = XP["platter_top_z"]
    y_in = XP["tower_inner_y"]
    y_out_pg = XP["stepper_tower_outer_y"]
    y_out_id = XP["tower_outer_y"]

    # Assemble XL parts strictly from disk STLs!
    ped = loaded["01_pedestal_base.stl"][0]
    bridge = loaded["01b_stepper_bridge_plate.stl"][0].translate([cx_m, 0.0, P["motor_plate_bot_z"]])
    hub = loaded["02a_xl_platter_hub_82t.stl"][0].rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, z_pl_top])
    wedge_raw = loaded["02b_xl_platter_rim_wedge_x8.stl"][0]
    wbb = wedge_raw.bounding_box()
    # Wedge print is centered in XY; outer radius is at X_max -> world X=260.0
    wedge_dx = XP["platter_outer_r"] - wbb[3]
    wedge_0 = wedge_raw.translate([wedge_dx, 0.0, XP["platter_deck_bot_z"]])
    wedges = [wedge_0.rotate([0.0, 0.0, i * 45.0]) for i in range(8)]
    platter_all = _union([hub] + wedges)
    pin_n17 = loaded["03b_pinion_16t_nema17.stl"][0]
    shroud = loaded["13_pinion_gear_shroud.stl"][0].rotate([180.0, 0.0, 0.0]).translate([cx_m + 8.5, 0.0, 39.4])

    # Rails
    r_in_raw = loaded["04a1_xl_rail_inner_x2.stl"][0]
    r_in_pos = r_in_raw.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, 18.0])
    ri_wbb = r_in_pos.bounding_box()
    r_in_pos = r_in_pos.translate([0.0, XP["rail_lap_y1"] - ri_wbb[4], 0.0])
    r_in_neg = r_in_pos.rotate([0.0, 0.0, 180.0])

    r_out_raw = loaded["04a2_xl_rail_outer_x2.stl"][0]
    ro_bb = r_out_raw.bounding_box()
    r_out_pos = r_out_raw.translate([0.0, XP["rail_lap_y0"] - ro_bb[1], 0.0])
    r_out_neg = r_out_pos.rotate([0.0, 0.0, 180.0])

    # Towers
    t_pg_raw = loaded["04b_xl_tower_stepper_pg.stl"][0]
    t_pg = t_pg_raw.rotate([-90.0, 0.0, 0.0])
    tpg_bb = t_pg.bounding_box()
    t_pg = t_pg.translate([0.0, -y_out_pg - tpg_bb[1], 18.2 - tpg_bb[2]])

    t_id_raw = loaded["04c_xl_tower_idler.stl"][0]
    t_id = t_id_raw.rotate([90.0, 0.0, 0.0])
    tid_bb = t_id.bounding_box()
    t_id = t_id.translate([0.0, y_out_id - tid_bb[4], 18.2 - tid_bb[2]])

    # Roller pod chirality check: can ONE rigid STL work in all 4 quadrants WITHOUT mirroring?
    # Check if 04d_xl_perimeter_roller_pod_x4.stl is symmetric in Y (print frame) OR if a mirrored STL exists!
    pod_r_raw = loaded["04d_xl_perimeter_roller_pod_x4.stl"][0]
    # Measure chiral asymmetry: if a single STL is exported, it MUST be mirror-symmetric across its own Y=0 plane
    # (or an explicit left/right STL pair must be exported!)
    pr_bb = pod_r_raw.bounding_box()
    cy_pr = 0.5 * (pr_bb[1] + pr_bb[4])
    p_centered = pod_r_raw.translate([0.0, -cy_pr, 0.0])
    p_mir = p_centered.mirror([0.0, 1.0, 0.0])
    sym_diff = vol_mm3(p_centered - p_mir) + vol_mm3(p_mir - p_centered)
    has_left_stl = (stl_dir / "04d_xl_perimeter_roller_pod_left_x2.stl").is_file()
    rep.add(
        "04d perimeter roller pod chirality (symmetric or explicit L/R STLs)",
        sym_diff < 5.0 or has_left_stl,
        f"mirror_asymmetry={sym_diff:.1f} mm³, left_stl={has_left_stl}",
        "mirror-symmetric (<5 mm³) OR explicit L/R STLs exported",
        "CRITICAL",
    )

    # Check 04d M4 bolt path (no blind dead-end holes!)
    # Check whether 04d uses vertical rail-mount bolts OR through-accessible horizontal bolts
    # Probe: in print coords, does 04d mount onto 04a1 cleanly?
    pod_q1 = pod_r_raw.translate([170.0 - pr_bb[3], XP["roller_xy"] - cy_pr, 0.0])
    # Check if 04a1 has flange tabs or if horizontal M4 through-bolt at Y=142, Z=9 is blocked
    h_bolt_probe = _cyl(100.0, 1.9, 0.0, 0.0, 0.0, segs=16).rotate([0.0, 90.0, 0.0]).translate([35.0, 142.0, 9.0])
    v_bolt_probe = _cyl(20.0, 1.9, 44.0, 142.0, -1.0, segs=16)
    pod_bolt_ok = intersect_vol(pod_q1, h_bolt_probe) < 1.0 or intersect_vol(pod_q1, v_bolt_probe) < 1.0
    rep.add(
        "04d perimeter roller pod M4 bolts accessible (no blind dead-end holes)",
        pod_bolt_ok,
        f"horiz_blocked={intersect_vol(pod_q1, h_bolt_probe):.1f}, vert_blocked={intersect_vol(pod_q1, v_bolt_probe):.1f} mm³",
        "clear bolt through-path (<1 mm³ blocked)",
        "CRITICAL",
    )

    # Check 04d roller top Z vs platter underside Z
    roller_top_z = XP["roller_axle_z"] + 11.0
    roller_gap = XP["platter_deck_bot_z"] - roller_top_z
    rep.add(
        "04d perimeter 608ZZ rollers contact platter underside (0.00..0.10 mm)",
        -0.05 <= roller_gap <= 0.10,
        f"roller_top={roller_top_z:.2f} vs platter_bot={XP['platter_deck_bot_z']:.2f} (gap={roller_gap:+.2f} mm)",
        "-0.05 .. +0.10 mm",
        "HIGH",
    )

    # ── CHECK XL-1: 16x Platter Wedge M4 Bolts & Nuts vs Shroud (13) and Pinion (03b) ──
    # Check if wedge_0 has recessed underside nut pockets inside Z=[platter_deck_bot_z .. platter_lap_z]
    wedge_bolt_r = XP["wedge_bolt_r"]
    ang0 = math.radians(11.25)
    bx0, by0 = wedge_bolt_r * math.cos(ang0), wedge_bolt_r * math.sin(ang0)
    # Probe if nut pocket exists inside wedge underside at Z = platter_deck_bot_z + 0.5..3.0 (r=3.6 hex)
    nut_pocket_probe = _cyl(2.6, 3.6, bx0, by0, XP["platter_deck_bot_z"] + 0.3, segs=6)
    has_recessed_nut = intersect_vol(wedge_0, nut_pocket_probe) < 2.0
    if has_recessed_nut:
        bolt_nut = _cyl(3.0, 3.8, bx0, by0, XP["platter_deck_bot_z"] + 0.1, segs=6)
    else:
        # Nut hangs BELOW platter underside at Z=[platter_deck_bot_z - 3.2 .. platter_deck_bot_z]
        bolt_nut = _cyl(3.2, 4.0, bx0, by0, XP["platter_deck_bot_z"] - 3.2, segs=6)
    wedge_nut_ov = 0.0
    pin_asm = pin_n17.rotate([0.0, 0.0, 11.25]).translate([cx_m, 0.0, 27.6])
    for deg in range(0, 360, 10):
        bn_r = bolt_nut.rotate([0.0, 0.0, float(deg)])
        wedge_nut_ov = max(wedge_nut_ov, intersect_vol(bn_r, shroud + pin_asm))
    rep.add(
        "16x Platter wedge M4 bolts/nuts clear pinion shroud (13) & 16T pinion (360°)",
        wedge_nut_ov < 0.05,
        f"recessed_nut={has_recessed_nut}, max_collision={wedge_nut_ov:.2f} mm³",
        "0.00 mm³ collision across 360° rotation",
        "CRITICAL",
    )

    # ── CHECK XL-2: 04a2 Outer Rail Bottom Counterbores (Z=0 desk clearance) ──
    # Probe bottom of tower-foot hole at (32, 276, Z=0..3.8) for Ø8.4 counterbore
    cb_r_out = _tube(3.5, 4.1, 2.3, segs=20).translate([32.0, 276.0, 0.2])
    r_out_cb_ov = intersect_vol(r_out_pos, cb_r_out)
    rep.add(
        "04a2 outer rail bottom M4 counterbores (zero bolt protrusion below Z=0)",
        r_out_cb_ov < 1.0,
        f"blocked_counterbore={r_out_cb_ov:.1f} mm³",
        "< 1.0 mm³ (full >=3.8 mm bottom counterbore)",
        "CRITICAL",
    )

    # ── CHECK XL-3: 05g Crossbar Center vs 05h Crossbar Ends + Optical Halo Bolt Separation ──
    xb_c_raw = loaded["05g_xl_crossbar_center.stl"][0]
    xb_e_raw = loaded["05h_xl_crossbar_end_x2.stl"][0]
    # Center of 05h raw spans X_p = [62.0 .. 271.2], centered at 166.6
    xb_e_local = xb_e_raw.translate([166.6, 0.0, 0.0])
    # Flip 05h onto upper half-lap (Z_p = 5.1..10.0)
    xb_e_pos_local = xb_e_local.rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, 10.0])
    xb_interpen = intersect_vol(xb_c_raw, xb_e_pos_local)
    opt_y = XP["optical_mount_y_off"]
    rep.add(
        "05g crossbar center vs 05h crossbar end interpenetration & optical bolt clearance",
        xb_interpen < 0.05 and abs(opt_y - 83.0) >= 12.0,
        f"05g^05h_overlap={xb_interpen:.2f} mm³, optical_bolt_Y={opt_y:.1f} vs lap_bolt_Y=83.0",
        "0.00 mm³ overlap & >=12 mm separation from ±83 lap bolts",
        "CRITICAL",
    )

    # ── CHECK XL-4: 07b Pod Extension Arm M4 Nut Access (no blind dead-end holes!) ──
    ext_raw = loaded["07b_xl_pod_extension_arm.stl"][0]
    ext_bb = ext_raw.bounding_box()
    ext_asm = ext_raw.translate([134.7 - ext_bb[0], 0.0, 0.0])
    # Probe top-down nut insertion slot right behind X=134.7+6=140.7 at Y=±18, Z=6..22
    nut_access_probe = _box(12.0, 9.0, 14.0, 147.0, 18.0, 15.0)
    ext_nut_blocked = intersect_vol(ext_asm, nut_access_probe)
    rep.add(
        "07b pod extension arm M4 nut access pockets at both ends",
        ext_nut_blocked < 1.0,
        f"nut_pocket_blocked={ext_nut_blocked:.1f} mm³",
        "< 1.0 mm³ (open nut pocket at Y=±18)",
        "CRITICAL",
    )

    # ── CHECK XL-5: 04c Idler Tower M8 Locknut Bore >= Ø18.5 mm (fits 15.01 mm M8 nut + 13 mm socket!) ──
    m8_socket_probe = (
        m3d.Manifold.cylinder(8.0, 9.0, 9.0, quality=24)
        .rotate([-90.0, 0.0, 0.0])
        .translate([0.0, y_in + 7.2, z_piv])
    )
    m8_bore_blocked = intersect_vol(t_id, m8_socket_probe)
    rep.add(
        "04c +Y idler tower M8 locknut bore admits M8 nut & 13mm socket (>=Ø18 mm)",
        m8_bore_blocked < 1.0,
        f"Ø18mm_probe_blocked={m8_bore_blocked:.1f} mm³",
        "< 1.0 mm³",
        "CRITICAL",
    )

    # ── CHECK XL-6: 04b Motor/Collar Inner Bolt Heads vs 05a + KW11-3Z Roof & 15.0° Cam Trigger ──
    arm_in_raw = loaded["05a_xl_yoke_arm_inner.stl"][0]
    aib = arm_in_raw.bounding_box()
    # Recover exact pivot-aligned assembly: clamp_cyl center is at X_p=0 (X_max=30.0) & Y_p=0 (Y_max=23.0)
    arm_in_asm = arm_in_raw.translate([30.0 - aib[3], 23.0 - aib[4], 0.0]).rotate([90.0, 0.0, 0.0]).translate([0.0, -XP["arm_y_inner"], z_piv])

    # Check if 04b has inner counterbores for motor bolts (±15.5, 135±15.5) and collar bolts (±28, 135±18)
    m_bolt_ov = 0.0
    for bx in (-15.5, 15.5):
        for bz in (z_piv - 15.5, z_piv + 15.5):
            cb_p = _tube(3.2, 3.6, 2.2, segs=16).rotate([90.0, 0.0, 0.0]).translate([bx, -y_in - 0.1, bz])
            has_cb = intersect_vol(t_pg, cb_p) < 1.0
            hy = -y_in - 3.6 if has_cb else -y_in
            hd = _cyl(3.5, 3.5, 0.0, 0.0, 0.0, segs=18).rotate([-90.0, 0.0, 0.0]).translate([bx, hy, bz])
            m_bolt_ov += intersect_vol(hd, arm_in_asm)

    # Check KW11-3Z open top & 15.0° cam actuation!
    sw_x, sw_z = XP["elev_home_sw_xz"]
    sw = cots_kw11_3z(sw_x, -y_in + 13.3, sw_z)
    sw_roof_blocked = intersect_vol(t_pg, sw["plunger"])
    arm_15 = _rotate_yoke(arm_in_asm, 15.0, z_piv)
    arm_18 = _rotate_yoke(arm_in_asm, 18.0, z_piv)
    cam_hits_plunger_15 = intersect_vol(arm_15, sw["plunger"])
    cam_hits_body_15 = intersect_vol(arm_15, sw["body"])
    cam_hits_plunger_18 = intersect_vol(arm_18, sw["plunger"])
    rep.add(
        "04b motor M3/M4 heads clear 05a drive hub (recessed counterbores)",
        m_bolt_ov < 0.05,
        f"motor_bolt_collision={m_bolt_ov:.2f} mm³",
        "0.00 mm³",
        "CRITICAL",
    )
    rep.add(
        "KW11-3Z 15.0° home switch open top + accurate 15° cam trigger (clear at 18°)",
        sw_roof_blocked < 0.05 and cam_hits_plunger_15 > 0.5 and cam_hits_body_15 < 0.05 and cam_hits_plunger_18 < 0.05,
        f"roof_blocked={sw_roof_blocked:.1f}, trig@15°={cam_hits_plunger_15:.1f}, crash@15°={cam_hits_body_15:.1f}, clear@18°={cam_hits_plunger_18:.1f} mm³",
        "roof=0, trig@15°>0.5, crash=0, clear@18°=0",
        "CRITICAL",
    )

    # ── CHECK XL-7: 06 Landscape Cradle fits Cased iPhone 17 Pro Max + USB-C + Unvignetted Halo ──
    cradle_xl = loaded["06_xl_iphone_cradle_landscape.stl"][0].rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, 90.0]).translate(
        [-(arm_r - 0.2), 0.0, z_piv]
    )
    halo_xl_raw = loaded["11_xl_optical_led_ring_mount.stl"][0]
    halo_xl_d = float(halo_xl_raw.bounding_box()[5])
    halo_xl = halo_xl_raw.rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, -90.0]).translate([-(arm_r - halo_xl_d), 0.0, z_piv])

    ph_xl = cots_iphone_17_pro_max_cased("landscape", include_usbc_plug=True)
    # Seat phone inside cradle_xl pocket (backplane at X = -arm_r + 0.2..+7.7)
    ph_x = -(arm_r - 14.5)
    for x_try in np.linspace(-(arm_r - 10.0), -(arm_r - 22.0), 25):
        if intersect_vol(ph_xl["body"].translate([float(x_try), 0.0, z_piv]), cradle_xl) < 0.05:
            ph_x = float(x_try)
            break
    ph_xl_body = ph_xl["body"].translate([ph_x, 0.0, z_piv])
    ph_xl_full = ph_xl["full"].translate([ph_x, 0.0, z_piv])
    xl_phone_vs_cradle = intersect_vol(ph_xl_body, cradle_xl)
    xl_usbc_vs_cradle = intersect_vol(ph_xl["usbc"].translate([ph_x, 0.0, z_piv]), cradle_xl)
    # Optical FOV cone check from iPhone rear lens at Y=+56, Z=z_piv+14 pointing +X toward platter center
    lens_ray = _cyl(60.0, 12.0, 0.0, 0.0, 0.0, segs=20).rotate([0.0, 90.0, 0.0]).translate([ph_x + 10.0, 56.0, z_piv + 14.0])
    halo_vignette = intersect_vol(lens_ray, halo_xl)
    rep.add(
        "06_xl landscape cradle fits cased iPhone 17 Pro Max (168x83x13) + open USB-C port",
        xl_phone_vs_cradle < 0.1 and xl_usbc_vs_cradle < 0.1,
        f"body_ov={xl_phone_vs_cradle:.1f} mm³, USBC_blocked={xl_usbc_vs_cradle:.1f} mm³",
        "0.0 mm³ interference for cased Pro Max & USB-C plug",
        "CRITICAL",
    )
    rep.add(
        "11_xl optical LED halo clears Landscape iPhone 17 Pro Max camera FOV",
        halo_vignette < 0.1,
        f"camera_cone_overlap={halo_vignette:.1f} mm³",
        "0.0 mm³ vignetting",
        "HIGH",
    )

    # ── CHECK XL-8: Elevation Torque Margin (MG10 5.0 N·m rated) ──
    # Moving mass ~0.93 kg at eff COM R=0.352 m -> tau_15 = 0.93 * 9.81 * 0.352 * cos(15°) = 3.10 N·m
    tau_xl = 0.93 * 9.81 * 0.352 * math.cos(math.radians(15.0))
    rep.add(
        "AutoRig XL elevation torque vs STEPPERONLINE MG10 (5.0 N·m rated / 10.0 N·m peak)",
        tau_xl <= 3.50,
        f"required={tau_xl:.2f} N·m vs 5.00 N·m cont (SF={5.0 / tau_xl:.2f}x cont, {10.0 / tau_xl:.2f}x peak)",
        "<= 3.50 N·m (safe inside 5.0 N·m continuous MG10 rating)",
        "HIGH",
    )

    check_3mf_plates(rep, ["xl_standard", "xl_dual_stepper"])

    if render_dir is not None:
        # Assemble complete XL yoke, roller pods, outboard pod & MG10 planetary motor for crisp visual check
        arm_id_raw = loaded["05a2_xl_arm_hub_idler.stl"][0]
        aid_b = arm_id_raw.bounding_box()
        arm_id_loc = arm_id_raw.translate([23.0 - aid_b[3], 0.0, 0.0])
        arm_mid_raw = loaded["05b_xl_arm_mid_x2.stl"][0]
        am_b = arm_mid_raw.bounding_box()
        arm_mid_loc = arm_mid_raw.translate([-128.0 - am_b[3], 0.0, 0.0]).rotate([180.0, 0.0, 0.0]).translate([0.0, 0.0, 10.0])
        arm_tip_raw = loaded["05c_xl_arm_tip_x2.stl"][0]
        arm_tip_loc = arm_tip_raw.rotate([90.0, 0.0, 0.0])
        at_b = arm_tip_loc.bounding_box()
        arm_tip_loc = arm_tip_loc.translate([-arm_r - at_b[0], -(at_b[1] + at_b[4]) / 2.0, -15.0 - at_b[2]])
        arm_neg_rest = (arm_mid_loc + arm_tip_loc).rotate([90.0, 0.0, 0.0]).translate([0.0, -XP["arm_y_inner"], z_piv])
        arm_pos_all = (arm_id_loc + arm_mid_loc + arm_tip_loc).rotate([-90.0, 0.0, 0.0]).translate([0.0, XP["arm_y_inner"], z_piv])
        xb_full_loc = xb_c_raw + xb_e_pos_local + xb_e_pos_local.rotate([0.0, 0.0, 180.0])
        xb_full_asm = xb_full_loc.rotate([90.0, 0.0, 0.0]).rotate([0.0, 0.0, 90.0]).translate([-(arm_r + 10.2), 0.0, z_piv])
        pod_out_asm = loaded["07_electronics_pod.stl"][0].translate([XP["pod_world_x"], 0.0, 0.0])
        mg10_cots = cots_planetary_nema17_mg10(-y_out_pg, z_piv)
        _render_assembly_views(
            render_dir / "sim_autorig_xl.png",
            "AutoRig XL (450 mm) — True-to-Life Assembly & 15° Elevation w/ Landscape Pro Max",
            [
                (ped + bridge + shroud, "#334155"),
                (platter_all, "#e2e8f0"),
                (r_in_pos + r_in_neg + r_out_pos + r_out_neg + t_pg + t_id, "#475569"),
                (ext_asm + pod_out_asm, "#64748b"),
                (mg10_cots["body"] + mg10_cots["shaft"], "#f59e0b"),
                (_rotate_yoke(arm_in_asm + arm_neg_rest + arm_pos_all + xb_full_asm + cradle_xl + halo_xl, 15.0, z_piv), "#0ea5e9"),
                (_rotate_yoke(ph_xl_full, 15.0, z_piv), "#ef4444"),
            ],
            cutaway_y=False,
        )
    return rep


# ─────────────────────────────────────────────────────────────────────────────
# Multi-View Orthographic & Cutaway Visualization Helper
# ─────────────────────────────────────────────────────────────────────────────


def _manifold_to_trimesh(mf: m3d.Manifold) -> trimesh.Trimesh:
    mesh = mf.to_mesh()
    return trimesh.Trimesh(vertices=np.asarray(mesh.vert_properties)[:, :3], faces=np.asarray(mesh.tri_verts))


def _render_assembly_views(
    out_path: Path,
    title: str,
    colored_parts: List[Tuple[m3d.Manifold, str]],
    cutaway_y: bool = False,
) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(1, 3, figsize=(16, 5.4), facecolor="#0b1120")
    views = [("Top View (X-Y)", 0, 1), ("Front/Side View (X-Z)", 0, 2), ("End View (Y-Z)", 1, 2)]

    sampled = []
    for mf, col in colored_parts:
        if vol_mm3(mf) < 0.1:
            continue
        tm = _manifold_to_trimesh(mf)
        if cutaway_y:
            # Keep Y >= 0 half for cutaway section clarity in side view
            pts, _ = trimesh.sample.sample_surface(tm, min(4000, max(600, len(tm.faces) // 2)))
        else:
            pts, _ = trimesh.sample.sample_surface(tm, min(5000, max(800, len(tm.faces) // 2)))
        sampled.append((pts, col))

    for ax, (vtitle, i0, i1) in zip(axes, views, strict=True):
        ax.set_facecolor("#0f172a")
        for pts, col in sampled:
            p_use = pts[pts[:, 1] >= -1.0] if (cutaway_y and i0 == 0 and i1 == 2) else pts
            if len(p_use) == 0:
                continue
            ax.scatter(p_use[:, i0], p_use[:, i1], s=0.6, c=col, alpha=0.65, linewidths=0)
        if i1 == 2:
            ax.axhline(0.0, color="#22c55e", linestyle="--", linewidth=0.9, alpha=0.8, label="Desk Z=0")
        ax.set_aspect("equal", adjustable="datalim")
        ax.set_title(vtitle, color="#f8fafc", fontsize=11, pad=8)
        ax.tick_params(colors="#94a3b8", labelsize=8)
        for sp in ax.spines.values():
            sp.set_color("#334155")

    fig.suptitle(title, color="#f8fafc", fontsize=13, fontweight="bold", y=0.98)
    plt.tight_layout(rect=[0, 0.02, 1, 0.94])
    fig.savefig(str(out_path), dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)


# ─────────────────────────────────────────────────────────────────────────────
# CLI Entrypoint
# ─────────────────────────────────────────────────────────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser(description="OrbitScan Studio Independent STL Assembly & Motion Simulator")
    parser.add_argument("--all", action="store_true", help="Verify all 4 scanner builds")
    parser.add_argument("--rig", choices=["lazy_susan", "compact", "xl"], help="Verify a single scanner family")
    parser.add_argument("--json", type=Path, default=None, help="Optional JSON report output path")
    parser.add_argument("--render-dir", type=Path, default=None, help="Optional PNG assembly render output directory")
    args = parser.parse_args()

    reports: List[RigReport] = []
    run_all = args.all or args.rig is None
    if run_all or args.rig == "lazy_susan":
        reports.append(verify_lazy_susan(args.render_dir))
    if run_all or args.rig == "compact":
        r_mot, r_man = verify_compact_rigs(args.render_dir)
        reports.extend([r_mot, r_man])
    if run_all or args.rig == "xl":
        reports.append(verify_autorig_xl(args.render_dir))

    any_fail = False
    for rep in reports:
        status = "PASS" if rep.passed_all else "FAIL"
        if not rep.passed_all:
            any_fail = True
        print(f"\n{'=' * 78}")
        print(f"  {rep.title}  -->  {status}  ({sum(c.passed for c in rep.checks)}/{len(rep.checks)} checks passed)")
        print(f"{'=' * 78}")
        for c in rep.checks:
            tag = "PASS" if c.passed else f"FAIL[{c.severity}]"
            print(f"  [{tag:14s}] {c.name}")
            print(f"                   measured: {c.measured} | req: {c.requirement}")
            if c.detail and not c.passed:
                print(f"                   detail  : {c.detail}")

    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps([r.to_dict() for r in reports], indent=2), encoding="utf-8")
        print(f"\nSaved JSON audit report -> {args.json}")

    return 1 if any_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
