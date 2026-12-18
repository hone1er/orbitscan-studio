# Print kits

Six kits, packed as `.3mf` plates for a 220 × 220 mm bed. No supports. Each folder has a guide with print settings and assembly steps.

| Kit | Status | Plates | Pieces | Filament | Guide |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **Manual Upgradable Lazy Susan, Standard (202 mm)** | Checked in simulation, not yet built | 8 | 19 | 934 g | [`compact_manual_zero_hw/PRINT_GUIDE.md`](compact_manual_zero_hw/PRINT_GUIDE.md) |
| **Manual Upgradable Lazy Susan, XL (520 mm)** | Checked in simulation, not yet built | 22 | 50 | 2920 g | [`xl_manual_zero_hw/PRINT_GUIDE.md`](xl_manual_zero_hw/PRINT_GUIDE.md) |
| **Full Motorized Lazy Susan, Standard (202 mm)** | Motors not yet tested on real hardware | 9 | 28 | 1202 g | [`compact_motorized/PRINT_GUIDE.md`](compact_motorized/PRINT_GUIDE.md) |
| **Full Motorized Lazy Susan, XL (520 mm)** | Motors not yet tested on real hardware | 24 | 61 | 3310 g | [`xl_motorized/PRINT_GUIDE.md`](xl_motorized/PRINT_GUIDE.md) |
| **Motor Upgrade for the Manual Lazy Susan, Standard (202 mm)** | Motors not yet tested on real hardware | 2 | 10 | 280 g | [`compact_upgrade/PRINT_GUIDE.md`](compact_upgrade/PRINT_GUIDE.md) |
| **Motor Upgrade for the Manual Lazy Susan, XL (520 mm)** | Motors not yet tested on real hardware | 3 | 11 | 390 g | [`xl_upgrade/PRINT_GUIDE.md`](xl_upgrade/PRINT_GUIDE.md) |

- **Manual Upgradable:** a complete hand-turned build. Nothing to buy. You can add motors later.
- **Full Motorized:** a complete motorized build from nothing. You also buy the motors and electronics.
- **Upgrade:** only the extra printed parts that motorize a finished manual build of the same size.

Each `.3mf` file is one plate. Print every plate in the folder to get the whole kit.

## Two-color platter with built-in markers

The plates here are single-color, for use with a paper calibration mat. With a multi-material printer you can print the ArUco markers into the platter instead: in OrbitScan Studio, open **Print Rig** and turn on **Built-In Multi-Color ArUco Platter**. It replaces `02_geared_platter.stl` (standard) or the eight `02b` rim wedges (XL) in the manual and full motorized kits. Not yet test-printed.

## Other printer sizes

OrbitScan Studio packs any kit for your printer under **Print Rig**. From the command line:

```bash
.venv/bin/python cad/build_print_plates.py --variant xl_manual_zero_hw --bed 325x320 --out /tmp/xl_manual
```
