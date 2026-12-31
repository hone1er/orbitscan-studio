// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * HTTP REST API, Captive Portal Setup UI, NVS Storage & Wi-Fi/mDNS Lifecycle.
 */

#pragma once

#include <Arduino.h>
#include <DNSServer.h>
#include <WebServer.h>

extern WebServer server;
extern DNSServer dnsServer;
extern const char* const SETUP_CONFIRM_HARDWARE_ATTR;

void loadConfigFromNvs();
void saveConfigToNvs();

bool isBootPortalButtonHeld();
void connectWifiOrPortal(bool forcePortal);
void updateWifiReconnect();

void httpApiRegisterRoutes();

bool httpApiIsApMode();
String httpApiWifiSsid();
int httpApiWifiRssi();  // dBm, or 0 while not connected to a router
String httpApiFullHostname();
String httpApiCurrentIpString();
String httpApiRigName();
const char* httpApiSetupPassword();  // Of the rig's own setup Wi-Fi; only for a display on the rig itself
bool httpApiPendingRebootDue();
void httpApiRestart(bool intoSetup);  // Soon, so that a last message can still be shown or sent
bool httpApiTakeSetupRequest();       // After a restart: the Wi-Fi setup was asked for. Only true once
