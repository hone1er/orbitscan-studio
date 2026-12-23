// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Pure C++ Signed LAN OTA Security & Safety Gate Core.
 *
 * Zero Arduino/ESP-IDF dependencies in all manifest, anti-rollback, digest,
 * and interlock gate logic so PlatformIO [env:native] exercises the exact
 * production implementation. On ESP32 ([env:esp32dev]), ECDSA P-256 verification
 * uses ESP-IDF's built-in mbedTLS stack (`mbedtls_pk_verify`).
 */

#pragma once

#include <stddef.h>
#include <stdint.h>

#include "config.h"
#include "safety_interlocks.h"

namespace orbitscan {

struct OtaManifest {
  uint32_t versionCode = 0;
  char versionStr[32] = {0};
  uint32_t imageSize = 0;
  char sha256Hex[65] = {0};
  char signatureHex[161] = {0};
};

struct OtaGateInput {
  bool authenticated = false;
  bool confirmHardware = false;
  bool otaPublicKeyConfigured = false;
  RigInterlockState interlock = {};
  bool armParked = false;
};

using OtaSignatureVerifyFn = bool (*)(const uint8_t* pubKeyDer,
                                      size_t pubKeyLen,
                                      const uint8_t* payload,
                                      size_t payloadLen,
                                      const uint8_t* sigDer,
                                      size_t sigLen);

bool isArmParkedForOta(const RigInterlockState& state, float armDeg);

/// Safety interlock gate for starting OTA (fails closed when no public key is compiled in).
InterlockResult canStartOta(const OtaGateInput& input);

/// Validates monotonic anti-rollback version_code, image size bounds, SHA-256 hex, and signature hex.
InterlockResult validateOtaManifest(const OtaManifest& manifest,
                                    uint32_t currentVersionCode,
                                    uint32_t maxSlotBytes);

bool isValidSha256Hex(const char* hex);
bool decodeHexBytes(const char* hex, uint8_t* outBuf, size_t maxOut, size_t* outLen);
bool constantTimeSha256Equal(const char expectedHex[65], const char actualHex[65]);
bool constantTimeStringEqual(const char* a, size_t aLen, const char* b, size_t bLen);
bool isExactConfirmHardwareTrue(const char* raw);

/// Formats canonical signing payload: "orbitscan-ota-v1|<version_code>|<version_str>|<size>|<sha256_lower>"
size_t formatOtaSigningPayload(const OtaManifest& manifest, char* outBuf, size_t outBufLen);

/// Verifies manifest + ECDSA P-256 signature (pre-flash gate before touching inactive OTA partition).
InterlockResult verifyOtaManifestSignature(const OtaManifest& manifest,
                                           uint32_t currentVersionCode,
                                           uint32_t maxSlotBytes,
                                           const uint8_t* pubKeyDer,
                                           size_t pubKeyLen,
                                           OtaSignatureVerifyFn verifyFn);

/// Verifies manifest + actual streamed SHA-256 digest + ECDSA P-256 signature before activating OTA slot.
InterlockResult verifyOtaImageAndSignature(const OtaManifest& manifest,
                                           const char actualSha256Hex[65],
                                           uint32_t currentVersionCode,
                                           uint32_t maxSlotBytes,
                                           const uint8_t* pubKeyDer,
                                           size_t pubKeyLen,
                                           OtaSignatureVerifyFn verifyFn);

/// Returns compiled-in SPKI DER ECDSA P-256 public key if configured (nullptr / 0 when unconfigured -> fail closed).
const uint8_t* getCompiledOtaPublicKey(size_t* lenOut);

#if defined(ARDUINO) && !defined(ORBITSCAN_NATIVE_TEST)
/// Hardware ECDSA P-256 (SECP256R1 + SHA-256, ASN.1 DER signature) verifier via built-in ESP32 mbedTLS.
bool verifyEcdsaP256MbedTls(const uint8_t* pubKeyDer,
                            size_t pubKeyLen,
                            const uint8_t* payload,
                            size_t payloadLen,
                            const uint8_t* sigDer,
                            size_t sigLen);
#endif

}  // namespace orbitscan
