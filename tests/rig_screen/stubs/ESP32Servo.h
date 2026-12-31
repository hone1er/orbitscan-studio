// SPDX-License-Identifier: AGPL-3.0-or-later
#pragma once
struct Servo {
  void setPeriodHertz(int) {}
  void attach(int, int, int) {}
  void detach() {}
  void writeMicroseconds(int us);
};
struct ESP32PWM {
  static void allocateTimer(int) {}
};
