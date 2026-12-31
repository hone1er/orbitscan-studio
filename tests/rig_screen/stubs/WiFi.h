// SPDX-License-Identifier: AGPL-3.0-or-later
#pragma once
constexpr int WL_CONNECTED = 3;
struct FakeWiFi {
  int status() const;
};
extern FakeWiFi WiFi;
class WiFiClient {};
