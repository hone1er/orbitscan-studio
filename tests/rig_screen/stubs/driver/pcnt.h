// SPDX-License-Identifier: AGPL-3.0-or-later
// The pulse counter of the ESP32, as far as the knob uses it. It follows the two contacts the way it was set up.
#pragma once
#include <stdint.h>

typedef int esp_err_t;
constexpr esp_err_t ESP_OK = 0;
typedef int gpio_num_t;
enum gpio_pull_mode_t { GPIO_FLOATING, GPIO_PULLUP_ONLY };
enum pcnt_unit_t { PCNT_UNIT_0 };
enum pcnt_channel_t { PCNT_CHANNEL_0, PCNT_CHANNEL_1 };
enum pcnt_ctrl_mode_t { PCNT_MODE_DISABLE, PCNT_MODE_KEEP, PCNT_MODE_REVERSE };
enum pcnt_count_mode_t { PCNT_COUNT_DIS, PCNT_COUNT_INC, PCNT_COUNT_DEC };
struct pcnt_config_t {
  int pulse_gpio_num;
  int ctrl_gpio_num;
  pcnt_ctrl_mode_t lctrl_mode;
  pcnt_ctrl_mode_t hctrl_mode;
  pcnt_count_mode_t pos_mode;
  pcnt_count_mode_t neg_mode;
  int16_t counter_h_lim;
  int16_t counter_l_lim;
  pcnt_unit_t unit;
  pcnt_channel_t channel;
};

struct FakeCounter {
  pcnt_config_t channels[2] = {};
  bool running = false;
  int value = 0;
  bool high[40] = {};  // Level of each pin
  bool pulledUp[40] = {};

  void pin(int number, bool level) {
    if (high[number] == level) return;
    high[number] = level;
    if (!running) return;
    for (const pcnt_config_t& c : channels) {
      if (c.pulse_gpio_num != number) continue;
      const pcnt_count_mode_t count = level ? c.pos_mode : c.neg_mode;
      const pcnt_ctrl_mode_t control = high[c.ctrl_gpio_num] ? c.hctrl_mode : c.lctrl_mode;
      const int step = count == PCNT_COUNT_INC ? 1 : (count == PCNT_COUNT_DEC ? -1 : 0);
      value += control == PCNT_MODE_KEEP ? step : (control == PCNT_MODE_REVERSE ? -step : 0);
      if (value >= c.counter_h_lim || value <= c.counter_l_lim) value = 0;
    }
  }
};
extern FakeCounter counter;

inline esp_err_t pcnt_unit_config(const pcnt_config_t* c) { counter.channels[c->channel] = *c; return ESP_OK; }
inline esp_err_t gpio_set_pull_mode(gpio_num_t pin, gpio_pull_mode_t mode) {
  counter.pulledUp[pin] = mode == GPIO_PULLUP_ONLY;
  counter.high[pin] = true;
  return ESP_OK;
}
inline esp_err_t pcnt_set_filter_value(pcnt_unit_t, uint16_t cycles) { return cycles <= 1023 ? ESP_OK : -1; }
inline esp_err_t pcnt_filter_enable(pcnt_unit_t) { return ESP_OK; }
inline esp_err_t pcnt_counter_clear(pcnt_unit_t) { counter.value = 0; return ESP_OK; }
inline esp_err_t pcnt_counter_resume(pcnt_unit_t) { counter.running = true; return ESP_OK; }
inline esp_err_t pcnt_counter_pause(pcnt_unit_t) { counter.running = false; return ESP_OK; }
inline esp_err_t pcnt_get_counter_value(pcnt_unit_t, int16_t* out) {
  *out = static_cast<int16_t>(counter.value);
  return ESP_OK;
}
