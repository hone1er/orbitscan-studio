// SPDX-License-Identifier: AGPL-3.0-or-later
#pragma once
#include <IPAddress.h>
#include <stddef.h>
#include <stdint.h>
struct WiFiUDP {
  int beginPacket(IPAddress, uint16_t) { return 0; }
  size_t write(const uint8_t*, size_t size) { return size; }
  int endPacket() { return 0; }
};
