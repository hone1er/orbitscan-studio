# SPDX-License-Identifier: AGPL-3.0-or-later
"""Modular reconstruction engine package for OrbitScan Studio (Project HyperMesh)."""

from backend.recon_engine.contracts import (
    EngineCapabilities,
    LiveMeshMeta,
    ReconPreset,
    ReconTimings,
    parse_engine_capabilities,
)
from backend.recon_engine.ingest_pipeline import (
    CapturePrestageManager,
    DebouncedSessionWriter,
    get_host_resources,
    recommended_live_hull_grid_res,
    recommended_prestage_workers,
    stage_frame_for_recon,
)
from backend.recon_engine.live_hull import (
    LiveVisualHullManager,
    extract_calibrated_pose_for_hull,
)
from backend.recon_engine.presets import (
    DEFAULT_PRESET_ID,
    RECON_PRESETS,
    get_recon_preset,
    list_recon_presets,
    resolve_recon_preset,
)
from backend.recon_engine.stream_transport import (
    LIVE_MESH_GZ_NAME,
    LIVE_MESH_META_NAME,
    LiveMeshBroadcaster,
    build_live_mesh_response,
    clear_live_mesh_osmb,
    load_live_mesh_osmb,
    write_live_mesh_osmb,
    write_live_mesh_osmb_bytes,
)
from backend.recon_engine.sweep_beacon import (
    SWEEP_BEACON_MAX_BUFFER,
    SWEEP_BEACON_MAX_BYTES,
    SweepBeaconListener,
    SweepBeaconSample,
    parse_sweep_beacon_datagram,
)

__all__ = [
    "CapturePrestageManager",
    "DEFAULT_PRESET_ID",
    "DebouncedSessionWriter",
    "EngineCapabilities",
    "LIVE_MESH_GZ_NAME",
    "LIVE_MESH_META_NAME",
    "LiveMeshBroadcaster",
    "LiveMeshMeta",
    "LiveVisualHullManager",
    "RECON_PRESETS",
    "ReconPreset",
    "ReconTimings",
    "SWEEP_BEACON_MAX_BUFFER",
    "SWEEP_BEACON_MAX_BYTES",
    "SweepBeaconListener",
    "SweepBeaconSample",
    "build_live_mesh_response",
    "clear_live_mesh_osmb",
    "extract_calibrated_pose_for_hull",
    "get_host_resources",
    "get_recon_preset",
    "list_recon_presets",
    "load_live_mesh_osmb",
    "parse_engine_capabilities",
    "parse_sweep_beacon_datagram",
    "recommended_live_hull_grid_res",
    "recommended_prestage_workers",
    "resolve_recon_preset",
    "stage_frame_for_recon",
    "write_live_mesh_osmb",
    "write_live_mesh_osmb_bytes",
]
