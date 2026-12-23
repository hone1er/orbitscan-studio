// SPDX-License-Identifier: AGPL-3.0-or-later
#include "ota_security.h"

#include <stdio.h>
#include <string.h>

#if defined(ARDUINO) && !defined(ORBITSCAN_NATIVE_TEST)
#include <mbedtls/ecp.h>
#include <mbedtls/md.h>
#include <mbedtls/pk.h>
#include <mbedtls/sha256.h>
#endif

namespace orbitscan {

static int hexNibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return 10 + (c - 'a');
  if (c >= 'A' && c <= 'F') return 10 + (c - 'A');
  return -1;
}

static char toLowerAscii(char c) {
  return (c >= 'A' && c <= 'Z') ? static_cast<char>(c - 'A' + 'a') : c;
}

bool isArmParkedForOta(const RigInterlockState& state, float armDeg) {
  if (state.elevMode == 1 && !state.armHomed) {
    // Unhomed XL stepper has not been lifted by firmware (EN disabled at boot);
    // user still confirms phone OFF cradle & arm parked via confirm_hardware:true.
    return true;
  }
  return armDeg <= (ARM_PARK_DEG + ARM_PARK_TOLERANCE_DEG);
}

InterlockResult canStartOta(const OtaGateInput& input) {
  if (!input.otaPublicKeyConfigured) {
    return InterlockResult{
        false,
        503,
        "OTA disabled: no trusted ECDSA P-256 public key compiled into firmware",
    };
  }
  if (!input.authenticated) {
    return InterlockResult{
        false,
        401,
        "Unauthorized: OTA requires a configured API token",
    };
  }
  if (!input.confirmHardware) {
    return InterlockResult{
        false,
        400,
        "OTA requires confirm_hardware:true (verify USB-C unplugged, phone OFF cradle, and arm parked)",
    };
  }
  if (!isMotorIdle(input.interlock)) {
    return InterlockResult{
        false,
        409,
        "Cannot start OTA while motors or homing are active",
    };
  }
  if (!input.armParked) {
    return InterlockResult{
        false,
        409,
        "Park the elevation arm at or below 22 deg (phone OFF cradle) before starting OTA",
    };
  }
  return InterlockResult{true, 200, nullptr};
}

bool isValidSha256Hex(const char* hex) {
  if (hex == nullptr) return false;
  size_t len = strlen(hex);
  if (len != 64U) return false;
  for (size_t i = 0; i < 64U; i++) {
    if (hexNibble(hex[i]) < 0) return false;
  }
  return true;
}

bool decodeHexBytes(const char* hex, uint8_t* outBuf, size_t maxOut, size_t* outLen) {
  if (hex == nullptr || outBuf == nullptr || outLen == nullptr) return false;
  size_t len = strlen(hex);
  if (len == 0 || (len % 2U) != 0) return false;
  size_t byteCount = len / 2U;
  if (byteCount > maxOut) return false;
  for (size_t i = 0; i < byteCount; i++) {
    int hi = hexNibble(hex[i * 2U]);
    int lo = hexNibble(hex[i * 2U + 1U]);
    if (hi < 0 || lo < 0) return false;
    outBuf[i] = static_cast<uint8_t>((hi << 4) | lo);
  }
  *outLen = byteCount;
  return true;
}

bool constantTimeSha256Equal(const char expectedHex[65], const char actualHex[65]) {
  if (!isValidSha256Hex(expectedHex) || !isValidSha256Hex(actualHex)) return false;
  uint8_t diff = 0;
  for (size_t i = 0; i < 64U; i++) {
    diff |= static_cast<uint8_t>(toLowerAscii(expectedHex[i]) ^ toLowerAscii(actualHex[i]));
  }
  return diff == 0;
}

bool constantTimeStringEqual(const char* a, size_t aLen, const char* b, size_t bLen) {
  if (a == nullptr || b == nullptr) return false;
  size_t maxLen = (aLen > bLen) ? aLen : bLen;
  uint8_t diff = static_cast<uint8_t>((aLen ^ bLen) != 0 ? 1U : 0U);
  for (size_t i = 0; i < maxLen; i++) {
    uint8_t ba = (i < aLen) ? static_cast<uint8_t>(a[i]) : 0U;
    uint8_t bb = (i < bLen) ? static_cast<uint8_t>(b[i]) : 0U;
    diff |= static_cast<uint8_t>(ba ^ bb);
  }
  return diff == 0U;
}

bool isExactConfirmHardwareTrue(const char* raw) {
  if (raw == nullptr) return false;
  while (*raw == ' ' || *raw == '\t' || *raw == '\r' || *raw == '\n') raw++;
  size_t len = strlen(raw);
  while (len > 0 && (raw[len - 1] == ' ' || raw[len - 1] == '\t' ||
                     raw[len - 1] == '\r' || raw[len - 1] == '\n')) {
    len--;
  }
  if (len != 4U) return false;
  return toLowerAscii(raw[0]) == 't' &&
         toLowerAscii(raw[1]) == 'r' &&
         toLowerAscii(raw[2]) == 'u' &&
         toLowerAscii(raw[3]) == 'e';
}

static bool isValidVersionString(const char* s) {
  if (s == nullptr || s[0] == '\0') return false;
  size_t len = strlen(s);
  if (len > 31U) return false;
  for (size_t i = 0; i < len; i++) {
    char c = s[i];
    bool ok = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
              (c >= 'A' && c <= 'Z') || c == '.' || c == '-' || c == '+';
    if (!ok) return false;
  }
  return true;
}

InterlockResult validateOtaManifest(const OtaManifest& manifest,
                                    uint32_t currentVersionCode,
                                    uint32_t maxSlotBytes) {
  if (manifest.versionCode == 0U || manifest.versionCode <= currentVersionCode) {
    return InterlockResult{
        false,
        400,
        "OTA anti-rollback rejected: new version_code must be strictly greater than current version_code",
    };
  }
  if (!isValidVersionString(manifest.versionStr)) {
    return InterlockResult{
        false,
        400,
        "OTA manifest missing valid version string",
    };
  }
  if (manifest.imageSize == 0U || manifest.imageSize > maxSlotBytes) {
    return InterlockResult{
        false,
        400,
        "OTA image size is zero or exceeds target OTA partition slot",
    };
  }
  if (!isValidSha256Hex(manifest.sha256Hex)) {
    return InterlockResult{
        false,
        400,
        "OTA manifest sha256 must be 64 hex characters",
    };
  }
  uint8_t sigTmp[80];
  size_t sigLen = 0;
  if (!decodeHexBytes(manifest.signatureHex, sigTmp, sizeof(sigTmp), &sigLen) || sigLen < 8U) {
    return InterlockResult{
        false,
        400,
        "OTA manifest signature must be valid hex-encoded DER ECDSA P-256 signature",
    };
  }
  return InterlockResult{true, 200, nullptr};
}

size_t formatOtaSigningPayload(const OtaManifest& manifest, char* outBuf, size_t outBufLen) {
  if (outBuf == nullptr || outBufLen == 0) return 0;
  char lowerHash[65];
  for (size_t i = 0; i < 64U; i++) {
    lowerHash[i] = toLowerAscii(manifest.sha256Hex[i]);
  }
  lowerHash[64] = '\0';
  int n = snprintf(
      outBuf,
      outBufLen,
      "%s|%lu|%s|%lu|%s",
      OTA_SIGNING_DOMAIN,
      static_cast<unsigned long>(manifest.versionCode),
      manifest.versionStr,
      static_cast<unsigned long>(manifest.imageSize),
      lowerHash);
  if (n < 0 || static_cast<size_t>(n) >= outBufLen) {
    outBuf[0] = '\0';
    return 0;
  }
  return static_cast<size_t>(n);
}

InterlockResult verifyOtaManifestSignature(const OtaManifest& manifest,
                                           uint32_t currentVersionCode,
                                           uint32_t maxSlotBytes,
                                           const uint8_t* pubKeyDer,
                                           size_t pubKeyLen,
                                           OtaSignatureVerifyFn verifyFn) {
  if (pubKeyDer == nullptr || pubKeyLen == 0 || verifyFn == nullptr) {
    return InterlockResult{
        false,
        503,
        "OTA disabled: no trusted ECDSA P-256 public key compiled into firmware",
    };
  }
  InterlockResult mfCheck = validateOtaManifest(manifest, currentVersionCode, maxSlotBytes);
  if (!mfCheck.allowed) return mfCheck;

  char payload[256];
  size_t payloadLen = formatOtaSigningPayload(manifest, payload, sizeof(payload));
  if (payloadLen == 0) {
    return InterlockResult{false, 400, "Failed to encode canonical OTA signing payload"};
  }

  uint8_t sigDer[80];
  size_t sigLen = 0;
  if (!decodeHexBytes(manifest.signatureHex, sigDer, sizeof(sigDer), &sigLen)) {
    return InterlockResult{false, 400, "Invalid OTA signature hex"};
  }

  bool valid = verifyFn(
      pubKeyDer,
      pubKeyLen,
      reinterpret_cast<const uint8_t*>(payload),
      payloadLen,
      sigDer,
      sigLen);
  if (!valid) {
    return InterlockResult{false, 400, "OTA ECDSA P-256 signature verification failed"};
  }
  return InterlockResult{true, 200, nullptr};
}

InterlockResult verifyOtaImageAndSignature(const OtaManifest& manifest,
                                           const char actualSha256Hex[65],
                                           uint32_t currentVersionCode,
                                           uint32_t maxSlotBytes,
                                           const uint8_t* pubKeyDer,
                                           size_t pubKeyLen,
                                           OtaSignatureVerifyFn verifyFn) {
  InterlockResult sigCheck = verifyOtaManifestSignature(
      manifest, currentVersionCode, maxSlotBytes, pubKeyDer, pubKeyLen, verifyFn);
  if (!sigCheck.allowed) return sigCheck;

  if (!constantTimeSha256Equal(manifest.sha256Hex, actualSha256Hex)) {
    return InterlockResult{
        false,
        400,
        "OTA image SHA-256 mismatch (payload corrupted or tampered)",
    };
  }
  return InterlockResult{true, 200, nullptr};
}

const uint8_t* getCompiledOtaPublicKey(size_t* lenOut) {
#if defined(ORBITSCAN_OTA_PUBKEY_SPKI_DER_LEN) && (ORBITSCAN_OTA_PUBKEY_SPKI_DER_LEN > 0)
  if (lenOut != nullptr) *lenOut = ORBITSCAN_OTA_PUBKEY_SPKI_DER_LEN;
  return ORBITSCAN_OTA_PUBKEY_SPKI_DER;
#else
  if (lenOut != nullptr) *lenOut = 0;
  return nullptr;
#endif
}

#if defined(ARDUINO) && !defined(ORBITSCAN_NATIVE_TEST)
bool verifyEcdsaP256MbedTls(const uint8_t* pubKeyDer,
                            size_t pubKeyLen,
                            const uint8_t* payload,
                            size_t payloadLen,
                            const uint8_t* sigDer,
                            size_t sigLen) {
  if (pubKeyDer == nullptr || pubKeyLen == 0 || payload == nullptr || payloadLen == 0 ||
      sigDer == nullptr || sigLen == 0) {
    return false;
  }

  mbedtls_pk_context pk;
  mbedtls_pk_init(&pk);
  bool ok = false;

  if (mbedtls_pk_parse_public_key(&pk, pubKeyDer, pubKeyLen) == 0 &&
      mbedtls_pk_get_type(&pk) == MBEDTLS_PK_ECKEY) {
    const mbedtls_ecp_keypair* ec = mbedtls_pk_ec(pk);
    if (ec != nullptr && ec->grp.id == MBEDTLS_ECP_DP_SECP256R1) {
      uint8_t digest[32];
      if (mbedtls_sha256_ret(payload, payloadLen, digest, 0) == 0) {
        if (mbedtls_pk_verify(&pk, MBEDTLS_MD_SHA256, digest, sizeof(digest), sigDer, sigLen) == 0) {
          ok = true;
        }
      }
    }
  }

  mbedtls_pk_free(&pk);
  return ok;
}
#endif

}  // namespace orbitscan
