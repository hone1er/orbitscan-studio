// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The page with a QR code for a phone: to pair it with OrbitScan Studio, or to join the setup Wi-Fi of the rig.
 *
 * Only Studio can make a code for pairing. That code opens the door to Studio, so it comes sealed for this one rig:
 * nobody who listens on the network can read it, nor anyone who only claims to be the rig. SECURITY.md has the details.
 */

#pragma once

#include <Arduino.h>
#include <OrbitScanScreens.h>

static constexpr size_t RIG_KEY_BYTES = 32;

void codePageSetKey(const uint8_t secret[RIG_KEY_BYTES]);  // Random, always the same on one rig, and never leaves it
const char* codePagePublicKey();                           // What Studio seals for, 64 hex digits. "" without a key

void codePagePairPhone();  // Asks Studio for a code, and shows it when it comes
void codePageJoinWifi();   // The setup Wi-Fi of this rig, with its password
void codePageClose();
bool codePageIsOpen();
void codePageShow(orbitscan::ScreenPage& page);

// What Studio answers: a code, or two lines about why there is none
struct PairingAnswer {
  uint32_t request;       // Number of the request
  const char* studioKey;  // Hex digits, and so is the next one
  const char* sealed;     // The link, or "" without a code
  uint32_t seconds;       // How long the code works
  const char* line1;
  const char* line2;
};
bool codePageTake(const PairingAnswer& answer);  // False if nobody waits for it, or it cannot be used on this rig
