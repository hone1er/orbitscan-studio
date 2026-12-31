# SPDX-License-Identifier: AGPL-3.0-or-later
"""Strictly allowlisted in-app Build, Wiring, Print-Kit, and Setup Guides API.

Security invariants:
- Every readable document, HTML viewer, and media asset is mapped via an explicit static
  Python allowlist (`GUIDES_BY_ID`, `INTERACTIVE_VIEWERS`, `MEDIA_ALLOWLIST`).
- User-supplied path segments are never dynamically joined to the filesystem; unknown keys
  or keys containing traversal/separator/control characters return HTTP 404.
- Every resolved target is verified not to traverse symlinks and to remain strictly inside
  `REPO_ROOT`.
- Standalone SVG assets are served with a strict sandbox CSP; interactive HTML viewers are
  served with `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and a
  self-contained no-egress CSP.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

REPO_ROOT = Path(__file__).resolve().parent.parent

router = APIRouter(tags=["guides"])

MOTORIZED_WIP_NOTICE = (
    "CAD & simulation verified — not yet physically bench-tested. "
    "Complete multimeter power checks and pre-home direction probes before mounting a phone."
)
XL_BENCH_TESTED_NOTICE = (
    "AutoRig XL (minus optional 4-LED ring) has been physically built & bench-tested "
    "(early prototype); the optional 4-LED ring is not yet physically bench-tested. "
    "Complete multimeter power checks and pre-home direction probes before mounting a phone."
)

_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MD_LINK_RE = re.compile(r"(!?\[[^\]]*\])\(([^)\s]+)(\s+\"[^\"]*\")?\)")

_SVG_CSP = "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; sandbox"
_VIEWER_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'none'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'self'"
)


@dataclass(frozen=True)
class GuideCategory:
    id: str
    label: str


@dataclass(frozen=True)
class GuideEntry:
    id: str
    title: str
    category: str
    kind: str  # "markdown" | "diagram" | "interactive"
    rel_path: str
    summary: str
    kit_id: Optional[str] = None
    rig_profile: str = "all"
    hardware_wip_notice: Optional[str] = None
    keywords: str = ""
    svg_key: Optional[str] = None
    png_key: Optional[str] = None
    interactive_slug: Optional[str] = None


GUIDE_CATEGORIES: Tuple[GuideCategory, ...] = (
    GuideCategory("wiring", "Wiring & Electronics"),
    GuideCategory("viewers", "Interactive Viewers"),
    GuideCategory("bom", "Build & BOM"),
    GuideCategory("print_kits", "Print Kits"),
    GuideCategory("setup", "Setup"),
)

# Explicit static allowlist of standalone interactive HTML viewers (slug -> repo-relative path).
INTERACTIVE_VIEWERS: Dict[str, str] = {
    "wiring-viewer": "docs/wiring/wiring_viewer.html",
    "autorig-compact-animation": "cad/motorized_rig/autorig_animation.html",
    "autorig-xl-animation": "cad/autorig_xl/autorig_xl_animation.html",
}

_VIEWER_FILENAME_TO_SLUG: Dict[str, str] = {
    "wiring_viewer.html": "wiring-viewer",
    "autorig_animation.html": "autorig-compact-animation",
    "autorig_xl_animation.html": "autorig-xl-animation",
}

# Explicit static allowlist of all serveable SVG/PNG media assets (media_key -> repo-relative path).
MEDIA_ALLOWLIST: Dict[str, str] = {
    # 10 wiring diagram pairs (20 files) in docs/wiring/
    "beginner_wiring_silent_pro.svg": "docs/wiring/beginner_wiring_silent_pro.svg",
    "beginner_wiring_silent_pro.png": "docs/wiring/beginner_wiring_silent_pro.png",
    "beginner_wiring_standard.svg": "docs/wiring/beginner_wiring_standard.svg",
    "beginner_wiring_standard.png": "docs/wiring/beginner_wiring_standard.png",
    "beginner_wiring_xl_dual_stepper.svg": "docs/wiring/beginner_wiring_xl_dual_stepper.svg",
    "beginner_wiring_xl_dual_stepper.png": "docs/wiring/beginner_wiring_xl_dual_stepper.png",
    "schematic_silent_pro_nema17.svg": "docs/wiring/schematic_silent_pro_nema17.svg",
    "schematic_silent_pro_nema17.png": "docs/wiring/schematic_silent_pro_nema17.png",
    "schematic_standard_28byj48.svg": "docs/wiring/schematic_standard_28byj48.svg",
    "schematic_standard_28byj48.png": "docs/wiring/schematic_standard_28byj48.png",
    "schematic_xl_dual_stepper.svg": "docs/wiring/schematic_xl_dual_stepper.svg",
    "schematic_xl_dual_stepper.png": "docs/wiring/schematic_xl_dual_stepper.png",
    "visual_bench_bringup_steps.svg": "docs/wiring/visual_bench_bringup_steps.svg",
    "visual_bench_bringup_steps.png": "docs/wiring/visual_bench_bringup_steps.png",
    "visual_esp32_pinout_map.svg": "docs/wiring/visual_esp32_pinout_map.svg",
    "visual_esp32_pinout_map.png": "docs/wiring/visual_esp32_pinout_map.png",
    "visual_power_buck_and_switches.svg": "docs/wiring/visual_power_buck_and_switches.svg",
    "visual_power_buck_and_switches.png": "docs/wiring/visual_power_buck_and_switches.png",
    "visual_tmc2209_vref_and_coils.svg": "docs/wiring/visual_tmc2209_vref_and_coils.svg",
    "visual_tmc2209_vref_and_coils.png": "docs/wiring/visual_tmc2209_vref_and_coils.png",
    # AutoRig XL BOM studio renders (2 files)
    "autorig_xl_studio_front.png": "cad/autorig_xl/autorig_xl_studio_front.png",
    "autorig_xl_studio_rear.png": "cad/autorig_xl/autorig_xl_studio_rear.png",
    # 32 step-by-step XL manual assembly images in cad/assembly_guides/images/xl_manual/
    "xl_manual_1.png": "cad/assembly_guides/images/xl_manual/1.png",
    "xl_manual_2-1.png": "cad/assembly_guides/images/xl_manual/2-1.png",
    "xl_manual_2-2.png": "cad/assembly_guides/images/xl_manual/2-2.png",
    "xl_manual_2-3.png": "cad/assembly_guides/images/xl_manual/2-3.png",
    "xl_manual_2-4.png": "cad/assembly_guides/images/xl_manual/2-4.png",
    "xl_manual_2-5.png": "cad/assembly_guides/images/xl_manual/2-5.png",
    "xl_manual_3-1.png": "cad/assembly_guides/images/xl_manual/3-1.png",
    "xl_manual_3-2.png": "cad/assembly_guides/images/xl_manual/3-2.png",
    "xl_manual_3-3.png": "cad/assembly_guides/images/xl_manual/3-3.png",
    "xl_manual_4-1.png": "cad/assembly_guides/images/xl_manual/4-1.png",
    "xl_manual_4-2.png": "cad/assembly_guides/images/xl_manual/4-2.png",
    "xl_manual_4-3.png": "cad/assembly_guides/images/xl_manual/4-3.png",
    "xl_manual_4-3-markers.png": "cad/assembly_guides/images/xl_manual/4-3-markers.png",
    "xl_manual_4-4.png": "cad/assembly_guides/images/xl_manual/4-4.png",
    "xl_manual_4-5.png": "cad/assembly_guides/images/xl_manual/4-5.png",
    "xl_manual_4-6.png": "cad/assembly_guides/images/xl_manual/4-6.png",
    "xl_manual_4-7.png": "cad/assembly_guides/images/xl_manual/4-7.png",
    "xl_manual_5-1.png": "cad/assembly_guides/images/xl_manual/5-1.png",
    "xl_manual_5-2.png": "cad/assembly_guides/images/xl_manual/5-2.png",
    "xl_manual_5-3.png": "cad/assembly_guides/images/xl_manual/5-3.png",
    "xl_manual_5-4.png": "cad/assembly_guides/images/xl_manual/5-4.png",
    "xl_manual_5-5.png": "cad/assembly_guides/images/xl_manual/5-5.png",
    "xl_manual_6-1.png": "cad/assembly_guides/images/xl_manual/6-1.png",
    "xl_manual_6-2.png": "cad/assembly_guides/images/xl_manual/6-2.png",
    "xl_manual_6-3.png": "cad/assembly_guides/images/xl_manual/6-3.png",
    "xl_manual_6-4.png": "cad/assembly_guides/images/xl_manual/6-4.png",
    "xl_manual_7-1.png": "cad/assembly_guides/images/xl_manual/7-1.png",
    "xl_manual_7-2.png": "cad/assembly_guides/images/xl_manual/7-2.png",
    "xl_manual_7-3.png": "cad/assembly_guides/images/xl_manual/7-3.png",
    "xl_manual_cables.png": "cad/assembly_guides/images/xl_manual/cables.png",
    "xl_manual_finished.png": "cad/assembly_guides/images/xl_manual/finished.png",
    "xl_manual_spring.png": "cad/assembly_guides/images/xl_manual/spring.png",
}

GUIDE_CATALOG: Tuple[GuideEntry, ...] = (
    # --- 1. Wiring & Electronics (11) ---
    GuideEntry(
        id="wiring-assembly-guide",
        title="Assembly & Wiring Guide",
        category="wiring",
        kind="markdown",
        rel_path="docs/wiring/ASSEMBLY_AND_WIRING_GUIDE.md",
        summary="Step-by-step ESP32-WROOM-32, TMC2209, buck converter, and bench bring-up wiring instructions.",
        rig_profile="all",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords=(
            "esp32 tmc2209 gpio 23 13 14 27 vref buck mp1584en kw11-3z microswitch multimeter star ground "
            "1602 lcd color screen display knob menu ender 3 v2"
        ),
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="diagram-beginner-wiring-xl",
        title="Beginner Wiring: AutoRig XL Dual-Stepper",
        category="wiring",
        kind="diagram",
        rel_path="docs/wiring/beginner_wiring_xl_dual_stepper.svg",
        summary="Color-coded beginner wiring map for AutoRig XL with dual TMC2209 drivers and 12V 5A PSU.",
        rig_profile="xl_450",
        hardware_wip_notice=XL_BENCH_TESTED_NOTICE,
        keywords="xl dual stepper tmc2209 pg10 pg14 nema17 12v 5a mp1584en kw11-3z gpio 13 14 18 22 23",
        svg_key="beginner_wiring_xl_dual_stepper.svg",
        png_key="beginner_wiring_xl_dual_stepper.png",
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="diagram-beginner-wiring-silent-pro",
        title="Beginner Wiring: Compact Silent Pro (NEMA 17)",
        category="wiring",
        kind="diagram",
        rel_path="docs/wiring/beginner_wiring_silent_pro.svg",
        summary="Beginner wiring diagram for AutoRig Compact with TMC2209 NEMA 17 turntable and MG996R elevation servo.",
        rig_profile="compact_202",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="compact silent pro nema17 tmc2209 mg996r servo 6v buck 5v buck esp32 gpio 23 25 26 27",
        svg_key="beginner_wiring_silent_pro.svg",
        png_key="beginner_wiring_silent_pro.png",
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="diagram-beginner-wiring-standard",
        title="Beginner Wiring: Compact Standard (28BYJ-48)",
        category="wiring",
        kind="diagram",
        rel_path="docs/wiring/beginner_wiring_standard.svg",
        summary="Beginner wiring diagram for AutoRig Compact using a 28BYJ-48 stepper, ULN2003 driver, and servo.",
        rig_profile="compact_202",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="compact standard 28byj-48 uln2003 mg996r servo esp32 gpio 27 button 5v 6v",
        svg_key="beginner_wiring_standard.svg",
        png_key="beginner_wiring_standard.png",
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="diagram-schematic-xl",
        title="Engineering Schematic: AutoRig XL Dual-Stepper",
        category="wiring",
        kind="diagram",
        rel_path="docs/wiring/schematic_xl_dual_stepper.svg",
        summary="Full electrical schematic for AutoRig XL with pull-ups, VMOT bulk caps, EMI filter cap, and star ground.",
        rig_profile="xl_450",
        hardware_wip_notice=XL_BENCH_TESTED_NOTICE,
        keywords="schematic xl dual stepper tmc2209 10k pullup 100uf 470uf 100nf c1 c2 c3 c4 r1 r2 star ground",
        svg_key="schematic_xl_dual_stepper.svg",
        png_key="schematic_xl_dual_stepper.png",
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="diagram-schematic-silent-pro",
        title="Engineering Schematic: Compact Silent Pro (NEMA 17)",
        category="wiring",
        kind="diagram",
        rel_path="docs/wiring/schematic_silent_pro_nema17.svg",
        summary="Full engineering schematic for AutoRig Compact Silent Pro with TMC2209 and isolated 6V servo rail.",
        rig_profile="compact_202",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="schematic compact silent pro nema17 tmc2209 2200uf servo cap 6v buck 5v buck esp32",
        svg_key="schematic_silent_pro_nema17.svg",
        png_key="schematic_silent_pro_nema17.png",
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="diagram-schematic-standard",
        title="Engineering Schematic: Compact Standard (28BYJ-48)",
        category="wiring",
        kind="diagram",
        rel_path="docs/wiring/schematic_standard_28byj48.svg",
        summary="Full engineering schematic for AutoRig Compact 28BYJ-48 + ULN2003 + MG996R build.",
        rig_profile="compact_202",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="schematic compact standard 28byj-48 uln2003 servo esp32 gpio capacitors",
        svg_key="schematic_standard_28byj48.svg",
        png_key="schematic_standard_28byj48.png",
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="diagram-bench-bringup",
        title="Visual Guide: Pre-Power Bench Bring-Up Steps",
        category="wiring",
        kind="diagram",
        rel_path="docs/wiring/visual_bench_bringup_steps.svg",
        summary="Step-by-step multimeter voltage verification and safe first-power checklist before connecting motors.",
        rig_profile="all",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="bench bringup multimeter 5v 6v 12v vref safety checklist probe first home",
        svg_key="visual_bench_bringup_steps.svg",
        png_key="visual_bench_bringup_steps.png",
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="diagram-esp32-pinout",
        title="Visual Guide: ESP32-WROOM-32 Pinout Map",
        category="wiring",
        kind="diagram",
        rel_path="docs/wiring/visual_esp32_pinout_map.svg",
        summary="Complete GPIO pin assignment map for turntable, elevation stepper/servo, microswitch, LCD, and button.",
        rig_profile="all",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="esp32 pinout gpio 4 5 13 14 18 21 22 23 25 26 27 32 33 i2c lcd color screen knob microswitch button",
        svg_key="visual_esp32_pinout_map.svg",
        png_key="visual_esp32_pinout_map.png",
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="diagram-power-buck-switches",
        title="Visual Guide: Power Rails, Buck Converters & Switches",
        category="wiring",
        kind="diagram",
        rel_path="docs/wiring/visual_power_buck_and_switches.svg",
        summary="Visual guide to adjusting MP1584EN buck converters, wiring KW11-3Z home switch, and GPIO 27 start button.",
        rig_profile="all",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="power buck mp1584en trimpot kw11-3z microswitch com no nc gpio 14 gpio 27 button dc-005",
        svg_key="visual_power_buck_and_switches.svg",
        png_key="visual_power_buck_and_switches.png",
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="diagram-tmc2209-vref-coils",
        title="Visual Guide: TMC2209 Vref Tuning & Stepper Coils",
        category="wiring",
        kind="diagram",
        rel_path="docs/wiring/visual_tmc2209_vref_and_coils.svg",
        summary="How to set TMC2209 Vref with a multimeter and identify NEMA 17 coil pairs (1A/1B, 2A/2B).",
        rig_profile="all",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="tmc2209 vref trimpot 0.85v 1.20v 1.40v coils 1a 1b 2a 2b nema17 multimeter",
        svg_key="visual_tmc2209_vref_and_coils.svg",
        png_key="visual_tmc2209_vref_and_coils.png",
        interactive_slug="wiring-viewer",
    ),
    # --- 2. Interactive Viewers (3) ---
    GuideEntry(
        id="viewer-wiring",
        title="Interactive Wiring Diagram Viewer",
        category="viewers",
        kind="interactive",
        rel_path="docs/wiring/wiring_viewer.html",
        summary="Zoomable, pan-enabled interactive viewer containing all 10 beginner, schematic, and pinout diagrams.",
        rig_profile="all",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="interactive zoom pan wiring diagrams schematic pinout tmc2209 esp32",
        interactive_slug="wiring-viewer",
    ),
    GuideEntry(
        id="viewer-autorig-compact",
        title="AutoRig Compact 3D Motion Simulator",
        category="viewers",
        kind="interactive",
        rel_path="cad/motorized_rig/autorig_animation.html",
        summary="Interactive 3D kinematic viewer of the 202 mm AutoRig Compact turntable and elevation arm.",
        kit_id="compact_motorized",
        rig_profile="compact_202",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="compact 202mm 3d animation kinematics simulation turntable arm",
        interactive_slug="autorig-compact-animation",
    ),
    GuideEntry(
        id="viewer-autorig-xl",
        title="AutoRig XL 3D Motion Simulator",
        category="viewers",
        kind="interactive",
        rel_path="cad/autorig_xl/autorig_xl_animation.html",
        summary="Interactive 3D kinematic viewer of the 520 mm AutoRig XL planetary-stepper rig and 450 mm scan envelope.",
        kit_id="xl_motorized",
        rig_profile="xl_450",
        hardware_wip_notice=XL_BENCH_TESTED_NOTICE,
        keywords="xl 520mm 450mm 3d animation kinematics simulation planetary stepper yoke",
        interactive_slug="autorig-xl-animation",
    ),
    # --- 3. Build & BOM (8) ---
    GuideEntry(
        id="bom-compact-motorized",
        title="AutoRig Compact — BOM & Wiring Reference",
        category="bom",
        kind="markdown",
        rel_path="cad/motorized_rig/BOM_AND_WIRING.md",
        summary="Complete hardware bill of materials, fasteners, motors, and wiring summary for AutoRig Compact (202 mm).",
        kit_id="compact_motorized",
        rig_profile="compact_202",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="bom bill of materials compact 202mm nema17 28byj-48 mg996r m3 m4 screws bearings",
        interactive_slug="autorig-compact-animation",
    ),
    GuideEntry(
        id="bom-xl-motorized",
        title="AutoRig XL — BOM & Wiring Reference",
        category="bom",
        kind="markdown",
        rel_path="cad/autorig_xl/BOM_AND_WIRING.md",
        summary="Complete hardware BOM, PG10/MG10/PG14 planetary gearbox specs, fasteners, and safety checks for AutoRig XL.",
        kit_id="xl_motorized",
        rig_profile="xl_450",
        hardware_wip_notice=XL_BENCH_TESTED_NOTICE,
        keywords="bom bill of materials xl 520mm pg10 mg10 pg14 planetary nema17 kw11-3z m3 m4 m2 screws",
        interactive_slug="autorig-xl-animation",
    ),
    GuideEntry(
        id="assembly-compact-manual-zero-hw",
        title="Assembly Guide: Manual Upgradable Standard (202 mm)",
        category="bom",
        kind="markdown",
        rel_path="cad/assembly_guides/compact_manual_zero_hw.md",
        summary="Step-by-step assembly instructions for the $0-hardware fully printed 202 mm manual turntable with tilt arm.",
        kit_id="compact_manual_zero_hw",
        rig_profile="compact_202",
        keywords="assembly compact manual zero hardware 202mm pins arm detent 15 30 45 60",
    ),
    GuideEntry(
        id="assembly-compact-motorized",
        title="Assembly Guide: Motorized AutoRig Compact (202 mm)",
        category="bom",
        kind="markdown",
        rel_path="cad/assembly_guides/compact_motorized.md",
        summary="Assembly instructions for the motorized 202 mm AutoRig Compact chassis, motor bay, and servo yoke.",
        kit_id="compact_motorized",
        rig_profile="compact_202",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="assembly compact motorized 202mm servo nema17 28byj-48 electronics pod",
    ),
    GuideEntry(
        id="assembly-compact-upgrade",
        title="Assembly Guide: Compact Manual → Motorized Upgrade",
        category="bom",
        kind="markdown",
        rel_path="cad/assembly_guides/compact_upgrade.md",
        summary="How to convert an existing manual 202 mm turntable into a motorized AutoRig Compact.",
        kit_id="compact_upgrade",
        rig_profile="compact_202",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="assembly upgrade compact manual to motorized retrofit servo stepper",
    ),
    GuideEntry(
        id="assembly-xl-manual-zero-hw",
        title="Assembly Guide: Manual Upgradable XL (520 mm)",
        category="bom",
        kind="markdown",
        rel_path="cad/assembly_guides/xl_manual_zero_hw.md",
        summary="Illustrated step-by-step assembly instructions for the 520 mm zero-hardware manual XL turntable.",
        kit_id="xl_manual_zero_hw",
        rig_profile="xl_450",
        keywords="assembly xl manual zero hardware 520mm wedges rollers hub two-color aruco dots",
    ),
    GuideEntry(
        id="assembly-xl-motorized",
        title="Assembly Guide: Motorized AutoRig XL (520 mm)",
        category="bom",
        kind="markdown",
        rel_path="cad/assembly_guides/xl_motorized.md",
        summary="Assembly instructions for the full motorized 520 mm AutoRig XL with planetary tilt motor and microswitch.",
        kit_id="xl_motorized",
        rig_profile="xl_450",
        hardware_wip_notice=XL_BENCH_TESTED_NOTICE,
        keywords="assembly xl motorized 520mm planetary gearbox collar microswitch yoke clamp",
    ),
    GuideEntry(
        id="assembly-xl-upgrade",
        title="Assembly Guide: XL Manual → Motorized Upgrade",
        category="bom",
        kind="markdown",
        rel_path="cad/assembly_guides/xl_upgrade.md",
        summary="How to retrofit motors, planetary tilt drive, and electronics onto an existing manual XL rig.",
        kit_id="xl_upgrade",
        rig_profile="xl_450",
        hardware_wip_notice=XL_BENCH_TESTED_NOTICE,
        keywords="assembly upgrade xl manual to motorized retrofit planetary gearbox",
    ),
    # --- 4. Print Kits (10) ---
    GuideEntry(
        id="print-kits-overview",
        title="1-Click .3mf Print Plates Overview",
        category="print_kits",
        kind="markdown",
        rel_path="cad/print_plates/README.md",
        summary="Index of all support-free .3mf print plate kits, multi-color ArUco platters, and custom-bed packing.",
        rig_profile="all",
        keywords="print plates 3mf kits multicolor aruco platter bed size bambu prusa",
    ),
    GuideEntry(
        id="print-kit-compact-manual-zero-hw",
        title="Print Guide: Manual Upgradable Standard (202 mm)",
        category="print_kits",
        kind="markdown",
        rel_path="cad/print_plates/compact_manual_zero_hw/PRINT_GUIDE.md",
        summary="Plate breakdown, filament weights, slicer settings, and assembly steps for the manual 202 mm kit.",
        kit_id="compact_manual_zero_hw",
        rig_profile="compact_202",
        keywords="print guide compact manual zero hardware 202mm 3mf plates pla",
    ),
    GuideEntry(
        id="print-kit-compact-motorized",
        title="Print Guide: Full Motorized Standard (202 mm)",
        category="print_kits",
        kind="markdown",
        rel_path="cad/print_plates/compact_motorized/PRINT_GUIDE.md",
        summary="Plate list, slicer settings, and build instructions for the full motorized 202 mm AutoRig Compact kit.",
        kit_id="compact_motorized",
        rig_profile="compact_202",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="print guide compact motorized 202mm 3mf plates pla",
    ),
    GuideEntry(
        id="print-kit-compact-upgrade",
        title="Print Guide: Standard Motor Upgrade Kit",
        category="print_kits",
        kind="markdown",
        rel_path="cad/print_plates/compact_upgrade/PRINT_GUIDE.md",
        summary="Extra printed parts needed to upgrade a finished manual 202 mm turntable to motorized.",
        kit_id="compact_upgrade",
        rig_profile="compact_202",
        hardware_wip_notice=MOTORIZED_WIP_NOTICE,
        keywords="print guide compact upgrade motorized 202mm 3mf plates",
    ),
    GuideEntry(
        id="print-kit-lazy-susan-bearing",
        title="Print Guide: Pocket Lazy Susan (608ZZ Bearing)",
        category="print_kits",
        kind="markdown",
        rel_path="cad/print_plates/lazy_susan_bearing/PRINT_GUIDE.md",
        summary="Print guide for the compact pocket turntable using a 608ZZ skate bearing and 6 mm BBs.",
        kit_id="lazy_susan_bearing",
        rig_profile="lazy_susan",
        keywords="print guide lazy susan pocket 608zz bearing 6mm bb turntable",
    ),
    GuideEntry(
        id="print-kit-lazy-susan-zero-hw",
        title="Print Guide: Pocket Lazy Susan ($0 Hardware)",
        category="print_kits",
        kind="markdown",
        rel_path="cad/print_plates/lazy_susan_zero_hw/PRINT_GUIDE.md",
        summary="Print guide for the 100% 3D-printed pocket scanning turntable with zero purchased hardware.",
        kit_id="lazy_susan_zero_hw",
        rig_profile="lazy_susan",
        keywords="print guide lazy susan pocket zero hardware printable bearing",
    ),
    GuideEntry(
        id="print-kit-xl-manual-zero-hw",
        title="Print Guide: Manual Upgradable XL (520 mm)",
        category="print_kits",
        kind="markdown",
        rel_path="cad/print_plates/xl_manual_zero_hw/PRINT_GUIDE.md",
        summary="Plate breakdown, filament weights, two-color wedge order, and illustrated build guide for manual XL.",
        kit_id="xl_manual_zero_hw",
        rig_profile="xl_450",
        keywords="print guide xl manual zero hardware 520mm 3mf plates wedges",
    ),
    GuideEntry(
        id="print-kit-xl-motorized",
        title="Print Guide: Full Motorized XL (520 mm)",
        category="print_kits",
        kind="markdown",
        rel_path="cad/print_plates/xl_motorized/PRINT_GUIDE.md",
        summary="Complete plate list, slicer settings, and assembly guide for the motorized 520 mm AutoRig XL.",
        kit_id="xl_motorized",
        rig_profile="xl_450",
        hardware_wip_notice=XL_BENCH_TESTED_NOTICE,
        keywords="print guide xl motorized 520mm 3mf plates planetary stepper",
    ),
    GuideEntry(
        id="print-kit-xl-upgrade",
        title="Print Guide: XL Motor Upgrade Kit",
        category="print_kits",
        kind="markdown",
        rel_path="cad/print_plates/xl_upgrade/PRINT_GUIDE.md",
        summary="Extra printed parts required to convert a manual 520 mm XL turntable into a motorized AutoRig XL.",
        kit_id="xl_upgrade",
        rig_profile="xl_450",
        hardware_wip_notice=XL_BENCH_TESTED_NOTICE,
        keywords="print guide xl upgrade motorized 520mm 3mf plates",
    ),
    GuideEntry(
        id="print-kit-lazy-susan-master",
        title="Manual Lazy Susan Detailed Print & Parts Guide",
        category="print_kits",
        kind="markdown",
        rel_path="cad/lazy_susan/PRINT_GUIDE.md",
        summary="Individual STL breakdown, clip clearances, ball cage details, and multi-color platter notes for Lazy Susan.",
        kit_id="lazy_susan_zero_hw",
        rig_profile="lazy_susan",
        keywords="lazy susan stl breakdown clips ball cage multicolor platter tolerances",
    ),
    # --- 5. Setup (5) ---
    GuideEntry(
        id="setup-guide",
        title="OrbitScan Studio Setup & Connection Guide",
        category="setup",
        kind="markdown",
        rel_path="docs/SETUP_GUIDE.md",
        summary="Apple Silicon USB-C tether, local Wi-Fi, Safari TLS trust, capture modes, and AI CAD connector setup.",
        rig_profile="all",
        keywords="setup usb-c usbmuxd wifi tls safari qr aruco colmap realitykit",
    ),
    GuideEntry(
        id="setup-ios-companion",
        title="Native iOS Companion App Guide",
        category="setup",
        kind="markdown",
        rel_path="docs/IOS_COMPANION.md",
        summary="48 MP HEIF/ProRAW capture, manual camera lock, LiDAR depth, offline queue, and Bonjour/QR pairing.",
        rig_profile="all",
        keywords="ios iphone companion app 48mp heif proraw lidar bonjour pairing",
    ),
    GuideEntry(
        id="setup-mesh-edit",
        title="Mesh Edit & Surface Cleanup Guide",
        category="setup",
        kind="markdown",
        rel_path="docs/MESH_EDIT.md",
        summary="How to mark areas, clean surface defects, preview edits, and accept or undo mesh changes.",
        rig_profile="all",
        keywords="mesh edit circled area cleanup preview accept undo stl",
    ),
    GuideEntry(
        id="setup-extensions",
        title="Extensions & Manufacturing Pipelines Guide",
        category="setup",
        kind="markdown",
        rel_path="docs/EXTENSIONS.md",
        summary="Chaining DFM inspection, cost estimation, CNC prep, batch nesting, Bambu Studio, and storefront extensions.",
        rig_profile="all",
        keywords="extensions pipelines dfm cost cnc batch bambu studio storefront commerce webhook",
    ),
    GuideEntry(
        id="setup-ios-telemetry-contract",
        title="iOS Telemetry & Live Sensor Contract",
        category="setup",
        kind="markdown",
        rel_path="docs/IOS_TELEMETRY_CONTRACT.md",
        summary="Protocol specification for iPhone orientation telemetry, WebSocket shutter sync, and coverage radar data.",
        rig_profile="all",
        keywords="ios telemetry websocket protocol pitch roll gravity radar shutter",
    ),
)

GUIDES_BY_ID: Dict[str, GuideEntry] = {entry.id: entry for entry in GUIDE_CATALOG}


def _validate_opaque_key(raw: str) -> str:
    """Validate an opaque URL key without ever touching the filesystem."""
    if not raw or len(raw) > 128:
        raise HTTPException(status_code=404, detail="Not found")
    lowered = raw.lower()
    if (
        ".." in raw
        or "/" in raw
        or "\\" in raw
        or "\x00" in raw
        or "%2e" in lowered
        or "%2f" in lowered
        or "%5c" in lowered
        or not _SAFE_KEY_RE.fullmatch(raw)
    ):
        raise HTTPException(status_code=404, detail="Not found")
    return raw


def _resolve_allowlisted_path(rel_path: str) -> Path:
    """Resolve an allowlisted repo-relative path, rejecting symlinks and escapes outside REPO_ROOT."""
    repo_root = REPO_ROOT.resolve()
    target = repo_root / rel_path

    # Reject symlinks at target or any intermediate component below repo_root.
    cur = target
    while cur != repo_root and cur != cur.parent:
        if cur.is_symlink():
            raise HTTPException(status_code=404, detail="Not found")
        cur = cur.parent

    try:
        resolved = target.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Not found") from exc

    if not resolved.is_relative_to(repo_root) or not resolved.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    return resolved


def _rewrite_relative_target(raw_target: str) -> str:
    """Rewrite known repo-relative diagram/image/viewer links to allowlisted `/guides/...` URLs."""
    t = raw_target.strip()
    if not t or t.startswith(("http://", "https://", "mailto:", "#", "/")):
        return raw_target

    # Split off optional fragment/query cleanly
    path_only = t.split("#", 1)[0].split("?", 1)[0]
    norm = path_only.lstrip("./")
    while norm.startswith("../"):
        norm = norm[3:]

    # Map `images/xl_manual/<name>.png` -> `/guides/media/xl_manual_<name>.png`
    if "images/xl_manual/" in norm:
        fname = norm.split("images/xl_manual/", 1)[1]
        key = f"xl_manual_{fname}"
        if key in MEDIA_ALLOWLIST:
            return f"/guides/media/{key}"

    basename = Path(norm).name
    if basename in MEDIA_ALLOWLIST:
        return f"/guides/media/{basename}"
    if basename in _VIEWER_FILENAME_TO_SLUG:
        return f"/guides/interactive/{_VIEWER_FILENAME_TO_SLUG[basename]}"
    return raw_target


def rewrite_markdown_media_links(markdown: str) -> str:
    """Rewrite allowlisted relative image/viewer markdown links to `/guides/media/...` or `/guides/interactive/...`."""

    def _sub(match: re.Match[str]) -> str:
        label = match.group(1)
        target = match.group(2)
        title = match.group(3) or ""
        rewritten = _rewrite_relative_target(target)
        return f"{label}({rewritten}{title})"

    return _MD_LINK_RE.sub(_sub, markdown)


def _serialize_guide_summary(entry: GuideEntry) -> Dict[str, Any]:
    search_parts = [
        entry.title,
        entry.summary,
        entry.category,
        entry.rig_profile,
        entry.kit_id or "",
        entry.keywords,
    ]
    return {
        "id": entry.id,
        "title": entry.title,
        "category": entry.category,
        "kind": entry.kind,
        "summary": entry.summary,
        "kit_id": entry.kit_id,
        "rig_profile": entry.rig_profile,
        "hardware_wip_notice": entry.hardware_wip_notice,
        "search_text": " ".join(p for p in search_parts if p).lower(),
        "svg_url": f"/guides/media/{entry.svg_key}" if entry.svg_key else None,
        "png_url": f"/guides/media/{entry.png_key}" if entry.png_key else None,
        "interactive_url": f"/guides/interactive/{entry.interactive_slug}" if entry.interactive_slug else None,
    }


@router.get("/api/guides")
async def list_guides() -> Dict[str, Any]:
    """List all allowlisted in-app build, wiring, print-kit, and setup guides grouped by category."""
    counts: Dict[str, int] = {cat.id: 0 for cat in GUIDE_CATEGORIES}
    items: List[Dict[str, Any]] = []
    for entry in GUIDE_CATALOG:
        counts[entry.category] = counts.get(entry.category, 0) + 1
        items.append(_serialize_guide_summary(entry))

    categories = [
        {"id": cat.id, "label": cat.label, "count": counts.get(cat.id, 0)}
        for cat in GUIDE_CATEGORIES
    ]
    return {"categories": categories, "guides": items}


@router.get("/api/guides/{guide_id}")
async def get_guide_detail(guide_id: str) -> Dict[str, Any]:
    """Return full guide details, including rewritten markdown content or diagram/viewer URLs."""
    safe_id = _validate_opaque_key(guide_id)
    entry = GUIDES_BY_ID.get(safe_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Guide not found")

    target = _resolve_allowlisted_path(entry.rel_path)
    payload = _serialize_guide_summary(entry)
    if entry.kind == "markdown":
        raw_md = target.read_text(encoding="utf-8")
        payload["content_markdown"] = rewrite_markdown_media_links(raw_md)
    else:
        payload["content_markdown"] = None
    return payload


@router.get("/guides/interactive/{slug}")
async def get_interactive_viewer(slug: str) -> Response:
    """Serve an allowlisted self-contained interactive HTML viewer with hardened security headers."""
    safe_slug = _validate_opaque_key(slug)
    rel_path = INTERACTIVE_VIEWERS.get(safe_slug)
    if rel_path is None:
        raise HTTPException(status_code=404, detail="Interactive viewer not found")

    target = _resolve_allowlisted_path(rel_path)
    content = target.read_bytes()
    return Response(
        content=content,
        media_type="text/html; charset=utf-8",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": _VIEWER_CSP,
            "Cache-Control": "public, max-age=300",
        },
    )


@router.get("/guides/media/{filename}")
async def get_guide_media(filename: str) -> Response:
    """Serve an allowlisted SVG or PNG diagram/photo by exact opaque media key."""
    safe_key = _validate_opaque_key(filename)
    rel_path = MEDIA_ALLOWLIST.get(safe_key)
    if rel_path is None:
        raise HTTPException(status_code=404, detail="Guide media not found")

    target = _resolve_allowlisted_path(rel_path)
    ext = target.suffix.lower()
    headers: Dict[str, str] = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "public, max-age=300",
    }
    if ext == ".svg":
        media_type = "image/svg+xml"
        headers["Content-Security-Policy"] = _SVG_CSP
    elif ext == ".png":
        media_type = "image/png"
    else:
        raise HTTPException(status_code=404, detail="Unsupported media type")

    return Response(
        content=target.read_bytes(),
        media_type=media_type,
        headers=headers,
    )
