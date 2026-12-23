// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * AI model picker: future-proof model labels, live per-provider discovery,
 * unfiltered combobox + quick-pick chips, and strict cross-provider API key hygiene.
 */

import { urlOrigin, clearTypedKeyEl, guardKeyElForBaseUrl } from "./dom.js";

export { urlOrigin };

export const CLOUD_PROVIDERS = new Set(["openai", "anthropic", "google_gemini", "openrouter", "custom_openai"]);
export const LOCAL_PROVIDERS = new Set(["ollama", "lmstudio", "llamacpp_vllm"]);
export const HARNESS_PROVIDERS = new Set(["t3_code", "claude_code", "opencode"]);

export const MODEL_ALIAS_LABELS = {
  sonnet: "Sonnet (Always Latest)",
  opus: "Opus (Always Latest)",
  haiku: "Haiku (Always Latest)",
  default: "Default",
  auto: "T3 Project Default (Auto)",
  "t3:default": "T3 Project Default (Auto)",
  "external-mcp-agent": "External MCP Agent",
};

export const MODEL_HARNESS_NAMES = {
  claudeagent: "Claude Code",
  antigravity: "Antigravity",
  opencode: "OpenCode",
  codex: "Codex",
  cursor: "Cursor",
  t3: "T3",
};

export const MODEL_VENDOR_NAMES = {
  openai: "OpenAI",
  anthropic: "Anthropic",
  google: "Google",
  opencode: "OpenCode",
  "meta-llama": "Meta Llama",
  mistralai: "Mistral",
  deepseek: "DeepSeek",
  "x-ai": "xAI",
  qwen: "Qwen",
  cohere: "Cohere",
  nvidia: "NVIDIA",
  microsoft: "Microsoft",
};

export const MODEL_WORD_NAMES = {
  gpt: "GPT",
  ai: "AI",
  vl: "VL",
  llm: "LLM",
  gguf: "GGUF",
  it: "IT",
  deepseek: "DeepSeek",
  openai: "OpenAI",
};

export const PROVIDER_MODEL_SOURCES = {
  openai: "OpenAI API",
  anthropic: "Anthropic API",
  google_gemini: "Gemini API",
  openrouter: "OpenRouter",
  custom_openai: "your endpoint",
  ollama: "Ollama",
  lmstudio: "LM Studio",
  llamacpp_vllm: "your local server",
  t3_code: "T3 Code",
  opencode: "OpenCode CLI",
};

export const MODEL_SOURCE_TAGS = { live: "Live", alias: "Latest", recent: "Recent" };
export const MODEL_KEY_HINT = "Fallback defaults · Enter API key & click Refresh Models, or type any model ID";

export const providerModelsCache = {};
export const providerModelsSeq = {};
export const providerModelsInflight = {};

export function _formatModelWords(name) {
  const tokens = String(name).split(/[-_\s]+/).filter(Boolean);
  const words = [];
  for (let i = 0; i < tokens.length; i++) {
    const tok = tokens[i];
    const lower = tok.toLowerCase();
    if (lower === "gpt" && i + 1 < tokens.length && /^\d/.test(tokens[i + 1])) {
      words.push(`GPT-${tokens[++i]}`);
    } else if (/^\d{1,2}$/.test(tok)) {
      let ver = tok;
      while (i + 1 < tokens.length && /^\d{1,2}$/.test(tokens[i + 1])) ver += `.${tokens[++i]}`;
      words.push(ver);
    } else if (/^\d{8}$/.test(tok)) {
      words.push(`(${tok.slice(0, 4)}-${tok.slice(4, 6)}-${tok.slice(6)})`);
    } else if (/^\d+(\.\d+)?[bkm]$/i.test(tok)) {
      words.push(tok.toUpperCase());
    } else if (MODEL_WORD_NAMES[lower]) {
      words.push(MODEL_WORD_NAMES[lower]);
    } else if (/^o\d/.test(tok) || /^\d/.test(tok)) {
      words.push(tok);
    } else {
      words.push(tok.charAt(0).toUpperCase() + tok.slice(1));
    }
  }
  return words.join(" ");
}

/** A readable name for any model id, including ones that ship after this build. */
export function formatModelLabel(slug, metaLabel) {
  const label = typeof metaLabel === "string" ? metaLabel.trim() : "";
  const id = String(slug ?? "").trim();
  if (label) {
    // Keep the harness visible so "Claude Code · X" and "Antigravity · X" stay distinct
    const harness = id.includes(":") ? MODEL_HARNESS_NAMES[id.slice(0, id.indexOf(":")).toLowerCase()] : "";
    return harness && !label.toLowerCase().startsWith(harness.toLowerCase()) ? `${harness} · ${label}` : label;
  }
  if (!id) return "";
  if (MODEL_ALIAS_LABELS[id] || MODEL_ALIAS_LABELS[id.toLowerCase()]) {
    return MODEL_ALIAS_LABELS[id] || MODEL_ALIAS_LABELS[id.toLowerCase()];
  }
  const colon = id.indexOf(":");
  if (colon > 0) {
    const head = id.slice(0, colon);
    const rest = id.slice(colon + 1);
    const harness = MODEL_HARNESS_NAMES[head.toLowerCase()];
    if (harness) {
      const inner = formatModelLabel(rest);
      return inner.startsWith(`${harness} · `) ? inner : `${harness} · ${inner}`;
    }
    // Ollama style "name:tag"
    return rest
      ? `${formatModelLabel(head)} · ${/^\d+(\.\d+)?[bkm]$/i.test(rest) ? rest.toUpperCase() : rest}`
      : formatModelLabel(head);
  }
  const path = id.replace(/^models\//, "");
  const slash = path.indexOf("/");
  if (slash > 0) {
    const vendor = path.slice(0, slash);
    const vendorName = MODEL_VENDOR_NAMES[vendor.toLowerCase()] || _formatModelWords(vendor);
    return `${vendorName} · ${formatModelLabel(path.slice(slash + 1))}`;
  }
  return _formatModelWords(path) || id;
}

/** Model items as { id, label, source, group, created }, deduped by id; accepts ids or items. */
export function normalizeModelItems(...lists) {
  const seen = new Map();
  lists.flat().forEach((raw) => {
    const item = typeof raw === "string" ? { id: raw } : (raw && typeof raw === "object" ? raw : {});
    const id = String(item.id ?? "").trim();
    if (!id) return;
    const label = typeof item.label === "string" ? item.label.trim() : "";
    const prev = seen.get(id);
    if (prev) {
      if (!prev.label && label) prev.label = label;
      if (prev.source === "fallback" && item.source && item.source !== "fallback") prev.source = item.source;
      return;
    }
    seen.set(id, {
      id,
      label,
      source: typeof item.source === "string" && item.source ? item.source : "fallback",
      group: typeof item.group === "string" ? item.group : "",
      created: Number(item.created) || 0,
    });
  });
  return [...seen.values()];
}

/** Up to 8 quick picks: the active model, recent ones, then the top live (or default) models. */
export function modelChipPicks(provId, current, choices, recentModels = []) {
  const safeChoices = Array.isArray(choices) ? choices : [];
  const live = safeChoices.filter((c) => c.source === "live");
  const ids = normalizeModelItems(current ? [current] : [], recentModels, live, safeChoices);
  return ids.slice(0, 8).map((p) => safeChoices.find((c) => c.id === p.id) || p);
}

/** Filter combobox model choices against a user query without hiding all models on open. */
export function filterModelChoices(choices, query) {
  const list = Array.isArray(choices) ? choices : [];
  const q = String(query ?? "").trim().toLowerCase();
  if (!q) return list;
  return list.filter((item) => {
    const id = String(item?.id || "").toLowerCase();
    const label = formatModelLabel(item?.id, item?.label).toLowerCase();
    return id.includes(q) || label.includes(q);
  });
}

export function typedCloudKey(keyInputEl, provId) {
  if (!CLOUD_PROVIDERS.has(provId)) return "";
  return (keyInputEl?.value || "").trim();
}

export function clearTypedKey(keyInputEl) {
  clearTypedKeyEl(keyInputEl);
}

export function guardKeyForBaseUrl(keyInputEl, baseUrlValue) {
  return guardKeyElForBaseUrl(keyInputEl, baseUrlValue);
}

export function modelCacheKey(provId, { apiKey = "", baseUrl = "" } = {}) {
  return apiKey || baseUrl ? `${provId}::${baseUrl}` : provId;
}

export function modelEntryFor(provId, cacheKey = provId) {
  return (cacheKey !== provId && providerModelsCache[cacheKey]) || providerModelsCache[provId] || null;
}

export function describeModelDiscovery(provId, entry, typedKey, { supportsDiscovery = true, needsKey = false, sourceName = "" } = {}) {
  if (!supportsDiscovery) return "";
  if (!entry) return needsKey ? MODEL_KEY_HINT : "";
  const n = (entry.items || []).length;
  const label = sourceName || PROVIDER_MODEL_SOURCES[provId] || provId;
  const parts = [
    entry.live
      ? `${entry.cached ? "Cached" : "Live"} · ${n} model${n === 1 ? "" : "s"} from ${label}`
      : (entry.needsApiKey ? MODEL_KEY_HINT : "Fallback defaults · Click Refresh Models, or type any model ID"),
  ];
  if (entry.note) parts.push(entry.note);
  if (entry.warning) parts.push(`⚠ ${entry.warning}`);
  return parts.join(" · ");
}

export async function fetchProviderModels(provId, { force = false, apiKey = "", baseUrl = "", fetcher = fetch } = {}) {
  if (!provId) return null;
  const cacheKey = modelCacheKey(provId, { apiKey, baseUrl });
  const plain = !force && cacheKey === provId;
  if (plain && providerModelsCache[provId]) return providerModelsCache[provId];
  if (plain && providerModelsInflight[provId]) return providerModelsInflight[provId];

  const seq = (providerModelsSeq[cacheKey] = (providerModelsSeq[cacheKey] || 0) + 1);
  const promise = (async () => {
    try {
      const usePost = Boolean(apiKey || baseUrl);
      const res = usePost
        ? await fetcher("/api/cad-agent/models", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              provider: provId,
              api_key: apiKey || undefined,
              base_url: baseUrl || undefined,
              refresh: Boolean(force),
            }),
          })
        : await fetcher(`/api/cad-agent/models?provider=${encodeURIComponent(provId)}&refresh=${force ? "1" : "0"}`);
      if (!res.ok) return null;
      const data = await res.json();
      if (providerModelsSeq[cacheKey] !== seq) return null;
      const items = normalizeModelItems(
        Array.isArray(data.models) ? data.models : [],
        Array.isArray(data.model_ids) ? data.model_ids : []
      );
      const entry = {
        items,
        live: Boolean(data.live),
        cached: Boolean(data.cached),
        fetchedAt: Date.now(),
        note: typeof data.note === "string" ? data.note : "",
        warning: typeof data.warning === "string" ? data.warning : "",
        needsApiKey: Boolean(data.needs_api_key),
      };
      providerModelsCache[cacheKey] = entry;
      return entry;
    } catch (_) {
      return null;
    } finally {
      if (plain && providerModelsInflight[provId] === promise) {
        delete providerModelsInflight[provId];
      }
    }
  })();

  if (plain) providerModelsInflight[provId] = promise;
  return promise;
}
