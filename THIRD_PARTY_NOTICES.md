<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Third-Party Notices

OrbitScan Studio ships the third-party software listed here. Each item keeps its own license, which is separate from the project's `LICENSE` and `HARDWARE_LICENSE`.

## three.js 0.170.0

- **Used for:** the 3D previews in `frontend/index.html`. The files are bundled so the previews work with no internet connection.
- **Location:** `frontend/assets/vendor/three/`
- **License:** MIT, Copyright © 2010-2024 three.js authors. Full text: [`frontend/assets/vendor/three/LICENSE`](frontend/assets/vendor/three/LICENSE)
- **Source:** <https://registry.npmjs.org/three/-/three-0.170.0.tgz>
- **Package integrity:** `sha512-FQK+LEpYc0fBD+J8g6oSEyyNzjp+Q7Ks1C568WWaoMRLW+TkNNWmenWeGgJjV105Gd+p/2ql1ZcjYvNiPZBhuQ==`

The files are unmodified copies from that package:

| Bundled file | File in the npm package | SHA-256 |
| --- | --- | --- |
| `three.module.min.js` | `build/three.module.min.js` | `08fd7545d13d2c7fb65ab691530a802dafefd638596501854f267d0fb13c39e7` |
| `addons/controls/OrbitControls.js` | `examples/jsm/controls/OrbitControls.js` | `80efaadea4f8a636a65fb0bd08bfef62f3d93a0bb94e2e7500f23176c5c07f4e` |
| `addons/loaders/STLLoader.js` | `examples/jsm/loaders/STLLoader.js` | `a0a83c88b269c94e25b690fae770d350c4728c81853195186976be7af0f8a3b3` |
| `LICENSE` | `LICENSE` | `4c40a1ef62450b857c3b2aaf294936304cd552d965fbcd9d32d4c5bcf4ba4454` |

To update, replace these files with the ones from the new package, then update the version, integrity and SHA-256 values above. `tests/test_offline_frontend_assets.py` checks that they match.

## Ubuntu Mono (modified)

- **Used for:** the text on the rig's color screen, after the optional memory card step.
- **Location:** `firmware/esp32_orbitscan_rig/screen_card/truefont/font.ttf`
- **License:** Ubuntu Font Licence 1.0, Copyright 2011 Canonical Ltd. Full text: [`LICENCE.txt`](firmware/esp32_orbitscan_rig/screen_card/truefont/LICENCE.txt)
- **Source:** <https://github.com/google/fonts/tree/main/ufl/ubuntumono>
- **Changes:** only the basic letters are kept, the line height is changed, and the font is called "Ubuntu Mono derivative OrbitScan", as the licence asks. `tools/generate_screen_art.py` makes it. The letters have the original shapes.
