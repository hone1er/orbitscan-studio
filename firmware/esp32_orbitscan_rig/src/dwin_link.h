// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Serial link to the optional Ender 3 V2 color screen (GPIO 33 -> DIN, GPIO 32 <- DOUT, 115200 baud).
 *
 * The rig finds the screen by itself. The DOUT wire of a powered screen rests at 3.3 V, while a free GPIO 32
 * is pulled low. Until a screen is found nothing is sent and GPIO 33 is left alone.
 *
 * The rig greets the screen once a second. If an answer stays out, commands may have been lost to a loose wire
 * or the screen has restarted, so everything is drawn again as soon as it answers.
 *
 * Sending never blocks the main loop: a command is only sent when it fits in the hardware buffer of the serial
 * port, which then empties without help from the CPU. Callers must not use the link while a motor is moving, the
 * same rule as for the 1602 LCD.
 */

#pragma once

#include "dwin_page.h"

// The ULN2003 of a 28BYJ-48 build uses the same two pins, so call these whenever the motor pins change
void dwinLinkStart();
void dwinLinkStop();

// starting: the rig is still busy connecting, so the start animation goes on
void dwinLinkService(const orbitscan::ScreenPage& page, bool starting);
void dwinLinkFlush(const orbitscan::ScreenPage& page, unsigned long maxMs);
void dwinLinkSetBacklight(bool on);
void dwinLinkSetIntroText(const char* text);  // The line below the lettering of the start animation
void dwinLinkSkipIntro();                     // Something more important wants to be seen

bool dwinLinkIsReady();
bool dwinLinkHasAnswered();  // The screen answers the greetings, so both signal wires work
