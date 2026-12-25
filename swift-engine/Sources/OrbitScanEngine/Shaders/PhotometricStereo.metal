// SPDX-License-Identifier: AGPL-3.0-or-later
#include <metal_stdlib>
using namespace metal;

struct PSParams {
    uint4 dimsAndCount;   // x = width, y = height, z = lightCount, w = hasMask
    uint4 maskAndPad;     // x = maskOffset
    uint4 imageOffsets0;  // offsets 0..3
    uint4 imageOffsets1;  // offsets 4..7
    float4 lightDirs[8];  // unit light directions in camera space (xyz), pad
    float4 r0;            // R_world_to_cam row 0 (used transposed for cam->world)
    float4 r1;            // R_world_to_cam row 1
    float4 r2;            // R_world_to_cam row 2
};

inline bool psSolve3x3(float3x3 A, float3 b, thread float3& xOut) {
    float det = determinant(A);
    if (abs(det) < 1e-7f) {
        return false;
    }
    // Solve A * x = b using Cramer's rule
    float3x3 Ax = float3x3(b, A[1], A[2]);
    float3x3 Ay = float3x3(A[0], b, A[2]);
    float3x3 Az = float3x3(A[0], A[1], b);
    xOut = float3(determinant(Ax), determinant(Ay), determinant(Az)) / det;
    return true;
}

inline float psSrgbToLinear(uchar v) {
    float s = float(v) * (1.0f / 255.0f);
    return (s <= 0.04045f) ? (s / 12.92f) : pow((s + 0.055f) / 1.055f, 2.4f);
}

kernel void solve_photometric_stereo(
    device const uchar* images [[buffer(0)]],
    device const uchar* masks [[buffer(1)]],
    device float4* outWorldNormals [[buffer(2)]],
    constant PSParams& params [[buffer(3)]],
    uint2 gid [[thread_position_in_grid]]
) {
    uint width = params.dimsAndCount.x;
    uint height = params.dimsAndCount.y;
    uint lightCount = params.dimsAndCount.z;
    uint hasMask = params.dimsAndCount.w;
    uint maskOffset = params.maskAndPad.x;

    if (gid.x >= width || gid.y >= height) {
        return;
    }
    uint idx = gid.y * width + gid.x;
    outWorldNormals[idx] = float4(0.0f, 0.0f, 0.0f, 0.0f);

    if (hasMask != 0 && masks[maskOffset + idx] < 128) {
        return;
    }

    uint n = min(lightCount, 8u);
    if (n < 3u) {
        return;
    }

    float intensities[8];
    int dropIdx = -1;
    float worstPenalty = 0.0f;
    for (uint i = 0; i < n; ++i) {
        uint imgOff = (i < 4u) ? params.imageOffsets0[i] : params.imageOffsets1[i - 4u];
        float lum = psSrgbToLinear(images[imgOff + idx]);
        intensities[i] = lum;
        // 1-pass specular / shadow outlier detection when >= 4 lights are present
        if (n >= 4u) {
            float pen = 0.0f;
            if (lum > 0.96f) {
                pen = lum - 0.96f + 0.1f;
            } else if (lum < 0.025f) {
                pen = 0.025f - lum + 0.1f;
            }
            if (pen > worstPenalty) {
                worstPenalty = pen;
                dropIdx = int(i);
            }
        }
    }

    // Build normal equations (L^T L) g = L^T I
    float3x3 ata = float3x3(0.0f);
    float3 atb = float3(0.0f);
    uint used = 0;
    for (uint i = 0; i < n; ++i) {
        if (int(i) == dropIdx) {
            continue;
        }
        float3 L = params.lightDirs[i].xyz;
        float val = intensities[i];
        ata[0] += L * L.x;
        ata[1] += L * L.y;
        ata[2] += L * L.z;
        atb += L * val;
        used++;
    }
    if (used < 3u) {
        return;
    }

    float3 g = float3(0.0f);
    if (!psSolve3x3(ata, atb, g)) {
        return;
    }
    float gLen = length(g);
    if (gLen < 1e-4f) {
        return;
    }
    float3 nCam = g / gLen;
    // Camera looks along +Z in OpenCV, so visible surface normal points toward -Z_cam
    if (nCam.z > 0.0f) {
        nCam = -nCam;
    }
    // Transform normal from camera space to world space: n_world = R^T * n_cam
    float3 rawWorld = float3(
        params.r0.x * nCam.x + params.r1.x * nCam.y + params.r2.x * nCam.z,
        params.r0.y * nCam.x + params.r1.y * nCam.y + params.r2.y * nCam.z,
        params.r0.z * nCam.x + params.r1.z * nCam.y + params.r2.z * nCam.z
    );
    float wLen = length(rawWorld);
    if (!isfinite(wLen) || wLen < 1e-4f) {
        return;
    }
    float3 nWorld = rawWorld / wLen;
    if (!isfinite(nWorld.x) || !isfinite(nWorld.y) || !isfinite(nWorld.z)) {
        return;
    }
    outWorldNormals[idx] = float4(nWorld, 1.0f);
}
