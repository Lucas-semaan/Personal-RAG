/* Offline-safe, streaming-resilient Markdown renderer with rich visual blocks,
   KaTeX math, interactive citations [1], enhanced tables, and code copy headers. */

import { icon } from "./icons.js";

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderKatexSafe(tex, displayMode) {
  if (typeof window !== "undefined" && window.katex) {
    try {
      return window.katex.renderToString(tex.trim(), {
        displayMode,
        throwOnError: false,
        strict: false,
      });
    } catch {
      return escapeHtml(tex);
    }
  }
  return displayMode ? `<pre class="math-fallback">${escapeHtml(tex)}</pre>` : `<code>${escapeHtml(tex)}</code>`;
}

function inlineFormat(raw, msgUid) {
  // Protect inline code & inline LaTeX before escaping
  const tokens = [];
  let work = String(raw ?? "");

  work = work.replace(/`([^`]+)`/g, (_, code) => {
    const idx = tokens.length;
    tokens.push(`<code>${escapeHtml(code)}</code>`);
    return `@@TOK_${idx}@@`;
  });

  // Inline LaTeX: $...$ (avoid matching prices like $100 with spaces or trailing digits only) or \(...\)
  work = work.replace(/\\\((.+?)\\\)/g, (_, tex) => {
    const idx = tokens.length;
    tokens.push(`<span class="math-inline">${renderKatexSafe(tex, false)}</span>`);
    return `@@TOK_${idx}@@`;
  });
  work = work.replace(/\$([^\s$][^$\n]*?[^\s$]|\S)\$/g, (full, tex) => {
    if (/^\d+([.,]\d+)?$/.test(tex.trim())) return full;
    const idx = tokens.length;
    tokens.push(`<span class="math-inline">${renderKatexSafe(tex, false)}</span>`);
    return `@@TOK_${idx}@@`;
  });

  let s = escapeHtml(work);

  // Links [label](https://...)
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer" class="text-[#67a5db] underline decoration-[#67a5db]/45 hover:decoration-[#67a5db]">$1</a>');
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/~~([^~]+)~~/g, "<del>$1</del>");
  s = s.replace(/(?<!\*)\*([^*]+)\*(?!\*)/g, "<em>$1</em>");

  if (msgUid) {
    s = s.replace(/\[(Z?\d{1,2})\]/g, (_, num) => {
      if (String(num).startsWith("Z")) {
        return `<span class="inline-flex items-center px-1.5 mx-0.5 rounded bg-[#67a5db]/18 text-[#67a5db] text-[11px] font-semibold">[${num}]</span>`;
      }
      return `<button type="button" class="cite-chip inline-flex items-center justify-center px-1.5 mx-0.5 rounded-md bg-[#628d17]/15 dark:bg-[#eaf066]/15 text-[#4b6e10] dark:text-[#eaf066] hover:bg-[#628d17] hover:text-white text-[11px] font-semibold transition cursor-pointer" data-msg="${msgUid}" data-src="${num}" title="Voir la source [${num}]">[${num}]</button>`;
    });
  }

  tokens.forEach((html, idx) => {
    s = s.replace(`@@TOK_${idx}@@`, html);
  });
  return s;
}

const VISUAL_LANGS = new Set(["chart", "chartjs", "mermaid", "html-artifact", "artifact", "svg", "slides-json", "docx-json"]);

export function renderMarkdown(md, msgUid, { streaming = false } = {}) {
  if (!md) return "";

  const blocks = [];
  const pushBlock = (html) => {
    const idx = blocks.length;
    blocks.push(html);
    return `\n@@BLOCK_${idx}@@\n`;
  };

  let text = String(md).replace(/\r\n/g, "\n");

  // 1. Display math blocks $$...$$ and \[...\]
  text = text.replace(/\$\$([\s\S]*?)\$\$/g, (_, tex) =>
    pushBlock(`<div class="math-block my-3 overflow-x-auto py-2 px-3 rounded-xl bg-zinc-100/70 dark:bg-zinc-900/80 border border-zinc-200/70 dark:border-zinc-800 text-center">${renderKatexSafe(tex, true)}</div>`)
  );
  text = text.replace(/\\\[([\s\S]*?)\\\]/g, (_, tex) =>
    pushBlock(`<div class="math-block my-3 overflow-x-auto py-2 px-3 rounded-xl bg-zinc-100/70 dark:bg-zinc-900/80 border border-zinc-200/70 dark:border-zinc-800 text-center">${renderKatexSafe(tex, true)}</div>`)
  );

  // 2. Closed fenced code blocks (including chart, mermaid, html-artifact, svg, slides-json)
  let visualSeq = 0;
  text = text.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, rawLang, rawCode) => {
    const lang = (rawLang || "").trim().toLowerCase();
    const code = rawCode.replace(/\n$/, "");
    const vid = `${msgUid || "doc"}_v${visualSeq++}`;
    const encoded = encodeURIComponent(code);

    if (lang === "chart" || lang === "chartjs") {
      return pushBlock(
        `<div class="visual-widget visual-chart my-3 rounded-2xl border border-zinc-200/90 dark:border-zinc-800 bg-white dark:bg-zinc-900/90 shadow-xs overflow-hidden" data-visual-kind="chart" data-visual-id="${vid}" data-visual-raw="${encoded}">
          <div class="flex items-center justify-between gap-2 px-4 py-2.5 border-b border-zinc-200/70 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40">
            <div class="flex items-center gap-2 min-w-0">
              <span class="inline-flex h-6 w-6 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-600 dark:text-emerald-400">${icon("barChart", "w-3.5 h-3.5")}</span>
              <span class="visual-title text-xs font-semibold text-zinc-800 dark:text-zinc-200 truncate">Graphique interactif</span>
            </div>
            <div class="flex items-center gap-1 shrink-0">
              <button type="button" class="visual-btn" data-vaction="png" data-vid="${vid}" title="Télécharger PNG">${icon("download", "w-3.5 h-3.5")}<span>PNG</span></button>
              <button type="button" class="visual-btn" data-vaction="csv" data-vid="${vid}" title="Copier CSV">${icon("copy", "w-3.5 h-3.5")}<span>CSV</span></button>
              <button type="button" class="visual-btn" data-vaction="toggle-code" data-vid="${vid}" title="Voir les données JSON">${icon("code", "w-3.5 h-3.5")}</button>
              <button type="button" class="visual-btn" data-vaction="canvas" data-vid="${vid}" title="Agrandir dans le Canvas">${icon("maximize", "w-3.5 h-3.5")}</button>
            </div>
          </div>
          <div class="visual-stage p-4 relative min-h-[260px]"><canvas id="canvas_${vid}"></canvas></div>
          <pre class="visual-code hidden m-0 rounded-none border-t border-zinc-800"><code>${escapeHtml(code)}</code></pre>
        </div>`
      );
    }

    if (lang === "mermaid") {
      return pushBlock(
        `<div class="visual-widget visual-mermaid my-3 rounded-2xl border border-zinc-200/90 dark:border-zinc-800 bg-white dark:bg-zinc-900/90 shadow-xs overflow-hidden" data-visual-kind="mermaid" data-visual-id="${vid}" data-visual-raw="${encoded}">
          <div class="flex items-center justify-between gap-2 px-4 py-2.5 border-b border-zinc-200/70 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40">
            <div class="flex items-center gap-2 min-w-0">
              <span class="inline-flex h-6 w-6 items-center justify-center rounded-lg bg-blue-500/15 text-blue-600 dark:text-blue-400">${icon("network", "w-3.5 h-3.5")}</span>
              <span class="visual-title text-xs font-semibold text-zinc-800 dark:text-zinc-200 truncate">Diagramme vectoriel</span>
            </div>
            <div class="flex items-center gap-1 shrink-0">
              <button type="button" class="visual-btn" data-vaction="svg" data-vid="${vid}" title="Télécharger SVG">${icon("download", "w-3.5 h-3.5")}<span>SVG</span></button>
              <button type="button" class="visual-btn" data-vaction="toggle-code" data-vid="${vid}" title="Voir le code Mermaid">${icon("code", "w-3.5 h-3.5")}</button>
              <button type="button" class="visual-btn" data-vaction="canvas" data-vid="${vid}" title="Ouvrir dans le Canvas">${icon("maximize", "w-3.5 h-3.5")}</button>
            </div>
          </div>
          <div class="visual-stage p-4 overflow-x-auto flex items-center justify-center min-h-[140px]">
            <div class="text-xs text-zinc-400 animate-pulse">Rendu du diagramme…</div>
          </div>
          <pre class="visual-code hidden m-0 rounded-none border-t border-zinc-800"><code>${escapeHtml(code)}</code></pre>
        </div>`
      );
    }

    if (lang === "html-artifact" || lang === "artifact" || lang === "svg") {
      const label = lang === "svg" ? "Illustration SVG" : "Visuel interactif Canvas";
      return pushBlock(
        `<div class="visual-widget visual-artifact my-3 rounded-2xl border border-zinc-200/90 dark:border-zinc-800 bg-white dark:bg-zinc-900/90 shadow-xs overflow-hidden" data-visual-kind="${lang === "svg" ? "svg" : "artifact"}" data-visual-id="${vid}" data-visual-raw="${encoded}">
          <div class="flex items-center justify-between gap-2 px-4 py-2.5 border-b border-zinc-200/70 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40">
            <div class="flex items-center gap-2 min-w-0">
              <span class="inline-flex h-6 w-6 items-center justify-center rounded-lg bg-amber-500/15 text-amber-600 dark:text-amber-400">${icon("layers", "w-3.5 h-3.5")}</span>
              <span class="visual-title text-xs font-semibold text-zinc-800 dark:text-zinc-200 truncate">${label}</span>
            </div>
            <div class="flex items-center gap-1 shrink-0">
              <button type="button" class="visual-btn" data-vaction="download-html" data-vid="${vid}" title="Télécharger">${icon("download", "w-3.5 h-3.5")}<span>Export</span></button>
              <button type="button" class="visual-btn" data-vaction="toggle-code" data-vid="${vid}" title="Voir le code source">${icon("code", "w-3.5 h-3.5")}</button>
              <button type="button" class="visual-btn" data-vaction="canvas" data-vid="${vid}" title="Ouvrir dans le Canvas latéral">${icon("maximize", "w-3.5 h-3.5")}<span>Canvas</span></button>
            </div>
          </div>
          <div class="visual-stage bg-zinc-50/40 dark:bg-zinc-950/40 min-h-[220px]"></div>
          <pre class="visual-code hidden m-0 rounded-none border-t border-zinc-800"><code>${escapeHtml(code)}</code></pre>
        </div>`
      );
    }

    if (lang === "slides-json") {
      return pushBlock(
        `<div class="visual-widget visual-slides my-3 rounded-2xl border border-[#ee8c00]/35 bg-[#ee8c00]/6 dark:bg-[#ee8c00]/10 p-4 space-y-3" data-visual-kind="slides" data-visual-id="${vid}" data-visual-raw="${encoded}">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2.5">
              <span class="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[#ee8c00]/18 text-[#ee8c00]">${icon("presentation", "w-4 h-4")}</span>
              <div>
                <div class="visual-title font-display text-sm font-semibold text-zinc-900 dark:text-zinc-100">Présentation PowerPoint (.pptx) prête</div>
                <div class="visual-subtitle text-[11px] text-zinc-500 dark:text-zinc-400">Modèle maître IFPC · Validation OpenXML 100 % Python</div>
              </div>
            </div>
            <div class="flex items-center gap-1.5">
              <button type="button" class="visual-btn" data-vaction="toggle-code" data-vid="${vid}">${icon("code", "w-3.5 h-3.5")}<span>JSON</span></button>
              <button type="button" class="inline-flex items-center gap-1.5 rounded-xl bg-[#ee8c00] hover:bg-[#d87e00] text-white px-3.5 py-1.5 text-xs font-semibold shadow-xs transition cursor-pointer" data-vaction="build-pptx" data-vid="${vid}">${icon("presentation", "w-3.5 h-3.5")}<span>Générer le .pptx</span></button>
            </div>
          </div>
          <div class="visual-stage text-xs text-zinc-700 dark:text-zinc-300"></div>
          <pre class="visual-code hidden rounded-xl"><code>${escapeHtml(code)}</code></pre>
        </div>`
      );
    }

    if (lang === "docx-json") {
      return pushBlock(
        `<div class="visual-widget visual-docx my-3 rounded-2xl border border-[#67a5db]/40 bg-[#67a5db]/8 dark:bg-[#67a5db]/10 p-4 space-y-3" data-visual-kind="docx" data-visual-id="${vid}" data-visual-raw="${encoded}">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2.5">
              <span class="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[#67a5db]/20 text-[#67a5db]">${icon("fileText", "w-4 h-4")}</span>
              <div>
                <div class="visual-title font-display text-sm font-semibold text-zinc-900 dark:text-zinc-100">Document Word (.docx) prêt à générer</div>
                <div class="visual-subtitle text-[11px] text-zinc-500 dark:text-zinc-400">Charte graphique IFPC (Abel / Roboto · Vert #628d17 · Orange #ee8c00)</div>
              </div>
            </div>
            <div class="flex items-center gap-1.5">
              <button type="button" class="visual-btn" data-vaction="toggle-code" data-vid="${vid}">${icon("code", "w-3.5 h-3.5")}<span>JSON</span></button>
              <button type="button" class="inline-flex items-center gap-1.5 rounded-xl bg-[#628d17] hover:bg-[#537813] text-white px-3.5 py-1.5 text-xs font-semibold shadow-xs transition cursor-pointer" data-vaction="build-docx" data-vid="${vid}">${icon("fileText", "w-3.5 h-3.5")}<span>Générer le .docx</span></button>
            </div>
          </div>
          <div class="visual-stage text-xs text-zinc-700 dark:text-zinc-300"></div>
          <pre class="visual-code hidden rounded-xl"><code>${escapeHtml(code)}</code></pre>
        </div>`
      );
    }

    // Standard code block with header + Copy button
    const langLabel = lang || "code";
    return pushBlock(
      `<div class="code-card my-3 rounded-xl overflow-hidden border border-zinc-200 dark:border-zinc-800 bg-[#111318]">
        <div class="flex items-center justify-between px-3.5 py-1.5 bg-zinc-900/95 border-b border-zinc-800 text-[11px] text-zinc-400">
          <span class="font-mono uppercase tracking-wider">${escapeHtml(langLabel)}</span>
          <button type="button" class="inline-flex items-center gap-1 rounded-md px-2 py-0.5 hover:bg-zinc-800 hover:text-zinc-100 transition cursor-pointer" data-copy-code="${encoded}">${icon("copy", "w-3 h-3")}<span>Copier</span></button>
        </div>
        <pre class="m-0 border-0 rounded-none"><code>${escapeHtml(code)}</code></pre>
      </div>`
    );
  });

  // 3. Unclosed visual fence while streaming → clean animated skeleton instead of raw JSON/SVG
  if (streaming) {
    text = text.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*)$/, (full, rawLang, partial) => {
      const lang = (rawLang || "").trim().toLowerCase();
      if (VISUAL_LANGS.has(lang)) {
        const msgMap = {
          chart: "Construction du graphique interactif…",
          chartjs: "Construction du graphique interactif…",
          mermaid: "Génération du diagramme vectoriel…",
          "html-artifact": "Création du visuel Canvas…",
          artifact: "Création du visuel Canvas…",
          svg: "Dessin du schéma vectoriel SVG…",
          "slides-json": "Structuration des slides PowerPoint (.pptx)…",
          "docx-json": "Structuration du document Word (.docx)…",
        };
        return pushBlock(
          `<div class="my-3 rounded-2xl border border-[#628d17]/35 bg-[#628d17]/8 px-4 py-5 flex items-center gap-3">
            <span class="h-4 w-4 rounded-full border-2 border-[#628d17] dark:border-[#eaf066] border-t-transparent animate-spin"></span>
            <span class="text-xs font-medium text-[#4b6e10] dark:text-[#eaf066]">${msgMap[lang] || "Génération du visuel…"}</span>
          </div>`
        );
      }
      return pushBlock(
        `<div class="code-card my-3 rounded-xl overflow-hidden border border-zinc-800 bg-[#111318]">
          <div class="px-3.5 py-1.5 bg-zinc-900 border-b border-zinc-800 text-[11px] font-mono text-zinc-400">${escapeHtml(lang || "code")}</div>
          <pre class="m-0 border-0 rounded-none"><code>${escapeHtml(partial)}</code></pre>
        </div>`
      );
    });
  }

  // 4. Line-by-line block parser
  const lines = text.split("\n");
  const out = [];
  let inUl = false;
  let inOl = false;
  let inTable = false;
  let tableRows = [];

  const closeLists = () => {
    if (inUl) { out.push("</ul>"); inUl = false; }
    if (inOl) { out.push("</ol>"); inOl = false; }
  };

  const flushTable = () => {
    if (!inTable) return;
    const csvRows = [];
    let html = `<div class="md-table-card my-3 rounded-xl border border-zinc-200/80 dark:border-zinc-800 overflow-hidden bg-white dark:bg-zinc-900/50">`;
    html += `<div class="md-table-wrap m-0 border-0 rounded-none"><table>`;
    tableRows.forEach((row, i) => {
      const rawCells = row.replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      if (i === 1 && rawCells.every((c) => /^:?-{2,}:?$/.test(c))) return;
      csvRows.push(rawCells);
      const tag = i === 0 ? "th" : "td";
      html += "<tr>" + rawCells.map((c) => `<${tag}>${inlineFormat(c, msgUid)}</${tag}>`).join("") + "</tr>";
    });
    const csvData = csvRows
      .map((r) => r.map((v) => `"${String(v).replace(/"/g, '""')}"`).join(";"))
      .join("\n");
    html += `</table></div>`;
    html += `<div class="flex items-center justify-end gap-1.5 px-2.5 py-1.5 border-t border-zinc-200/70 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 text-[11px]">
      <button type="button" class="visual-btn" data-table-csv="${encodeURIComponent(csvData)}" title="Télécharger en CSV (Excel)">${icon("download", "w-3 h-3")}<span>CSV / Excel</span></button>
    </div></div>`;
    out.push(html);
    inTable = false;
    tableRows = [];
  };

  for (let i = 0; i < lines.length; i++) {
    const trimmed = lines[i].trim();

    if (/^@@BLOCK_\d+@@$/.test(trimmed)) {
      closeLists();
      flushTable();
      out.push(trimmed);
      continue;
    }
    if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
      closeLists();
      inTable = true;
      tableRows.push(trimmed);
      continue;
    } else if (inTable) {
      flushTable();
    }

    if (!trimmed) {
      closeLists();
      continue;
    }
    if (/^[-*_]{3,}$/.test(trimmed)) {
      closeLists();
      out.push('<hr class="my-3 border-zinc-200 dark:border-zinc-800" />');
      continue;
    }

    const hMatch = trimmed.match(/^(#{1,4})\s+(.*)$/);
    if (hMatch) {
      closeLists();
      const lvl = Math.min(4, hMatch[1].length);
      out.push(`<h${lvl}>${inlineFormat(hMatch[2], msgUid)}</h${lvl}>`);
      continue;
    }

    if (/^>\s?/.test(trimmed)) {
      closeLists();
      out.push(`<blockquote>${inlineFormat(trimmed.replace(/^>\s?/, ""), msgUid)}</blockquote>`);
      continue;
    }

    const ulMatch = trimmed.match(/^[-*•]\s+(.*)$/);
    if (ulMatch) {
      if (inOl) { out.push("</ol>"); inOl = false; }
      if (!inUl) { out.push("<ul>"); inUl = true; }
      out.push(`<li>${inlineFormat(ulMatch[1], msgUid)}</li>`);
      continue;
    }

    const olMatch = trimmed.match(/^\d+[.)]\s+(.*)$/);
    if (olMatch) {
      if (inUl) { out.push("</ul>"); inUl = false; }
      if (!inOl) { out.push("<ol>"); inOl = true; }
      out.push(`<li>${inlineFormat(olMatch[1], msgUid)}</li>`);
      continue;
    }

    closeLists();
    out.push(`<p>${inlineFormat(trimmed, msgUid)}</p>`);
  }
  closeLists();
  flushTable();

  let html = out.join("\n");
  blocks.forEach((block, idx) => {
    html = html.replace(`@@BLOCK_${idx}@@`, block);
  });
  return html;
}
