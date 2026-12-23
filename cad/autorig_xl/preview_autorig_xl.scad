// SPDX-License-Identifier: CERN-OHL-S-2.0
// Exact assembled 3D Studio CMF preview of OrbitScan AutoRig XL (450 mm Large-Part Edition)
// Palette:
//   - Matte Obsidian Charcoal (#1E232B) pedestal, rails, roller pods, towers & electronics pod
//   - Satin Titanium Gray (#5A6577) 3-piece 415mm U-yoke arms, shrouds, pod lid & planetary motor collar
//   - Matte Ceramic Off-White (#E6EAF0) Ø520mm modular interlocking platter (hub + 8 wedges)
//   - Anodized Studio Teal (#0EA5B7) light ring, Start Scan button & rollers
//   - Brushed Alloy & Matte Black Coaxial All-Metal Planetary NEMA 17 (MG17-G20 20:1, 51 mm gearbox) + KW11-3Z 15° home switch
$fn = 64;

elev = 30;
arm_r = 415;
pivot_z = 135;
pod_x = 268.0;

c_charcoal = [0.15, 0.17, 0.21];
c_slate    = [0.22, 0.25, 0.30];
c_titanium = [0.46, 0.50, 0.57];
c_silver   = [0.68, 0.72, 0.78];
c_platter  = [0.89, 0.91, 0.94];
c_teal     = [0.06, 0.64, 0.72];
c_brass    = [0.78, 0.62, 0.28];
c_phone    = [0.10, 0.11, 0.14];
c_lens     = [0.04, 0.05, 0.07];
c_part     = [0.30, 0.34, 0.42];

// Frame, electronics box and platter
color(c_charcoal) import("stl/01_pedestal_base.stl");
color(c_slate) translate([98.35, 0, 24]) import("stl/01b_stepper_bridge_plate.stl");
color(c_brass) translate([98.35, 0, 27.6]) rotate([0, 0, 180/16]) import("stl/03a_pinion_16t_28byj48.stl");
color(c_titanium) translate([106.85, 0, 39.4]) rotate([180, 0, 0]) import("stl/13_pinion_gear_shroud.stl");
color(c_slate) translate([201.25, 0, 0]) import("stl/07b_xl_pod_extension_arm.stl");
color(c_charcoal) translate([pod_x, 0, 0]) import("stl/07_electronics_pod.stl");
color(c_titanium) translate([pod_x + 35.0, 0, 34.7]) rotate([180, 0, 0]) import("stl/12_electronics_pod_lid.stl");
translate([pod_x + 35.0, -10.5, 34.7]) {
    color(c_silver) translate([0, 0, -1.2]) cylinder(h=1.7, r1=6.0, r2=7.4, $fn=48);
    color(c_teal) translate([0, 0, 0.4]) cylinder(h=2.0, r=5.3, $fn=48);
}
color(c_platter) {
    translate([0, 0, 47.2]) rotate([180, 0, 0]) import("stl/02a_xl_platter_hub_82t.stl");
    translate([0, 0, 52.2]) rotate([180, 0, 0]) import("stl/02c_xl_platter_center_cap.stl");
    for (i = [0:7]) rotate([0, 0, i * 45]) translate([154.05, 0, 52.2]) rotate([180, 0, 0]) import("stl/02b_xl_platter_rim_wedge_x8.stl");
}

// Rails and roller pods (each pair is one file, turned by 180 degrees for the other side)
for (a = [0, 180]) rotate([0, 0, a]) {
    color(c_charcoal) translate([0, 137.8, 18.0]) rotate([180, 0, 0]) import("stl/04a1_xl_rail_inner_x2.stl");
    color(c_charcoal) translate([0, 241.0, 0]) import("stl/04a2_xl_rail_outer_x2.stl");
    color(c_slate) translate([118.8, 107.5, 0]) import("stl/04d_xl_perimeter_roller_pod_right_x2.stl");
    color(c_slate) translate([-118.8, 107.5, 0]) import("stl/04d_xl_perimeter_roller_pod_left_x2.stl");
}
// The six printed rollers (from 04e_xl_roller_set.stl), shown as plain wheels
color(c_teal) for (a = [30, 90, 150, 210, 270, 330])
    rotate([0, 0, a]) translate([215, 0, 29]) rotate([0, 90, 0]) cylinder(h=9, r=11, center=true, $fn=36);

// Towers and the support for the tilt motor
color(c_slate) {
    translate([0, -310.0, 105.1]) rotate([-90, 0, 0]) import("stl/04b_xl_tower_stepper_pg.stl");
    translate([0, 314.0, 105.1]) rotate([90, 0, 0]) import("stl/04c_xl_tower_idler.stl");
}
color(c_titanium) translate([0, -310.2, pivot_z]) rotate([90, 0, 0]) import("stl/14_xl_nema17_rear_collar.stl");

// Realistic Coaxial All-Metal Planetary-Geared NEMA 17 (STEPPERONLINE MG17-G20: 51 mm planetary gearbox + 42.3×42.3 mm NEMA 17 body + Ø8 mm shaft!)
translate([0, -310.0, pivot_z]) {
    // Cylindrical Ø36 mm MG17-G20 planetary barrel (0..38 mm) + silver adapter flange (38..51 mm)
    color(c_silver) rotate([90, 0, 0]) cylinder(h=38.0, r=18.0, $fn=48);
    color(c_silver) translate([0, -44.5, 0]) cube([42.0, 13.0, 42.0], center=true);
    // Matte black NEMA 17 stator body (51..87 mm) + brushed rear endbell (87..99 mm) for L=48 mm 17HS19-1684S-MG20 (L=39 mm 17HS15-1584S-MG20 also fits)
    color(c_phone) translate([0, -69.0, 0]) cube([42.3, 36.0, 42.3], center=true);
    color(c_silver) translate([0, -93.0, 0]) cube([41.8, 12.0, 41.8], center=true);
    // Hardened Ø8 mm steel planetary output shaft passing into clamping hub
    color(c_silver) rotate([-90, 0, 0]) cylinder(h=22.0, r=4.0, $fn=32);
}

// Realistic KW11-3Z 15.0° Home Microswitch seated in -Y tower pocket at (-34, -286.7, 108.5)
translate([-34.0, -286.7, 108.5]) {
    color(c_phone) cube([20.0, 6.5, 10.6], center=true);
    color(c_teal) translate([-4.0, 0, 6.4]) rotate([0, -14, 0]) cube([14.0, 3.6, 0.8], center=true);
    color(c_brass) for (tx = [-6.5, 0.0, 6.5]) translate([tx, 0, -7.2]) cube([1.6, 3.2, 4.2], center=true);
}

// Arm, crossbar, cradle and light ring
translate([0, 0, pivot_z]) rotate([0, elev, 0]) translate([0, 0, -pivot_z]) {
    color(c_titanium) {
        translate([-65.88, -263.6, 132.2]) rotate([90, 0, 0]) import("stl/05a_xl_yoke_arm_inner.stl");
        translate([-69.38, 263.6, pivot_z]) rotate([-90, 0, 0]) import("stl/05a2_xl_arm_hub_idler.stl");
        for (m = [0, 1]) mirror([0, m, 0]) {
            translate([-205.0, 273.6, pivot_z]) rotate([90, 0, 0]) import("stl/05b_xl_arm_mid_x2.stl");
            translate([-331.62, 261.1, 118.0]) import("stl/05c_xl_arm_tip_x2.stl");
        }
    }
    color(c_slate) {
        translate([-425.2, 0, pivot_z]) rotate([90, 0, 90]) import("stl/05g_xl_crossbar_center.stl");
        for (m = [0, 1]) mirror([0, m, 0])
            translate([-415.2, 166.6, pivot_z]) rotate([90, 0, 90]) rotate([180, 0, 0]) import("stl/05h_xl_crossbar_end_x2.stl");
    }
    color(c_charcoal) translate([-414.8, 0, pivot_z]) rotate([90, 0, 90]) import("stl/06_xl_iphone_cradle_landscape.stl");
    color(c_teal) translate([-377.0, 0, pivot_z]) rotate([90, 0, 90]) rotate([180, 0, 0]) import("stl/11_xl_optical_led_ring_mount.stl");

    // Realistic Landscape iPhone 17 Pro Reference Silhouette seated inside XL Cradle
    translate([-(arm_r - 0.2) + 10.0, 0, pivot_z]) {
        color(c_phone) cube([9.5, 160.0, 77.0], center=true);
        color(c_slate) translate([5.2, 54, 16]) cube([2.4, 34.0, 34.0], center=true);
        color(c_lens) {
            translate([6.8, 62, 24]) rotate([0, 90, 0]) cylinder(h=2.0, r=6.2, center=true);
            translate([6.8, 62, 8]) rotate([0, 90, 0]) cylinder(h=2.0, r=6.2, center=true);
            translate([6.8, 46, 16]) rotate([0, 90, 0]) cylinder(h=2.0, r=6.2, center=true);
        }
    }
}

// Reference 438 mm Large Plastic Motorcycle Floorboard / Trim Panel resting inside Ø450 mm scan zone!
color(c_part)
    translate([0, 0, 52.7])
    rotate([0, 0, 22]) {
        hull() {
            translate([-195, -45, 0]) cylinder(h=14, r=24, $fn=32);
            translate([195, -35, 0]) cylinder(h=14, r=28, $fn=32);
            translate([195, 35, 0]) cylinder(h=14, r=28, $fn=32);
            translate([-195, 45, 0]) cylinder(h=14, r=24, $fn=32);
        }
        // Raised ribs showing 3D detail
        for (rx = [-140, -70, 0, 70, 140])
            translate([rx, 0, 14]) cube([10, 88, 6], center=true);
    }
