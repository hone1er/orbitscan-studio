// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * In-App Build, Wiring, Print-Kit & Setup Guides Hub.
 *
 * Security invariants:
 * - Zero raw HTML injection: every DOM node (markdown AST, tables, alerts, code blocks,
 *   toolbars, sidebar items, and interactive controls) is created with createElement and
 *   populated via textContent / createTextNode / replaceChildren.
 * - Inline interactive HTML viewers mount inside an iframe with sandbox="allow-scripts"
 *   (strictly script-only, isolated origin, no-referrer policy).
 * - All markdown link/image URLs and diagram/viewer URLs pass isSafeGuideUrl().
 */

const DEFAULT_CATEGORIES = [
  { id: "wiring", label: "Wiring & Electronics", count: 0 },
  { id: "viewers", label: "Interactive Viewers", count: 0 },
  { id: "bom", label: "Build & BOM", count: 0 },
  { id: "print_kits", label: "Print Kits", count: 0 },
  { id: "setup", label: "Setup", count: 0 },
];

const ALERT_META = {
  note: { label: "Note", tone: "cyan", color: "#22d3ee", bg: "rgba(34, 211, 238, 0.10)" },
  tip: { label: "Tip", tone: "cyan", color: "#06b6d4", bg: "rgba(6, 182, 212, 0.10)" },
  important: { label: "Important", tone: "amber", color: "#f59e0b", bg: "rgba(245, 158, 11, 0.10)" },
  warning: { label: "Warning", tone: "amber", color: "#f59e0b", bg: "rgba(245, 158, 11, 0.10)" },
  caution: { label: "Caution", tone: "red", color: "#ef4444", bg: "rgba(239, 68, 68, 0.11)" },
};

const KIND_LABELS = {
  markdown: "Guide",
  diagram: "Diagram",
  interactive: "Interactive",
};

const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/;
const INTERACTIVE_PREFIX = "/guides/interactive/";
const TABLE_SEP_RE = /^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/;
const TABLE_SINGLE_SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*\|?\s*$/;
const HEADING_RE = /^(#{1,6})\s+(.+?)\s*#*$/;
const FENCE_OPEN_RE = /^(`{3,}|~{3,})([^\s`~]*)\s*$/;
const ALERT_HEADER_RE = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/i;
const UL_ITEM_RE = /^(\s*)[-*+]\s+(.*)$/;
const OL_ITEM_RE = /^(\s*)\d+[.)]\s+(.*)$/;
const HR_RE = /^\s*(?:---+|\*\*\*+|___+)\s*$/;
const QUOTE_RE = /^\s*>\s?(.*)$/;
const BLOCKED_SCHEME_RE = /^(?:javascript|data|vbscript|file|blob|mailto):/i;

function makeEl(doc, tag, className = "", text = null) {
  const node = doc.createElement(tag);
  if (className) node.className = className;
  if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

function replaceAll(node, ...children) {
  if (!node) return;
  if (typeof node.replaceChildren === "function") {
    node.replaceChildren(...children);
    return;
  }
  while (node.firstChild) node.removeChild(node.firstChild);
  for (const child of children) {
    if (child !== null && child !== undefined) node.appendChild(child);
  }
}

function slugifyHeading(text) {
  return String(text || "")
    .toLowerCase()
    .replace(/[^a-z0-9\s-]/g, "")
    .trim()
    .replace(/\s+/g, "-")
    .slice(0, 64);
}

/**
 * Validate and sanitize a URL for use in markdown links, images, diagrams, or viewers.
 * Allows only single-slash relative paths (/...), fragment anchors (#...), http://, or https://.
 * Rejects javascript:, data:, vbscript:, protocol-relative //..., backslashes, traversal segments,
 * and ASCII control characters.
 *
 * @param {unknown} rawUrl
 * @returns {string}
 */
export function isSafeGuideUrl(rawUrl) {
  const str = String(rawUrl ?? "").trim();
  if (!str) return "";
  if (CONTROL_CHAR_RE.test(str)) return "";
  if (BLOCKED_SCHEME_RE.test(str)) return "";

  if (str.startsWith("#")) {
    return str;
  }

  if (str.startsWith("/")) {
    if (str.startsWith("//") || str.startsWith("/\\") || str.includes("\\")) return "";
    const pathPart = str.split("#", 1)[0].split("?", 1)[0];
    if (/(?:^|\/)\.\.(?:\/|$)/.test(pathPart)) return "";
    return str;
  }

  if (/^https?:\/\//i.test(str)) {
    try {
      const parsed = new URL(str);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        return str;
      }
    } catch (_) {
      return "";
    }
  }

  return "";
}

/**
 * Parse a markdown link/image destination `(url "optional title")` starting at `openParenIdx`.
 * Returns `{ url, title, endIdx }` or `null` if unmatched.
 */
function parseMarkdownDestination(text, openParenIdx) {
  if (text[openParenIdx] !== "(") return null;
  let i = openParenIdx + 1;
  while (i < text.length && text[i] === " ") i += 1;
  if (i >= text.length) return null;

  let url = "";
  let depth = 0;
  if (text[i] === "<") {
    i += 1;
    const start = i;
    while (i < text.length && text[i] !== ">") i += 1;
    if (i >= text.length) return null;
    url = text.slice(start, i);
    i += 1;
  } else {
    const start = i;
    while (i < text.length) {
      const ch = text[i];
      if (ch === "(") {
        depth += 1;
      } else if (ch === ")") {
        if (depth === 0) break;
        depth -= 1;
      } else if (ch === " " || ch === "\t") {
        break;
      }
      i += 1;
    }
    url = text.slice(start, i);
  }

  while (i < text.length && (text[i] === " " || text[i] === "\t")) i += 1;

  let title = "";
  if (i < text.length && (text[i] === '"' || text[i] === "'")) {
    const quote = text[i];
    i += 1;
    const tStart = i;
    while (i < text.length && text[i] !== quote) i += 1;
    if (i >= text.length) return null;
    title = text.slice(tStart, i);
    i += 1;
    while (i < text.length && (text[i] === " " || text[i] === "\t")) i += 1;
  }

  if (i >= text.length || text[i] !== ")") return null;
  return { url: url.trim(), title, endIdx: i };
}

/**
 * Find the matching closing `]` for an opening `[` at `startIdx`.
 */
function findClosingBracket(text, startIdx) {
  let depth = 0;
  for (let i = startIdx; i < text.length; i += 1) {
    if (text[i] === "\\" && i + 1 < text.length) {
      i += 1;
      continue;
    }
    if (text[i] === "[") depth += 1;
    else if (text[i] === "]") {
      depth -= 1;
      if (depth === 0) return i;
    }
  }
  return -1;
}

function isWordChar(ch) {
  return Boolean(ch && /[A-Za-z0-9]/.test(ch));
}

function appendInlineMarkdown(parent, rawText, ctx) {
  const doc = ctx.doc;
  const text = String(rawText ?? "");
  let i = 0;
  let buf = "";

  const flush = () => {
    if (buf) {
      parent.appendChild(doc.createTextNode(buf));
      buf = "";
    }
  };

  while (i < text.length) {
    const ch = text[i];

    // Escaped markdown punctuation
    if (ch === "\\" && i + 1 < text.length && /[\\`*_{}[\]()#+\-.!|>]/.test(text[i + 1])) {
      buf += text[i + 1];
      i += 2;
      continue;
    }

    // Inline code span (`...` or ``...``)
    if (ch === "`") {
      let tickLen = 1;
      while (i + tickLen < text.length && text[i + tickLen] === "`") tickLen += 1;
      const delim = "`".repeat(tickLen);
      const closeIdx = text.indexOf(delim, i + tickLen);
      if (closeIdx !== -1) {
        flush();
        let codeStr = text.slice(i + tickLen, closeIdx);
        if (tickLen >= 2 && codeStr.startsWith(" ") && codeStr.endsWith(" ") && codeStr.trim()) {
          codeStr = codeStr.slice(1, -1);
        }
        const codeEl = makeEl(doc, "code", "guide-inline-code", codeStr);
        parent.appendChild(codeEl);
        i = closeIdx + tickLen;
        continue;
      }
      buf += delim;
      i += tickLen;
      continue;
    }

    // Image: ![alt](url "title")
    if (ch === "!" && text[i + 1] === "[") {
      const closeBracket = findClosingBracket(text, i + 1);
      if (closeBracket !== -1 && text[closeBracket + 1] === "(") {
        const dest = parseMarkdownDestination(text, closeBracket + 1);
        if (dest) {
          flush();
          const alt = text.slice(i + 2, closeBracket);
          const safeUrl = isSafeGuideUrl(dest.url);
          if (safeUrl) {
            const img = doc.createElement("img");
            img.className = "guide-md-img";
            img.src = safeUrl;
            img.alt = alt;
            img.setAttribute("loading", "lazy");
            if (dest.title) img.title = dest.title;
            img.style.maxWidth = "100%";
            img.style.height = "auto";
            img.style.borderRadius = "6px";
            if (typeof ctx.onImageClick === "function") {
              img.style.cursor = "zoom-in";
              img.tabIndex = 0;
              img.setAttribute("role", "button");
              const openImg = () => ctx.onImageClick(safeUrl, alt);
              img.addEventListener("click", openImg);
              img.addEventListener("keydown", (ev) => {
                if (ev.key === "Enter" || ev.key === " ") {
                  ev.preventDefault();
                  openImg();
                }
              });
            }
            parent.appendChild(img);
          } else {
            parent.appendChild(doc.createTextNode(alt));
          }
          i = dest.endIdx + 1;
          continue;
        }
      }
    }

    // Link: [label](url "title")
    if (ch === "[") {
      const closeBracket = findClosingBracket(text, i);
      if (closeBracket !== -1 && text[closeBracket + 1] === "(") {
        const dest = parseMarkdownDestination(text, closeBracket + 1);
        if (dest) {
          flush();
          const label = text.slice(i + 1, closeBracket);
          const safeUrl = isSafeGuideUrl(dest.url);
          if (safeUrl) {
            const a = doc.createElement("a");
            a.className = "guide-md-link";
            a.setAttribute("href", safeUrl);
            if (dest.title) a.title = dest.title;
            if (/^https?:\/\//i.test(safeUrl)) {
              a.target = "_blank";
              a.rel = "noopener noreferrer";
            }
            appendInlineMarkdown(a, label, ctx);
            parent.appendChild(a);
          } else {
            appendInlineMarkdown(parent, label, ctx);
          }
          i = dest.endIdx + 1;
          continue;
        }
      }
    }

    // Strong emphasis (**...** or __...__)
    if ((ch === "*" && text[i + 1] === "*") || (ch === "_" && text[i + 1] === "_")) {
      const marker = text.slice(i, i + 2);
      const canOpen = marker === "**" || !isWordChar(text[i - 1]);
      if (canOpen) {
        const closeIdx = text.indexOf(marker, i + 2);
        if (closeIdx > i + 2) {
          const canClose = marker === "**" || !isWordChar(text[closeIdx + 2]);
          if (canClose) {
            flush();
            const strong = doc.createElement("strong");
            appendInlineMarkdown(strong, text.slice(i + 2, closeIdx), ctx);
            parent.appendChild(strong);
            i = closeIdx + 2;
            continue;
          }
        }
      }
    }

    // Italic emphasis (*...* or _..._)
    if (ch === "*" || ch === "_") {
      const canOpen = ch === "*" || !isWordChar(text[i - 1]);
      if (canOpen && i + 1 < text.length && text[i + 1] !== " ") {
        let closeIdx = -1;
        for (let j = i + 1; j < text.length; j += 1) {
          if (text[j] === "`") {
            const endTick = text.indexOf("`", j + 1);
            if (endTick !== -1) {
              j = endTick;
              continue;
            }
          }
          if (text[j] === ch && text[j - 1] !== " " && text[j - 1] !== "\\") {
            if (ch === "*" || !isWordChar(text[j + 1])) {
              closeIdx = j;
              break;
            }
          }
        }
        if (closeIdx > i + 1) {
          flush();
          const em = doc.createElement("em");
          appendInlineMarkdown(em, text.slice(i + 1, closeIdx), ctx);
          parent.appendChild(em);
          i = closeIdx + 1;
          continue;
        }
      }
    }

    buf += ch;
    i += 1;
  }

  flush();
}

function splitTableRow(line) {
  let trimmed = String(line || "").trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|") && !trimmed.endsWith("\\|")) trimmed = trimmed.slice(0, -1);

  const cells = [];
  let cur = "";
  for (let i = 0; i < trimmed.length; i += 1) {
    if (trimmed[i] === "\\" && trimmed[i + 1] === "|") {
      cur += "|";
      i += 1;
      continue;
    }
    if (trimmed[i] === "|") {
      cells.push(cur.trim());
      cur = "";
      continue;
    }
    cur += trimmed[i];
  }
  cells.push(cur.trim());
  return cells;
}

function parseTableAlignments(sepLine) {
  return splitTableRow(sepLine).map((cell) => {
    const left = cell.startsWith(":");
    const right = cell.endsWith(":");
    if (left && right) return "center";
    if (right) return "right";
    return "left";
  });
}

function isTableSeparator(line) {
  if (!line || !line.includes("-")) return false;
  return TABLE_SEP_RE.test(line) || (line.includes("|") && TABLE_SINGLE_SEP_RE.test(line));
}

function buildCodeBlock(lang, codeText, ctx) {
  const doc = ctx.doc;
  const wrap = makeEl(doc, "div", "guide-code-wrap");
  const bar = makeEl(doc, "div", "guide-code-bar");
  const safeLang = String(lang || "").replace(/[^A-Za-z0-9_+-]/g, "").slice(0, 24);
  if (safeLang) {
    bar.appendChild(makeEl(doc, "span", "guide-code-lang", safeLang));
  }
  const copyBtn = makeEl(doc, "button", "sm ghost guide-copy-btn", "Copy");
  copyBtn.type = "button";
  copyBtn.addEventListener("click", () => {
    if (typeof ctx.onCopyCode === "function") {
      ctx.onCopyCode(codeText, copyBtn);
      return;
    }
    const nav = typeof navigator !== "undefined" ? navigator : null;
    if (nav?.clipboard?.writeText) {
      Promise.resolve(nav.clipboard.writeText(codeText))
        .then(() => {
          copyBtn.textContent = "Copied";
          if (typeof setTimeout === "function") {
            setTimeout(() => {
              copyBtn.textContent = "Copy";
            }, 1400);
          }
        })
        .catch(() => {
          copyBtn.textContent = "Copy failed";
        });
    }
  });
  bar.appendChild(copyBtn);
  wrap.appendChild(bar);

  const pre = doc.createElement("pre");
  const codeEl = doc.createElement("code");
  if (safeLang) codeEl.className = `language-${safeLang}`;
  codeEl.textContent = codeText;
  pre.appendChild(codeEl);
  wrap.appendChild(pre);
  return wrap;
}

function renderBlocksInto(container, lines, ctx) {
  const doc = ctx.doc;
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Skip blank lines
    if (!line.trim()) {
      i += 1;
      continue;
    }

    // Fenced code block
    const fenceMatch = line.match(FENCE_OPEN_RE);
    if (fenceMatch) {
      const fenceChar = fenceMatch[1][0];
      const fenceLen = fenceMatch[1].length;
      const lang = fenceMatch[2] || "";
      const closeRe = new RegExp(`^${fenceChar}{${fenceLen},}\\s*$`);
      const codeLines = [];
      i += 1;
      while (i < lines.length && !closeRe.test(lines[i])) {
        codeLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      container.appendChild(buildCodeBlock(lang, codeLines.join("\n"), ctx));
      continue;
    }

    // Heading (# through ####; deeper levels clamp cleanly to h4)
    const headingMatch = line.match(HEADING_RE);
    if (headingMatch) {
      const level = Math.min(headingMatch[1].length, 4);
      const headingText = headingMatch[2].trim();
      const h = makeEl(doc, `h${level}`, `guide-h${level}`);
      const slug = slugifyHeading(headingText);
      if (slug) h.id = `guide-${slug}`;
      appendInlineMarkdown(h, headingText, ctx);
      container.appendChild(h);
      i += 1;
      continue;
    }

    // Horizontal rule
    if (HR_RE.test(line)) {
      container.appendChild(makeEl(doc, "hr", "guide-hr"));
      i += 1;
      continue;
    }

    // Blockquote / GitHub Alert
    if (QUOTE_RE.test(line)) {
      const quoteLines = [];
      while (i < lines.length) {
        const qm = lines[i].match(QUOTE_RE);
        if (!qm) break;
        quoteLines.push(qm[1]);
        i += 1;
      }
      const firstAlert = quoteLines[0]?.match(ALERT_HEADER_RE);
      if (firstAlert) {
        const alertType = firstAlert[1].toLowerCase();
        const meta = ALERT_META[alertType] || ALERT_META.note;
        const alertEl = makeEl(doc, "div", `guide-alert guide-alert-${alertType}`);
        alertEl.setAttribute("role", "note");
        alertEl.dataset.alertType = alertType;
        alertEl.dataset.alertTone = meta.tone;
        alertEl.style.borderLeft = `3px solid ${meta.color}`;
        alertEl.style.background = meta.bg;
        alertEl.style.padding = "10px 14px";
        alertEl.style.margin = "12px 0";
        alertEl.style.borderRadius = "6px";

        const titleEl = makeEl(doc, "div", "guide-alert-title", meta.label);
        titleEl.style.fontWeight = "600";
        titleEl.style.color = meta.color;
        titleEl.style.marginBottom = "4px";
        alertEl.appendChild(titleEl);

        const bodyLines = [];
        if (firstAlert[2] && firstAlert[2].trim()) bodyLines.push(firstAlert[2].trim());
        for (let k = 1; k < quoteLines.length; k += 1) bodyLines.push(quoteLines[k]);
        if (bodyLines.length) {
          const bodyEl = makeEl(doc, "div", "guide-alert-body");
          renderBlocksInto(bodyEl, bodyLines, ctx);
          alertEl.appendChild(bodyEl);
        }
        container.appendChild(alertEl);
      } else {
        const bq = makeEl(doc, "blockquote", "guide-blockquote");
        renderBlocksInto(bq, quoteLines, ctx);
        container.appendChild(bq);
      }
      continue;
    }

    // Pipe table
    if (line.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableRow(line);
      const alignments = parseTableAlignments(lines[i + 1]);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(splitTableRow(lines[i]));
        i += 1;
      }
      const scrollWrap = makeEl(doc, "div", "guide-table-scroll");
      scrollWrap.style.overflowX = "auto";
      const table = makeEl(doc, "table", "guide-table");
      const thead = doc.createElement("thead");
      const headTr = doc.createElement("tr");
      headers.forEach((cellText, colIdx) => {
        const th = doc.createElement("th");
        if (alignments[colIdx] && alignments[colIdx] !== "left") {
          th.style.textAlign = alignments[colIdx];
        }
        appendInlineMarkdown(th, cellText, ctx);
        headTr.appendChild(th);
      });
      thead.appendChild(headTr);
      table.appendChild(thead);

      const tbody = doc.createElement("tbody");
      rows.forEach((rowCells) => {
        const tr = doc.createElement("tr");
        for (let colIdx = 0; colIdx < headers.length; colIdx += 1) {
          const td = doc.createElement("td");
          if (alignments[colIdx] && alignments[colIdx] !== "left") {
            td.style.textAlign = alignments[colIdx];
          }
          appendInlineMarkdown(td, rowCells[colIdx] ?? "", ctx);
          tr.appendChild(td);
        }
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      scrollWrap.appendChild(table);
      container.appendChild(scrollWrap);
      continue;
    }

    // Unordered or ordered list
    const ulMatch = line.match(UL_ITEM_RE);
    const olMatch = !ulMatch ? line.match(OL_ITEM_RE) : null;
    if (ulMatch || olMatch) {
      const ordered = Boolean(olMatch);
      const baseIndent = (ulMatch ? ulMatch[1] : olMatch[1]).length;
      const listEl = makeEl(doc, ordered ? "ol" : "ul", ordered ? "guide-ol" : "guide-ul");
      const itemRe = ordered ? OL_ITEM_RE : UL_ITEM_RE;

      while (i < lines.length) {
        const cur = lines[i];
        if (!cur.trim()) break;
        const m = cur.match(itemRe);
        if (!m || m[1].length !== baseIndent) break;

        const li = doc.createElement("li");
        const itemTextParts = [m[2]];
        i += 1;

        const subLines = [];
        while (i < lines.length) {
          const next = lines[i];
          if (!next.trim()) break;
          const nextUl = next.match(UL_ITEM_RE);
          const nextOl = next.match(OL_ITEM_RE);
          const leadSpaces = (next.match(/^(\s*)/)?.[1] || "").length;
          if ((nextUl || nextOl) && leadSpaces <= baseIndent) break;
          if ((nextUl || nextOl) && leadSpaces > baseIndent) {
            subLines.push(next);
            i += 1;
            continue;
          }
          if (subLines.length > 0) {
            subLines.push(next);
            i += 1;
            continue;
          }
          if (
            HEADING_RE.test(next) ||
            FENCE_OPEN_RE.test(next) ||
            QUOTE_RE.test(next) ||
            HR_RE.test(next)
          ) {
            break;
          }
          itemTextParts.push(next.trim());
          i += 1;
        }

        appendInlineMarkdown(li, itemTextParts.join(" "), ctx);
        if (subLines.length > 0) {
          renderBlocksInto(li, subLines, ctx);
        }
        listEl.appendChild(li);
      }

      container.appendChild(listEl);
      continue;
    }

    // Paragraph: collect contiguous plain lines until blank or start of another block
    const paraLines = [];
    while (i < lines.length) {
      const cur = lines[i];
      if (!cur.trim()) break;
      if (
        paraLines.length > 0 &&
        (FENCE_OPEN_RE.test(cur) ||
          HEADING_RE.test(cur) ||
          HR_RE.test(cur) ||
          QUOTE_RE.test(cur) ||
          UL_ITEM_RE.test(cur) ||
          OL_ITEM_RE.test(cur) ||
          (cur.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])))
      ) {
        break;
      }
      paraLines.push(cur);
      i += 1;
    }

    const p = makeEl(doc, "p", "guide-p");
    paraLines.forEach((pLine, idx) => {
      const hasBreak = /  $/.test(pLine);
      appendInlineMarkdown(p, pLine.trim(), ctx);
      if (idx < paraLines.length - 1) {
        if (hasBreak) p.appendChild(doc.createElement("br"));
        else p.appendChild(doc.createTextNode(" "));
      }
    });
    container.appendChild(p);
  }
}

/**
 * Pure safe markdown-to-DOM renderer returning `<div class="guide-md">`.
 * Raw HTML tags are always emitted as inert literal text nodes.
 *
 * @param {string} markdownText
 * @param {{ doc?: Document, onImageClick?: Function|null, onCopyCode?: Function|null }} [options]
 * @returns {HTMLDivElement}
 */
export function renderSafeMarkdown(
  markdownText,
  { doc = document, onImageClick = null, onCopyCode = null } = {}
) {
  const root = makeEl(doc, "div", "guide-md");
  const normalized = String(markdownText ?? "").replace(/\r\n?/g, "\n");
  const lines = normalized.split("\n");
  renderBlocksInto(root, lines, { doc, onImageClick, onCopyCode });
  return root;
}

/**
 * Create a strictly sandboxed iframe for inline preview of an allowlisted interactive viewer.
 * Enforces `/guides/interactive/...` URL validation and script-only sandboxing without same-origin access.
 *
 * @param {string} url
 * @param {string} title
 * @param {Document} [doc]
 * @returns {HTMLIFrameElement}
 */
export function createInteractiveViewerIframe(url, title, doc = document) {
  const safeUrl = isSafeGuideUrl(url);
  if (!safeUrl || !safeUrl.startsWith(INTERACTIVE_PREFIX) || safeUrl.length <= INTERACTIVE_PREFIX.length) {
    throw new Error("Invalid interactive viewer URL");
  }
  const iframe = doc.createElement("iframe");
  iframe.className = "guide-interactive-iframe";
  iframe.setAttribute("sandbox", "allow-scripts");
  iframe.referrerPolicy = "no-referrer";
  iframe.setAttribute("referrerpolicy", "no-referrer");
  iframe.title = String(title || "Interactive Guide Viewer");
  iframe.src = safeUrl;
  iframe.style.width = "100%";
  iframe.style.height = "62vh";
  iframe.style.border = "1px solid var(--border, rgba(255, 255, 255, 0.14))";
  iframe.style.borderRadius = "8px";
  iframe.style.background = "#0e1116";
  return iframe;
}

/**
 * Filter a guides catalog by search query and active category.
 *
 * @param {Array<object>} guides
 * @param {string} query
 * @param {string} [activeCategory]
 * @returns {{ allMatches: Array<object>, visibleMatches: Array<object>, countsByCategory: Record<string, number> }}
 */
export function filterGuidesCatalog(guides, query, activeCategory = "all") {
  const list = Array.isArray(guides) ? guides : [];
  const tokens = String(query ?? "")
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean);

  const allMatches = tokens.length === 0
    ? list.slice()
    : list.filter((guide) => {
        if (!guide || typeof guide !== "object") return false;
        const haystack = [
          guide.title,
          guide.summary,
          guide.search_text,
          guide.id,
          guide.kit_id,
          guide.rig_profile,
        ]
          .filter(Boolean)
          .join(" ")
          .toLowerCase();
        return tokens.every((tok) => haystack.includes(tok));
      });

  const countsByCategory = { all: allMatches.length };
  for (const guide of allMatches) {
    const cat = String(guide?.category || "");
    if (!cat) continue;
    countsByCategory[cat] = (countsByCategory[cat] || 0) + 1;
  }

  const catFilter = String(activeCategory || "all");
  const visibleMatches =
    !catFilter || catFilter === "all"
      ? allMatches.slice()
      : allMatches.filter((guide) => guide?.category === catFilter);

  return { allMatches, visibleMatches, countsByCategory };
}

/**
 * Find the best matching guide for a print kit ID.
 * Prefers `category === "print_kits"`, then `category === "bom"`, then first match.
 *
 * @param {Array<object>} guides
 * @param {string} kitId
 * @returns {object|null}
 */
export function findGuideForPrintKit(guides, kitId) {
  if (!Array.isArray(guides)) return null;
  const target = String(kitId ?? "").trim();
  if (!target) return null;
  const matches = guides.filter((g) => g && g.kit_id === target);
  if (matches.length === 0) return null;
  return (
    matches.find((g) => g.category === "print_kits") ||
    matches.find((g) => g.category === "bom") ||
    matches[0]
  );
}

function defaultCopyText(text, btn, toastFn) {
  const nav = typeof navigator !== "undefined" ? navigator : null;
  if (nav?.clipboard?.writeText) {
    Promise.resolve(nav.clipboard.writeText(text))
      .then(() => {
        if (btn) {
          btn.textContent = "Copied";
          setTimeout(() => {
            btn.textContent = "Copy";
          }, 1400);
        }
        if (typeof toastFn === "function") toastFn("Copied", "Code copied to clipboard.", "ok", 1800);
      })
      .catch(() => {
        if (typeof toastFn === "function") toastFn("Copy failed", "Could not access clipboard.", "warn", 2600);
      });
  }
}

function createWipBanner(doc, text) {
  const banner = makeEl(doc, "div", "wip-notice guide-wip-notice");
  banner.setAttribute("role", "note");
  const strong = makeEl(doc, "strong", "", "Hardware Status: ");
  banner.appendChild(strong);
  banner.appendChild(doc.createTextNode(String(text)));
  return banner;
}

/**
 * Create a controller managing the `#guidesModal` Build & Wiring Guides Hub.
 */
export function createGuidesHubController({
  modalEl = null,
  openModalFn = null,
  closeModalFn = null,
  openLightboxFn = null,
  openBenchWizardFn = null,
  fetcher = (...args) => fetch(...args),
  toastFn = null,
  copyFn = null,
} = {}) {
  const doc = modalEl?.ownerDocument || document;
  const doFetch = (...args) => fetcher(...args);

  let catalog = null;
  let catalogPromise = null;
  const detailCache = new Map();

  let activeCategory = "wiring";
  let selectedGuideId = null;
  let searchQuery = "";
  let searchTimer = null;
  let selectionSeq = 0;
  let diagramZoom = "fit";
  let diagramMatte = "light";
  let inlinePreviewOpen = false;
  let uiBuilt = false;

  // DOM refs
  let tablistEl = null;
  let searchInputEl = null;
  let clearSearchBtnEl = null;
  let mobileSelectEl = null;
  let sidebarListEl = null;
  let contentPaneEl = null;
  let searchMetaEl = null;
  let inlineIframeHostEl = null;

  const handleCopy = (codeText, btn) => {
    if (typeof copyFn === "function") {
      copyFn(codeText, btn);
      if (btn) {
        btn.textContent = "Copied";
        setTimeout(() => {
          btn.textContent = "Copy";
        }, 1400);
      }
      return;
    }
    defaultCopyText(codeText, btn, toastFn);
  };

  function teardownInlineViewer() {
    inlinePreviewOpen = false;
    if (inlineIframeHostEl) {
      replaceAll(inlineIframeHostEl);
      inlineIframeHostEl = null;
    }
  }

  function getCategories() {
    if (Array.isArray(catalog?.categories) && catalog.categories.length > 0) {
      return catalog.categories;
    }
    return DEFAULT_CATEGORIES;
  }

  function getGuides() {
    return Array.isArray(catalog?.guides) ? catalog.guides : [];
  }

  function buildUi() {
    if (uiBuilt || !modalEl) return;
    uiBuilt = true;

    const box = makeEl(doc, "div", "modal-box guides-modal-box");
    box.style.display = "flex";
    box.style.flexDirection = "column";
    box.style.maxHeight = "90vh";
    box.style.width = "min(1180px, 96vw)";

    // Header
    const header = makeEl(doc, "div", "guides-header");
    header.style.display = "flex";
    header.style.alignItems = "center";
    header.style.justifyContent = "space-between";
    header.style.gap = "12px";
    header.style.flexWrap = "wrap";
    header.style.paddingBottom = "10px";
    header.style.borderBottom = "1px solid var(--border, rgba(255, 255, 255, 0.12))";

    const titleGroup = makeEl(doc, "div", "guides-title-group");
    const h2 = makeEl(doc, "h2", "guides-modal-title", "Build & Wiring Guides");
    h2.style.margin = "0";
    const sub = makeEl(
      doc,
      "div",
      "guides-modal-subtitle",
      "Wiring diagrams, interactive viewers, BOMs, print kits, and setup docs"
    );
    sub.style.fontSize = "12px";
    sub.style.opacity = "0.78";
    titleGroup.appendChild(h2);
    titleGroup.appendChild(sub);
    header.appendChild(titleGroup);

    const headerActions = makeEl(doc, "div", "guides-header-actions");
    headerActions.style.display = "flex";
    headerActions.style.alignItems = "center";
    headerActions.style.gap = "8px";

    if (typeof openBenchWizardFn === "function") {
      const wizardBtn = makeEl(doc, "button", "sm guides-wizard-btn", "Bench Commissioning Wizard");
      wizardBtn.type = "button";
      wizardBtn.setAttribute("data-testid", "open-bench-wizard-btn");
      wizardBtn.addEventListener("click", () => {
        close();
        openBenchWizardFn();
      });
      headerActions.appendChild(wizardBtn);
    }

    const closeBtn = makeEl(doc, "button", "sm ghost guides-close-btn", "Close");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Close guides");
    closeBtn.setAttribute("data-testid", "close-guides-btn");
    closeBtn.addEventListener("click", () => close());
    headerActions.appendChild(closeBtn);
    header.appendChild(headerActions);
    box.appendChild(header);

    // Search + tabs toolbar
    const controls = makeEl(doc, "div", "guides-controls");
    controls.style.display = "flex";
    controls.style.flexDirection = "column";
    controls.style.gap = "8px";
    controls.style.padding = "10px 0";
    controls.style.borderBottom = "1px solid var(--border, rgba(255, 255, 255, 0.12))";

    const searchRow = makeEl(doc, "div", "guides-search-row");
    searchRow.style.display = "flex";
    searchRow.style.alignItems = "center";
    searchRow.style.gap = "8px";
    searchRow.style.flexWrap = "wrap";

    searchInputEl = doc.createElement("input");
    searchInputEl.type = "search";
    searchInputEl.id = "guidesSearchInput";
    searchInputEl.className = "guides-search-input";
    searchInputEl.placeholder = "Search guides, pins, parts (e.g. TMC2209, GPIO 23, XL)...";
    searchInputEl.autocomplete = "off";
    searchInputEl.setAttribute("aria-label", "Search guides");
    searchInputEl.style.flex = "1 1 240px";
    searchInputEl.addEventListener("input", () => {
      const nextVal = searchInputEl.value;
      if (clearSearchBtnEl) clearSearchBtnEl.hidden = !nextVal.trim();
      if (searchTimer) clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        searchQuery = nextVal;
        renderNavigation();
      }, 120);
    });
    searchRow.appendChild(searchInputEl);

    clearSearchBtnEl = makeEl(doc, "button", "sm ghost guides-search-clear", "Clear");
    clearSearchBtnEl.type = "button";
    clearSearchBtnEl.hidden = true;
    clearSearchBtnEl.addEventListener("click", () => {
      if (searchTimer) clearTimeout(searchTimer);
      searchInputEl.value = "";
      searchQuery = "";
      clearSearchBtnEl.hidden = true;
      renderNavigation();
      searchInputEl.focus();
    });
    searchRow.appendChild(clearSearchBtnEl);

    mobileSelectEl = doc.createElement("select");
    mobileSelectEl.id = "guidesMobileSelect";
    mobileSelectEl.className = "guides-mobile-select";
    mobileSelectEl.setAttribute("aria-label", "Choose a guide");
    mobileSelectEl.addEventListener("change", () => {
      if (mobileSelectEl.value) {
        selectGuide(mobileSelectEl.value);
      }
    });
    searchRow.appendChild(mobileSelectEl);
    controls.appendChild(searchRow);

    tablistEl = makeEl(doc, "div", "guides-tablist");
    tablistEl.setAttribute("role", "tablist");
    tablistEl.setAttribute("aria-label", "Guide categories");
    tablistEl.style.display = "flex";
    tablistEl.style.flexWrap = "wrap";
    tablistEl.style.gap = "6px";
    controls.appendChild(tablistEl);

    searchMetaEl = makeEl(doc, "div", "guides-search-meta");
    searchMetaEl.style.fontSize = "12px";
    searchMetaEl.style.opacity = "0.8";
    searchMetaEl.hidden = true;
    controls.appendChild(searchMetaEl);

    box.appendChild(controls);

    // 2-column layout
    const body = makeEl(doc, "div", "guides-layout");
    body.style.display = "grid";
    body.style.gridTemplateColumns = "minmax(220px, 280px) minmax(0, 1fr)";
    body.style.gap = "14px";
    body.style.flex = "1 1 auto";
    body.style.minHeight = "0";
    body.style.paddingTop = "12px";
    body.style.overflow = "hidden";

    const sidebar = makeEl(doc, "aside", "guides-sidebar");
    sidebar.setAttribute("aria-label", "Guides catalog");
    sidebar.style.overflowY = "auto";
    sidebar.style.maxHeight = "66vh";
    sidebar.style.paddingRight = "6px";
    sidebarListEl = makeEl(doc, "div", "guides-sidebar-list");
    sidebarListEl.style.display = "flex";
    sidebarListEl.style.flexDirection = "column";
    sidebarListEl.style.gap = "6px";
    sidebar.appendChild(sidebarListEl);
    body.appendChild(sidebar);

    contentPaneEl = makeEl(doc, "main", "guides-content");
    contentPaneEl.style.overflowY = "auto";
    contentPaneEl.style.maxHeight = "66vh";
    contentPaneEl.style.minWidth = "0";
    contentPaneEl.style.paddingRight = "6px";
    body.appendChild(contentPaneEl);

    box.appendChild(body);
    replaceAll(modalEl, box);
  }

  function renderNavigation() {
    if (!tablistEl || !sidebarListEl || !mobileSelectEl) return;

    const guides = getGuides();
    const categories = getCategories();
    const isSearching = Boolean(searchQuery.trim());
    const { allMatches, visibleMatches, countsByCategory } = filterGuidesCatalog(
      guides,
      searchQuery,
      activeCategory
    );

    // Render category tabs
    const tabNodes = categories.map((cat) => {
      const count = isSearching
        ? countsByCategory[cat.id] || 0
        : guides.filter((g) => g.category === cat.id).length;
      const isSelected = cat.id === activeCategory;
      const btn = makeEl(doc, "button", `sm guides-tab${isSelected ? " active" : ""}`);
      btn.type = "button";
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", isSelected ? "true" : "false");
      btn.setAttribute("data-category", cat.id);
      btn.appendChild(doc.createTextNode(`${cat.label} `));
      const badge = makeEl(doc, "span", "guides-tab-count", String(count));
      btn.appendChild(badge);
      if (isSearching && count === 0) btn.style.opacity = "0.5";
      btn.addEventListener("click", () => {
        activeCategory = cat.id;
        const catGuides = isSearching
          ? allMatches.filter((g) => g.category === cat.id)
          : guides.filter((g) => g.category === cat.id);
        renderNavigation();
        if (catGuides.length > 0 && !catGuides.some((g) => g.id === selectedGuideId)) {
          selectGuide(catGuides[0].id);
        }
      });
      return btn;
    });
    replaceAll(tablistEl, ...tabNodes);

    // When searching across all categories, show all matching guides so matches in other tabs are immediately visible
    const listItems = isSearching ? allMatches : visibleMatches;

    if (searchMetaEl) {
      if (isSearching) {
        searchMetaEl.hidden = false;
        searchMetaEl.textContent =
          allMatches.length === 0
            ? `No guides matched "${searchQuery.trim()}".`
            : `${allMatches.length} matching guide${allMatches.length === 1 ? "" : "s"} across all categories`;
      } else {
        searchMetaEl.hidden = true;
        searchMetaEl.textContent = "";
      }
    }

    // Sidebar items
    if (listItems.length === 0) {
      const empty = makeEl(
        doc,
        "div",
        "guides-empty",
        isSearching ? "No guides match your search." : "No guides in this category."
      );
      empty.style.opacity = "0.75";
      empty.style.padding = "12px 6px";
      replaceAll(sidebarListEl, empty);
    } else {
      const catLabels = new Map(categories.map((c) => [c.id, c.label]));
      const nodes = listItems.map((guide) => {
        const active = guide.id === selectedGuideId;
        const item = makeEl(doc, "button", `guides-list-item${active ? " active" : ""}`);
        item.type = "button";
        item.setAttribute("data-guide-id", guide.id);
        if (active) item.setAttribute("aria-current", "true");
        item.style.textAlign = "left";
        item.style.display = "flex";
        item.style.flexDirection = "column";
        item.style.gap = "3px";
        item.style.padding = "8px 10px";
        item.style.borderRadius = "6px";

        const titleEl = makeEl(doc, "span", "guides-list-title", guide.title);
        titleEl.style.fontWeight = active ? "600" : "500";
        item.appendChild(titleEl);

        const metaRow = makeEl(doc, "span", "guides-list-meta");
        metaRow.style.display = "flex";
        metaRow.style.gap = "6px";
        metaRow.style.flexWrap = "wrap";
        metaRow.style.fontSize = "11px";
        metaRow.style.opacity = "0.78";
        metaRow.appendChild(makeEl(doc, "span", "guides-kind-pill", KIND_LABELS[guide.kind] || guide.kind));
        if (isSearching && catLabels.has(guide.category)) {
          metaRow.appendChild(makeEl(doc, "span", "guides-cat-pill", catLabels.get(guide.category)));
        }
        if (guide.rig_profile && guide.rig_profile !== "all") {
          metaRow.appendChild(makeEl(doc, "span", "guides-rig-pill", guide.rig_profile));
        }
        item.appendChild(metaRow);

        item.addEventListener("click", () => selectGuide(guide.id));
        return item;
      });
      replaceAll(sidebarListEl, ...nodes);
    }

    // Mobile <select>
    const selectNodes = listItems.map((guide) => {
      const opt = doc.createElement("option");
      opt.value = guide.id;
      opt.textContent = `${guide.title} (${KIND_LABELS[guide.kind] || guide.kind})`;
      if (guide.id === selectedGuideId) opt.selected = true;
      return opt;
    });
    if (selectNodes.length === 0) {
      const opt = doc.createElement("option");
      opt.value = "";
      opt.textContent = "No matching guides";
      selectNodes.push(opt);
    }
    replaceAll(mobileSelectEl, ...selectNodes);
  }

  function renderGuideHeader(guide) {
    const wrap = makeEl(doc, "div", "guide-detail-header");
    wrap.style.marginBottom = "12px";

    const title = makeEl(doc, "h3", "guide-detail-title", guide.title);
    title.style.margin = "0 0 4px 0";
    wrap.appendChild(title);

    if (guide.summary) {
      const summary = makeEl(doc, "p", "guide-detail-summary", guide.summary);
      summary.style.margin = "0 0 8px 0";
      summary.style.opacity = "0.85";
      wrap.appendChild(summary);
    }

    const meta = makeEl(doc, "div", "guide-detail-meta");
    meta.style.display = "flex";
    meta.style.flexWrap = "wrap";
    meta.style.gap = "6px";
    meta.appendChild(makeEl(doc, "span", "badge b-muted", KIND_LABELS[guide.kind] || guide.kind));
    if (guide.rig_profile && guide.rig_profile !== "all") {
      meta.appendChild(makeEl(doc, "span", "badge b-muted", guide.rig_profile));
    }
    if (guide.kit_id) {
      meta.appendChild(makeEl(doc, "span", "badge b-muted", guide.kit_id));
    }
    wrap.appendChild(meta);

    if (guide.hardware_wip_notice) {
      const banner = createWipBanner(doc, guide.hardware_wip_notice);
      banner.style.marginTop = "10px";
      wrap.appendChild(banner);
    }

    return wrap;
  }

  function applyDiagramStyles(viewport, img) {
    if (diagramMatte === "light") {
      viewport.style.background = "#f8fafc";
      viewport.style.color = "#0f172a";
    } else {
      viewport.style.background = "#0e1116";
      viewport.style.color = "#e2e8f0";
    }

    if (diagramZoom === "fit") {
      img.style.width = "100%";
      img.style.maxWidth = "100%";
      img.style.height = "auto";
    } else if (diagramZoom === "100") {
      img.style.width = "auto";
      img.style.maxWidth = "none";
      img.style.height = "auto";
    } else {
      img.style.width = "200%";
      img.style.maxWidth = "none";
      img.style.height = "auto";
    }
  }

  function renderDiagramPane(guide) {
    const safeSvg = isSafeGuideUrl(guide.svg_url);
    const safePng = isSafeGuideUrl(guide.png_url);
    const primaryUrl = safeSvg || safePng;
    const downloadUrl = safePng || safeSvg;

    const wrap = makeEl(doc, "div", "guide-diagram-viewer");
    wrap.appendChild(renderGuideHeader(guide));

    if (!primaryUrl) {
      wrap.appendChild(makeEl(doc, "div", "guides-error", "Diagram asset URL is unavailable."));
      return wrap;
    }

    const toolbar = makeEl(doc, "div", "guide-diagram-toolbar");
    toolbar.style.display = "flex";
    toolbar.style.flexWrap = "wrap";
    toolbar.style.alignItems = "center";
    toolbar.style.gap = "6px";
    toolbar.style.marginBottom = "10px";

    const viewport = makeEl(doc, "div", "guide-diagram-viewport");
    viewport.style.overflow = "auto";
    viewport.style.borderRadius = "8px";
    viewport.style.padding = "12px";
    viewport.style.border = "1px solid var(--border, rgba(255, 255, 255, 0.14))";
    viewport.style.maxHeight = "56vh";

    const img = doc.createElement("img");
    img.className = "guide-diagram-img";
    img.src = primaryUrl;
    img.alt = guide.title || "Guide diagram";
    img.style.display = "block";
    if (safeSvg && safePng) {
      let fellBack = false;
      img.addEventListener("error", () => {
        if (!fellBack) {
          fellBack = true;
          img.src = safePng;
        }
      });
    }
    if (typeof openLightboxFn === "function") {
      img.style.cursor = "zoom-in";
      img.addEventListener("click", () => openLightboxFn(img.src, guide.title));
    }

    const zoomBtns = [];
    const makeZoomBtn = (label, mode) => {
      const btn = makeEl(doc, "button", `sm guide-zoom-btn${diagramZoom === mode ? " active" : ""}`, label);
      btn.type = "button";
      btn.setAttribute("data-zoom", mode);
      btn.setAttribute("aria-pressed", diagramZoom === mode ? "true" : "false");
      btn.addEventListener("click", () => {
        diagramZoom = mode;
        zoomBtns.forEach(([b, m]) => {
          const active = m === mode;
          b.className = `sm guide-zoom-btn${active ? " active" : ""}`;
          b.setAttribute("aria-pressed", active ? "true" : "false");
        });
        applyDiagramStyles(viewport, img);
      });
      zoomBtns.push([btn, mode]);
      return btn;
    };

    toolbar.appendChild(makeZoomBtn("Fit", "fit"));
    toolbar.appendChild(makeZoomBtn("100%", "100"));
    toolbar.appendChild(makeZoomBtn("200%", "200"));

    const matteBtn = makeEl(
      doc,
      "button",
      "sm ghost guide-matte-btn",
      diagramMatte === "light" ? "Dark Matte" : "Light Matte"
    );
    matteBtn.type = "button";
    matteBtn.setAttribute("data-matte", diagramMatte);
    matteBtn.addEventListener("click", () => {
      diagramMatte = diagramMatte === "light" ? "dark" : "light";
      matteBtn.textContent = diagramMatte === "light" ? "Dark Matte" : "Light Matte";
      matteBtn.setAttribute("data-matte", diagramMatte);
      applyDiagramStyles(viewport, img);
    });
    toolbar.appendChild(matteBtn);

    const openLink = makeEl(doc, "a", "sm ghost guide-open-full-link", "Open Full Tab ↗");
    openLink.setAttribute("href", primaryUrl);
    openLink.target = "_blank";
    openLink.rel = "noopener noreferrer";
    toolbar.appendChild(openLink);

    if (downloadUrl) {
      const dlLink = makeEl(doc, "a", "sm ghost guide-download-link", "Download");
      dlLink.setAttribute("href", downloadUrl);
      dlLink.setAttribute("download", "");
      toolbar.appendChild(dlLink);
    }

    const safeInteractive = isSafeGuideUrl(guide.interactive_url);
    if (safeInteractive && safeInteractive.startsWith(INTERACTIVE_PREFIX)) {
      const ivLink = makeEl(doc, "a", "sm ghost guide-interactive-jump", "Interactive Viewer ↗");
      ivLink.setAttribute("href", safeInteractive);
      ivLink.target = "_blank";
      ivLink.rel = "noopener noreferrer";
      toolbar.appendChild(ivLink);
    }

    applyDiagramStyles(viewport, img);
    viewport.appendChild(img);
    wrap.appendChild(toolbar);
    wrap.appendChild(viewport);
    return wrap;
  }

  function renderInteractivePane(guide) {
    const safeUrl = isSafeGuideUrl(guide.interactive_url);
    const wrap = makeEl(doc, "div", "guide-interactive-pane");
    wrap.appendChild(renderGuideHeader(guide));

    if (!safeUrl || !safeUrl.startsWith(INTERACTIVE_PREFIX)) {
      wrap.appendChild(makeEl(doc, "div", "guides-error", "Interactive viewer URL is unavailable."));
      return wrap;
    }

    const actions = makeEl(doc, "div", "guide-interactive-actions");
    actions.style.display = "flex";
    actions.style.flexWrap = "wrap";
    actions.style.gap = "8px";
    actions.style.marginBottom = "12px";

    const launchLink = makeEl(doc, "a", "btn primary guide-launch-viewer", "Launch Interactive Viewer ↗");
    launchLink.setAttribute("href", safeUrl);
    launchLink.target = "_blank";
    launchLink.rel = "noopener noreferrer";
    actions.appendChild(launchLink);

    const previewBtn = makeEl(doc, "button", "sm ghost guide-preview-inline-btn", "Preview Inline");
    previewBtn.type = "button";
    previewBtn.setAttribute("aria-pressed", "false");
    actions.appendChild(previewBtn);

    const host = makeEl(doc, "div", "guide-inline-iframe-host");
    inlineIframeHostEl = host;

    previewBtn.addEventListener("click", () => {
      inlinePreviewOpen = !inlinePreviewOpen;
      if (inlinePreviewOpen) {
        try {
          const iframe = createInteractiveViewerIframe(safeUrl, guide.title, doc);
          replaceAll(host, iframe);
          previewBtn.textContent = "Hide Inline Preview";
          previewBtn.setAttribute("aria-pressed", "true");
        } catch (err) {
          inlinePreviewOpen = false;
          replaceAll(host, makeEl(doc, "div", "guides-error", String(err?.message || "Invalid viewer URL")));
        }
      } else {
        replaceAll(host);
        previewBtn.textContent = "Preview Inline";
        previewBtn.setAttribute("aria-pressed", "false");
      }
    });

    wrap.appendChild(actions);
    wrap.appendChild(host);
    return wrap;
  }

  function renderMarkdownPane(guide, markdownText) {
    const wrap = makeEl(doc, "div", "guide-markdown-pane");
    wrap.appendChild(renderGuideHeader(guide));

    const safeInteractive = isSafeGuideUrl(guide.interactive_url);
    if (safeInteractive && safeInteractive.startsWith(INTERACTIVE_PREFIX)) {
      const ivBar = makeEl(doc, "div", "guide-md-actions");
      ivBar.style.marginBottom = "10px";
      const ivLink = makeEl(doc, "a", "sm ghost guide-interactive-jump", "Open Interactive Viewer ↗");
      ivLink.setAttribute("href", safeInteractive);
      ivLink.target = "_blank";
      ivLink.rel = "noopener noreferrer";
      ivBar.appendChild(ivLink);
      wrap.appendChild(ivBar);
    }

    const mdEl = renderSafeMarkdown(markdownText || "", {
      doc,
      onImageClick: typeof openLightboxFn === "function" ? openLightboxFn : null,
      onCopyCode: handleCopy,
    });
    wrap.appendChild(mdEl);
    return wrap;
  }

  async function fetchGuideDetail(guideId) {
    if (detailCache.has(guideId)) return detailCache.get(guideId);
    const res = await doFetch(`/api/guides/${encodeURIComponent(guideId)}`);
    if (!res.ok) {
      throw new Error(`Failed to load guide (${res.status})`);
    }
    const data = await res.json();
    detailCache.set(guideId, data);
    return data;
  }

  async function loadCatalog() {
    if (catalog) return catalog;
    if (catalogPromise) return catalogPromise;
    catalogPromise = (async () => {
      try {
        const res = await doFetch("/api/guides");
        if (!res.ok) {
          throw new Error(`Failed to load guides catalog (${res.status})`);
        }
        const data = await res.json();
        catalog = {
          categories: Array.isArray(data?.categories) ? data.categories : DEFAULT_CATEGORIES,
          guides: Array.isArray(data?.guides) ? data.guides : [],
        };
        return catalog;
      } catch (err) {
        catalogPromise = null;
        throw err;
      }
    })();
    return catalogPromise;
  }

  async function selectGuide(guideId) {
    if (!guideId) return null;
    if (!catalog) {
      try {
        await loadCatalog();
      } catch (err) {
        if (contentPaneEl) {
          replaceAll(
            contentPaneEl,
            makeEl(doc, "div", "guides-error", String(err?.message || "Unable to load guides catalog."))
          );
        }
        return null;
      }
    }

    const guides = getGuides();
    const summary = guides.find((g) => g.id === guideId);
    if (!summary) return null;

    teardownInlineViewer();
    selectedGuideId = summary.id;
    activeCategory = summary.category || activeCategory;
    const seq = ++selectionSeq;

    renderNavigation();
    if (!contentPaneEl) return summary;

    if (summary.kind === "diagram") {
      replaceAll(contentPaneEl, renderDiagramPane(summary));
      return summary;
    }

    if (summary.kind === "interactive") {
      replaceAll(contentPaneEl, renderInteractivePane(summary));
      return summary;
    }

    // Markdown guide: use cached detail or fetch asynchronously
    if (detailCache.has(summary.id)) {
      const cached = detailCache.get(summary.id);
      replaceAll(contentPaneEl, renderMarkdownPane(cached, cached.content_markdown));
      return cached;
    }

    replaceAll(
      contentPaneEl,
      renderGuideHeader(summary),
      makeEl(doc, "div", "guides-loading", "Loading guide...")
    );

    try {
      const detail = await fetchGuideDetail(summary.id);
      if (seq !== selectionSeq) return null;
      replaceAll(contentPaneEl, renderMarkdownPane(detail, detail.content_markdown));
      return detail;
    } catch (err) {
      if (seq !== selectionSeq) return null;
      const errWrap = makeEl(doc, "div", "guides-error-wrap");
      errWrap.appendChild(renderGuideHeader(summary));
      errWrap.appendChild(
        makeEl(doc, "div", "guides-error", String(err?.message || "Could not load guide content."))
      );
      const retryBtn = makeEl(doc, "button", "sm ghost", "Retry");
      retryBtn.type = "button";
      retryBtn.addEventListener("click", () => {
        detailCache.delete(summary.id);
        selectGuide(summary.id);
      });
      errWrap.appendChild(retryBtn);
      replaceAll(contentPaneEl, errWrap);
      return null;
    }
  }

  async function open({ category = null, guideId = null, kitId = null } = {}) {
    buildUi();
    if (typeof openModalFn === "function") {
      openModalFn(modalEl, close);
    } else if (modalEl) {
      modalEl.hidden = false;
      modalEl.classList?.add("open");
    }

    if (!catalog && contentPaneEl) {
      replaceAll(contentPaneEl, makeEl(doc, "div", "guides-loading", "Loading guides catalog..."));
    }

    try {
      await loadCatalog();
    } catch (err) {
      if (contentPaneEl) {
        const errWrap = makeEl(doc, "div", "guides-error-wrap");
        errWrap.appendChild(
          makeEl(doc, "div", "guides-error", String(err?.message || "Unable to load guides."))
        );
        const retryBtn = makeEl(doc, "button", "sm ghost", "Retry");
        retryBtn.type = "button";
        retryBtn.addEventListener("click", () => open({ category, guideId, kitId }));
        errWrap.appendChild(retryBtn);
        replaceAll(contentPaneEl, errWrap);
      }
      return;
    }

    const guides = getGuides();
    if (guides.length === 0) {
      renderNavigation();
      if (contentPaneEl) {
        replaceAll(contentPaneEl, makeEl(doc, "div", "guides-empty", "No guides available."));
      }
      return;
    }

    let targetId = null;
    if (guideId && guides.some((g) => g.id === guideId)) {
      targetId = guideId;
    } else if (kitId) {
      const kitGuide = findGuideForPrintKit(guides, kitId);
      if (kitGuide) targetId = kitGuide.id;
    }

    if (!targetId && category) {
      activeCategory = category;
      const firstInCat = guides.find((g) => g.category === category);
      if (firstInCat) targetId = firstInCat.id;
    }

    if (!targetId) {
      if (selectedGuideId && guides.some((g) => g.id === selectedGuideId)) {
        targetId = selectedGuideId;
      } else {
        const firstInActive = guides.find((g) => g.category === activeCategory);
        targetId = (firstInActive || guides[0]).id;
      }
    }

    await selectGuide(targetId);
  }

  function close() {
    if (searchTimer) {
      clearTimeout(searchTimer);
      searchTimer = null;
    }
    teardownInlineViewer();
    if (typeof closeModalFn === "function") {
      closeModalFn(modalEl);
    } else if (modalEl) {
      modalEl.hidden = true;
      modalEl.classList?.remove("open");
    }
  }

  function getCatalog() {
    return catalog;
  }

  return {
    open,
    close,
    loadCatalog,
    selectGuide,
    getCatalog,
  };
}
