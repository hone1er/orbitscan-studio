// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Host Unit Tests for Signed LAN OTA Security & Safety Gates ([env:native]).
 */

#include <string.h>
#include <unity.h>

#include "config.h"
#include "ota_security.h"
#include "safety_interlocks.h"

using namespace orbitscan;

static const uint8_t kFakePubKeyDer[4] = {0x30, 0x59, 0x30, 0x13};
static const char kValidSha256[65] =
    "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
static const char kTamperedSha256[65] =
    "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdee";
// Synthetic valid-hex DER-shaped signature bytes for pluggable host verifier callback
static const char kValidSigHex[] = "30440220112233445566778802208877665544332211";
static const char kBadSigHex[]   = "30440220ffffffffffffffff02200000000000000000";

static bool fakeVerifyAlwaysPass(const uint8_t* pubKey,
                                 size_t pubKeyLen,
                                 const uint8_t* payload,
                                 size_t payloadLen,
                                 const uint8_t* sigDer,
                                 size_t sigLen) {
  (void)pubKey;
  (void)pubKeyLen;
  (void)payload;
  (void)payloadLen;
  return (sigDer != nullptr && sigLen >= 8U && sigDer[0] == 0x30 && sigDer[4] == 0x11);
}

static OtaManifest makeValidManifest() {
  OtaManifest mf{};
  mf.versionCode = FW_VERSION_CODE + 1U;
  strncpy(mf.versionStr, "0.2.1", sizeof(mf.versionStr) - 1);
  mf.imageSize = 1085440U;
  strncpy(mf.sha256Hex, kValidSha256, sizeof(mf.sha256Hex) - 1);
  strncpy(mf.signatureHex, kValidSigHex, sizeof(mf.signatureHex) - 1);
  return mf;
}

static OtaGateInput makeSafeGateInput() {
  OtaGateInput g{};
  resetToBootSafeState(g.interlock);
  g.authenticated = true;
  g.confirmHardware = true;
  g.otaPublicKeyConfigured = true;
  g.armParked = true;
  return g;
}

void setUp() {}
void tearDown() {}

void test_ota_gate_fails_closed_without_public_key() {
  size_t compiledLen = 999;
  const uint8_t* compiledKey = getCompiledOtaPublicKey(&compiledLen);
  TEST_ASSERT_NULL(compiledKey);
  TEST_ASSERT_EQUAL_UINT(0, compiledLen);

  OtaGateInput g = makeSafeGateInput();
  g.otaPublicKeyConfigured = false;
  InterlockResult res = canStartOta(g);
  TEST_ASSERT_FALSE(res.allowed);
  TEST_ASSERT_EQUAL_INT(503, res.httpStatus);
}

void test_ota_gate_enforces_auth_confirm_idle_and_parked() {
  // Missing auth -> 401
  OtaGateInput noAuth = makeSafeGateInput();
  noAuth.authenticated = false;
  TEST_ASSERT_EQUAL_INT(401, canStartOta(noAuth).httpStatus);

  // Missing confirm_hardware -> 400
  OtaGateInput noConfirm = makeSafeGateInput();
  noConfirm.confirmHardware = false;
  TEST_ASSERT_EQUAL_INT(400, canStartOta(noConfirm).httpStatus);

  // Turntable moving -> 409
  OtaGateInput busyTT = makeSafeGateInput();
  busyTT.interlock.stepperMoving = true;
  TEST_ASSERT_EQUAL_INT(409, canStartOta(busyTT).httpStatus);

  // Elevation homing -> 409
  OtaGateInput busyHome = makeSafeGateInput();
  busyHome.interlock.homePhase = HOME_SEEK_SWITCH;
  TEST_ASSERT_EQUAL_INT(409, canStartOta(busyHome).httpStatus);

  // Arm not parked -> 409
  OtaGateInput unparked = makeSafeGateInput();
  unparked.armParked = false;
  TEST_ASSERT_EQUAL_INT(409, canStartOta(unparked).httpStatus);

  // Helper check: XL homed at 45 deg is NOT parked; parked at 20 deg IS parked
  RigInterlockState xl{};
  xl.elevMode = 1;
  xl.armHomed = true;
  TEST_ASSERT_FALSE(isArmParkedForOta(xl, 45.0f));
  TEST_ASSERT_TRUE(isArmParkedForOta(xl, 20.0f));

  // All safe -> 200
  OtaGateInput ok = makeSafeGateInput();
  InterlockResult allowed = canStartOta(ok);
  TEST_ASSERT_TRUE(allowed.allowed);
  TEST_ASSERT_EQUAL_INT(200, allowed.httpStatus);
}

void test_ota_anti_rollback_and_size_bounds() {
  OtaManifest mf = makeValidManifest();

  // Equal version_code rejected
  mf.versionCode = FW_VERSION_CODE;
  TEST_ASSERT_FALSE(validateOtaManifest(mf, FW_VERSION_CODE, OTA_MAX_IMAGE_BYTES).allowed);

  // Lower version_code rejected
  mf.versionCode = FW_VERSION_CODE - 1U;
  TEST_ASSERT_FALSE(validateOtaManifest(mf, FW_VERSION_CODE, OTA_MAX_IMAGE_BYTES).allowed);

  // Zero version_code rejected
  mf.versionCode = 0U;
  TEST_ASSERT_FALSE(validateOtaManifest(mf, FW_VERSION_CODE, OTA_MAX_IMAGE_BYTES).allowed);

  // Oversized image (> min_spiffs.csv 1,966,080 B) rejected
  mf = makeValidManifest();
  mf.imageSize = OTA_MAX_IMAGE_BYTES + 1U;
  TEST_ASSERT_FALSE(validateOtaManifest(mf, FW_VERSION_CODE, OTA_MAX_IMAGE_BYTES).allowed);

  // Zero-byte image rejected
  mf.imageSize = 0U;
  TEST_ASSERT_FALSE(validateOtaManifest(mf, FW_VERSION_CODE, OTA_MAX_IMAGE_BYTES).allowed);
}

void test_ota_rejects_bad_signature_and_tampered_payload_digest() {
  // Bad signature rejected
  OtaManifest badSig = makeValidManifest();
  strncpy(badSig.signatureHex, kBadSigHex, sizeof(badSig.signatureHex) - 1);
  InterlockResult badSigRes = verifyOtaImageAndSignature(
      badSig, kValidSha256, FW_VERSION_CODE, OTA_MAX_IMAGE_BYTES,
      kFakePubKeyDer, sizeof(kFakePubKeyDer), fakeVerifyAlwaysPass);
  TEST_ASSERT_FALSE(badSigRes.allowed);
  TEST_ASSERT_EQUAL_INT(400, badSigRes.httpStatus);

  // Tampered payload digest (valid manifest signature, mismatched streamed SHA-256) rejected
  OtaManifest goodMf = makeValidManifest();
  InterlockResult tamperedRes = verifyOtaImageAndSignature(
      goodMf, kTamperedSha256, FW_VERSION_CODE, OTA_MAX_IMAGE_BYTES,
      kFakePubKeyDer, sizeof(kFakePubKeyDer), fakeVerifyAlwaysPass);
  TEST_ASSERT_FALSE(tamperedRes.allowed);
  TEST_ASSERT_EQUAL_INT(400, tamperedRes.httpStatus);

  // Valid signed upgrade accepted!
  InterlockResult okRes = verifyOtaImageAndSignature(
      goodMf, kValidSha256, FW_VERSION_CODE, OTA_MAX_IMAGE_BYTES,
      kFakePubKeyDer, sizeof(kFakePubKeyDer), fakeVerifyAlwaysPass);
  TEST_ASSERT_TRUE(okRes.allowed);
  TEST_ASSERT_EQUAL_INT(200, okRes.httpStatus);
}

void test_canonical_signing_payload_format() {
  OtaManifest mf = makeValidManifest();
  mf.versionCode = 201U;
  char buf[256];
  size_t len = formatOtaSigningPayload(mf, buf, sizeof(buf));
  TEST_ASSERT_TRUE(len > 0);
  const char* expected =
      "orbitscan-ota-v1|201|0.2.1|1085440|"
      "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
  TEST_ASSERT_EQUAL_STRING(expected, buf);

  // Version allowlist rejects underscore (aligned with tools/sign_firmware.py)
  OtaManifest badVer = makeValidManifest();
  strncpy(badVer.versionStr, "0.2.1_rc1", sizeof(badVer.versionStr) - 1);
  TEST_ASSERT_FALSE(validateOtaManifest(badVer, FW_VERSION_CODE, OTA_MAX_IMAGE_BYTES).allowed);
}

void test_constant_time_token_and_exact_confirm_hardware() {
  TEST_ASSERT_TRUE(constantTimeStringEqual("secret-token-123", 16, "secret-token-123", 16));
  TEST_ASSERT_FALSE(constantTimeStringEqual("secret-token-123", 16, "secret-token-124", 16));
  TEST_ASSERT_FALSE(constantTimeStringEqual("secret-token-123", 16, "secret-token-12", 15));
  TEST_ASSERT_FALSE(constantTimeStringEqual(nullptr, 0, "abc", 3));

  TEST_ASSERT_TRUE(isExactConfirmHardwareTrue("true"));
  TEST_ASSERT_TRUE(isExactConfirmHardwareTrue(" TRUE "));
  TEST_ASSERT_FALSE(isExactConfirmHardwareTrue("1"));
  TEST_ASSERT_FALSE(isExactConfirmHardwareTrue("yes"));
  TEST_ASSERT_FALSE(isExactConfirmHardwareTrue("true1"));
  TEST_ASSERT_FALSE(isExactConfirmHardwareTrue(""));
  TEST_ASSERT_FALSE(isExactConfirmHardwareTrue(nullptr));
}

int main(int argc, char** argv) {
  (void)argc;
  (void)argv;
  UNITY_BEGIN();
  RUN_TEST(test_ota_gate_fails_closed_without_public_key);
  RUN_TEST(test_ota_gate_enforces_auth_confirm_idle_and_parked);
  RUN_TEST(test_ota_anti_rollback_and_size_bounds);
  RUN_TEST(test_ota_rejects_bad_signature_and_tampered_payload_digest);
  RUN_TEST(test_canonical_signing_payload_format);
  RUN_TEST(test_constant_time_token_and_exact_confirm_hardware);
  return UNITY_END();
}
