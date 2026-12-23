// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * ESP32 Diagnostics — Task Watchdog (esp_task_wdt) & Reset Reason Reporting.
 */

#pragma once

#include <stdint.h>

void diagnosticsInitWatchdog(uint32_t timeoutSec);
void diagnosticsFeedWatchdog();
int diagnosticsResetReasonCode();
const char* diagnosticsResetReasonString();
