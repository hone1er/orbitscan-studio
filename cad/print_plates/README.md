# OrbitScan Studio — Ready-to-Print Multi-Plate `.3mf` Bundles

Every folder below contains pre-filtered, pre-duplicated (`×2`/`×4`/`×8`), support-free **`.3mf` build plates** packed for a universal **`220 × 220 mm`** bed (fits Ender-3, Prusa MK4/Core One, Bambu A1/P1S/X1C/H2D/H2C, Voron, and more).

**How to print:** Pick your version below → open `plate_01.3mf`, `plate_02.3mf`, … in **Bambu Studio, OrcaSlicer, PrusaSlicer, or Cura** → click **Slice & Print** (zero supports needed).

| Version | Status | Plates (`220×220`) | Pieces | Est. PLA | Open Folder |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **AutoRig Compact — $0 HW Manual Test Unit (Upgradeable to Motorized!)** | WIP · Untested HW | `7` | `17` | `882.0 g` | [`compact_manual_zero_hw/PRINT_GUIDE.md`](compact_manual_zero_hw/PRINT_GUIDE.md) |
| **Manual Lazy Susan ($0 Hardware · 100% Printable)** | Ready Now | `3` | `5` | `170.1 g` | [`lazy_susan_zero_hw/PRINT_GUIDE.md`](lazy_susan_zero_hw/PRINT_GUIDE.md) |
| **Manual Lazy Susan (608ZZ Bearing + 6mm BBs)** | Ready Now | `3` | `4` | `164.0 g` | [`lazy_susan_bearing/PRINT_GUIDE.md`](lazy_susan_bearing/PRINT_GUIDE.md) |
| **AutoRig Compact (202 mm · Standard 28BYJ-48 + Servo)** | WIP · Untested HW | `7` | `21` | `974.3 g` | [`compact_standard/PRINT_GUIDE.md`](compact_standard/PRINT_GUIDE.md) |
| **AutoRig Compact (202 mm · Silent Pro NEMA 17 + TMC2209)** | WIP · Untested HW | `7` | `23` | `1028.3 g` | [`compact_silent_pro/PRINT_GUIDE.md`](compact_silent_pro/PRINT_GUIDE.md) |
| **AutoRig XL (450 mm · 28BYJ-48 Turntable + Planetary NEMA 17 Elev)** | WIP · Untested HW | `19` | `40` | `2321.1 g` | [`xl_standard/PRINT_GUIDE.md`](xl_standard/PRINT_GUIDE.md) |
| **AutoRig XL (450 mm · Dual-TMC2209 NEMA 17 + Planetary Elev)** | WIP · Untested HW | `19` | `42` | `2375.2 g` | [`xl_dual_stepper/PRINT_GUIDE.md`](xl_dual_stepper/PRINT_GUIDE.md) |

## Have a Larger Printer Bed? (Fewer Plates!)

Pack any version specifically for your printer's bed size (e.g., **Bambu Lab H2D / H2C `325×320 mm`** or **P1S / X1C `256×256 mm`**) directly from the OrbitScan Studio UI (**Connections → Target 3D Printer → 1-Click Print Kits**) or via CLI:

```bash
# Example: pack AutoRig XL Dual-Stepper for a Bambu H2D/H2C (325x320 mm)
.venv/bin/python cad/build_print_plates.py --variant xl_dual_stepper --bed 325x320 --out /tmp/xl_h2d_plates
```
