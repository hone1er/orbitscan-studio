// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * ESP32 Diagnostics — Task Watchdog (esp_task_wdt), Reset Reason & OTA Rollback Confirmation.
 */

#pragma once

#include <stdint.h>

void diagnosticsInitWatchdog(uint32_t timeoutSec);
void diagnosticsFeedWatchdog();
int diagnosticsResetReasonCode();
const char* diagnosticsResetReasonString();
bool diagnosticsConfirmBootValid();
const char* diagnosticsRunningPartitionLabel();
