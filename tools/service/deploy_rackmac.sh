#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Safe one-command deploy & drain-aware restart for OrbitScan Studio on macOS / RackMac.
set -euo pipefail

REPO_DIR="${PWD}"
PORT="${ORBITSCAN_PORT:-8443}"
PORT_EXPLICIT=0
FORCE=0
SKIP_DRAIN_CHECK=0
TARGET_SHA=""
DRY_RUN=0
LABEL_OVERRIDE=""
RUN_QA=0
QA_SESSION=""

usage() {
  cat <<'EOF'
Usage: deploy_rackmac.sh [OPTIONS]

Safely deploys and restarts OrbitScan Studio with active-job drain checking,
clean launchd/process handoff, health verification, and automatic rollback.

Options:
  --repo-dir <path>      Repository directory (default: $PWD)
  --port <port>          OrbitScan Studio port (default: 8443 or .env ORBITSCAN_PORT)
  --target-sha <sha>     Deploy a specific commit/ref instead of fast-forwarding upstream
  --force                Allow restart even if drain-status reports active jobs
  --skip-drain-check     Skip drain-status check (requires --force)
  --label <label>        Override macOS LaunchAgent label
  --qa                   Run strictly read-only post-deploy QA (RAM headroom vs rackmac_m1_pro_16gb + optional session audit)
  --qa-session <path>    Path to a saved session.json (or session dir) for read-only retention audit (implies --qa)
  --dry-run              Validate repo/environment and print planned steps without changes
  -h, --help             Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo-dir)
      REPO_DIR="${2:?--repo-dir requires a value}"
      shift 2
      ;;
    --port)
      PORT="${2:?--port requires a value}"
      PORT_EXPLICIT=1
      shift 2
      ;;
    --target-sha)
      TARGET_SHA="${2:?--target-sha requires a value}"
      shift 2
      ;;
    --force)
      FORCE=1
      shift
      ;;
    --skip-drain-check)
      SKIP_DRAIN_CHECK=1
      shift
      ;;
    --label)
      LABEL_OVERRIDE="${2:?--label requires a value}"
      shift 2
      ;;
    --qa)
      RUN_QA=1
      shift
      ;;
    --qa-session)
      QA_SESSION="${2:?--qa-session requires a value}"
      RUN_QA=1
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "${SKIP_DRAIN_CHECK}" -eq 1 && "${FORCE}" -ne 1 ]]; then
  echo "ERROR: --skip-drain-check requires --force." >&2
  exit 2
fi

if [[ ! "${PORT}" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
  echo "ERROR: Invalid port: ${PORT}" >&2
  exit 2
fi

if [[ ! -d "${REPO_DIR}" ]]; then
  echo "ERROR: Repository directory does not exist: ${REPO_DIR}" >&2
  exit 1
fi

validate_qa_session_path() {
  local raw="$1"
  [[ -n "${raw}" ]] || return 0
  case "/${raw}/" in
    *"/../"*|*"/./"*)
      echo "ERROR: --qa-session rejects path traversal segments: ${raw}" >&2
      return 1
      ;;
  esac
  python3 - "${raw}" <<'PY'
import sys
from pathlib import Path

raw = sys.argv[1]
if "\x00" in raw:
    print("ERROR: --qa-session rejects null bytes.", file=sys.stderr)
    sys.exit(1)
p = Path(raw)
if ".." in p.parts:
    print(f"ERROR: --qa-session rejects traversal segment: {raw}", file=sys.stderr)
    sys.exit(1)
if p.is_symlink():
    print(f"ERROR: --qa-session rejects symlink target: {p}", file=sys.stderr)
    sys.exit(1)
for parent in p.parents:
    if parent.is_symlink() and str(parent) not in ("/var", "/tmp", "/etc"):
        print(f"ERROR: --qa-session rejects symlinked parent directory: {parent}", file=sys.stderr)
        sys.exit(1)
if not p.exists():
    print(f"ERROR: --qa-session path does not exist: {p}", file=sys.stderr)
    sys.exit(1)
target = (p / "session.json") if p.is_dir() else p
if target.is_symlink():
    print(f"ERROR: --qa-session rejects symlinked session.json: {target}", file=sys.stderr)
    sys.exit(1)
if not target.is_file():
    print(f"ERROR: --qa-session must point to a regular session.json file or directory containing one: {target}", file=sys.stderr)
    sys.exit(1)
PY
}

if [[ -n "${QA_SESSION}" ]]; then
  validate_qa_session_path "${QA_SESSION}" || exit 2
fi

REPO_DIR="$(cd "${REPO_DIR}" && pwd)"

if ! git -C "${REPO_DIR}" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "ERROR: Not a git repository: ${REPO_DIR}" >&2
  exit 1
fi

ENV_FILE="${REPO_DIR}/.env"
SCHEME="https"
if [[ -f "${ENV_FILE}" ]]; then
  if [[ "${PORT_EXPLICIT}" -eq 0 && -z "${ORBITSCAN_PORT:-}" ]]; then
    ENV_PORT="$(grep -E '^ORBITSCAN_PORT=' "${ENV_FILE}" | tail -n 1 | cut -d= -f2- | tr -d '[:space:]\"'\''' || true)"
    if [[ -n "${ENV_PORT}" ]]; then
      PORT="${ENV_PORT}"
    fi
  fi
  ENV_NO_TLS="$(grep -E '^ORBITSCAN_NO_TLS=' "${ENV_FILE}" | tail -n 1 | cut -d= -f2- | tr -d '[:space:]\"'\''' | tr '[:upper:]' '[:lower:]' || true)"
  if [[ "${ENV_NO_TLS}" == "1" || "${ENV_NO_TLS}" == "true" ]]; then
    SCHEME="http"
  fi
fi

BASE_URL="${SCHEME}://127.0.0.1:${PORT}"
UID_NUM="$(id -u)"
LA_DIR="${HOME}/Library/LaunchAgents"
LAUNCH_LABEL=""
PLIST_PATH=""

if [[ -n "${LABEL_OVERRIDE}" ]]; then
  LAUNCH_LABEL="${LABEL_OVERRIDE}"
  if [[ -f "${LA_DIR}/${LAUNCH_LABEL}.plist" ]]; then
    PLIST_PATH="${LA_DIR}/${LAUNCH_LABEL}.plist"
  fi
else
  for cand in "com.rackmac.orbitscan-studio" "com.orbitscan.studio"; do
    if [[ -f "${LA_DIR}/${cand}.plist" ]]; then
      LAUNCH_LABEL="${cand}"
      PLIST_PATH="${LA_DIR}/${cand}.plist"
      break
    fi
  done
  if [[ -z "${LAUNCH_LABEL}" ]]; then
    LAUNCH_LABEL="com.orbitscan.studio"
  fi
fi

APP_BUNDLE="/Applications/OrbitScan Studio.app"
TMP_CURL_CFG=""
cleanup_tmp() {
  if [[ -n "${TMP_CURL_CFG}" && -f "${TMP_CURL_CFG}" ]]; then
    rm -f "${TMP_CURL_CFG}"
  fi
}
trap cleanup_tmp EXIT

# Prepare a 0600 temporary curl config for optional ORBITSCAN_API_TOKEN without exposing it in argv.
prepare_auth_curl_cfg() {
  [[ -f "${ENV_FILE}" ]] || return 0
  TMP_CURL_CFG="$(mktemp /tmp/orbitscan_deploy_curl.XXXXXX)"
  chmod 600 "${TMP_CURL_CFG}"
  python3 - "${ENV_FILE}" "${TMP_CURL_CFG}" <<'PY'
import sys
from pathlib import Path

env_p, out_p = Path(sys.argv[1]), Path(sys.argv[2])
tok = ""
for raw in env_p.read_text(encoding="utf-8", errors="replace").splitlines():
    s = raw.strip()
    if s.startswith("ORBITSCAN_API_TOKEN="):
        tok = raw.split("=", 1)[1].strip().strip('"').strip("'")
if tok:
    out_p.write_text(f'header = "X-OrbitScan-Token: {tok}"\n', encoding="utf-8")
else:
    out_p.write_text("", encoding="utf-8")
PY
}

curl_local() {
  local url="$1"
  shift
  if [[ -n "${TMP_CURL_CFG}" && -s "${TMP_CURL_CFG}" ]]; then
    curl -ksS --max-time 5 -K "${TMP_CURL_CFG}" "$@" "${url}"
  else
    curl -ksS --max-time 5 "$@" "${url}"
  fi
}

listener_pid() {
  if command -v lsof >/dev/null 2>&1; then
    lsof -tiTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null | head -n 1 || true
  fi
}

parent_app_pid() {
  local pid="$1"
  [[ -n "${pid}" ]] || return 0
  local cur="${pid}"
  for _ in 1 2 3 4; do
    local ppid
    ppid="$(ps -o ppid= -p "${cur}" 2>/dev/null | tr -d '[:space:]' || true)"
    [[ -n "${ppid}" && "${ppid}" != "0" && "${ppid}" != "1" ]] || break
    local cmd
    cmd="$(ps -o command= -p "${ppid}" 2>/dev/null || true)"
    if [[ "${cmd}" == *"OrbitScan Studio.app"* ]]; then
      echo "${ppid}"
      return 0
    fi
    cur="${ppid}"
  done
}

check_drain_status() {
  local cur_pid
  cur_pid="$(listener_pid)"
  if [[ -z "${cur_pid}" ]]; then
    echo "Drain check: no active listener on port ${PORT} (service stopped)."
    return 0
  fi

  local body http_code
  body="$(mktemp /tmp/orbitscan_drain.XXXXXX)"
  http_code="$(curl_local "${BASE_URL}/api/ops/drain-status" -o "${body}" -w '%{http_code}' 2>/dev/null || echo "000")"
  local verdict
  verdict="$(python3 - "${body}" "${http_code}" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
code = sys.argv[2]
if code != "200":
    print(f"ERR:http={code}")
    sys.exit(0)
try:
    data = json.loads(p.read_text(encoding="utf-8"))
except Exception as exc:
    print(f"ERR:json={exc}")
    sys.exit(0)
safe = data.get("safe_to_restart") is True
summary = {
    "safe_to_restart": safe,
    "active_reconstructions": data.get("active_reconstructions"),
    "active_autoscans": data.get("active_autoscans"),
    "active_cad_jobs": data.get("active_cad_jobs"),
    "active_pipelines": data.get("active_pipelines"),
}
print(("OK:" if safe else "BUSY:") + json.dumps(summary))
PY
)"
  rm -f "${body}"

  case "${verdict}" in
    OK:*)
      echo "Drain check PASSED: ${verdict#OK:}"
      return 0
      ;;
    BUSY:*)
      echo "Drain check BLOCKED (active work in progress): ${verdict#BUSY:}" >&2
      if [[ "${FORCE}" -eq 1 ]]; then
        echo "WARNING: --force specified; proceeding despite active jobs." >&2
        return 0
      fi
      return 1
      ;;
    *)
      echo "Drain check FAILED (${verdict#ERR:}) on ${BASE_URL}/api/ops/drain-status." >&2
      if [[ "${FORCE}" -eq 1 ]]; then
        echo "WARNING: --force specified; proceeding despite drain check failure." >&2
        return 0
      fi
      return 1
      ;;
  esac
}

sync_dependencies() {
  local venv_py="${REPO_DIR}/.venv/bin/python"
  local venv_pip="${REPO_DIR}/.venv/bin/pip"
  if [[ ! -x "${venv_py}" ]]; then
    echo "WARNING: ${venv_py} not found; skipping Python dependency sync." >&2
    return 0
  fi

  local extras="${ORBITSCAN_EXTRAS:-}"
  if [[ -z "${extras}" && -f "${ENV_FILE}" ]]; then
    extras="$(grep -E '^ORBITSCAN_EXTRAS=' "${ENV_FILE}" | tail -n 1 | cut -d= -f2- | tr -d '[:space:]\"'\''' || true)"
  fi
  if [[ -n "${extras}" && ! "${extras}" =~ ^[A-Za-z0-9_,.-]+$ ]]; then
    echo "ERROR: Invalid ORBITSCAN_EXTRAS value: ${extras}" >&2
    return 1
  fi

  if command -v uv >/dev/null 2>&1; then
    echo "Syncing Python dependencies via uv..."
    uv pip install --python "${venv_py}" -r "${REPO_DIR}/requirements.txt"
    if [[ -d "${REPO_DIR}/tools/meshkit" ]]; then
      uv pip install --python "${venv_py}" --no-deps -e "${REPO_DIR}/tools/meshkit"
    fi
    if [[ -n "${extras}" ]]; then
      echo "Installing optional extras via uv: [${extras}]..."
      uv pip install --python "${venv_py}" -e "${REPO_DIR}[${extras}]"
    fi
  elif [[ -x "${venv_pip}" ]]; then
    echo "Syncing Python dependencies via .venv/bin/pip..."
    "${venv_pip}" install -r "${REPO_DIR}/requirements.txt"
    if [[ -d "${REPO_DIR}/tools/meshkit" ]]; then
      "${venv_pip}" install --no-deps -e "${REPO_DIR}/tools/meshkit"
    fi
    if [[ -n "${extras}" ]]; then
      echo "Installing optional extras via .venv/bin/pip: [${extras}]..."
      "${venv_pip}" install -e "${REPO_DIR}[${extras}]"
    fi
  else
    echo "WARNING: Neither uv nor .venv/bin/pip found; skipping dependency sync." >&2
  fi
}

rebuild_swift_engine_if_stale() {
  local build_timeout="${ORBITSCAN_ENGINE_BUILD_TIMEOUT_S:-120}"
  local py_bin="${REPO_DIR}/.venv/bin/python"
  if [[ ! -x "${py_bin}" ]]; then
    py_bin="$(command -v python3 || true)"
  fi
  if [[ -n "${py_bin}" && -f "${REPO_DIR}/tools/swift_engine_build.py" ]]; then
    echo "Ensuring swift-engine binary matches source tree hash..."
    "${py_bin}" "${REPO_DIR}/tools/swift_engine_build.py" --repo-dir "${REPO_DIR}" --ensure --timeout "${build_timeout}"
    return $?
  fi
  if command -v swift >/dev/null 2>&1 \
    && [ -f "${REPO_DIR}/swift-engine/Sources/OrbitScanEngine/main.swift" ] \
    && { [ ! -x "${REPO_DIR}/swift-engine/.build/release/orbitscan-engine" ] \
         || [ "${REPO_DIR}/swift-engine/Sources/OrbitScanEngine/main.swift" -nt "${REPO_DIR}/swift-engine/.build/release/orbitscan-engine" ]; }; then
    echo "Rebuilding stale swift-engine release binary..."
    (cd "${REPO_DIR}/swift-engine" && swift build -c release)
  fi
}

stop_running_service() {
  local pid app_pid
  pid="$(listener_pid)"
  app_pid="$(parent_app_pid "${pid}")"

  if [[ -n "${PLIST_PATH}" ]]; then
    echo "Unloading LaunchAgent ${LAUNCH_LABEL}..."
    launchctl bootout "gui/${UID_NUM}/${LAUNCH_LABEL}" 2>/dev/null || true
    for _ in $(seq 1 30); do
      if ! launchctl print "gui/${UID_NUM}/${LAUNCH_LABEL}" >/dev/null 2>&1; then
        break
      fi
      sleep 0.5
    done
  fi

  pid="$(listener_pid)"
  if [[ -n "${pid}" ]]; then
    echo "Sending SIGTERM to listener PID ${pid}..."
    kill -TERM "${pid}" 2>/dev/null || true
  fi
  if [[ -n "${app_pid}" ]] && kill -0 "${app_pid}" 2>/dev/null; then
    echo "Sending SIGTERM to parent OrbitScan Studio.app PID ${app_pid}..."
    kill -TERM "${app_pid}" 2>/dev/null || true
  fi

  local released=0
  for _ in $(seq 1 30); do
    if [[ -z "$(listener_pid)" ]]; then
      released=1
      break
    fi
    sleep 0.5
  done
  if [[ "${released}" -ne 1 ]]; then
    echo "ERROR: Port ${PORT} did not release within 15s (still held by PID $(listener_pid))." >&2
    return 1
  fi
  echo "Port ${PORT} released cleanly."
}

start_service() {
  if [[ -n "${PLIST_PATH}" ]]; then
    echo "Bootstrapping LaunchAgent ${LAUNCH_LABEL} (${PLIST_PATH})..."
    launchctl bootstrap "gui/${UID_NUM}" "${PLIST_PATH}"
    launchctl kickstart -k "gui/${UID_NUM}/${LAUNCH_LABEL}"
  elif [[ -d "${APP_BUNDLE}" ]]; then
    echo "No LaunchAgent plist found; falling back to ${APP_BUNDLE} via open -W (bounded check)..."
    open -W "${APP_BUNDLE}" >/dev/null 2>&1 &
  else
    echo "ERROR: No LaunchAgent plist (${LA_DIR}/${LAUNCH_LABEL}.plist) and no ${APP_BUNDLE} found." >&2
    return 1
  fi
}

verify_swift_engine_smoke() {
  local engine_bin="${REPO_DIR}/swift-engine/.build/release/orbitscan-engine"
  if [[ "$(uname -s)" != "Darwin" || ! -x "${engine_bin}" ]]; then
    return 0
  fi
  local check_out=""
  local check_rc=0
  check_out="$("${engine_bin}" --check 2>/dev/null)" || check_rc=$?
  python3 - "${check_out}" "${check_rc}" <<'PY'
import json
import sys

stdout = sys.argv[1]
rc = int(sys.argv[2])
parsed = None
for line in reversed(stdout.splitlines()):
    s = line.strip()
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                parsed = obj
                break
        except json.JSONDecodeError:
            continue

if rc != 0 or not isinstance(parsed, dict):
    print(f"ERROR: orbitscan-engine --check failed (rc={rc}).", file=sys.stderr)
    sys.exit(1)

ok = parsed.get("ok") is True or (parsed.get("ok") is None and parsed.get("supported") is True)
abi = parsed.get("abi")
metal_device = parsed.get("metal_device") or parsed.get("device") or ""
recommended_workers = parsed.get("recommended_workers")
thermal_state = parsed.get("thermal_state")
hypermesh_metal = parsed.get("hypermesh_metal_supported")
vision_masking = parsed.get("vision_masking_supported")

if not ok or abi != 2 or not isinstance(vision_masking, bool):
    print(
        f"ERROR: orbitscan-engine --check smoke gate failed "
        f"(ok={ok}, abi={abi}, vision_masking_supported={vision_masking!r}; "
        f"expected ok=True, abi=2, bool vision_masking_supported).",
        file=sys.stderr,
    )
    sys.exit(1)

print(
    "Swift engine ABI v2 + Metal smoke OK: "
    f"abi={abi} ok={ok} metal_device={metal_device!r} "
    f"recommended_workers={recommended_workers} thermal_state={thermal_state} "
    f"hypermesh_metal_supported={hypermesh_metal} "
    f"vision_masking_supported={vision_masking}"
)
PY
}

verify_live_service() {
  local old_pid="$1"
  local new_pid=""
  local healthy=0
  for _ in $(seq 1 50); do
    new_pid="$(listener_pid)"
    if [[ -n "${new_pid}" ]]; then
      if [[ -n "${old_pid}" && "${new_pid}" == "${old_pid}" ]]; then
        sleep 0.5
        continue
      fi
      local health_body health_code
      health_body="$(mktemp /tmp/orbitscan_health.XXXXXX)"
      health_code="$(curl -ksS --max-time 2 -o "${health_body}" -w '%{http_code}' "${BASE_URL}/api/health" 2>/dev/null || echo "000")"
      local ok_flag
      ok_flag="$(python3 - "${health_body}" "${health_code}" <<'PY'
import json, sys
from pathlib import Path
if sys.argv[2] != "200":
    print("no")
    sys.exit(0)
try:
    d = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print("yes" if d.get("ok") is True else "no")
except Exception:
    print("no")
PY
)"
      rm -f "${health_body}"
      if [[ "${ok_flag}" == "yes" ]]; then
        healthy=1
        break
      fi
    fi
    sleep 0.5
  done

  if [[ "${healthy}" -ne 1 ]]; then
    echo "ERROR: Service failed health verification on ${BASE_URL}/api/health (old_pid=${old_pid:-none}, new_pid=${new_pid:-none})." >&2
    return 1
  fi

  local pub_code
  pub_code="$(curl -ksS --max-time 5 -o /dev/null -w '%{http_code}' "${BASE_URL}/api/config/public" 2>/dev/null || echo "000")"
  if [[ "${pub_code}" != "200" ]]; then
    echo "ERROR: ${BASE_URL}/api/config/public returned HTTP ${pub_code}." >&2
    return 1
  fi

  local drain_code
  drain_code="$(curl_local "${BASE_URL}/api/ops/drain-status" -o /dev/null -w '%{http_code}' 2>/dev/null || echo "000")"
  if [[ "${drain_code}" != "200" ]]; then
    echo "ERROR: ${BASE_URL}/api/ops/drain-status returned HTTP ${drain_code}." >&2
    return 1
  fi

  # Auth-safe protected-route smoke check: accept 200 (open/authenticated) or 401 (auth-enabled without token).
  local presets_code
  presets_code="$(curl -ksS --max-time 5 -o /dev/null -w '%{http_code}' "${BASE_URL}/api/recon/presets" 2>/dev/null || echo "000")"
  if [[ "${presets_code}" != "200" && "${presets_code}" != "401" ]]; then
    echo "ERROR: ${BASE_URL}/api/recon/presets returned unexpected HTTP ${presets_code} (expected 200 or 401)." >&2
    return 1
  fi

  echo "Verified live server: PID ${new_pid} (previous: ${old_pid:-none}), /api/health=200 (ok=true), /api/config/public=200, /api/ops/drain-status=200, /api/recon/presets=${presets_code}."

  verify_swift_engine_smoke

  if command -v dns-sd >/dev/null 2>&1; then
    local bonjour_ok
    bonjour_ok="$(python3 - <<'PY'
import subprocess
try:
    proc = subprocess.Popen(
        ["dns-sd", "-B", "_orbitscan._tcp", "local."],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        out, _ = proc.communicate(timeout=3.0)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=1.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
    print("yes" if "_orbitscan._tcp" in (out or "") and "Add" in (out or "") else "timeout")
except Exception:
    print("err")
PY
)"
    if [[ "${bonjour_ok}" == "yes" ]]; then
      echo "Bonjour check OK: _orbitscan._tcp advertised on local."
    else
      echo "WARNING: Bonjour browse (_orbitscan._tcp local.) timed out or saw no Add record (best-effort)." >&2
    fi
  fi
}

run_readonly_post_deploy_qa() {
  local live_pid="${1:-}"
  local py_bin="${REPO_DIR}/.venv/bin/python"
  if [[ ! -x "${py_bin}" ]]; then
    py_bin="$(command -v python3 || true)"
  fi
  if [[ -z "${py_bin}" ]]; then
    echo "ERROR: Python interpreter not found for --qa verification." >&2
    return 1
  fi
  if [[ -n "${QA_SESSION}" ]]; then
    validate_qa_session_path "${QA_SESSION}" || return 1
  fi

  local live_rss_mb=""
  if [[ -n "${live_pid}" ]]; then
    local rss_kb
    rss_kb="$(ps -o rss= -p "${live_pid}" 2>/dev/null | tr -d '[:space:]' || true)"
    if [[ "${rss_kb}" =~ ^[0-9]+$ ]]; then
      live_rss_mb="$(python3 -c "print(round(${rss_kb} / 1024.0, 2))")"
    fi
  fi

  PYTHONPATH="${REPO_DIR}${PYTHONPATH:+:${PYTHONPATH}}" \
    "${py_bin}" - "${QA_SESSION}" "${live_rss_mb}" <<'PY'
import json
import sys
from pathlib import Path

from tools.hypermesh_benchmark.gates import collect_host_resource_headroom, resolve_gate_profile

qa_session_raw = sys.argv[1].strip()
live_rss_raw = sys.argv[2].strip()

profile = resolve_gate_profile("rackmac_m1_pro_16gb")
headroom = collect_host_resource_headroom(host_ram_gb=profile.host_ram_gb)

qa_summary = {
    "profile": profile.name,
    "ram_target_mb": profile.target_rss_mb,
    "ram_hard_ceiling_mb": profile.hard_rss_mb,
    "host_headroom": headroom,
    "live_server_rss_mb": float(live_rss_raw) if live_rss_raw else None,
    "session_audit": None,
}

failures = []
if live_rss_raw:
    rss_mb = float(live_rss_raw)
    if rss_mb > profile.hard_rss_mb:
        failures.append(
            f"Live server RSS {rss_mb:.1f} MiB exceeds rackmac_m1_pro_16gb hard ceiling {profile.hard_rss_mb:.1f} MiB"
        )
    elif rss_mb > profile.target_rss_mb:
        print(
            f"WARNING: Live server RSS {rss_mb:.1f} MiB exceeds rackmac_m1_pro_16gb target {profile.target_rss_mb:.1f} MiB.",
            file=sys.stderr,
        )

if qa_session_raw:
    from tools.hypermesh_benchmark.real_scan_qa import audit_real_scan_session_retention

    p = Path(qa_session_raw)
    session_json = (p / "session.json") if p.is_dir() else p
    audit = audit_real_scan_session_retention(session_json)
    qa_summary["session_audit"] = audit
    if not audit.get("passed", False):
        failures.extend(audit.get("failures") or ["real_scan_session_retention_failed"])

print("Post-deploy read-only QA: " + json.dumps(qa_summary, sort_keys=True))
if failures:
    for f in failures:
        print(f"ERROR: Post-deploy QA failed: {f}", file=sys.stderr)
    sys.exit(1)
PY
}

# --- Preflight ---
DIRTY_STATUS="$(git -C "${REPO_DIR}" status --porcelain)"
OLD_SHA="$(git -C "${REPO_DIR}" rev-parse HEAD)"
OLD_BRANCH="$(git -C "${REPO_DIR}" symbolic-ref --short -q HEAD || true)"
OLD_PID="$(listener_pid)"
prepare_auth_curl_cfg

if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "[DRY-RUN] Repository: ${REPO_DIR}"
  echo "[DRY-RUN] Current SHA: ${OLD_SHA} (branch: ${OLD_BRANCH:-detached})"
  if [[ -n "${DIRTY_STATUS}" ]]; then
    echo "[DRY-RUN] Git working tree: DIRTY (live deploy would refuse)"
  else
    echo "[DRY-RUN] Git working tree: clean"
  fi
  echo "[DRY-RUN] Target URL: ${BASE_URL} (port ${PORT}, listener PID: ${OLD_PID:-none})"
  echo "[DRY-RUN] LaunchAgent: ${LAUNCH_LABEL} (plist: ${PLIST_PATH:-not installed})"
  if [[ "${SKIP_DRAIN_CHECK}" -eq 1 ]]; then
    echo "[DRY-RUN] Drain check: skipped (--skip-drain-check --force)"
  else
    check_drain_status || echo "[DRY-RUN] Drain check would block live restart without --force."
  fi
  if [[ -n "${TARGET_SHA}" ]]; then
    echo "[DRY-RUN] Planned git step: fetch origin + checkout ${TARGET_SHA}"
  else
    echo "[DRY-RUN] Planned git step: fetch origin + merge --ff-only"
  fi
  if [[ "${RUN_QA}" -eq 1 ]]; then
    echo "[DRY-RUN] Post-deploy QA: enabled (strictly read-only rackmac_m1_pro_16gb 4608/5632 MiB RAM check; session: ${QA_SESSION:-none})"
  fi
  echo "[DRY-RUN] Planned steps: sync deps -> rebuild swift-engine if stale -> stop listener/LaunchAgent -> start -> verify /api/health, /api/config/public, /api/ops/drain-status, /api/recon/presets (200|401), ABI v2 Metal smoke gate, Bonjour${RUN_QA:+ -> read-only --qa gate} -> rollback to ${OLD_SHA} on failure."
  exit 0
fi

if [[ -n "${DIRTY_STATUS}" ]]; then
  echo "ERROR: Working tree in ${REPO_DIR} is dirty. Commit or stash changes before deploying." >&2
  exit 1
fi

if [[ "${SKIP_DRAIN_CHECK}" -eq 0 ]]; then
  check_drain_status
else
  echo "WARNING: Skipping drain-status check (--skip-drain-check --force)." >&2
fi

CODE_UPDATED=0
rollback() {
  local rc=$?
  if [[ "${CODE_UPDATED}" -eq 1 ]]; then
    echo "ERROR: Deploy failed (exit ${rc}); rolling back to ${OLD_SHA}..." >&2
    if [[ -n "${OLD_BRANCH}" ]]; then
      git -C "${REPO_DIR}" checkout "${OLD_BRANCH}" >/dev/null 2>&1 || true
      git -C "${REPO_DIR}" reset --hard "${OLD_SHA}" >/dev/null 2>&1 || true
    else
      git -C "${REPO_DIR}" checkout --detach "${OLD_SHA}" >/dev/null 2>&1 || true
    fi
    sync_dependencies || true
    rebuild_swift_engine_if_stale || true
    stop_running_service || true
    start_service || true
    verify_live_service "" || echo "ERROR: Rollback health verification also failed; manual inspection required." >&2
  fi
  cleanup_tmp
  exit "${rc}"
}
trap rollback ERR

echo "Updating repository from ${OLD_SHA}..."
git -C "${REPO_DIR}" fetch --prune origin
if [[ -n "${TARGET_SHA}" ]]; then
  if [[ -n "${OLD_BRANCH}" ]] && git -C "${REPO_DIR}" merge-base --is-ancestor HEAD "${TARGET_SHA}" 2>/dev/null; then
    git -C "${REPO_DIR}" merge --ff-only "${TARGET_SHA}"
  else
    git -C "${REPO_DIR}" checkout --detach "${TARGET_SHA}"
  fi
else
  UPSTREAM="$(git -C "${REPO_DIR}" rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null || echo "origin/main")"
  git -C "${REPO_DIR}" merge --ff-only "${UPSTREAM}"
fi
CODE_UPDATED=1
NEW_SHA="$(git -C "${REPO_DIR}" rev-parse HEAD)"
echo "Checked out ${NEW_SHA}."

sync_dependencies
rebuild_swift_engine_if_stale
stop_running_service
start_service
verify_live_service "${OLD_PID}"
if [[ "${RUN_QA}" -eq 1 ]]; then
  run_readonly_post_deploy_qa "$(listener_pid)"
fi

trap cleanup_tmp EXIT
echo "Deploy succeeded: ${OLD_SHA} -> ${NEW_SHA}."
