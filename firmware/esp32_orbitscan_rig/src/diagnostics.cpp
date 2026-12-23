// SPDX-License-Identifier: AGPL-3.0-or-later
#include "diagnostics.h"

#include <Arduino.h>
#include <esp_idf_version.h>
#include <esp_system.h>
#include <esp_task_wdt.h>

static bool g_wdtActive = false;

void diagnosticsInitWatchdog(uint32_t timeoutSec) {
  if (timeoutSec < 5U) {
    timeoutSec = 5U;
  }
#if defined(ESP_IDF_VERSION) && (ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 0, 0))
  esp_task_wdt_config_t cfg = {};
  cfg.timeout_ms = timeoutSec * 1000U;
  cfg.idle_core_mask = 0;
  cfg.trigger_panic = true;
  esp_err_t initErr = esp_task_wdt_reconfigure(&cfg);
  if (initErr != ESP_OK) {
    initErr = esp_task_wdt_init(&cfg);
  }
#else
  esp_err_t initErr = esp_task_wdt_init(timeoutSec, true);
#endif
  if (initErr == ESP_OK || initErr == ESP_ERR_INVALID_STATE) {
    esp_err_t addErr = esp_task_wdt_add(nullptr);
    if (addErr == ESP_OK || addErr == ESP_ERR_INVALID_STATE) {
      g_wdtActive = true;
    }
  }
}

void diagnosticsFeedWatchdog() {
  if (g_wdtActive) {
    esp_task_wdt_reset();
  }
}

int diagnosticsResetReasonCode() {
  return static_cast<int>(esp_reset_reason());
}

const char* diagnosticsResetReasonString() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON:   return "poweron";
    case ESP_RST_EXT:       return "ext";
    case ESP_RST_SW:        return "sw";
    case ESP_RST_PANIC:     return "panic";
    case ESP_RST_INT_WDT:   return "int_wdt";
    case ESP_RST_TASK_WDT:  return "task_wdt";
    case ESP_RST_WDT:       return "wdt";
    case ESP_RST_DEEPSLEEP: return "deepsleep";
    case ESP_RST_BROWNOUT:  return "brownout";
    case ESP_RST_SDIO:      return "sdio";
    default:                return "unknown";
  }
}
