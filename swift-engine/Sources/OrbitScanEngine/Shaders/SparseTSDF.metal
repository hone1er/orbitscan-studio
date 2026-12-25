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
};

struct TSDFParams {
    float4 originAndVoxel; // xyz = originMm, w = voxelSizeMm
    float4 truncAndPad;    // x = truncDistMm
    uint4 counts;          // x = activeBlockCount, y = viewCount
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
    float truncDistMm = params.truncAndPad.x;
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
    float4 normAcc = tsdfNormals[gid];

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
        if (sdf >= -truncDistMm) {
            if (sdf <= truncDistMm) {
                // High-weight surface-band observation (dominates interior prior ~25:1 for unbiased zero-crossing)
                float tsdfObs = clamp(sdf / truncDistMm, -1.0f, 1.0f);
                float effW = cObs * 2.5f;
                tsdf = (tsdf * weight + tsdfObs * effW) / (weight + effW);
                weight = min(weight + effW, 128.0f);

                if (cam.hasNormals != 0 && abs(tsdfObs) < 0.75f) {
                    float4 vn = viewNormals[cam.normalOffset + pixIdx];
                    if (vn.w > 0.0f) {
                        float nw = cObs * vn.w * (1.0f - abs(tsdfObs));
                        normAcc.xyz += vn.xyz * nw;
                        normAcc.w += nw;
                    }
                }
            } else if (cObs >= 0.35f) {
                // Multi-view free-space carving (requires >= 2 agreeing reliable views to overcome 0.35 interior prior)
                float effW = 0.30f;
                tsdf = (tsdf * weight + 1.0f * effW) / (weight + effW);
                weight = min(weight + effW, 128.0f);
            }
        }
    }

    tsdfValues[gid] = tsdf;
    tsdfWeights[gid] = weight;
    tsdfNormals[gid] = normAcc;
}
