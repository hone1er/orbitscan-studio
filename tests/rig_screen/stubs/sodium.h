// SPDX-License-Identifier: AGPL-3.0-or-later
// As much of libsodium as the rig uses. The test in Python does the work, with the same library as OrbitScan Studio.
#pragma once
#include <stddef.h>
constexpr size_t crypto_hash_sha256_BYTES = 32;
constexpr size_t crypto_aead_chacha20poly1305_ietf_ABYTES = 16;
constexpr size_t crypto_aead_chacha20poly1305_ietf_NPUBBYTES = 12;
int crypto_scalarmult_base(unsigned char* q, const unsigned char* n);
int crypto_scalarmult(unsigned char* q, const unsigned char* n, const unsigned char* p);
int crypto_hash_sha256(unsigned char* out, const unsigned char* in, unsigned long long size);
int crypto_aead_chacha20poly1305_ietf_decrypt(unsigned char* m, unsigned long long* mlen, unsigned char* nsec,
                                              const unsigned char* c, unsigned long long clen, const unsigned char* ad,
                                              unsigned long long adlen, const unsigned char* npub, const unsigned char* k);
