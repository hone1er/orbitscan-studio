// SPDX-License-Identifier: AGPL-3.0-or-later
// OrbitScan Studio — Pure phone-connection stall diagnosis, diagnostics grouping,
// and automatic USB-C transport switching helpers (browser + Node testable).
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.OrbitScanPhoneConnect = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  /**
   * Select ONE most likely Wi-Fi stall cause in strict priority order:
   *   1. Custom macOS pf anchors (/etc/pf.conf)
   *   2. macOS Application Firewall blocking Python (or Stealth Mode on)
   *   3. Guest / isolated Wi-Fi network
   * Always uses tentative wording ("may") and never recommends disabling a firewall.
   */
  function selectLikelyWifiCause(opts) {
    const o = opts || {};
    const port = Number(o.port) || 8443;
    if (o.pf_custom_anchors === true) {
      return {
        id: "macos_pf_firewall",
        title: "Custom macOS packet filter (pf) may block Wi-Fi",
        summary:
          "A custom pf firewall is configured in /etc/pf.conf and may block port " +
          port +
          ". Turning off the macOS Application Firewall does not affect it.",
        next_step:
          "Allow inbound TCP port " +
          port +
          " from your iPhone in your pf rules (for example: pass in quick on en0 inet proto tcp from <phone-ip> to (en0) port " +
          port +
          " flags S/SA keep state), or switch to USB-C.",
      };
    }
    const fwNeedsAction = Boolean(
      o.stealth_mode === true ||
        (o.firewall_enabled === true && o.python_fw_allowed !== true)
    );
    if (fwNeedsAction) {
      return {
        id: "macos_firewall",
        title: "macOS Firewall may block Python on Wi-Fi",
        summary:
          "macOS Firewall or Stealth Mode may block incoming Wi-Fi connections to Python on port " +
          port +
          ".",
        next_step:
          "Allow incoming connections for Python in System Settings → Network → Firewall (and turn Stealth Mode off if enabled), or switch to USB-C.",
      };
    }
    return {
      id: "wifi_client_isolation",
      title: "Guest or isolated Wi-Fi may block device-to-device traffic",
      summary:
        "Your Wi-Fi network may have Guest mode or AP/Client Isolation enabled, which prevents your iPhone from reaching port " +
        port +
        ".",
      next_step:
        "Connect both devices to your main (non-guest) Wi-Fi network or your iPhone's Personal Hotspot, or switch to USB-C.",
    };
  }

  /**
   * Decide what the Wi-Fi stall help banner should show based on arrivals SINCE this QR was shown.
   * Stale arrivals (wifiSeenEpoch < qrShownEpoch) do NOT suppress stall help.
   * Fresh arrivals (wifiSeenEpoch >= qrShownEpoch) while phone is still offline tell the user
   * to finish on the phone rather than showing Wi-Fi troubleshooting.
   */
  function evaluateWifiStallState(opts) {
    const o = opts || {};
    const activeTransport = String(o.activeTransport || "wifi");
    const onWifiMode = activeTransport === "wifi" || activeTransport === "mdns";
    if (!onWifiMode || o.phoneOnline === true) {
      return { kind: "hidden", arrivedSinceQr: false };
    }
    const qrShownEpoch =
      typeof o.qrShownEpoch === "number" && Number.isFinite(o.qrShownEpoch)
        ? o.qrShownEpoch
        : null;
    const wifiSeenEpoch =
      typeof o.wifiSeenEpoch === "number" && Number.isFinite(o.wifiSeenEpoch)
        ? o.wifiSeenEpoch
        : null;
    const arrivedSinceQr = Boolean(
      wifiSeenEpoch !== null &&
        qrShownEpoch !== null &&
        wifiSeenEpoch >= qrShownEpoch
    );
    const stallThresholdMs =
      typeof o.stallThresholdMs === "number" ? o.stallThresholdMs : 20000;
    const elapsedMs = typeof o.elapsedMs === "number" ? o.elapsedMs : 0;

    if (arrivedSinceQr) {
      if (elapsedMs >= stallThresholdMs || o.alreadyVisible === true) {
        return {
          kind: "finish_on_phone",
          arrivedSinceQr: true,
          headline: "Your phone reached the Mac; finish on the phone",
          next_step:
            "In Safari, tap Show Details → visit this website, then tap Open Camera on your iPhone.",
        };
      }
      return { kind: "waiting", arrivedSinceQr: true };
    }

    if (elapsedMs < stallThresholdMs) {
      return { kind: "waiting", arrivedSinceQr: false };
    }

    const cause =
      o.likelyCause && typeof o.likelyCause === "object" && o.likelyCause.id
        ? o.likelyCause
        : selectLikelyWifiCause(o.probeInfo || {});

    return {
      kind: "stalled_wifi",
      arrivedSinceQr: false,
      cause: cause,
    };
  }

  /**
   * Decide automatic transport transitions on USB-C plug/unplug.
   * - NEVER switches during an active phone session (phoneOnline || captureActive).
   * - Newly plugged-in USB-C (!prevUsbIp && usbIp) switches to "usb" EVEN IF userPickedTransport
   *   was previously true, returning autoSwitchedToUsb=true so the UI shows a "Back to Wi-Fi" notice.
   * - Unplugging USB-C (prevUsbIp && !usbIp) while on "usb" returns to "wifi" cleanly.
   */
  function decideTransportTransition(opts) {
    const o = opts || {};
    const activeTransport = String(o.activeTransport || "wifi");
    const userPickedTransport = Boolean(o.userPickedTransport);
    const prevUsb = Boolean(o.prevUsbIp);
    const hasUsb = Boolean(o.usbIp);
    const sessionBusy = Boolean(o.phoneOnline || o.captureActive);

    if (sessionBusy) {
      return {
        nextTransport: activeTransport,
        changed: false,
        autoSwitchedToUsb: false,
        autoReturnedToWifi: false,
      };
    }

    // Newly plugged in USB-C cable overrides prior manual transport selection
    if (!prevUsb && hasUsb) {
      if (activeTransport !== "usb") {
        return {
          nextTransport: "usb",
          changed: true,
          autoSwitchedToUsb: true,
          autoReturnedToWifi: false,
        };
      }
      return {
        nextTransport: "usb",
        changed: false,
        autoSwitchedToUsb: false,
        autoReturnedToWifi: false,
      };
    }

    // USB-C cable unplugged while on USB-C -> return cleanly to Wi-Fi
    if (prevUsb && !hasUsb && activeTransport === "usb") {
      return {
        nextTransport: "wifi",
        changed: true,
        autoSwitchedToUsb: false,
        autoReturnedToWifi: true,
      };
    }

    // Initial auto-selection before the user manually picked a transport
    if (!userPickedTransport) {
      if (hasUsb && activeTransport !== "usb") {
        return {
          nextTransport: "usb",
          changed: true,
          autoSwitchedToUsb: true,
          autoReturnedToWifi: false,
        };
      }
      if (!hasUsb && activeTransport === "usb") {
        return {
          nextTransport: "wifi",
          changed: true,
          autoSwitchedToUsb: false,
          autoReturnedToWifi: true,
        };
      }
    }

    return {
      nextTransport: activeTransport,
      changed: false,
      autoSwitchedToUsb: false,
      autoReturnedToWifi: false,
    };
  }

  /**
   * Split diagnostics recommendations into one primary cause card and secondary
   * items collapsed under "Other things to check".
   */
  function splitDiagnosticsRecommendations(diagnostics) {
    const d = diagnostics || {};
    const recs = Array.isArray(d.recommendations) ? d.recommendations.slice() : [];
    if (!recs.length) {
      return { primary: null, others: [] };
    }
    const primaryId =
      d.primary_recommendation_id ||
      (d.likely_wifi_cause && d.likely_wifi_cause.id) ||
      null;
    let idx = primaryId ? recs.findIndex((r) => r && r.id === primaryId) : -1;
    if (idx < 0) idx = 0;
    const primary = recs[idx];
    const others = recs.filter((_, i) => i !== idx);
    return { primary: primary, others: others };
  }

  /**
   * Decide whether the "connect your iPhone" details (QR code, Wi-Fi/USB-C switch, Safari guide) are open.
   * They close when the phone connects and reopen when it has been gone for graceMs, so a brief drop does not
   * flash the QR code. Between those moments the user's own choice is kept.
   */
  function decideConnectCard(input) {
    const opts = input || {};
    const graceMs = typeof opts.graceMs === "number" ? opts.graceMs : 4000;
    const online = Boolean(opts.online);
    const wasOnline = Boolean(opts.wasOnline);
    if (online) {
      return { expanded: wasOnline ? Boolean(opts.expanded) : false, settledOnline: true, reconnecting: false };
    }
    if (wasOnline && !opts.switchedSession && (opts.offlineMs || 0) < graceMs) {
      return { expanded: Boolean(opts.expanded), settledOnline: true, reconnecting: true };
    }
    return {
      expanded: wasOnline || opts.switchedSession ? true : Boolean(opts.expanded),
      settledOnline: false,
      reconnecting: false,
    };
  }

  return {
    decideConnectCard: decideConnectCard,
    selectLikelyWifiCause: selectLikelyWifiCause,
    evaluateWifiStallState: evaluateWifiStallState,
    decideTransportTransition: decideTransportTransition,
    splitDiagnosticsRecommendations: splitDiagnosticsRecommendations,
  };
});
