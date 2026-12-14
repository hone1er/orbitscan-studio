## Summary

<!-- Describe what this PR changes and why. Link any related issues (e.g. Fixes #123). -->

## Type of Change

- [ ] Bug fix
- [ ] New feature
- [ ] Security hardening
- [ ] Hardware / CAD (`cad/`) or ESP32 Firmware (`firmware/`)
- [ ] Documentation / OSS governance

## Testing & Verification

- [ ] `pytest -v` passes locally
- [ ] `ruff check backend tests cad tools extensions docs/wiring bin` passes with zero warnings
- [ ] Inline frontend JS checked with `node --check` (if `frontend/` modified)
- [ ] `python cad/motorized_rig/generate_motorized_rig.py` returns `"status": "PASS"` with `0.000 mm³` collision (if `cad/` modified)

## Privacy, Security & License Checklist

- [ ] Zero personal absolute home paths, private hostnames, hardcoded LAN IPs, Wi-Fi passwords, or API tokens in diff
- [ ] Any new environment variables are documented in `.env.example`
- [ ] I agree that software/firmware contributions are licensed under **AGPL-3.0-or-later** (`LICENSE`) and hardware/CAD contributions under **CERN-OHL-S v2.0** (`HARDWARE_LICENSE`)
