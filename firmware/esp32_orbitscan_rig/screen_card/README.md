<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Start picture and font for the color screen

The color screen of the rig (from a Creality Ender 3 V2) keeps its start picture and its font in its own memory. A
memory card replaces them, so the screen starts with OrbitScan instead of the Creality logo and gets a font that is
easier to read. The rig also works without this step.

These files are only for the **DACAI** version of the screen. Its circuit board has a large chip marked `F1C100s`.

| File | What it is |
| :--- | :--- |
| `image/0.jpg` | Start picture, 480 × 272, turned on its side because that is how the screen stores it |
| `truefont/font.ttf` | Ubuntu Mono with the letters the rig needs. Its licence is in `truefont/LICENCE.txt` |

Both files are made by `tools/generate_screen_art.py card`.

## Put them on the screen

1. Download the folder [`private`](https://github.com/mriscoc/Ender3V2S1/tree/Ender3V2S1-Released/display%20assets/stock)
   with the original files of the screen, and keep a copy. It is the way back.
2. Replace `private/image/0.jpg` and `private/truefont/font.ttf` with the files from here.
3. Take a microSD card of 8 GB or less (MBR, FAT32) and copy the folder `private` to it. Nothing else may be on the
   card.
4. Turn the rig off, put the card into the slot on the back of the screen, and turn the rig on.
5. Wait until the screen changes from blue to orange. Do not turn it off before that.
6. Turn the rig off, take the card out, and turn the rig on again.
