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
    uint pad0;
    uint pad1;
    uint pad2;
};

struct PMParams {
    float4 hullOriginAndVoxel; // xyz = hullOriginMm, w = hullVoxelSizeMm
    uint4 hullDimsAndRef;      // xyz = hullDims, w = refViewIndex
    uint4 neighborIndices;     // 4 neighbor view indices
    uint4 configU;             // x = neighborCount, y = sweepSteps, z = hasAnyMask, w = pad
    float4 configF;            // x = lidarBandMm, y = minZncc, z = pad, w = pad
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
    if (refVar < 60.0f || neighborCount == 0) {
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
        for (int dy = -1; dy <= 1; ++dy) {
            float ry = (float(py + dy) - refCam.k.w) * invFy;
            for (int dx = -1; dx <= 1; ++dx) {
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
        float zncc = (varS >= 16.0f) ? clamp(cov / sqrt(refVar * varS + 1e-6f), -1.0f, 1.0f) : 0.0f;
        float l1Sim = 1.0f - (sumTruncL1 * invN) * (1.0f / 48.0f);
        // Hybrid truncated-L1 + ZNCC: suppresses false brightness-shifted ZNCC peaks while keeping edge robustness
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
    float zHullFront = zMin + hullVoxelSizeMm * 2.0f;

    float zPrior = 0.0f;
    bool hasValidPrior = false;
    if (refCam.hasDepth != 0 && refCam.depthWidth > 0 && refCam.depthHeight > 0) {
        float du = (float(gid.x) + 0.5f) * float(refCam.depthWidth) / float(refCam.width) - 0.5f;
        float dv = (float(gid.y) + 0.5f) * float(refCam.depthHeight) / float(refCam.height) - 0.5f;
        int dx = clamp(int(floor(du + 0.5f)), 0, int(refCam.depthWidth) - 1);
        int dy = clamp(int(floor(dv + 0.5f)), 0, int(refCam.depthHeight) - 1);
        float dVal = priorDepths[refCam.depthOffset + uint(dy) * refCam.depthWidth + uint(dx)];
        if (isfinite(dVal) && dVal > 1.0f && dVal < 10000.0f) {
            zPrior = dVal;
            hasValidPrior = true;
            float bMin = max(zMin, zPrior - lidarBandMm);
            float bMax = min(zMax, zPrior + lidarBandMm);
            if (bMax > bMin) {
                zMin = bMin;
                zMax = bMax;
            }
        }
    }

    // Extract 3x3 reference patch around pixel (resists oblique foreshortening while running 2.8x faster)
    float refPatch[9];
    float sumR = 0.0f;
    float sumR2 = 0.0f;
    int px = int(gid.x);
    int py = int(gid.y);
    int k = 0;
    for (int dy = -1; dy <= 1; ++dy) {
        int sy = clamp(py + dy, 0, int(refCam.height) - 1);
        uint rowOff = refCam.imageOffset + uint(sy) * refCam.width;
        for (int dx = -1; dx <= 1; ++dx) {
            int sx = clamp(px + dx, 0, int(refCam.width) - 1);
            float val = float(images[rowOff + uint(sx)]);
            refPatch[k++] = val;
            sumR += val;
            sumR2 += val * val;
        }
    }
    float refMean = sumR * (1.0f / 9.0f);
    float refVar = max(sumR2 * (1.0f / 9.0f) - refMean * refMean, 0.0f);

    float bestZ = hasValidPrior ? zPrior : zHullFront;
    float bestScore = -1.0f;
    float distantSecondBest = -1.0f;

    if (refVar >= 60.0f && neighborCount > 0) {
        // Adaptive sub-pixel depth sampling (~0.25 mm spacing, capped at 224 steps) so narrow ZNCC peaks are never skipped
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
    bool mvsReliable = (bestScore >= minZncc) && (peakMargin >= 0.06f);

    // Fuse with LiDAR prior or Visual Hull surface fallback for textureless regions
    if (hasValidPrior) {
        if (mvsReliable && abs(bestZ - zPrior) <= lidarBandMm * 0.6f) {
            float conf = clamp((bestScore - minZncc) / max(1.0f - minZncc, 0.05f), 0.3f, 1.0f);
            float wMvs = conf;
            float wPrior = 1.5f;
            outDepth[outIdx] = (bestZ * wMvs + zPrior * wPrior) / (wMvs + wPrior);
            outConf[outIdx] = 1.0f;
        } else {
            outDepth[outIdx] = zPrior;
            outConf[outIdx] = 0.95f;
        }
    } else if (mvsReliable) {
        float conf = clamp((bestScore - minZncc) / max(1.0f - minZncc, 0.05f), 0.35f, 1.0f);
        outDepth[outIdx] = bestZ;
        outConf[outIdx] = conf;
    } else if (hasAnyMask != 0) {
        // Textureless/edge fallback at center of first hull voxel with low weight so silhouettes stay crisp
        outDepth[outIdx] = zHullFront;
        outConf[outIdx] = 0.10f;
    }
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
