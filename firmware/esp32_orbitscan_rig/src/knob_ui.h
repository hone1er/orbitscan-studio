// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * What the knob does. With a screen that shows it, there is one rule: turning only moves the highlight, pressing only
 * does what is highlighted, and holding always stops everything. While a motor moves, the highlight is on "Stop".
 *
 * The start button of a rig without such a screen starts a scan. It is the same as a knob that nobody can turn: that
 * needs the contacts A and B of the knob on the two pins of the optional 1602 LCD, so a rig has one or the other.
 */

#pragma once

#include <Arduino.h>
#include <OrbitScanScreens.h>

// What is set in the menu and kept while the power is off
struct MenuSettings {
  int photos = 0;             // For a scan that is started at the rig, or 0 to leave it to OrbitScan Studio
  int brightness = 100;       // Of the screen, in percent
  int darkAfterMin = 0;       // Minutes without use until the screen turns dark, or 0 for never
  bool knobReversed = false;
};
extern MenuSettings g_menuSettings;
static constexpr int MENU_BRIGHTNESS_MIN = 10;

void knobStart();  // The pins for turning are free
void knobStop();
bool knobTurns();   // They are, so there can be more than one choice. Nobody can tell whether A and B are connected
long knobCounts();  // Changes of the turning contacts so far, to check the wiring from afar: 4 per click

void knobButton(bool down);  // Debounced, in every round of loop(), so that it stops the motors at any time
void knobService();          // Turning, and saving what was set. Not while a motor moves
void knobForget();           // For every stop: closes the menu, and what the knob did before starts nothing any more

void knobShow(orbitscan::ScreenPage& page);  // What can be chosen, and what is highlighted
