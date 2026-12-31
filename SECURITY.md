# Security Policy

## Supported Versions

Security fixes are actively maintained on the latest `0.2.x` release line:

| Version | Supported |
|---|---|
| `0.2.x` | Yes |
| `< 0.2` (including the former `3.0.0-alpha` pre-releases) | No |

---

## Security Architecture & Deployment Model

OrbitScan Studio is designed as a **local-first, LAN/USB-C hosted 3D scanning workstation** running on your Mac (or Linux host) alongside your iPhone and an optional ESP32 motorized turntable on your trusted local network.

### Built-In Protections

1. **Local TLS (HTTPS by Default), USB-C Tether Privacy & Host Allowlist:**
   - Automatically generates a local self-signed leaf TLS server certificate (`ca=False`, `ExtendedKeyUsage: serverAuth`, atomic `0600` private key file creation) in `.certs/` (excluded from Git), dynamically including detected LAN and Apple USB-C link-local IPs in SANs.
   - `TrustedHostMiddleware` restricts HTTP `Host` headers to `localhost`, `127.0.0.1`, `::1`, detected LAN/USB-C IPs, mDNS hostname, and `ORBITSCAN_ALLOWED_HOSTS` (mitigating DNS rebinding even when `ORBITSCAN_NO_TLS=1`).
   - macOS/Linux `usbmuxd` probing (`backend/tls_certs.py`) reports only boolean availability/connection state — **never** device UDIDs, serial numbers, or personal names.
2. **Optional Shared-Secret API Authentication (`ORBITSCAN_API_TOKEN`):**
   - Open on your local LAN by default for frictionless bench setup.
   - When `ORBITSCAN_API_TOKEN` is set in `.env`, browser sessions authenticate via `POST /api/auth/session` (setting an `HttpOnly; SameSite=Strict` `orbitscan_session` cookie validated with UTF-8 constant-time `hmac.compare_digest`), and API/rig clients may supply `X-OrbitScan-Token` or `Authorization: Bearer <token>`.
   - Raw `ORBITSCAN_API_TOKEN` values are **never** accepted in URL query strings (`?token=`), keeping credentials out of HTTP access logs. Remote slicer handoffs may mint short-lived (120 s) domain-separated HMAC-SHA256 signed query parameters (`dl_exp`, `dl_sig`) strictly scoped to `GET`/`HEAD` single-plate `.3mf` kit and calibration-mat downloads (`Cache-Control: private, no-store`, excluding `plate=all`, `.zip` bundles, and all other routes). `GET /api/config/public` and `GET /api/health` remain accessible for bootstrap.
3. **AI Mesh-to-CAD Agent, Connectors & Code-Execution Isolation (`backend/cad_agent.py`, `backend/cad_adapters.py`):**
   - **Loopback / Token Gate:** Every `POST /api/cad-agent/*` endpoint (`/config`, `/execution-consent`, `/test-connection`, `/analyze/{scan_id}`, `/run`, and the job `/reply`, `/request-changes` and `/cancel` routes), plus opening a print kit or a project's model in a slicer (`POST /api/printers/kits/{variant}/open-in-slicer`, `POST /api/sessions/{id}/open-in-slicer`), returns **HTTP `403`** unless the direct socket peer (`request.client.host`, ignoring `X-Forwarded-For` / `X-Real-IP`) is loopback (`127.0.0.1` / `::1`) OR `ORBITSCAN_API_TOKEN` is configured and authenticated. All gated POST routes strictly require JSON bodies (`HTTP 415` otherwise). Launching a local slicer subprocess on the Studio computer via `POST /api/printers/kits/{variant}/open-in-slicer` or `POST /api/calibration-mat/open-in-slicer` is restricted to loopback clients (`127.0.0.1` / `::1`); remote browsers receive a signed `deep_link` handoff instead.
   - **Official Google Gemini API Pinning:** The `google_gemini` provider strictly enforces `https://generativelanguage.googleapis.com/v1beta` with `x-goog-api-key` and rejects non-official hosts, proxy endpoints, or unofficial OAuth/cookie endpoints (`HTTP 400`).
   - **No Executables Over HTTP:** Executable paths and custom CLI/MCP commands (`custom_cli`, `custom_mcp`, `freecadcmd`, `openscad`, `ORBITSCAN_T3_BIN`, `ORBITSCAN_CLAUDE_BIN`, `ORBITSCAN_OPENCODE_BIN`) are **never accepted in HTTP POST payloads** (`HTTP 400`). They may only be configured via local environment variables or a local `0600` config file.
   - **Opt-In Code & Agent Execution:** Off by default. It is enabled either by clicking **Allow Local Agent Runs** in Studio (`POST /api/cad-agent/execution-consent`, which needs an explicit risk acknowledgement and is saved in the local `0600` config) or by setting `ORBITSCAN_ALLOW_CAD_CODE_EXEC=1`. Setting it to `0` blocks CAD jobs from running local code or agents and disables the button. Exception: **Test Connection** still runs a short Claude Code or OpenCode check, and replies to an existing T3 Code thread are still sent. When enabled, model-generated Python CAD code (`build123d` / `CadQuery` / headless `FreeCAD`) runs in a separate subprocess (never `exec()` in-process) with `cwd` set to `scans/<id>/cad_job/`, a stripped environment (zero `*_API_KEY`, `*_TOKEN`, `*_SECRET`, or `ORBITSCAN_*` variables), a strict timeout, and a POSIX `RLIMIT_CPU` cap. Local agent CLIs (**Claude Code**, **OpenCode**, **T3 Code**) start in the repo folder with a stripped environment and a job time limit, but no CPU cap. Neither is an OS-level sandbox: they run as your user and can read and change your files. Output files are checked with symlink-safe `ensure_within_dir` validation.
   - **OpenSCAD Sandboxing:** Runs with `shell=False`, `cwd` confined to the job directory, fixed `-o` output path, timeout, and static rejection of `import`/`include`/`use`/`surface` referencing absolute paths or `..` (including named `file=` arguments).
   - **API Key Hygiene:** Saved atomically (`0600`) in `scans/_cad_agent_config.json` (gitignored), never echoed in `GET` responses (masked `api_key_hint` only), and automatically cleared whenever `base_url` or `ai_provider` changes so a stored key can never be redirected to a different host. Cloud base URLs require `https://` and block loopback; `/api/cad-agent/local-models` probes only fixed `127.0.0.1` Ollama / LM Studio endpoints.
   - **DoS & Path Bounds:** HTTP mesh paths are confined with `ensure_within_dir(SCANS_DIR)`, mesh size/face count, `sample_count`, and `num_slices` are strictly capped, and at most one concurrent agent job runs at a time.
4. **WebSocket Origin Validation & Connection Caps:** `/ws/{session_id}` validates browser `Origin` headers against the server host and `ORBITSCAN_CORS_ORIGINS` (blocking cross-site WebSocket hijacking) and enforces bounded concurrency caps on WebSocket and SSE subscribers.
5. **ESP32 Rig Security & Hardware Interlocks (`ORBITSCAN_RIG_TOKEN`):**
   - `ORBITSCAN_RIG_TOKEN` is sent **only** to the verified `ORBITSCAN_RIG_HOST` rig—never broadcast during `/24` LAN discovery sweeps or sent to unverified hosts.
   - The ESP32 AutoRig firmware uses a hardware-TRNG (`esp_random()`) WPA2 SoftAP password persisted in NVS, enters `OrbitScan-Rig-Setup` **only** on first boot or when holding `GPIO 27` during boot (`≥ 2 s`), enforces `Content-Type: application/json` CSRF checks, requires `confirm_hardware: true` on hardware drive/direction changes, locks unhomed stepper arm moves (`HTTP 409`), and keeps `POST /stop` open as an unauthenticated e-stop.
   - **Pairing a phone at the rig:** A rig with a color screen can show a QR code that signs a phone in to Studio, so whoever can reach its knob can let a phone in. Studio only makes such a code for a rig that its owner has allowed: the first rig that the owner connects, or one with **Allow pairing a phone with a code on it** switched on in the rig card. A paired phone cannot switch that on. A phone that is paired this way has the same rights as any other paired phone (no local CAD or agent runs unless you allow them for it), and you can revoke it. The code works once and for two minutes, and a newer one replaces it. It also stops working as soon as you switch that off or disconnect the rig. On its way to the rig it is sealed for the key of that rig (X25519, SHA-256, ChaCha20-Poly1305), so nobody can read it on the network, and something that only pretends to be the rig gets no code.
   - **Limits of that:** Studio learns the key of the rig at the moment you allow it, so do that on a network you trust. The seal keeps the code secret, but it does not prove who sent it: without `ORBITSCAN_RIG_TOKEN`, anyone on your network can control the rig, and that includes what its screen shows.
6. **Strict Path-Traversal, SSRF, Slicer & Extension Defenses:** All file/artifact routes enforce `Path.resolve().is_relative_to(...)`; extension artifact proxies allowlist safe MIME types and force `Content-Disposition: attachment` + `Content-Security-Policy: sandbox` + `X-Content-Type-Options: nosniff`; outbound webhooks and extension URLs block non-HTTP schemes and cloud metadata IPs (`169.254.169.254`); `extensions/bambu_studio/` binds to `127.0.0.1` and launches only allowlisted local slicer binaries (`shell=False`); uploads enforce extension allow-lists and chunked caps (`ORBITSCAN_MAX_UPLOAD_MB`); subprocesses never use `shell=True`.

### Recommended Hardening for Shared Networks

- **Do not expose port `8443` directly to the public internet.** If you need remote access, place OrbitScan Studio behind a private VPN (e.g., Tailscale or WireGuard).
- On shared studio/makerspace Wi-Fi networks, set both `ORBITSCAN_API_TOKEN` and `ORBITSCAN_RIG_TOKEN` to high-entropy random tokens (`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`).
- If people use the rig who should not get into your Studio, switch off **Allow pairing a phone with a code on it** in the rig card.
- Set `ORBITSCAN_ALLOW_CAD_CODE_EXEC=0` in `.env` to block CAD jobs from running local code or agents, unless you intentionally want to run LLM-generated Python CAD scripts or local agent CLIs.
- Never commit `.env`, `.certs/`, `scans/`, or `firmware/esp32_orbitscan_rig/include/secrets.h`.

---

## Reporting a Vulnerability

If you discover a security vulnerability in OrbitScan Studio, the ESP32 firmware, or the companion `orbitscan-ios` app:

1. **Please do NOT open a public GitHub issue** with exploit details.
2. Use **GitHub Private Vulnerability Reporting** (*Security → Advisories → Report a vulnerability*) on this repository.
3. Include:
   - Affected component (`backend/`, `frontend/`, `firmware/`, `extensions/`, `orbitscan-ios`, etc.) and version
   - Steps to reproduce or minimal proof-of-concept
   - Estimated impact and any suggested remediation

We aim to acknowledge reports within **72 hours** and provide a coordinated fix and disclosure timeline as quickly as possible.
