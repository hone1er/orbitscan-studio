// SPDX-License-Identifier: AGPL-3.0-or-later
#include <metal_stdlib>
using namespace metal;

struct VHCamera {
    float4 k;        // fx, fy, cx, cy
    float4 r0;       // R row 0 (xyz), tx
    float4 r1;       // R row 1 (xyz), ty
    float4 r2;       // R row 2 (xyz), tz
    uint width;
    uint height;
    uint maskOffset; // offset in flat packed masks buffer (uint8)
    uint hasMask;
};

struct VHParams {
    float4 originAndVoxel; // xyz = originMm, w = voxelSizeMm
    uint4 dimsAndViews;    // xyz = dims, w = viewCount
    float4 flags;          // x = marginPx, y = maxBgFrac, z = minBgVotes, w = isFinalBatch
    uint4 votes;           // x = cameras that must see a voxel for it to survive
};

kernel void carve_visual_hull(
    device uchar* occupancy [[buffer(0)]],
    device const VHCamera* cameras [[buffer(1)]],
    device const uchar* masks [[buffer(2)]],
    constant VHParams& params [[buffer(3)]],
    device uchar* bgVotes [[buffer(4)]],
    device uchar* visVotes [[buffer(5)]],
    uint3 gid [[thread_position_in_grid]]
) {
    uint3 dims = params.dimsAndViews.xyz;
    if (gid.x >= dims.x || gid.y >= dims.y || gid.z >= dims.z) {
        return;
    }
    uint idx = (gid.z * dims.y + gid.y) * dims.x + gid.x;
    if (occupancy[idx] == 0) {
        return;
    }

    float3 pw = params.originAndVoxel.xyz + (float3(gid) + 0.5f) * params.originAndVoxel.w;
    uint viewCount = params.dimsAndViews.w;
    float marginPx = params.flags.x;
    float maxBgFrac = params.flags.y;
    float minBgVotes = params.flags.z;
    float isFinalBatch = params.flags.w;

    uint bg = uint(bgVotes[idx]);
    uint vis = uint(visVotes[idx]);

    for (uint i = 0; i < viewCount; ++i) {
        VHCamera cam = cameras[i];
        if (cam.hasMask == 0) {
            continue;
        }
        float xc = dot(cam.r0.xyz, pw) + cam.r0.w;
        float yc = dot(cam.r1.xyz, pw) + cam.r1.w;
        float zc = dot(cam.r2.xyz, pw) + cam.r2.w;
        if (zc <= 1e-3f) {
            continue;
        }
        float u = cam.k.x * (xc / zc) + cam.k.z;
        float v = cam.k.y * (yc / zc) + cam.k.w;

        // If the voxel projects outside the camera frustum, skip this view (do not clip corners)
        int ix = int(floor(u + 0.5f));
        int iy = int(floor(v + 0.5f));
        if (ix < 0 || ix >= int(cam.width) || iy < 0 || iy >= int(cam.height)) {
            continue;
        }

        if (vis < 255u) {
            vis += 1u;
        }

        // Check small 3x3 neighborhood when marginPx > 0 so thin features are never over-carved
        bool anyFg = false;
        int rad = (marginPx >= 0.5f) ? 1 : 0;
        for (int dy = -rad; dy <= rad && !anyFg; ++dy) {
            int sy = clamp(iy + dy, 0, int(cam.height) - 1);
            uint rowBase = cam.maskOffset + uint(sy) * cam.width;
            for (int dx = -rad; dx <= rad; ++dx) {
                int sx = clamp(ix + dx, 0, int(cam.width) - 1);
                if (masks[rowBase + uint(sx)] >= 128) {
                    anyFg = true;
                    break;
                }
            }
        }
        if (!anyFg && bg < 255u) {
            bg += 1u;
        }
    }

    bgVotes[idx] = uchar(bg);
    visVotes[idx] = uchar(vis);

    if (isFinalBatch >= 0.5f) {
        if (vis < max(params.votes.x, 1u)) {
            occupancy[idx] = 0;
        } else if (maxBgFrac <= 0.0f) {
            if (bg > 0u) {
                occupancy[idx] = 0;
            }
        } else {
            uint thresh = max(uint(minBgVotes), uint(ceil(maxBgFrac * float(vis))));
            if (bg >= thresh) {
                occupancy[idx] = 0;
            }
        }
    }
}
