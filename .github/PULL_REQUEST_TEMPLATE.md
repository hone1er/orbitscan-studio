## Summary

<!-- Describe what this PR changes and why. Link any related issues (e.g. Fixes #123). -->

## Type of Change

- [ ] Bug fix
- [ ] New feature
- [ ] AI Mesh-to-CAD / MCP / Extensions & Pipelines
- [ ] Security hardening
- [ ] Hardware / CAD (`cad/`) or ESP32 Firmware (`firmware/`)
- [ ] Documentation / OSS governance

## Testing & Verification

- [ ] `ruff check backend tests cad tools extensions docs/wiring bin` passes with zero errors
- [ ] `pytest -v` passes locally (including `tests/test_oss_hygiene.py`)
- [ ] Inline frontend/viewer JS syntax checked with `node --check` (if HTML/JS modified)
- [ ] CAD generator & `.3mf` plate checks pass with `"status": "PASS"` and `0.000 mm³` collision (if `cad/` modified: `generate_motorized_rig.py`, `generate_autorig_xl.py`, `generate_lazy_susan.py`, and/or `build_print_plates.py`)

## Privacy, Security & License Checklist

- [ ] Zero personal absolute home paths, private hostnames, hardcoded LAN IPs, Wi-Fi passwords, API keys, `.env`, `.certs/`, or `scans/` files in diff
- [ ] All new source files include the required `SPDX-License-Identifier` header (`AGPL-3.0-or-later` for software/firmware; `CERN-OHL-S-2.0` for `cad/` & `docs/wiring/`)
- [ ] Any new environment variables are documented in `.env.example`
- [ ] All relative Markdown links resolve cleanly
- [ ] I agree that software/firmware contributions are licensed under **AGPL-3.0-or-later** (`LICENSE`) and hardware/CAD contributions under **CERN-OHL-S v2.0** (`HARDWARE_LICENSE`)
