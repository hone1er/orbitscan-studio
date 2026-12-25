// SPDX-License-Identifier: AGPL-3.0-or-later
#include <metal_stdlib>
using namespace metal;

struct TSDFView {
    float4 k;          // fx, fy, cx, cy
    float4 r0;         // R row 0, tx
    float4 r1;         // R row 1, ty
    float4 r2;         // R row 2, tz
    uint width;
    uint height;
    uint depthOffset;  // offset in flat float32 depth buffer
    uint confOffset;   // offset in flat float32 conf buffer
    uint maskOffset;   // offset in flat uint8 mask buffer
    uint hasMask;
    uint normalOffset; // offset in flat float4 world normal buffer (xyz, valid)
    uint hasNormals;
    float4 extra;      // x = depthConfWeight (e.g. 1.6 for truedepth, 1.0 default)
};

struct TSDFParams {
    float4 originAndVoxel; // xyz = originMm, w = voxelSizeMm
    float4 truncAndPad;    // x = truncPosMm, y = truncNegMm
    uint4 counts;          // x = activeBlockCount, y = viewCount, z = hasAnyNormals
};

struct TSDFBlockCoord {
    uint4 coord; // xyz = bx, by, bz
};

kernel void integrate_sparse_tsdf(
    device float* tsdfValues [[buffer(0)]],
    device float* tsdfWeights [[buffer(1)]],
    device float4* tsdfNormals [[buffer(2)]],
    device const TSDFBlockCoord* blockCoords [[buffer(3)]],
    device const TSDFView* views [[buffer(4)]],
    device const float* depths [[buffer(5)]],
    device const float* confs [[buffer(6)]],
    device const uchar* masks [[buffer(7)]],
    device const float4* viewNormals [[buffer(8)]],
    constant TSDFParams& params [[buffer(9)]],
    uint gid [[thread_position_in_grid]]
) {
    uint activeBlockCount = params.counts.x;
    uint viewCount = params.counts.y;
    uint hasAnyNormals = params.counts.z;
    float truncPosMm = params.truncAndPad.x;
    float truncNegMm = params.truncAndPad.y;
    uint totalVoxels = activeBlockCount * 512u;
    if (gid >= totalVoxels) {
        return;
    }
    uint blockId = gid >> 9;
    uint localId = gid & 511u;
    uint lx = localId & 7u;
    uint ly = (localId >> 3) & 7u;
    uint lz = (localId >> 6) & 7u;

    uint3 bc = blockCoords[blockId].coord.xyz;
    uint gx = bc.x * 8u + lx;
    uint gy = bc.y * 8u + ly;
    uint gz = bc.z * 8u + lz;

    float3 pw = params.originAndVoxel.xyz + (float3(float(gx), float(gy), float(gz)) + 0.5f) * params.originAndVoxel.w;

    float tsdf = tsdfValues[gid];
    float weight = tsdfWeights[gid];
    float4 normAcc = (hasAnyNormals != 0) ? tsdfNormals[gid] : float4(0.0f);

    for (uint i = 0; i < viewCount; ++i) {
        TSDFView cam = views[i];
        float xc = dot(cam.r0.xyz, pw) + cam.r0.w;
        float yc = dot(cam.r1.xyz, pw) + cam.r1.w;
        float zc = dot(cam.r2.xyz, pw) + cam.r2.w;
        if (zc <= 1e-3f) {
            continue;
        }
        float u = cam.k.x * (xc / zc) + cam.k.z;
        float v = cam.k.y * (yc / zc) + cam.k.w;
        int ix = int(floor(u + 0.5f));
        int iy = int(floor(v + 0.5f));
        if (ix < 0 || ix >= int(cam.width) || iy < 0 || iy >= int(cam.height)) {
            continue;
        }
        uint pixIdx = uint(iy) * cam.width + uint(ix);

        if (cam.hasMask != 0) {
            uchar m = masks[cam.maskOffset + pixIdx];
            if (m < 128) {
                // Voxel projects outside foreground silhouette -> confirmed empty space
                float wFree = 4.0f;
                tsdf = (tsdf * weight + 1.0f * wFree) / (weight + wFree);
                weight = min(weight + wFree, 128.0f);
                continue;
            }
        }

        float zObs = depths[cam.depthOffset + pixIdx];
        float cObs = confs[cam.confOffset + pixIdx];
        if (!isfinite(zObs) || !isfinite(cObs) || zObs <= 0.0f || cObs <= 0.0f) {
            continue;
        }

        float sdf = zObs - zc;
        // Asymmetric Curless-Levoy truncation:
        // - Negative band stops at -truncNegMm so thin walls (1.6 mm) never bleed front-to-back.
        // - Both sides divide by truncPosMm for a continuous C1 slope across zero (no slope-kink bias).
        if (sdf >= -truncNegMm) {
            if (sdf <= truncPosMm) {
                float tsdfObs = clamp(sdf / truncPosMm, -1.0f, 1.0f);
                float depthConfScale = (isfinite(cam.extra.x) && cam.extra.x > 0.0f) ? cam.extra.x : 1.0f;
                float effW = cObs * depthConfScale * 2.5f;
                tsdf = (tsdf * weight + tsdfObs * effW) / (weight + effW);
                weight = min(weight + effW, 128.0f);

                if (hasAnyNormals != 0 && cam.hasNormals != 0 && abs(tsdfObs) < 0.75f) {
                    float4 vn = viewNormals[cam.normalOffset + pixIdx];
                    if (isfinite(vn.x) && isfinite(vn.y) && isfinite(vn.z) && isfinite(vn.w) && vn.w > 0.0f) {
                        float nw = cObs * vn.w * (1.0f - abs(tsdfObs));
                        normAcc.xyz += vn.xyz * nw;
                        normAcc.w += nw;
                    }
                }
            } else if (cObs >= 0.45f) {
                // Single-outlier-proof free-space carving:
                // hullPriorWeight (0.45) > max single-view effW (0.38), so 1 outlier cannot punch a tunnel,
                // while 2+ agreeing views cleanly carve visual-hull Z-cone caps and hollow interiors.
                float effW = clamp(cObs * 0.40f, 0.15f, 0.38f);
                tsdf = (tsdf * weight + 1.0f * effW) / (weight + effW);
                weight = min(weight + effW, 128.0f);
            }
        } else if (sdf < -max(truncNegMm * 3.0f, 2.5f) && cObs >= 0.45f) {
            // Gentle deep-interior occlusion support (strictly beyond 2.5 mm so 1.6 mm thin walls never bleed):
            // 20+ views seeing an opaque surface in front prevent 1-2 stray far MVS outliers from punching
            // tunnels through solid interiors, while 3+ genuine views into a Z-cone cap or narrow Ø8/Ø12 hole still carve.
            float effW = 0.015f;
            tsdf = (tsdf * weight - 1.0f * effW) / (weight + effW);
            weight = min(weight + effW, 128.0f);
        }
    }

    tsdfValues[gid] = tsdf;
    tsdfWeights[gid] = weight;
    if (hasAnyNormals != 0) {
        tsdfNormals[gid] = normAcc;
    }
}

struct TSDFSmoothParams {
    uint4 gridBlocksAndActive; // x = bxCount, y = byCount, z = bzCount, w = activeBlockCount
    float4 weightsAndPad;      // x = alpha (0.20), y = signLockWeight (4.0)
};

inline float tsdfSampleBlockGrid(
    int gx,
    int gy,
    int gz,
    uint bxCount,
    uint byCount,
    uint bzCount,
    device const float* tsdfValuesIn,
    device const uint* blockTable
) {
    int nx = int(bxCount) * 8;
    int ny = int(byCount) * 8;
    int nz = int(bzCount) * 8;
    if (gx <= 0 || gy <= 0 || gz <= 0 || gx >= nx - 1 || gy >= ny - 1 || gz >= nz - 1) {
        return 1.0f;
    }
    uint bx = uint(gx >> 3);
    uint by = uint(gy >> 3);
    uint bz = uint(gz >> 3);
    uint entry = blockTable[(bz * byCount + by) * bxCount + bx];
    if (entry == 0xFFFFFFFFu) {
        return 1.0f;
    }
    if (entry == 0xFFFFFFFEu) {
        return -1.0f;
    }
    uint localIdx = (uint(gz & 7) << 6) | (uint(gy & 7) << 3) | uint(gx & 7);
    return tsdfValuesIn[(entry << 9) | localIdx];
}

kernel void smooth_sparse_tsdf(
    device const float* tsdfValuesIn [[buffer(0)]],
    device float* tsdfValuesOut [[buffer(1)]],
    device const float* tsdfWeights [[buffer(2)]],
    device const TSDFBlockCoord* blockCoords [[buffer(3)]],
    device const uint* blockTable [[buffer(4)]],
    constant TSDFSmoothParams& params [[buffer(5)]],
    uint gid [[thread_position_in_grid]]
) {
    uint bxCount = params.gridBlocksAndActive.x;
    uint byCount = params.gridBlocksAndActive.y;
    uint bzCount = params.gridBlocksAndActive.z;
    uint activeBlockCount = params.gridBlocksAndActive.w;
    if (gid >= activeBlockCount * 512u) {
        return;
    }

    uint blockId = gid >> 9;
    uint localId = gid & 511u;
    int lx = int(localId & 7u);
    int ly = int((localId >> 3) & 7u);
    int lz = int((localId >> 6) & 7u);

    uint3 bc = blockCoords[blockId].coord.xyz;
    int gx = int(bc.x) * 8 + lx;
    int gy = int(bc.y) * 8 + ly;
    int gz = int(bc.z) * 8 + lz;

    float c = tsdfValuesIn[gid];
    float n0 = tsdfSampleBlockGrid(gx - 1, gy, gz, bxCount, byCount, bzCount, tsdfValuesIn, blockTable);
    float n1 = tsdfSampleBlockGrid(gx + 1, gy, gz, bxCount, byCount, bzCount, tsdfValuesIn, blockTable);
    float n2 = tsdfSampleBlockGrid(gx, gy - 1, gz, bxCount, byCount, bzCount, tsdfValuesIn, blockTable);
    float n3 = tsdfSampleBlockGrid(gx, gy + 1, gz, bxCount, byCount, bzCount, tsdfValuesIn, blockTable);
    float n4 = tsdfSampleBlockGrid(gx, gy, gz - 1, bxCount, byCount, bzCount, tsdfValuesIn, blockTable);
    float n5 = tsdfSampleBlockGrid(gx, gy, gz + 1, bxCount, byCount, bzCount, tsdfValuesIn, blockTable);
    float nAvg = (n0 + n1 + n2 + n3 + n4 + n5) * (1.0f / 6.0f);

    int sameSign = 0;
    if ((c < 0.0f) == (n0 < 0.0f)) sameSign++;
    if ((c < 0.0f) == (n1 < 0.0f)) sameSign++;
    if ((c < 0.0f) == (n2 < 0.0f)) sameSign++;
    if ((c < 0.0f) == (n3 < 0.0f)) sameSign++;
    if ((c < 0.0f) == (n4 < 0.0f)) sameSign++;
    if ((c < 0.0f) == (n5 < 0.0f)) sameSign++;

    float alpha = params.weightsAndPad.x;
    float signLockW = params.weightsAndPad.y;
    float smoothed;
    if (sameSign <= 1) {
        // Isolated 1-voxel topological pinhole or bridge (>= 5 of 6 face-neighbors have opposite sign):
        // collapse cleanly to neighbor average (never affects flat faces [5], 90-deg edges [4], or corners [3]).
        smoothed = nAvg;
    } else {
        smoothed = (1.0f - alpha) * c + alpha * nAvg;
        // Sign-lock high-confidence voxels so thin 1.6 mm rims and sharp 90-deg edges never erode
        float w = tsdfWeights[gid];
        if (w >= signLockW && (c * smoothed) < 0.0f) {
            smoothed = c;
        }
    }
    tsdfValuesOut[gid] = smoothed;
}
