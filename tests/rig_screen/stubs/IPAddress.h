// SPDX-License-Identifier: AGPL-3.0-or-later
#pragma once
class IPAddress {
 public:
  IPAddress() {}
  IPAddress(int, int, int, int) {}
  bool operator==(const IPAddress&) const { return true; }  // Nobody asks for the angles over the network here
};
