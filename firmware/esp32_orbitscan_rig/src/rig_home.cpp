// SPDX-License-Identifier: AGPL-3.0-or-later
#include "rig_home.h"

#include <initializer_list>

namespace orbitscan {

HomeItems homeItemsFor(const HomeSituation& now) {
  const HomeItem menu = now.turns ? HOME_MENU : HOME_NOTHING;
  if (now.moving) return HomeItems(HOME_NOTHING, HOME_STOP, HOME_NOTHING);
  if (now.stopped || now.message) return HomeItems();
  if (now.waitsForArm) return HomeItems(HOME_NOTHING, HOME_NEXT_RING, now.turns ? HOME_STOP : HOME_NOTHING);
  if (now.busy) return HomeItems(HOME_NOTHING, HOME_STOP, HOME_NOTHING);
  if (now.setup) return HomeItems(HOME_NOTHING, HOME_SHOW_CODE, menu);
  const HomeItem details = now.turns && now.detailsHide ? HOME_DETAILS : HOME_NOTHING;
  if (!now.online) return HomeItems(details, menu, HOME_NOTHING);  // Studio could not hear about a scan
  return HomeItems(details, HOME_START_SCAN, menu);
}

void RigHome::offer(const HomeItems& items, uint32_t nowMs) {
  m_items = items;
  m_byUser = m_byUser && items.has(m_chosen) && nowMs - m_usedMs < FORGOTTEN_MS;
  if (!m_byUser) m_chosen = items.first != HOME_NOTHING ? items.first : items.box;
}

void RigHome::turn(int clicks, uint32_t nowMs) {
  HomeItem order[3];  // As on the page, from top to bottom and from left to right
  int count = 0, at = 0;
  for (const HomeItem item : {m_items.box, m_items.first, m_items.second}) {
    if (item == HOME_NOTHING) continue;
    if (item == m_chosen) at = count;
    order[count++] = item;
  }
  if (count == 0) return;
  at += clicks;
  choose(order[at < 0 ? 0 : (at >= count ? count - 1 : at)], nowMs);
}

void RigHome::choose(HomeItem item, uint32_t nowMs) {
  if (!m_items.has(item)) return;
  m_chosen = item;
  m_byUser = true;
  m_usedMs = nowMs;
}

}  // namespace orbitscan
