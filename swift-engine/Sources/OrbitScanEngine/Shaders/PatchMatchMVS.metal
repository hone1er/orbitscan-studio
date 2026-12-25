// SPDX-License-Identifier: AGPL-3.0-or-later
#include <metal_stdlib>
using namespace metal;

struct PMView {
    float4 k;          // fx, fy, cx, cy
    float4 r0;         // R row 0, tx
    float4 r1;         // R row 1, ty
    float4 r2;         // R row 2, tz
    float4 camCenter;  // C_w = -R^T * t (xyz), pad
    uint width;
    uint height;
    uint imageOffset;  // offset in flat uint8 grayscale buffer
    uint maskOffset;   // offset in flat uint8 mask buffer
    uint hasMask;
    uint depthOffset;  // offset in flat float32 depth buffer
    uint depthWidth;
    uint depthHeight;
    uint hasDepth;
    uint mvsOffset;    // offset in flat float32 MVS depth/conf buffers
    uint pad1;
    uint pad2;
};

struct PMParams {
    float4 hullOriginAndVoxel; // xyz = hullOriginMm, w = hullVoxelSizeMm
    uint4 hullDimsAndRef;      // xyz = hullDims, w = refViewIndex
    uint4 neighborIndices;     // 4 neighbor view indices
    uint4 configU;             // x = neighborCount, y = sweepSteps, z = hasAnyMask, w = pad
    float4 configF;            // x = lidarBandMm, y = minZncc, z = consistencyTolMm, w = pad
};

inline float pmSampleGrayBilinear(device const uchar* images, uint offset, uint w, uint h, float u, float v) {
    float fu = clamp(u, 0.0f, float(w - 1));
    float fv = clamp(v, 0.0f, float(h - 1));
    int x0 = int(floor(fu));
    int y0 = int(floor(fv));
    int x1 = min(x0 + 1, int(w) - 1);
    int y1 = min(y0 + 1, int(h) - 1);
    float wx = fu - float(x0);
    float wy = fv - float(y0);
    float v00 = float(images[offset + uint(y0) * w + uint(x0)]);
    float v10 = float(images[offset + uint(y0) * w + uint(x1)]);
    float v01 = float(images[offset + uint(y1) * w + uint(x0)]);
    float v11 = float(images[offset + uint(y1) * w + uint(x1)]);
    float top = mix(v00, v10, wx);
    float bot = mix(v01, v11, wx);
    return mix(top, bot, wy);
}

inline bool pmSamplePriorDepthEdgeAware(
    PMView refCam,
    device const float* priorDepths,
    uint2 gid,
    thread float& zPriorOut
) {
    if (refCam.hasDepth == 0 || refCam.depthWidth == 0 || refCam.depthHeight == 0) {
        return false;
    }
    float du = (float(gid.x) + 0.5f) * float(refCam.depthWidth) / float(refCam.width) - 0.5f;
    float dv = (float(gid.y) + 0.5f) * float(refCam.depthHeight) / float(refCam.height) - 0.5f;
    float fu = clamp(du, 0.0f, float(refCam.depthWidth - 1));
    float fv = clamp(dv, 0.0f, float(refCam.depthHeight - 1));
    int x0 = int(floor(fu));
    int y0 = int(floor(fv));
    int x1 = min(x0 + 1, int(refCam.depthWidth) - 1);
    int y1 = min(y0 + 1, int(refCam.depthHeight) - 1);
    float wx = fu - float(x0);
    float wy = fv - float(y0);

    float d00 = priorDepths[refCam.depthOffset + uint(y0) * refCam.depthWidth + uint(x0)];
    float d10 = priorDepths[refCam.depthOffset + uint(y0) * refCam.depthWidth + uint(x1)];
    float d01 = priorDepths[refCam.depthOffset + uint(y1) * refCam.depthWidth + uint(x0)];
    float d11 = priorDepths[refCam.depthOffset + uint(y1) * refCam.depthWidth + uint(x1)];

    bool ok4 = isfinite(d00) && d00 > 1.0f && d00 < 10000.0f &&
               isfinite(d10) && d10 > 1.0f && d10 < 10000.0f &&
               isfinite(d01) && d01 > 1.0f && d01 < 10000.0f &&
               isfinite(d11) && d11 > 1.0f && d11 < 10000.0f;
    if (ok4) {
        float dMin = min(min(d00, d10), min(d01, d11));
        float dMax = max(max(d00, d10), max(d01, d11));
        if ((dMax - dMin) <= 4.0f) {
            float top = mix(d00, d10, wx);
            float bot = mix(d01, d11, wx);
            zPriorOut = mix(top, bot, wy);
            return true;
        }
    }
    int nx = clamp(int(floor(du + 0.5f)), 0, int(refCam.depthWidth) - 1);
    int ny = clamp(int(floor(dv + 0.5f)), 0, int(refCam.depthHeight) - 1);
    float dn = priorDepths[refCam.depthOffset + uint(ny) * refCam.depthWidth + uint(nx)];
    if (isfinite(dn) && dn > 1.0f && dn < 10000.0f) {
        zPriorOut = dn;
        return true;
    }
    return false;
}

inline bool pmHullRayInterval(
    float3 originW,
    float3 dirW,
    float3 hullOrigin,
    float hullVoxel,
    uint3 hullDims,
    device const uchar* hullOcc,
    uint hasAnyMask,
    thread float& tMinOut,
    thread float& tMaxOut
) {
    float3 boxMin = hullOrigin;
    float3 boxMax = hullOrigin + float3(hullDims) * hullVoxel;
    float3 invD = float3(
        abs(dirW.x) > 1e-6f ? (1.0f / dirW.x) : 1e9f,
        abs(dirW.y) > 1e-6f ? (1.0f / dirW.y) : 1e9f,
        abs(dirW.z) > 1e-6f ? (1.0f / dirW.z) : 1e9f
    );
    float3 t0 = (boxMin - originW) * invD;
    float3 t1 = (boxMax - originW) * invD;
    float3 tSmall = min(t0, t1);
    float3 tBig = max(t0, t1);
    float tEnter = max(max(tSmall.x, tSmall.y), max(tSmall.z, 1.0f));
    float tExit = min(min(tBig.x, tBig.y), tBig.z);
    if (tExit <= tEnter) {
        return false;
    }
    if (hasAnyMask == 0) {
        tMinOut = tEnter;
        tMaxOut = tExit;
        return true;
    }

    // Ray-march coarse visual hull occupancy to narrow [tMin, tMax]
    float step = max(hullVoxel * 0.5f, 0.25f);
    float firstHit = -1.0f;
    float lastHit = -1.0f;
    for (float t = tEnter; t <= tExit; t += step) {
        float3 p = originW + dirW * t;
        int3 g = int3(floor((p - hullOrigin) / hullVoxel));
        if (g.x >= 0 && g.x < int(hullDims.x) &&
            g.y >= 0 && g.y < int(hullDims.y) &&
            g.z >= 0 && g.z < int(hullDims.z)) {
            uint idx = (uint(g.z) * hullDims.y + uint(g.y)) * hullDims.x + uint(g.x);
            if (hullOcc[idx] != 0) {
                if (firstHit < 0.0f) {
                    firstHit = t;
                }
                lastHit = t;
            }
        }
    }
    if (firstHit < 0.0f) {
        return false;
    }
    float pad = hullVoxel * 1.5f;
    tMinOut = max(tEnter, firstHit - pad);
    tMaxOut = min(tExit, lastHit + pad);
    return tMaxOut > tMinOut;
}

/// 5x5 strided-by-2 patch (9 taps: -2, 0, +2) hybrid truncated-L1 + ZNCC scorer.
inline float pmEvaluateZnccAtDepth(
    float zHyp,
    int px,
    int py,
    PMView refCam,
    device const PMView* views,
    device const uchar* images,
    device const uchar* masks,
    constant PMParams& params,
    thread const float refPatch[9],
    float refMean,
    float refVar
) {
    uint neighborCount = min(params.configU.x, 4u);
    if (refVar < 6.0f || neighborCount == 0) {
        return -1.0f;
    }
    float best1 = -1.0f;
    float best2 = -1.0f;
    float invFx = 1.0f / refCam.k.x;
    float invFy = 1.0f / refCam.k.y;

    for (uint ni = 0; ni < neighborCount; ++ni) {
        PMView srcCam = views[params.neighborIndices[ni]];
        float sumS = 0.0f;
        float sumS2 = 0.0f;
        float sumRS = 0.0f;
        float sumTruncL1 = 0.0f;
        int valid = 0;

        int k = 0;
        for (int dy = -2; dy <= 2; dy += 2) {
            float ry = (float(py + dy) - refCam.k.w) * invFy;
            for (int dx = -2; dx <= 2; dx += 2) {
                float rx = (float(px + dx) - refCam.k.z) * invFx;
                float3 pc = float3(rx * zHyp, ry * zHyp, zHyp);
                // X_world = R_ref^T * (pc - t_ref)
                float3 d = pc - float3(refCam.r0.w, refCam.r1.w, refCam.r2.w);
                float3 pw = float3(
                    refCam.r0.x * d.x + refCam.r1.x * d.y + refCam.r2.x * d.z,
                    refCam.r0.y * d.x + refCam.r1.y * d.y + refCam.r2.y * d.z,
                    refCam.r0.z * d.x + refCam.r1.z * d.y + refCam.r2.z * d.z
                );
                float sxc = dot(srcCam.r0.xyz, pw) + srcCam.r0.w;
                float syc = dot(srcCam.r1.xyz, pw) + srcCam.r1.w;
                float szc = dot(srcCam.r2.xyz, pw) + srcCam.r2.w;
                if (szc <= 1e-3f) {
                    k++;
                    continue;
                }
                float su = srcCam.k.x * (sxc / szc) + srcCam.k.z;
                float sv = srcCam.k.y * (syc / szc) + srcCam.k.w;
                if (su < 1.0f || su >= float(srcCam.width - 2) || sv < 1.0f || sv >= float(srcCam.height - 2)) {
                    k++;
                    continue;
                }
                if (srcCam.hasMask != 0) {
                    int mIdx = int(floor(sv + 0.5f)) * int(srcCam.width) + int(floor(su + 0.5f));
                    if (masks[srcCam.maskOffset + uint(mIdx)] < 128) {
                        k++;
                        continue;
                    }
                }
                float svVal = pmSampleGrayBilinear(images, srcCam.imageOffset, srcCam.width, srcCam.height, su, sv);
                float rvVal = refPatch[k];
                sumS += svVal;
                sumS2 += svVal * svVal;
                sumRS += rvVal * svVal;
                sumTruncL1 += min(abs(rvVal - svVal), 48.0f);
                valid++;
                k++;
            }
        }
        if (valid < 7) {
            continue;
        }
        float invN = 1.0f / float(valid);
        float meanS = sumS * invN;
        float varS = max(sumS2 * invN - meanS * meanS, 0.0f);
        float cov = sumRS * invN - refMean * meanS;
        float zncc = (varS >= 4.0f) ? clamp(cov / sqrt(refVar * varS + 1e-6f), -1.0f, 1.0f) : 0.0f;
        float l1Sim = 1.0f - (sumTruncL1 * invN) * (1.0f / 48.0f);
        // Hybrid truncated-L1 + ZNCC: suppresses false brightness-shifted ZNCC peaks while keeping matte sensitivity
        float score = 0.65f * l1Sim + 0.35f * max(zncc, 0.0f);
        if (score > best1) {
            best2 = best1;
            best1 = score;
        } else if (score > best2) {
            best2 = score;
        }
    }

    if (best1 < -0.5f) {
        return -1.0f;
    }
    if (best2 >= 0.45f) {
        return 0.60f * best1 + 0.40f * best2;
    }
    return best1 * 0.85f;
}

/// Fast 5-tap cross multi-view photometric L1 check (works on smooth matte faces where refVar < 6
/// while rejecting single-pixel accidental grayscale coincidences).
inline float pmEvaluateMatteL1AtDepth(
    float zHyp,
    int px,
    int py,
    PMView refCam,
    device const PMView* views,
    device const uchar* images,
    device const uchar* masks,
    constant PMParams& params
) {
    uint neighborCount = min(params.configU.x, 4u);
    if (neighborCount == 0 || !isfinite(zHyp) || zHyp <= 1.0f) {
        return -1.0f;
    }
    const int2 taps[5] = { int2(0, 0), int2(-2, 0), int2(2, 0), int2(0, -2), int2(0, 2) };
    float refVals[5];
    float3 pws[5];
    float invFx = 1.0f / refCam.k.x;
    float invFy = 1.0f / refCam.k.y;
    for (int t = 0; t < 5; ++t) {
        int sx = clamp(px + taps[t].x, 0, int(refCam.width) - 1);
        int sy = clamp(py + taps[t].y, 0, int(refCam.height) - 1);
        refVals[t] = float(images[refCam.imageOffset + uint(sy) * refCam.width + uint(sx)]);
        float rx = (float(px + taps[t].x) - refCam.k.z) * invFx;
        float ry = (float(py + taps[t].y) - refCam.k.w) * invFy;
        float3 pc = float3(rx * zHyp, ry * zHyp, zHyp);
        float3 d = pc - float3(refCam.r0.w, refCam.r1.w, refCam.r2.w);
        pws[t] = float3(
            refCam.r0.x * d.x + refCam.r1.x * d.y + refCam.r2.x * d.z,
            refCam.r0.y * d.x + refCam.r1.y * d.y + refCam.r2.y * d.z,
            refCam.r0.z * d.x + refCam.r1.z * d.y + refCam.r2.z * d.z
        );
    }

    float best1 = -1.0f;
    float best2 = -1.0f;
    for (uint ni = 0; ni < neighborCount; ++ni) {
        PMView srcCam = views[params.neighborIndices[ni]];
        float sumDiff = 0.0f;
        int valid = 0;
        for (int t = 0; t < 5; ++t) {
            float3 pw = pws[t];
            float sxc = dot(srcCam.r0.xyz, pw) + srcCam.r0.w;
            float syc = dot(srcCam.r1.xyz, pw) + srcCam.r1.w;
            float szc = dot(srcCam.r2.xyz, pw) + srcCam.r2.w;
            if (szc <= 1e-3f) {
                continue;
            }
            float su = srcCam.k.x * (sxc / szc) + srcCam.k.z;
            float sv = srcCam.k.y * (syc / szc) + srcCam.k.w;
            if (su < 1.0f || su >= float(srcCam.width - 2) || sv < 1.0f || sv >= float(srcCam.height - 2)) {
                continue;
            }
            if (srcCam.hasMask != 0) {
                int mIdx = int(floor(sv + 0.5f)) * int(srcCam.width) + int(floor(su + 0.5f));
                if (masks[srcCam.maskOffset + uint(mIdx)] < 128) {
                    continue;
                }
            }
            float svVal = pmSampleGrayBilinear(images, srcCam.imageOffset, srcCam.width, srcCam.height, su, sv);
            sumDiff += min(abs(refVals[t] - svVal), 48.0f);
            valid++;
        }
        if (valid < 4) {
            continue;
        }
        float sim = 1.0f - (sumDiff / float(valid)) * (1.0f / 48.0f);
        if (sim > best1) {
            best2 = best1;
            best1 = sim;
        } else if (sim > best2) {
            best2 = sim;
        }
    }
    if (best1 < 0.0f) {
        return -1.0f;
    }
    if (best2 >= 0.0f) {
        return 0.5f * (best1 + best2);
    }
    return best1 * 0.85f;
}

kernel void mvs_narrow_band_patchmatch(
    device const PMView* views [[buffer(0)]],
    device const uchar* images [[buffer(1)]],
    device const uchar* masks [[buffer(2)]],
    device const float* priorDepths [[buffer(3)]],
    device const uchar* hullOccupancy [[buffer(4)]],
    device float* outDepth [[buffer(5)]],
    device float* outConf [[buffer(6)]],
    constant PMParams& params [[buffer(7)]],
    uint2 gid [[thread_position_in_grid]]
) {
    PMView refCam = views[params.hullDimsAndRef.w];
    if (gid.x >= refCam.width || gid.y >= refCam.height) {
        return;
    }
    uint outIdx = gid.y * refCam.width + gid.x;
    outDepth[outIdx] = 0.0f;
    outConf[outIdx] = 0.0f;

    if (refCam.hasMask != 0) {
        uchar m = masks[refCam.maskOffset + outIdx];
        if (m < 128) {
            return;
        }
    }

    // Ray in camera space (unit-Z parameterization so t along ray == z_cam)
    float rx = (float(gid.x) - refCam.k.z) / refCam.k.x;
    float ry = (float(gid.y) - refCam.k.w) / refCam.k.y;
    float3 dirCam = float3(rx, ry, 1.0f);
    // dirW = R^T * dirCam
    float3 dirW = float3(
        refCam.r0.x * dirCam.x + refCam.r1.x * dirCam.y + refCam.r2.x * dirCam.z,
        refCam.r0.y * dirCam.x + refCam.r1.y * dirCam.y + refCam.r2.y * dirCam.z,
        refCam.r0.z * dirCam.x + refCam.r1.z * dirCam.y + refCam.r2.z * dirCam.z
    );

    float hullVoxelSizeMm = params.hullOriginAndVoxel.w;
    uint hasAnyMask = params.configU.z;
    float lidarBandMm = params.configF.x;
    float minZncc = params.configF.y;
    uint neighborCount = min(params.configU.x, 4u);
    uint sweepSteps = params.configU.y;

    float zMin = 0.0f;
    float zMax = 0.0f;
    if (!pmHullRayInterval(
            refCam.camCenter.xyz,
            dirW,
            params.hullOriginAndVoxel.xyz,
            hullVoxelSizeMm,
            params.hullDimsAndRef.xyz,
            hullOccupancy,
            hasAnyMask,
            zMin,
            zMax
        )) {
        return;
    }

    float zPrior = 0.0f;
    bool hasValidPrior = pmSamplePriorDepthEdgeAware(refCam, priorDepths, gid, zPrior);
    if (hasValidPrior) {
        float bMin = max(zMin, zPrior - lidarBandMm);
        float bMax = min(zMax, zPrior + lidarBandMm);
        if (bMax > bMin) {
            zMin = bMin;
            zMax = bMax;
        }
    }

    // Extract 5x5 strided-by-2 reference patch (9 taps: -2, 0, +2) for wider matte texture support
    float refPatch[9];
    float sumR = 0.0f;
    float sumR2 = 0.0f;
    int px = int(gid.x);
    int py = int(gid.y);
    int k = 0;
    for (int dy = -2; dy <= 2; dy += 2) {
        int sy = clamp(py + dy, 0, int(refCam.height) - 1);
        uint rowOff = refCam.imageOffset + uint(sy) * refCam.width;
        for (int dx = -2; dx <= 2; dx += 2) {
            int sx = clamp(px + dx, 0, int(refCam.width) - 1);
            float val = float(images[rowOff + uint(sx)]);
            refPatch[k++] = val;
            sumR += val;
            sumR2 += val * val;
        }
    }
    float refMean = sumR * (1.0f / 9.0f);
    float refVar = max(sumR2 * (1.0f / 9.0f) - refMean * refMean, 0.0f);

    float bestZ = hasValidPrior ? zPrior : 0.0f;
    float bestScore = -1.0f;
    float distantSecondBest = -1.0f;

    if (refVar >= 6.0f && neighborCount > 0) {
        // Adaptive sub-pixel depth sampling (~0.25 mm spacing, capped at 224 steps)
        uint adaptiveSteps = uint(clamp(ceil((zMax - zMin) / 0.25f), float(max(sweepSteps, 32u)), 224.0f));
        float dz = (zMax - zMin) / float(adaptiveSteps - 1);
        for (uint s = 0; s < adaptiveSteps; ++s) {
            float zHyp = zMin + float(s) * dz;
            float score = pmEvaluateZnccAtDepth(
                zHyp, px, py, refCam, views, images, masks, params, refPatch, refMean, refVar
            );
            if (score > bestScore) {
                bestScore = score;
                bestZ = zHyp;
            }
        }
        // Check peak uniqueness: reject flat/periodic correlation curves
        float sepMm = max(dz * 4.0f, 2.5f);
        for (uint s = 0; s < adaptiveSteps; s += 3) {
            float zHyp = zMin + float(s) * dz;
            if (abs(zHyp - bestZ) < sepMm) {
                continue;
            }
            float score = pmEvaluateZnccAtDepth(
                zHyp, px, py, refCam, views, images, masks, params, refPatch, refMean, refVar
            );
            if (score > distantSecondBest) {
                distantSecondBest = score;
            }
        }

        // Local 3-scale golden-step refinement around bestZ (sub-voxel depth precision)
        float refineStep = dz * 0.5f;
        for (int iter = 0; iter < 3; ++iter) {
            float zMinus = clamp(bestZ - refineStep, zMin, zMax);
            float zPlus = clamp(bestZ + refineStep, zMin, zMax);
            float sMinus = pmEvaluateZnccAtDepth(
                zMinus, px, py, refCam, views, images, masks, params, refPatch, refMean, refVar
            );
            float sPlus = pmEvaluateZnccAtDepth(
                zPlus, px, py, refCam, views, images, masks, params, refPatch, refMean, refVar
            );
            if (sMinus > bestScore && sMinus >= sPlus) {
                bestScore = sMinus;
                bestZ = zMinus;
            } else if (sPlus > bestScore) {
                bestScore = sPlus;
                bestZ = zPlus;
            }
            refineStep *= 0.45f;
        }
    }

    float peakMargin = bestScore - max(distantSecondBest, 0.0f);
    float reqScore = (refVar < 30.0f) ? max(minZncc, 0.72f) : minZncc;
    bool mvsReliable = (bestScore >= reqScore) && (peakMargin >= 0.035f);

    if (hasValidPrior) {
        if (mvsReliable && abs(bestZ - zPrior) <= lidarBandMm * 0.85f) {
            // Weight reliable MVS strongly above noisy LiDAR prior
            float conf = clamp((bestScore - minZncc) / max(1.0f - minZncc, 0.05f), 0.35f, 1.0f);
            float wMvs = conf * 4.0f;
            float wPrior = 0.5f;
            outDepth[outIdx] = (bestZ * wMvs + zPrior * wPrior) / (wMvs + wPrior);
            outConf[outIdx] = 1.0f;
        } else {
            outDepth[outIdx] = zPrior;
            outConf[outIdx] = 0.70f;
        }
    } else if (mvsReliable) {
        // Confidence >= 0.48 clears Elena's 0.45 free-space carving gate
        float conf = clamp((bestScore - minZncc) / max(1.0f - minZncc, 0.05f), 0.48f, 1.0f);
        outDepth[outIdx] = bestZ;
        outConf[outIdx] = conf;
    } else {
        // Pure MVS: NEVER emit fake zHullFront (prevents pinning Visual-Hull Z-cone apex);
        // leave 0.0 for spatial depth propagation passes to fill smoothly from reliable anchors.
        outDepth[outIdx] = 0.0f;
        outConf[outIdx] = 0.0f;
    }
}

/// Lightweight spatial depth propagation across low-texture matte faces using exact perspective
/// inverse-depth interpolation between opposing edge-stopped reliable anchors + photometric verification.
kernel void mvs_propagate_depth(
    device const PMView* views [[buffer(0)]],
    device const uchar* images [[buffer(1)]],
    device const uchar* masks [[buffer(2)]],
    device const float* inDepth [[buffer(3)]],
    device const float* inConf [[buffer(4)]],
    device float* outDepth [[buffer(5)]],
    device float* outConf [[buffer(6)]],
    constant PMParams& params [[buffer(7)]],
    uint2 gid [[thread_position_in_grid]]
) {
    PMView refCam = views[params.hullDimsAndRef.w];
    if (gid.x >= refCam.width || gid.y >= refCam.height) {
        return;
    }
    uint outIdx = gid.y * refCam.width + gid.x;
    if (refCam.hasMask != 0) {
        if (masks[refCam.maskOffset + outIdx] < 128) {
            outDepth[outIdx] = 0.0f;
            outConf[outIdx] = 0.0f;
            return;
        }
    }

    float d0 = inDepth[outIdx];
    float c0 = inConf[outIdx];
    if (c0 >= 0.45f && d0 > 1.0f && isfinite(d0)) {
        outDepth[outIdx] = d0;
        outConf[outIdx] = c0;
        return;
    }

    float i0 = float(images[refCam.imageOffset + outIdx]);
    int px = int(gid.x);
    int py = int(gid.y);
    int w = int(refCam.width);
    int h = int(refCam.height);

    const int2 dirs[8] = {
        int2(1, 0), int2(-1, 0),
        int2(0, 1), int2(0, -1),
        int2(1, 1), int2(-1, -1),
        int2(1, -1), int2(-1, 1)
    };
    const int radii[13] = { 1, 2, 3, 5, 8, 12, 18, 26, 36, 48, 64, 88, 116 };

    float hitD[8];
    float hitC[8];
    float hitDist[8];
    float hitDiff[8];
    bool hasHit[8];

    for (int r = 0; r < 8; ++r) {
        hasHit[r] = false;
        hitD[r] = 0.0f;
        hitC[r] = 0.0f;
        hitDist[r] = 0.0f;
        hitDiff[r] = 255.0f;
        int2 dir = dirs[r];
        float stepScale = (dir.x != 0 && dir.y != 0) ? 1.41421356f : 1.0f;

        for (int s = 0; s < 13; ++s) {
            int rad = radii[s];
            int qx = px + dir.x * rad;
            int qy = py + dir.y * rad;
            if (qx < 0 || qx >= w || qy < 0 || qy >= h) {
                break;
            }
            uint qIdx = uint(qy) * refCam.width + uint(qx);
            if (refCam.hasMask != 0 && masks[refCam.maskOffset + qIdx] < 128) {
                break;
            }
            float iq = float(images[refCam.imageOffset + qIdx]);
            float diff = abs(iq - i0);
            if (diff > 36.0f) {
                // Edge-stop at strong intensity/shadow discontinuities (pockets, rims, holes)
                break;
            }
            float nc = inConf[qIdx];
            float nd = inDepth[qIdx];
            if (nc >= 0.45f && isfinite(nd) && nd > 1.0f) {
                hasHit[r] = true;
                hitD[r] = nd;
                hitC[r] = nc;
                hitDist[r] = float(rad) * stepScale;
                hitDiff[r] = diff;
                break;
            }
        }
    }

    // Prefer exact projective planar inverse-depth interpolation across opposing pairs
    float pairInvZSum = 0.0f;
    float pairWSum = 0.0f;
    int pairCount = 0;
    for (int p = 0; p < 4; ++p) {
        int a = p * 2;
        int b = a + 1;
        if (hasHit[a] && hasHit[b]) {
            float da = hitD[a];
            float db = hitD[b];
            float spanDist = hitDist[a] + hitDist[b];
            float t = hitDist[a] / max(spanDist, 1.0f);
            float invZ = mix(1.0f / da, 1.0f / db, t);
            float avgDiff = 0.5f * (hitDiff[a] + hitDiff[b]);
            float wColor = exp(-0.5f * (avgDiff / 16.0f) * (avgDiff / 16.0f));
            float wSpan = 1.0f / (1.0f + spanDist * 0.03f);
            float wConf = min(hitC[a], hitC[b]);
            float wPair = wColor * wSpan * wConf;
            pairInvZSum += invZ * wPair;
            pairWSum += wPair;
            pairCount++;
        }
    }

    float zCand = 0.0f;
    bool fromPair = false;
    if (pairCount >= 1 && pairWSum > 1e-6f) {
        zCand = 1.0f / max(pairInvZSum / pairWSum, 1e-6f);
        fromPair = true;
    } else {
        // Fallback: bilateral weighted average of >= 2 agreeing one-sided anchors
        float oneInvZSum = 0.0f;
        float oneWSum = 0.0f;
        int oneCount = 0;
        for (int r = 0; r < 8; ++r) {
            if (!hasHit[r]) {
                continue;
            }
            float wColor = exp(-0.5f * (hitDiff[r] / 14.0f) * (hitDiff[r] / 14.0f));
            float wDist = 1.0f / (1.0f + hitDist[r] * 0.06f);
            float wOne = wColor * wDist * hitC[r];
            oneInvZSum += (1.0f / hitD[r]) * wOne;
            oneWSum += wOne;
            oneCount++;
        }
        if (oneCount >= 2 && oneWSum > 1e-6f) {
            zCand = 1.0f / max(oneInvZSum / oneWSum, 1e-6f);
        }
    }

    if (zCand > 1.0f && isfinite(zCand)) {
        float l1Sim = pmEvaluateMatteL1AtDepth(zCand, px, py, refCam, views, images, masks, params);
        if (l1Sim >= 0.72f) {
            float normSim = clamp((l1Sim - 0.72f) / 0.28f, 0.0f, 1.0f);
            float propConf = fromPair ? (0.50f + 0.20f * normSim) : (0.48f + 0.10f * normSim);
            if (propConf > c0) {
                outDepth[outIdx] = zCand;
                outConf[outIdx] = propConf;
                return;
            }
        }
    }

    outDepth[outIdx] = d0;
    outConf[outIdx] = c0;
}

struct PMFilterParams {
    uint4 dimsAndPad; // x = width, y = height
};

kernel void mvs_median_filter_depth(
    device const float* inDepth [[buffer(0)]],
    device const float* inConf [[buffer(1)]],
    device float* outDepth [[buffer(2)]],
    device float* outConf [[buffer(3)]],
    constant PMFilterParams& params [[buffer(4)]],
    uint2 gid [[thread_position_in_grid]]
) {
    uint w = params.dimsAndPad.x;
    uint h = params.dimsAndPad.y;
    if (gid.x >= w || gid.y >= h) {
        return;
    }
    uint idx = gid.y * w + gid.x;
    float c0 = inConf[idx];
    float d0 = inDepth[idx];
    if (c0 <= 0.0f || d0 <= 0.0f) {
        outDepth[idx] = 0.0f;
        outConf[idx] = 0.0f;
        return;
    }

    float vals[9];
    int count = 0;
    float confSum = 0.0f;
    for (int dy = -1; dy <= 1; ++dy) {
        int sy = clamp(int(gid.y) + dy, 0, int(h) - 1);
        for (int dx = -1; dx <= 1; ++dx) {
            int sx = clamp(int(gid.x) + dx, 0, int(w) - 1);
            uint nIdx = uint(sy) * w + uint(sx);
            float nd = inDepth[nIdx];
            float nc = inConf[nIdx];
            if (nd > 0.0f && nc > 0.0f) {
                vals[count++] = nd;
                confSum += nc;
            }
        }
    }
    if (count < 3) {
        outDepth[idx] = 0.0f;
        outConf[idx] = 0.0f;
        return;
    }
    for (int i = 1; i < count; ++i) {
        float key = vals[i];
        int j = i - 1;
        while (j >= 0 && vals[j] > key) {
            vals[j + 1] = vals[j];
            j--;
        }
        vals[j + 1] = key;
    }
    float med = vals[count / 2];
    if (abs(d0 - med) > 2.5f && c0 < 0.85f) {
        outDepth[idx] = med;
        outConf[idx] = (confSum / float(count)) * 0.75f;
    } else {
        outDepth[idx] = med;
        outConf[idx] = c0;
    }
}

/// Multi-view 3D geometric consistency filter for pure-MVS depth maps:
/// unprojects each pixel's depth into 3D, projects into up to 4 neighbor views, and zeros out
/// hallucinations that fail 3D depth agreement within `tolMm = max(1.5, voxelSizeMm * 5.0)`.
kernel void mvs_geometric_consistency(
    device const PMView* views [[buffer(0)]],
    device const float* allInDepth [[buffer(1)]],
    device const float* allInConf [[buffer(2)]],
    device float* outDepth [[buffer(3)]],
    device float* outConf [[buffer(4)]],
    constant PMParams& params [[buffer(5)]],
    uint2 gid [[thread_position_in_grid]]
) {
    PMView refCam = views[params.hullDimsAndRef.w];
    if (gid.x >= refCam.width || gid.y >= refCam.height) {
        return;
    }
    uint localIdx = gid.y * refCam.width + gid.x;
    uint refGlobalIdx = refCam.mvsOffset + localIdx;
    float d = allInDepth[refGlobalIdx];
    float c0 = allInConf[refGlobalIdx];
    if (!isfinite(d) || !isfinite(c0) || d <= 1.0f || c0 <= 0.0f) {
        outDepth[localIdx] = 0.0f;
        outConf[localIdx] = 0.0f;
        return;
    }

    uint neighborCount = min(params.configU.x, 4u);
    if (neighborCount == 0u) {
        outDepth[localIdx] = d;
        outConf[localIdx] = c0;
        return;
    }

    // Unproject (gid.x, gid.y, d) from refCam into world coordinates
    float rx = (float(gid.x) - refCam.k.z) / refCam.k.x;
    float ry = (float(gid.y) - refCam.k.w) / refCam.k.y;
    float3 pc = float3(rx * d, ry * d, d);
    float3 dp = pc - float3(refCam.r0.w, refCam.r1.w, refCam.r2.w);
    float3 pw = float3(
        refCam.r0.x * dp.x + refCam.r1.x * dp.y + refCam.r2.x * dp.z,
        refCam.r0.y * dp.x + refCam.r1.y * dp.y + refCam.r2.y * dp.z,
        refCam.r0.z * dp.x + refCam.r1.z * dp.y + refCam.r2.z * dp.z
    );

    float tolMm = max(params.configF.z, 1.5f);
    uint agreeCount = 0u;
    for (uint ni = 0u; ni < neighborCount; ++ni) {
        PMView srcCam = views[params.neighborIndices[ni]];
        float sxc = dot(srcCam.r0.xyz, pw) + srcCam.r0.w;
        float syc = dot(srcCam.r1.xyz, pw) + srcCam.r1.w;
        float szc = dot(srcCam.r2.xyz, pw) + srcCam.r2.w;
        if (szc <= 1e-3f) {
            continue;
        }
        float su = srcCam.k.x * (sxc / szc) + srcCam.k.z;
        float sv = srcCam.k.y * (syc / szc) + srcCam.k.w;
        int nx = int(floor(su + 0.5f));
        int ny = int(floor(sv + 0.5f));
        if (nx < 0 || nx >= int(srcCam.width) || ny < 0 || ny >= int(srcCam.height)) {
            continue;
        }
        uint nbrIdx = srcCam.mvsOffset + uint(ny) * srcCam.width + uint(nx);
        float dNbr = allInDepth[nbrIdx];
        float cNbr = allInConf[nbrIdx];
        if (isfinite(dNbr) && isfinite(cNbr) && dNbr > 1.0f && cNbr > 0.0f && abs(dNbr - szc) <= tolMm) {
            agreeCount++;
        }
    }

    bool keep = (agreeCount >= 1u);
    if (neighborCount >= 3u && c0 < 0.70f && agreeCount < 2u) {
        keep = false;
    }
    if (keep) {
        outDepth[localIdx] = d;
        outConf[localIdx] = (agreeCount >= 2u) ? min(1.0f, max(c0, 0.55f)) : c0;
    } else {
        outDepth[localIdx] = 0.0f;
        outConf[localIdx] = 0.0f;
    }
}
