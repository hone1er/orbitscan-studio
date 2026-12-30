// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Serial link to the optional Ender 3 V2 color screen (GPIO 33 -> DIN, GPIO 32 <- DOUT, 115200 baud).
 *
 * The rig finds the screen by itself. The DOUT wire of a powered screen rests at 3.3 V, while a free GPIO 32
 * is pulled low. Until a screen is found nothing is sent and GPIO 33 is left alone.
 *
 * Sending never blocks the main loop: one short command at a time, and only when it fits in the hardware
 * buffer of the serial port, which then empties without help from the CPU. Callers must not use the link while
 * a motor is moving, the same rule as for the 1602 LCD.
 */

#pragma once

#include "dwin_page.h"

// The ULN2003 of a 28BYJ-48 build uses the same two pins, so call these whenever the motor pins change
void dwinLinkStart();
void dwinLinkStop();

void dwinLinkService(const orbitscan::ScreenPage& page);
void dwinLinkFlush(const orbitscan::ScreenPage& page, unsigned long maxMs);
void dwinLinkSetBacklight(bool on);

bool dwinLinkIsReady();
bool dwinLinkHasAnswered();  // The screen replied to the handshake, so both signal wires work
