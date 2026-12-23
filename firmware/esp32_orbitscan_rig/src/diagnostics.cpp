// SPDX-License-Identifier: AGPL-3.0-or-later
#include "diagnostics.h"

#include <Arduino.h>
#include <esp_idf_version.h>
#include <esp_ota_ops.h>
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

bool diagnosticsConfirmBootValid() {
  const esp_partition_t* running = esp_ota_get_running_partition();
  if (running == nullptr) {
    return false;
  }
  esp_ota_img_states_t otaState = ESP_OTA_IMG_UNDEFINED;
  if (esp_ota_get_state_partition(running, &otaState) == ESP_OK &&
      otaState == ESP_OTA_IMG_PENDING_VERIFY) {
    esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
    if (err == ESP_OK) {
      Serial.printf("[OTA] Boot self-check passed on %s -> rollback cancelled.\n", running->label);
      return true;
    }
    Serial.printf("[OTA] WARNING: Failed to confirm OTA slot %s (err=%d).\n", running->label, static_cast<int>(err));
    return false;
  }
  return true;
}

const char* diagnosticsRunningPartitionLabel() {
  const esp_partition_t* running = esp_ota_get_running_partition();
  return (running != nullptr && running->label[0] != '\0') ? running->label : "unknown";
}
