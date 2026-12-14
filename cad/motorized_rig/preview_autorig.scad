// SPDX-License-Identifier: CERN-OHL-S-2.0
// Exact assembled 3D Studio CMF preview of OrbitScan AutoRig v3.0 — Studio Edition
// Cohesive commercial desktop scanner palette:
//   - Matte Obsidian Charcoal (#1E232B) chassis, towers & electronics enclosure
//   - Satin Titanium Gray (#5A6577) gimbal arms, pinion cowling, pod lid & servo rear cap
//   - Matte Ceramic Off-White (#E6EAF0) precision geared scan platter
//   - Anodized Studio Teal (#0EA5B7) subtle accent clips, idler spacer & optical halo rim
$fn = 64;

elev = 32;
arm_r = 195;
pivot_z = 88;

// Palette
c_charcoal = [0.15, 0.17, 0.21];
c_slate    = [0.22, 0.25, 0.30];
c_titanium = [0.46, 0.50, 0.57];
c_silver   = [0.68, 0.72, 0.78];
c_platter  = [0.89, 0.91, 0.94];
c_teal     = [0.06, 0.64, 0.72];
c_brass    = [0.78, 0.62, 0.28];
c_phone    = [0.10, 0.11, 0.14];
c_lens     = [0.04, 0.05, 0.07];

// 01 Elevated Pedestal Base (Matte Obsidian Charcoal)
color(c_charcoal)
    import("stl/01_pedestal_base.stl");

// 01b Bolt-on Stepper Bridge Plate (Dark Slate)
color(c_slate)
    translate([98.35, 0, 24])
    import("stl/01b_stepper_bridge_plate.stl");

// 03a 16T Involute Stepper Pinion (Brass-Gold engineering accent tucked under shroud)
color(c_brass)
    translate([98.35, 0, 27.6])
    rotate([0, 0, 180/16])
    import("stl/03a_pinion_16t_28byj48.stl");

// 13 NEW v3.0 Curved Pinion & Motor-Bay Safety Shroud (Satin Titanium)
color(c_titanium)
    translate([106.85, 0, 39.4])
    rotate([180, 0, 0])
    import("stl/13_pinion_gear_shroud.stl");

// 02 Geared Platter in assembled position (Matte Ceramic Off-White)
color(c_platter)
    translate([0, 0, 44])
    rotate([180, 0, 0])
    import("stl/02_geared_platter.stl");

// 04a Left (-Y) & Right (+Y) Sculpted Outrigger Rails (Matte Obsidian Charcoal)
color(c_charcoal) {
    translate([0, 0, 18]) rotate([180, 0, 0]) import("stl/04a_outrigger_rail_left.stl");
    translate([0, 0, 18]) rotate([180, 0, 0]) import("stl/04a_outrigger_rail_right.stl");
}

// 04b -Y Sculpted Arch Servo Tower & 04c +Y Sculpted Arch Idler Tower (Dark Slate)
color(c_slate) {
    rotate([-90, 0, 0]) translate([0, -114, -164]) import("stl/04b_tower_servo.stl");
    rotate([90, 0, 0]) translate([0, 18, -164]) import("stl/04c_tower_idler.stl");
}

// 14 NEW v3.0 Sculpted Rear Servo Beauty Cap on -Y Tower (Satin Titanium)
color(c_titanium)
    translate([10.0, -198.5, pivot_z])
    rotate([90, 0, 0])
    rotate([0, 180, 0])
    import("stl/14_servo_rear_cap.stl");

// 07 Bolt-on Electronics Pod (Matte Obsidian Charcoal)
color(c_charcoal)
    translate([134.5, 0, 0])
    import("stl/07_electronics_pod.stl");

// 12 NEW v3.0 Flush Chamfered Louvered Electronics Pod Lid (Satin Titanium)
color(c_titanium)
    translate([169.5, 0, 26.7])
    rotate([180, 0, 0])
    import("stl/12_electronics_pod_lid.stl");

// Physical Ø12mm Start Scan Momentary Push Button seated in lid bezel at (169.5, -10.5, 26.7)
translate([169.5, -10.5, 26.7]) {
    // Satin silver M12 panel-mount bezel ring seated into the 45° chamfered recess
    color(c_silver)
        translate([0, 0, -1.2])
        cylinder(h=1.7, r1=6.0, r2=7.4, $fn=48);
    // Tactile Anodized Studio Teal Start-Scan plunger cap with chamfered top edge
    color(c_teal) {
        translate([0, 0, 0.4])
            cylinder(h=2.0, r=5.3, $fn=48);
        translate([0, 0, 2.4])
            cylinder(h=0.7, r1=5.3, r2=4.5, $fn=48);
    }
}

// Swinging Dual-Supported Sculpted U-Yoke + Crossbar + Cradle + Optical Halo + iPhone 17 Pro mockup at +32°!
translate([0, 0, pivot_z])
rotate([0, elev, 0])
translate([0, 0, -pivot_z]) {
    // 05a & 05b Tapered Sculpted Gimbal Arms (Satin Titanium)
    color(c_titanium) {
        translate([0, -138, pivot_z]) rotate([-90, 0, 0]) import("stl/05a_yoke_arm_servo.stl");
        translate([0, 138, pivot_z]) rotate([90, 0, 0]) import("stl/05b_yoke_arm_idler.stl");
    }
    // 05d 8mm Idler Bearing Spacer (Anodized Studio Teal Accent)
    color(c_teal)
        translate([0, 138, pivot_z]) rotate([-90, 0, 0]) import("stl/05d_idler_spacer_8mm.stl");

    // 05c Half-Lap Crossbar (Dark Slate)
    color(c_slate) {
        translate([-(arm_r + 10), 0, pivot_z]) rotate([0, 0, 90]) rotate([90, 0, 0]) import("stl/05c_yoke_crossbar_half_x2.stl");
        translate([-(arm_r + 10), 0, pivot_z]) rotate([0, 0, 90]) rotate([90, 0, 0]) translate([0, 0, 10]) rotate([0, 180, 0]) import("stl/05c_yoke_crossbar_half_x2.stl");
    }

    // 06 Bespoke Universal iPhone Cradle (Matte Charcoal)
    color(c_charcoal)
        translate([-arm_r, 0, pivot_z]) rotate([0, 0, 90]) rotate([90, 0, 0]) import("stl/06_iphone_cradle_magsafe.stl");

    // 11 Sculpted Coaxial 4-LED Photometric Stereo & Ring-Light Halo (Anodized Studio Teal Accent)
    color(c_teal)
        translate([-168.5, 0, pivot_z]) rotate([0, 0, -90]) rotate([90, 0, 0]) import("stl/11_optical_led_ring_mount.stl");

    // Realistic iPhone 17 Pro Reference Silhouette seated inside Cradle (for Studio scale preview)
    translate([-arm_r + 10.2, 0, pivot_z - 45]) {
        color(c_phone)
            cube([9.5, 76.0, 152.0], center=true);
        // Rear camera plateau facing +X (toward platter!)
        color(c_slate)
            translate([5.2, 16, 46])
            cube([2.4, 34.0, 34.0], center=true);
        color(c_lens) {
            translate([6.8, 24, 54]) rotate([0, 90, 0]) cylinder(h=2.0, r=6.2, center=true);
            translate([6.8, 24, 38]) rotate([0, 90, 0]) cylinder(h=2.0, r=6.2, center=true);
            translate([6.8, 8, 46]) rotate([0, 90, 0]) cylinder(h=2.0, r=6.2, center=true);
        }
    }
}
