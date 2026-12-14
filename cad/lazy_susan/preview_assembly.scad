// SPDX-License-Identifier: CERN-OHL-S-2.0
// Exploded 3D assembly preview of the generated watertight OrbitScan Lazy Susan v1.2 STLs
$fn = 64;

// 01 Stationary Base (Cyan-Teal)
color([0.12, 0.72, 0.82])
    import("stl/01_turntable_base.stl");

// 04 Printable 608 Bushing / Steel 608 Bearing (Emerald)
color([0.10, 0.78, 0.52])
    translate([0, 0, 26])
    import("stl/04_bushing_608_zero_hw.stl");

// 03 Printable V-Glide Ring (or 16x 6mm BBs) (Amber)
color([0.96, 0.65, 0.12])
    translate([0, 0, 44])
    import("stl/03_glide_ring_zero_hw.stl");

// 06 16-Ball Separator Cage (Soft Gold)
color([0.92, 0.80, 0.30])
    translate([0, 0, 62])
    import("stl/06_ball_cage_6mm_x16.stl");

// 02 Rotating Platter flipped back to assembled orientation (Slate Blue)
color([0.45, 0.65, 0.96])
    translate([0, 0, 96])
    rotate([180, 0, 0])
    import("stl/02_turntable_platter.stl");

// 05 Four Paper Calibration Mat Edge Clips (Light Gray)
color([0.88, 0.92, 0.96])
    translate([0, 0, 112])
    import("stl/05_mat_edge_clips_x4.stl");
