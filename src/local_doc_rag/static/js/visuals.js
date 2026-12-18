/* Rich visual rendering engine: Chart.js, Mermaid SVG, Canvas HTML/SVG Artifacts,
   Slides-JSON 1-click PowerPoint builder, and Interactive LightRAG Knowledge Graph. */

import { escapeHtml } from "./markdown.js";
import { icon } from "./icons.js";

/* Palette fidèle à Charte.txt (IFPC) */
const PALETTE = [
  "#628d17", // Vert foncé IFPC
  "#ee8c00", // Orange IFPC
  "#67a5db", // Bleu liens IFPC
  "#e7c275", // Doré IFPC
  "#eaf066", // Vert clair IFPC
  "#14b8a6", // Sarcelle complémentaire
  "#f43f5e", // Corail / alerte
  "#8b5cf6", // Violet complémentaire
];

const _chartInstances = new Map();
let _mermaidInited = false;
let _mermaidTheme = "";

function isDarkTheme() {
  return document.documentElement.classList.contains("dark");
}

function ensureMermaidConfig() {
  if (!window.mermaid) return false;
  const theme = isDarkTheme() ? "dark" : "default";
  if (!_mermaidInited || _mermaidTheme !== theme) {
    window.mermaid.initialize({
      startOnLoad: false,
      securityLevel: "loose",
      theme,
      fontFamily: '"Roboto", "Segoe UI", system-ui, sans-serif',
      themeVariables: isDarkTheme()
        ? {
            primaryColor: "#263611",
            primaryTextColor: "#eaf066",
            primaryBorderColor: "#628d17",
            lineColor: "#e7c275",
            secondaryColor: "#192018",
            tertiaryColor: "#232c20",
          }
        : {
            primaryColor: "#f3f7e8",
            primaryTextColor: "#2a2a2a",
            primaryBorderColor: "#628d17",
            lineColor: "#628d17",
            secondaryColor: "#f6f8f9",
          },
    });
    _mermaidInited = true;
    _mermaidTheme = theme;
  }
  return true;
}

function parseJsonRelaxed(raw) {
  let clean = String(raw || "").trim();
  // Strip trailing commas before ] or }
  clean = clean.replace(/,\s*([}\]])/g, "$1");
  return JSON.parse(clean);
}

function normalizeChartSpec(spec) {
  const dark = isDarkTheme();
  const gridColor = dark ? "rgba(161, 161, 170, 0.14)" : "rgba(113, 113, 122, 0.14)";
  const tickColor = dark ? "#a1a1aa" : "#52525b";
  const legendColor = dark ? "#e4e4e7" : "#27272a";

  // Accept either full Chart.js {type, data:{labels, datasets}, options} or shorthand {type, title, labels, datasets}
  const type = String(spec.type || "bar").toLowerCase();
  const rawData = spec.data && typeof spec.data === "object" ? spec.data : spec;
  const labels = Array.isArray(rawData.labels) ? rawData.labels : [];
  const datasetsIn = Array.isArray(rawData.datasets) ? rawData.datasets : [];
  const isCircular = type === "pie" || type === "doughnut" || type === "polararea";

  const datasets = datasetsIn.map((ds, i) => {
    const color = PALETTE[i % PALETTE.length];
    const out = { ...ds };
    if (!out.backgroundColor) {
      out.backgroundColor = isCircular
        ? labels.map((_, j) => PALETTE[j % PALETTE.length] + "dd")
        : type === "line"
          ? color + "26"
          : color + "cc";
    }
    if (!out.borderColor) {
      out.borderColor = isCircular ? (dark ? "#18181b" : "#ffffff") : color;
    }
    if (out.borderWidth == null) out.borderWidth = isCircular ? 2 : type === "line" ? 2.5 : 1.5;
    if (type === "line") {
      if (out.tension == null) out.tension = 0.32;
      if (out.fill == null) out.fill = true;
      if (out.pointRadius == null) out.pointRadius = 3.5;
    }
    if (type === "bar" && out.borderRadius == null) {
      out.borderRadius = 6;
    }
    return out;
  });

  const unit = spec.unit ? ` (${spec.unit})` : "";
  const hasScales = !isCircular && type !== "radar";

  return {
    type: type === "polararea" ? "polarArea" : type,
    title: spec.title || spec.options?.plugins?.title?.text || "Graphique interactif",
    config: {
      type: type === "polararea" ? "polarArea" : type,
      data: { labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: {
            display: datasets.length > 1 || isCircular,
            position: isCircular ? "right" : "top",
            labels: { color: legendColor, usePointStyle: true, boxWidth: 8, padding: 14, font: { size: 12 } },
          },
          tooltip: {
            backgroundColor: dark ? "#18181b" : "#ffffff",
            titleColor: dark ? "#fafafa" : "#18181b",
            bodyColor: dark ? "#d4d4d8" : "#3f3f46",
            borderColor: dark ? "#3f3f46" : "#e4e4e7",
            borderWidth: 1,
            padding: 10,
            cornerRadius: 10,
          },
          ...(spec.options?.plugins || {}),
          title: { display: false },
        },
        ...(hasScales
          ? {
              scales: {
                x: { grid: { display: false }, ticks: { color: tickColor, font: { size: 11 } } },
                y: {
                  grid: { color: gridColor },
                  ticks: { color: tickColor, font: { size: 11 } },
                  title: unit ? { display: true, text: unit.trim(), color: tickColor, font: { size: 11 } } : undefined,
                },
                ...(spec.options?.scales || {}),
              },
            }
          : type === "radar"
            ? {
                scales: {
                  r: {
                    grid: { color: gridColor },
                    angleLines: { color: gridColor },
                    pointLabels: { color: tickColor, font: { size: 11 } },
                    ticks: { color: tickColor, backdropColor: "transparent" },
                  },
                },
              }
            : {}),
      },
    },
  };
}

function hydrateChart(widget) {
  const vid = widget.dataset.visualId;
  const raw = decodeURIComponent(widget.dataset.visualRaw || "");
  const stage = widget.querySelector(".visual-stage");
  const titleEl = widget.querySelector(".visual-title");
  if (!stage) return;

  if (!window.Chart) {
    stage.innerHTML = `<div class="text-xs text-amber-500 p-3">Chart.js non chargé. Cliquez sur l'icône Code pour consulter les données JSON.</div>`;
    return;
  }

  let spec;
  try {
    spec = parseJsonRelaxed(raw);
  } catch (err) {
    stage.innerHTML = `<div class="text-xs text-rose-500 p-2">JSON graphique invalide : ${escapeHtml(err.message)}</div>`;
    return;
  }

  const norm = normalizeChartSpec(spec);
  if (titleEl) titleEl.textContent = norm.title;

  const existing = _chartInstances.get(vid);
  if (existing) {
    try { existing.destroy(); } catch {}
    _chartInstances.delete(vid);
  }

  stage.style.height = "290px";
  stage.innerHTML = `<canvas id="canvas_${vid}"></canvas>`;
  const canvas = stage.querySelector("canvas");
  try {
    const inst = new window.Chart(canvas.getContext("2d"), norm.config);
    _chartInstances.set(vid, inst);
  } catch (err) {
    stage.innerHTML = `<div class="text-xs text-rose-500 p-2">Erreur rendu Chart.js : ${escapeHtml(err.message)}</div>`;
  }
}

async function hydrateMermaid(widget) {
  const vid = widget.dataset.visualId;
  const raw = decodeURIComponent(widget.dataset.visualRaw || "").trim();
  const stage = widget.querySelector(".visual-stage");
  if (!stage) return;

  if (!ensureMermaidConfig()) {
    stage.innerHTML = `<div class="text-xs text-amber-500 p-3">Mermaid non chargé. Cliquez sur Code pour voir la source.</div>`;
    return;
  }

  try {
    const renderId = `mmd_${vid}_${Date.now()}`;
    const { svg } = await window.mermaid.render(renderId, raw);
    stage.innerHTML = `<div class="mermaid-svg-wrap w-full flex justify-center overflow-x-auto">${svg}</div>`;
    const svgEl = stage.querySelector("svg");
    if (svgEl) {
      svgEl.style.maxWidth = "100%";
      svgEl.style.height = "auto";
    }
  } catch (err) {
    // Clean any stray mermaid error container created on document.body
    document.querySelectorAll('[id^="dmmd_"]').forEach((el) => el.remove());
    stage.innerHTML = `<div class="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-700 dark:text-amber-300 space-y-1">
      <div class="font-semibold">Syntaxe Mermaid non rendue</div>
      <div class="opacity-80">${escapeHtml(err?.message || "Erreur de syntaxe")}</div>
    </div>`;
  }
}

function buildSandboxedHtml(raw, isSvg = false) {
  const dark = isDarkTheme();
  const bodyBg = dark ? "#0f1115" : "#ffffff";
  const bodyFg = dark ? "#e4e4e7" : "#18181b";
  if (isSvg) {
    return `<!DOCTYPE html><html><head><meta charset="utf-8"><style>
      html,body{margin:0;padding:12px;background:${bodyBg};color:${bodyFg};display:flex;align-items:center;justify-content:center;min-height:100%;box-sizing:border-box;font-family:Inter,Segoe UI,system-ui,sans-serif}
      svg{max-width:100%;height:auto}
    </style></head><body>${raw}</body></html>`;
  }
  const hasHtmlTag = /<html[\s>]/i.test(raw);
  if (hasHtmlTag) return raw;
  return `<!DOCTYPE html><html class="${dark ? "dark" : ""}"><head><meta charset="utf-8"><style>
    *{box-sizing:border-box}
    body{margin:0;padding:16px;background:${bodyBg};color:${bodyFg};font-family:"Inter","Segoe UI",system-ui,sans-serif;line-height:1.5}
  </style></head><body>${raw}</body></html>`;
}

function hydrateArtifact(widget, isSvg = false) {
  const raw = decodeURIComponent(widget.dataset.visualRaw || "");
  const stage = widget.querySelector(".visual-stage");
  if (!stage) return;
  const iframe = document.createElement("iframe");
  iframe.setAttribute("sandbox", "allow-scripts");
  iframe.className = "w-full border-0 block bg-transparent";
  iframe.style.height = isSvg ? "280px" : "340px";
  iframe.srcdoc = buildSandboxedHtml(raw, isSvg);
  stage.innerHTML = "";
  stage.appendChild(iframe);
}

function hydrateSlidesCard(widget) {
  const raw = decodeURIComponent(widget.dataset.visualRaw || "");
  const stage = widget.querySelector(".visual-stage");
  const titleEl = widget.querySelector(".visual-title");
  if (!stage) return;
  try {
    const parsed = parseJsonRelaxed(raw);
    const slides = Array.isArray(parsed) ? parsed : (parsed.slides || []);
    const fname = parsed.filename || "Presentation_RAG.pptx";
    if (titleEl) titleEl.textContent = `${fname} (${slides.length} slides)`;
    stage.innerHTML = `<ol class="grid grid-cols-1 sm:grid-cols-2 gap-1.5">${slides
      .slice(0, 12)
      .map(
        (s, i) =>
          `<li class="rounded-lg border border-zinc-200/70 dark:border-zinc-800 bg-white/80 dark:bg-zinc-900/70 px-2.5 py-1.5 flex items-center gap-2">
            <span class="text-[10.5px] font-bold text-emerald-600 dark:text-emerald-400">${i + 1}</span>
            <span class="truncate font-medium">${escapeHtml(s.title || s.text || s.type || "Slide")}</span>
            <span class="ml-auto text-[10px] uppercase px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-zinc-800 text-zinc-500">${escapeHtml(s.type || "bullets")}</span>
          </li>`
      )
      .join("")}</ol>`;
  } catch {
    stage.innerHTML = `<div class="text-xs text-zinc-500">Spécification slides détectée — cliquez sur « Générer le .pptx ».</div>`;
  }
}

function hydrateDocxCard(widget) {
  const raw = decodeURIComponent(widget.dataset.visualRaw || "");
  const stage = widget.querySelector(".visual-stage");
  const titleEl = widget.querySelector(".visual-title");
  if (!stage) return;
  try {
    const parsed = parseJsonRelaxed(raw);
    const sections = Array.isArray(parsed.sections) ? parsed.sections : [];
    const fname = parsed.filename || `${(parsed.title || "Document").slice(0, 32)}.docx`;
    if (titleEl) titleEl.textContent = `${parsed.title || fname} (${sections.length} blocs)`;
    const headings = sections.filter((s) => s.type === "heading").map((s) => s.text || s.title);
    const summaryHtml = parsed.summary
      ? `<p class="text-[11.5px] text-zinc-600 dark:text-zinc-300 italic border-l-2 border-[#628d17] pl-2.5 mb-2">${escapeHtml(parsed.summary)}</p>`
      : "";
    const outlineHtml = headings.length
      ? `<ul class="grid grid-cols-1 sm:grid-cols-2 gap-1.5">${headings
          .slice(0, 10)
          .map(
            (h, i) =>
              `<li class="rounded-lg border border-zinc-200/70 dark:border-zinc-800 bg-white/80 dark:bg-obsidian-900/80 px-2.5 py-1 flex items-center gap-2">
                <span class="text-[10.5px] font-bold text-[#67a5db]">§${i + 1}</span>
                <span class="truncate">${escapeHtml(h)}</span>
              </li>`
          )
          .join("")}</ul>`
      : `<div class="text-[11.5px] text-zinc-500">${sections.length} section(s) prêtes à compiler en Word (.docx).</div>`;
    stage.innerHTML = summaryHtml + outlineHtml;
  } catch {
    stage.innerHTML = `<div class="text-xs text-zinc-500">Document Word structuré détecté — cliquez sur « Générer le .docx ».</div>`;
  }
}

export function hydrateVisuals(rootEl) {
  if (!rootEl) return;
  rootEl.querySelectorAll(".visual-widget").forEach((widget) => {
    if (widget.dataset.hydrated === "1") return;
    widget.dataset.hydrated = "1";
    const kind = widget.dataset.visualKind;
    if (kind === "chart") hydrateChart(widget);
    else if (kind === "mermaid") hydrateMermaid(widget);
    else if (kind === "artifact") hydrateArtifact(widget, false);
    else if (kind === "svg") hydrateArtifact(widget, true);
    else if (kind === "slides") hydrateSlidesCard(widget);
    else if (kind === "docx") hydrateDocxCard(widget);
  });
}

export function rehydrateAllVisualsOnThemeChange() {
  _mermaidTheme = "";
  document.querySelectorAll(".visual-widget").forEach((w) => {
    w.dataset.hydrated = "";
  });
  hydrateVisuals(document.body);
}

export function exportChartPng(vid) {
  const inst = _chartInstances.get(vid);
  if (!inst) return false;
  const url = inst.toBase64Image("image/png", 1);
  const a = document.createElement("a");
  a.href = url;
  a.download = `graphique_${new Date().toISOString().slice(0, 10)}.png`;
  a.click();
  return true;
}

export function chartToCsv(vid) {
  const inst = _chartInstances.get(vid);
  if (!inst) return "";
  const labels = inst.data.labels || [];
  const dsets = inst.data.datasets || [];
  const header = ["Catégorie", ...dsets.map((d) => d.label || "Valeur")];
  const rows = [header];
  labels.forEach((lbl, i) => {
    rows.push([lbl, ...dsets.map((d) => d.data?.[i] ?? "")]);
  });
  return rows.map((r) => r.map((v) => `"${String(v).replace(/"/g, '""')}"`).join(";")).join("\n");
}

export function renderCanvasPanel(widget, canvasTitleEl, canvasBodyEl) {
  const kind = widget.dataset.visualKind;
  const raw = decodeURIComponent(widget.dataset.visualRaw || "");
  const title = widget.querySelector(".visual-title")?.textContent || "Canvas visuel";
  canvasTitleEl.textContent = title;

  if (kind === "chart") {
    canvasBodyEl.innerHTML = `<div class="h-full min-h-[420px] p-4"><canvas id="canvas_expanded_chart"></canvas></div>`;
    try {
      const spec = parseJsonRelaxed(raw);
      const norm = normalizeChartSpec(spec);
      const existing = _chartInstances.get("__canvas__");
      if (existing) existing.destroy();
      const cv = canvasBodyEl.querySelector("canvas");
      const inst = new window.Chart(cv.getContext("2d"), norm.config);
      _chartInstances.set("__canvas__", inst);
    } catch (err) {
      canvasBodyEl.innerHTML = `<div class="p-4 text-xs text-rose-500">${escapeHtml(err.message)}</div>`;
    }
    return { kind, raw, title };
  }

  if (kind === "mermaid") {
    const svgHtml = widget.querySelector(".mermaid-svg-wrap")?.innerHTML || "";
    canvasBodyEl.innerHTML = `<div class="p-6 flex items-center justify-center min-h-[420px] overflow-auto">${svgHtml}</div>`;
    return { kind, raw, title };
  }

  const iframe = document.createElement("iframe");
  iframe.setAttribute("sandbox", "allow-scripts");
  iframe.className = "w-full h-full min-h-[520px] border-0 block";
  iframe.srcdoc = buildSandboxedHtml(raw, kind === "svg");
  canvasBodyEl.innerHTML = "";
  canvasBodyEl.appendChild(iframe);
  return { kind, raw, title };
}

// ---------------------------------------------------------------------------
// Interactive LightRAG Knowledge Graph (Force-directed SVG, 100 % offline)
// ---------------------------------------------------------------------------

const NODE_COLORS = {
  project: "#628d17",
  person: "#67a5db",
  organization: "#ee8c00",
  document: "#e7c275",
  mail: "#eaf066",
};

export function renderInteractiveGraph(container, data, { onSelectNode, onAskNode } = {}) {
  if (!container) return;
  const rawNodes = data?.nodes || [];
  const rawEdges = data?.edges || [];
  if (!rawNodes.length) {
    container.innerHTML = `<div class="h-64 flex items-center justify-center text-xs text-zinc-400">Aucun nœud à afficher. Reconstruisez le graphe ou essayez une autre entité.</div>`;
    return;
  }

  const width = Math.max(container.clientWidth || 680, 560);
  const height = 390;
  const cx = width / 2;
  const cy = height / 2;

  const nodes = rawNodes.map((n, idx) => {
    const isCenter = n.id === data.center_id;
    const angle = (idx / Math.max(1, rawNodes.length)) * Math.PI * 2;
    const rad = isCenter ? 0 : Math.min(width, height) * (0.28 + (idx % 3) * 0.08);
    return {
      ...n,
      x: cx + Math.cos(angle) * rad,
      y: cy + Math.sin(angle) * rad,
      vx: 0,
      vy: 0,
      r: isCenter ? 14 : Math.max(6, Math.min(13, 5 + Math.log2((n.weight || 1) + 1) * 2.1)),
      color: NODE_COLORS[n.kind] || "#71717a",
      isCenter,
    };
  });
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const edges = rawEdges
    .map((e) => ({ ...e, s: byId.get(e.src), t: byId.get(e.dst) }))
    .filter((e) => e.s && e.t);

  // Fast deterministic force layout iterations
  for (let step = 0; step < 90; step++) {
    for (let i = 0; i < nodes.length; i++) {
      const a = nodes[i];
      // Gravity toward center
      a.vx += (cx - a.x) * 0.004;
      a.vy += (cy - a.y) * 0.004;
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j];
        const dx = a.x - b.x || 0.1;
        const dy = a.y - b.y || 0.1;
        const distSq = dx * dx + dy * dy + 120;
        const force = 1600 / distSq;
        a.vx += (dx / Math.sqrt(distSq)) * force;
        a.vy += (dy / Math.sqrt(distSq)) * force;
        b.vx -= (dx / Math.sqrt(distSq)) * force;
        b.vy -= (dy / Math.sqrt(distSq)) * force;
      }
    }
    for (const e of edges) {
      const dx = e.t.x - e.s.x;
      const dy = e.t.y - e.s.y;
      const dist = Math.sqrt(dx * dx + dy * dy) || 1;
      const ideal = 95;
      const pull = (dist - ideal) * 0.015;
      const fx = (dx / dist) * pull;
      const fy = (dy / dist) * pull;
      e.s.vx += fx;
      e.s.vy += fy;
      e.t.vx -= fx;
      e.t.vy -= fy;
    }
    for (const n of nodes) {
      if (n.isCenter) {
        n.x = cx;
        n.y = cy;
        continue;
      }
      n.vx *= 0.78;
      n.vy *= 0.78;
      n.x = Math.max(36, Math.min(width - 36, n.x + n.vx));
      n.y = Math.max(28, Math.min(height - 28, n.y + n.vy));
    }
  }

  const dark = isDarkTheme();
  const edgeStroke = dark ? "rgba(161,161,170,0.22)" : "rgba(113,113,122,0.26)";
  const labelFill = dark ? "#d4d4d8" : "#27272a";

  container.innerHTML = `
    <div class="relative rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/70 overflow-hidden">
      <div class="flex flex-wrap items-center justify-between gap-2 px-3 py-2 border-b border-zinc-200/70 dark:border-zinc-800 text-[11px]">
        <div class="flex flex-wrap items-center gap-3 text-zinc-600 dark:text-zinc-400">
          <span class="inline-flex items-center gap-1"><span class="h-2.5 w-2.5 rounded-full bg-emerald-500"></span>Projets</span>
          <span class="inline-flex items-center gap-1"><span class="h-2.5 w-2.5 rounded-full bg-blue-500"></span>Personnes</span>
          <span class="inline-flex items-center gap-1"><span class="h-2.5 w-2.5 rounded-full bg-amber-500"></span>Organisations</span>
          <span class="inline-flex items-center gap-1"><span class="h-2.5 w-2.5 rounded-full bg-purple-500"></span>Docs/Mails</span>
        </div>
        <span class="text-zinc-400">${nodes.length} nœuds · ${edges.length} liens · Cliquez un nœud pour explorer</span>
      </div>
      <svg class="w-full block select-none" viewBox="0 0 ${width} ${height}" style="height:${height}px">
        <g class="edges">
          ${edges
            .map(
              (e) =>
                `<line x1="${e.s.x.toFixed(1)}" y1="${e.s.y.toFixed(1)}" x2="${e.t.x.toFixed(1)}" y2="${e.t.y.toFixed(1)}" stroke="${edgeStroke}" stroke-width="${Math.min(3, 1 + Math.log2((e.weight || 1) + 1) * 0.6)}"/>`
            )
            .join("")}
        </g>
        <g class="nodes">
          ${nodes
            .map(
              (n) => `
            <g class="g-node cursor-pointer" data-label="${escapeHtml(n.label)}" data-kind="${escapeHtml(n.kind)}">
              <circle cx="${n.x.toFixed(1)}" cy="${n.y.toFixed(1)}" r="${n.r.toFixed(1)}" fill="${n.color}" fill-opacity="0.9" stroke="${dark ? "#09090b" : "#ffffff"}" stroke-width="2"/>
              <text x="${n.x.toFixed(1)}" y="${(n.y + n.r + 12).toFixed(1)}" text-anchor="middle" fill="${labelFill}" font-size="${n.isCenter ? 11.5 : 10}" font-weight="${n.isCenter ? 700 : 500}">${escapeHtml(n.label.length > 22 ? n.label.slice(0, 20) + "…" : n.label)}</text>
            </g>`
            )
            .join("")}
        </g>
      </svg>
      <div id="graphNodeActions" class="hidden items-center justify-between gap-2 px-3 py-2 border-t border-zinc-200/70 dark:border-zinc-800 bg-white/90 dark:bg-zinc-900/90 text-xs">
        <span id="graphSelectedLabel" class="font-semibold text-zinc-900 dark:text-zinc-100 truncate"></span>
        <div class="flex items-center gap-1.5 shrink-0">
          <button type="button" id="btnGraphFocusNode" class="rounded-lg border border-zinc-300 dark:border-zinc-700 px-2.5 py-1 text-[11px] hover:bg-zinc-100 dark:hover:bg-zinc-800 cursor-pointer">Centrer</button>
          <button type="button" id="btnGraphAskNode" class="rounded-lg bg-emerald-700 hover:bg-emerald-600 text-white px-2.5 py-1 text-[11px] font-medium cursor-pointer">Interroger dans le chat</button>
        </div>
      </div>
    </div>`;

  let selectedLabel = "";
  const bar = container.querySelector("#graphNodeActions");
  const lblEl = container.querySelector("#graphSelectedLabel");

  container.querySelectorAll(".g-node").forEach((g) => {
    g.addEventListener("click", () => {
      selectedLabel = g.dataset.label || "";
      if (lblEl) lblEl.textContent = `${selectedLabel} (${g.dataset.kind})`;
      if (bar) {
        bar.classList.remove("hidden");
        bar.classList.add("flex");
      }
    });
    g.addEventListener("dblclick", () => {
      if (onSelectNode && g.dataset.label) onSelectNode(g.dataset.label);
    });
  });

  container.querySelector("#btnGraphFocusNode")?.addEventListener("click", () => {
    if (selectedLabel && onSelectNode) onSelectNode(selectedLabel);
  });
  container.querySelector("#btnGraphAskNode")?.addEventListener("click", () => {
    if (selectedLabel && onAskNode) onAskNode(selectedLabel);
  });
}
