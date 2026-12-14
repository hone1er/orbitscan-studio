// SPDX-License-Identifier: CERN-OHL-S-2.0
// Exact assembled 3D Studio CMF preview of OrbitScan AutoRig XL (450 mm Large-Part Edition)
// Palette:
//   - Matte Obsidian Charcoal (#1E232B) pedestal, rails, roller pods, towers & electronics pod
//   - Satin Titanium Gray (#5A6577) 3-piece 415mm U-yoke arms, shrouds, pod lid & planetary motor collar
//   - Matte Ceramic Off-White (#E6EAF0) Ø520mm modular interlocking platter (hub + 8× dovetail wedges)
//   - Anodized Studio Teal (#0EA5B7) coaxial optical halo, Start Scan button & idler pivot spacer
//   - Brushed Alloy & Matte Black Coaxial All-Metal Planetary NEMA 17 (PG10 10:1) + KW11-3Z 15° home switch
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

// 01 Shared Pedestal Base + 01b Bridge + 03a Pinion + 13 Pinion Shroud
color(c_charcoal) import("stl/01_pedestal_base.stl");
color(c_slate) translate([98.35, 0, 24]) import("stl/01b_stepper_bridge_plate.stl");
color(c_brass) translate([98.35, 0, 27.6]) rotate([0, 0, 180/16]) import("stl/03a_pinion_16t_28byj48.stl");
color(c_titanium) translate([106.85, 0, 39.4]) rotate([180, 0, 0]) import("stl/13_pinion_gear_shroud.stl");

// 07b Outboard Pod Extension Arm + 07 Electronics Pod + 12 Louvered Lid + Physical Start Scan Button!
color(c_slate) translate([201.25, 0, 0]) import("stl/07b_xl_pod_extension_arm.stl");
color(c_charcoal) translate([pod_x, 0, 0]) import("stl/07_electronics_pod.stl");
color(c_titanium) translate([pod_x + 35.0, 0, 26.7]) rotate([180, 0, 0]) import("stl/12_electronics_pod_lid.stl");
translate([pod_x + 35.0, -10.5, 26.7]) {
    color(c_silver) translate([0, 0, -1.2]) cylinder(h=1.7, r1=6.0, r2=7.4, $fn=48);
    color(c_teal) {
        translate([0, 0, 0.4]) cylinder(h=2.0, r=5.3, $fn=48);
        translate([0, 0, 2.4]) cylinder(h=0.7, r1=5.3, r2=4.5, $fn=48);
    }
}

// 02a Central Geared Hub + 8× 02b Interlocking 45° Platter Rim Wedges (Ø520 mm!)
color(c_platter) {
    translate([0, 0, 46.2]) rotate([180, 0, 0]) import("stl/02a_xl_platter_hub_82t.stl");
    for (i = [0:7]) {
        rotate([0, 0, i * 45])
            translate([171.785, 0, 40.2])
            import("stl/02b_xl_platter_rim_wedge_x8.stl");
    }
}

// 04a1 Inner & 04a2 Outer Modular Outrigger Rails (±Y)
color(c_charcoal) {
    translate([0, 145.0, 18.0]) rotate([180, 0, 0]) import("stl/04a1_xl_rail_inner_x2.stl");
    rotate([0, 0, 180]) translate([0, 145.0, 18.0]) rotate([180, 0, 0]) import("stl/04a1_xl_rail_inner_x2.stl");
    translate([0, 249.0, 0]) import("stl/04a2_xl_rail_outer_x2.stl");
    rotate([0, 0, 180]) translate([0, 249.0, 0]) import("stl/04a2_xl_rail_outer_x2.stl");
}

// 4× 04d Perimeter 608ZZ Stabilizer Roller Pods + 4× chrome 608ZZ bearings at (±152, ±152)
module roller_pod_q1() {
    color(c_slate) translate([101.6, 152.0, 0]) import("stl/04d_xl_perimeter_roller_pod_x4.stl");
    color(c_silver)
        translate([152.0, 152.0, 29.05])
        rotate([0, 0, -45])
        rotate([90, 0, 0])
        difference() {
            cylinder(h=7.0, r=11.0, center=true, $fn=36);
            cylinder(h=9.0, r=4.0, center=true, $fn=24);
        }
}
roller_pod_q1();
mirror([1, 0, 0]) roller_pod_q1();
rotate([0, 0, 180]) roller_pod_q1();
rotate([0, 0, 180]) mirror([1, 0, 0]) roller_pod_q1();

// 04b -Y Coaxial Planetary NEMA 17 Tower & 04c +Y Idler Tower (inner faces Y = ±300)
color(c_slate) {
    translate([0, -310.0, 96.6]) rotate([-90, 0, 0]) import("stl/04b_xl_tower_stepper_pg.stl");
    translate([0, 314.0, 94.6]) rotate([90, 0, 0]) import("stl/04c_xl_tower_idler.stl");
}

// 14_xl Bolted Rear Support Cradle & Trim Collar for Coaxial Planetary NEMA 17
color(c_titanium)
    translate([0, -310.2, pivot_z])
    rotate([90, 0, 0])
    import("stl/14_xl_nema17_rear_collar.stl");

// Realistic Coaxial All-Metal Planetary-Geared NEMA 17 (17HS19-1684S-PG10: 42.3×42.3×78 mm + Ø8 mm D-shaft!)
translate([0, -310.0, pivot_z]) {
    // Machined aluminum planetary gearbox stage (30 mm)
    color(c_silver) translate([0, -15.0, 0]) cube([42.0, 30.0, 42.0], center=true);
    // Matte black NEMA 17 stator body (36 mm) + brushed rear endbell (12 mm)
    color(c_phone) translate([0, -48.0, 0]) cube([42.0, 36.0, 42.0], center=true);
    color(c_silver) translate([0, -72.0, 0]) cube([41.6, 12.0, 41.6], center=true);
    // Hardened Ø8 mm steel planetary output shaft passing through 608ZZ into clamping hub
    color(c_silver) rotate([-90, 0, 0]) cylinder(h=22.0, r=4.0, $fn=32);
}

// Realistic KW11-3Z 15.0° Home Microswitch seated in -Y tower pocket at (-34, -286.7, 108.5)
translate([-34.0, -286.7, 108.5]) {
    color(c_phone) cube([20.0, 6.5, 10.6], center=true);
    color(c_teal) translate([-4.0, 0, 6.4]) rotate([0, -14, 0]) cube([14.0, 3.6, 0.8], center=true);
    color(c_brass) for (tx = [-6.5, 0.0, 6.5]) translate([tx, 0, -7.2]) cube([1.6, 3.2, 4.2], center=true);
}

module one_arm_drive() {
    translate([-66.0, 0, 0]) import("stl/05a_xl_yoke_arm_inner.stl");
    translate([-215.0, 0, 10.0]) rotate([180, 0, 0]) import("stl/05b_xl_arm_mid_x2.stl");
    translate([-341.5, 0, -2.5]) rotate([90, 0, 0]) translate([0, 0, -17.0]) import("stl/05c_xl_arm_tip_x2.stl");
}

module one_arm_idler() {
    translate([-69.5, 0, 0]) import("stl/05a2_xl_arm_hub_idler.stl");
    translate([-215.0, 0, 10.0]) rotate([180, 0, 0]) import("stl/05b_xl_arm_mid_x2.stl");
    translate([-341.5, 0, -2.5]) rotate([90, 0, 0]) translate([0, 0, -17.0]) import("stl/05c_xl_arm_tip_x2.stl");
}

// Swinging 415mm Coaxial Planetary-Driven U-Yoke + 3-Piece Crossbar + Landscape iPhone 17 Pro!
translate([0, 0, pivot_z])
rotate([0, elev, 0])
translate([0, 0, -pivot_z]) {
    // 05d2 +Y Idler Pivot Spacer (Anodized Studio Teal)
    color(c_teal)
        translate([0, 273.8, pivot_z]) rotate([-90, 0, 0]) import("stl/05d2_xl_spacer_idler_26mm.stl");

    // 3-Piece Modular 415mm U-Yoke Arms (Satin Titanium)
    color(c_titanium) {
        translate([0, -263.6, pivot_z]) rotate([90, 0, 0]) one_arm_drive();
        translate([0, 263.6, pivot_z]) rotate([-90, 0, 0]) one_arm_idler();
    }

    // 3-Piece Crossbar (Dark Slate)
    color(c_slate) {
        translate([-(arm_r + 10.2), 0, pivot_z]) rotate([0, 0, 90]) rotate([90, 0, 0])
            import("stl/05g_xl_crossbar_center.stl");
        translate([-(arm_r + 10.2), 0, pivot_z]) rotate([0, 0, 90]) rotate([90, 0, 0])
            translate([0, 0, 10]) rotate([180, 0, 0]) translate([170.0, 0, 0])
            import("stl/05h_xl_crossbar_end_x2.stl");
        translate([-(arm_r + 10.2), 0, pivot_z]) rotate([0, 0, 90]) rotate([90, 0, 0])
            rotate([0, 0, 180]) translate([0, 0, 10]) rotate([180, 0, 0]) translate([170.0, 0, 0])
            import("stl/05h_xl_crossbar_end_x2.stl");
    }

    // 06_xl Rotatable Landscape iPhone Cradle (Matte Charcoal)
    color(c_charcoal)
        translate([-(arm_r - 0.2), 0, pivot_z]) rotate([0, 0, 90]) rotate([90, 0, 0])
        import("stl/06_xl_iphone_cradle_landscape.stl");

    // 11_xl Wide-Stance Coaxial Optical LED Halo (Studio Teal)
    color(c_teal)
        translate([-(arm_r - 34.5), 0, pivot_z]) rotate([0, 0, -90]) rotate([90, 0, 0])
        import("stl/11_xl_optical_led_ring_mount.stl");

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
    translate([0, 0, 46.5])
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
