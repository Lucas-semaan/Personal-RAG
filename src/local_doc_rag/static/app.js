/* Personal-RAG v2 — Unified Desktop-Grade Application Controller */

import { icon } from "./js/icons.js";
import { escapeHtml, renderMarkdown } from "./js/markdown.js";
import {
  chartToCsv,
  exportChartPng,
  hydrateVisuals,
  rehydrateAllVisualsOnThemeChange,
  renderCanvasPanel,
} from "./js/visuals.js";
import { getActiveModelDisplay, renderModelPickerPopover } from "./js/modelPicker.js";
import {
  initViews,
  loadAutomationsAndDiagnostics,
  loadWelcomePulse,
  onViewActivated,
  openDraftEditorWithText,
  switchSourcesTab,
} from "./js/views.js";

const LEGACY_STORAGE_KEY = "local_doc_rag_chats_v1";
const THEME_KEY = "local_doc_rag_theme_v2";

const URL_PRESETS = [
  { label: "OpenAI", url: "https://api.openai.com/v1", model: "gpt-4.1-mini" },
  { label: "Mistral", url: "https://api.mistral.ai/v1", model: "mistral-large-latest" },
  { label: "OpenRouter", url: "https://openrouter.ai/api/v1", model: "anthropic/claude-sonnet-4" },
  { label: "Groq", url: "https://api.groq.com/openai/v1", model: "llama-3.3-70b-versatile" },
  { label: "LM Studio", url: "http://127.0.0.1:1234/v1", model: "local-model" },
];

const VIEW_TITLES = {
  chat: "Assistant Documentaire",
  briefing: "Briefing & Agenda Outlook",
  graph: "Graphe de Connaissances & Versions",
  sources: "Sources & Synchronisation Silencieuse",
  zotero: "Bibliothèque Scientifique Zotero",
  memory: "Mémoire Agentique Persistante",
};

const state = {
  activeView: "chat",
  chats: [],
  currentChatId: null,
  historyFilter: "",
  streaming: false,
  abortController: null,
  drawerFilePath: null,
  drawerRawText: "",
  drawerCanvasMeta: null,
  providersData: null,
  selectedProviderInModal: "agy",
  stats: null,
  skills: [],
  pendingAttachments: [],
  slashMenuIndex: 0,
  syncPollTimer: null,
  wasSyncRunning: false,
};

const $ = (id) => document.getElementById(id);

export function showToast(msg, duration = 3400) {
  const t = $("toast");
  if (!t) return;
  t.textContent = msg;
  t.classList.remove("opacity-0", "translate-y-2", "pointer-events-none");
  t.classList.add("opacity-100", "translate-y-0");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    t.classList.add("opacity-0", "translate-y-2", "pointer-events-none");
    t.classList.remove("opacity-100", "translate-y-0");
  }, duration);
}

// ---------------------------------------------------------------------------
// Workspace View Navigation
// ---------------------------------------------------------------------------

function switchView(viewName) {
  state.activeView = viewName;
  document.querySelectorAll("[data-workspace-view]").forEach((el) => {
    const active = el.dataset.workspaceView === viewName;
    el.classList.toggle("hidden", !active);
    if (viewName === "chat" && active) el.classList.add("flex");
  });
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    const active = btn.dataset.view === viewName;
    btn.classList.toggle("nav-item-active", active);
    btn.classList.toggle("text-zinc-600", !active);
    btn.classList.toggle("dark:text-zinc-400", !active);
  });
  if ($("viewHeaderTitle")) {
    $("viewHeaderTitle").textContent = VIEW_TITLES[viewName] || "Personal-RAG";
  }
  onViewActivated(viewName);
  closeMobileSidebar();
}

// ---------------------------------------------------------------------------
// Chat Persistence & Grouped History (Pinned, Today, Yesterday, 7d, Older)
// ---------------------------------------------------------------------------

async function loadChats() {
  try {
    const resp = await fetch("/api/chats");
    const data = await resp.json();
    let serverChats = Array.isArray(data.chats) ? data.chats : [];
    if (!serverChats.length) {
      try {
        const legacyRaw = localStorage.getItem(LEGACY_STORAGE_KEY);
        if (legacyRaw) {
          const parsed = JSON.parse(legacyRaw);
          if (Array.isArray(parsed) && parsed.length) {
            serverChats = parsed;
            await persistChats(serverChats);
          }
        }
      } catch {}
    }
    state.chats = serverChats;
  } catch {
    state.chats = [];
  }
  renderHistory();
}

async function persistChats(chats = state.chats) {
  try {
    await fetch("/api/chats", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chats: chats.slice(0, 50) }),
    });
  } catch {}
}

function getCurrentChat() {
  return state.chats.find((c) => c.id === state.currentChatId) || null;
}

function createNewChat(firstTitle = "Nouvelle discussion") {
  const chat = {
    id: "c_" + Date.now() + "_" + Math.random().toString(36).slice(2, 6),
    title: firstTitle,
    pinned: false,
    createdAt: Date.now(),
    messages: [],
  };
  state.chats.unshift(chat);
  state.currentChatId = chat.id;
  persistChats();
  renderHistory();
  renderChat();
  return chat;
}

function dateBucketLabel(ts) {
  if (!ts) return "Plus ancien";
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const dayMs = 86400000;
  if (ts >= startToday) return "Aujourd'hui";
  if (ts >= startToday - dayMs) return "Hier";
  if (ts >= startToday - 7 * dayMs) return "7 derniers jours";
  return "Plus ancien";
}

function renderHistory() {
  const list = $("historyList");
  if (!list) return;
  const filter = state.historyFilter.trim().toLowerCase();
  const visible = filter
    ? state.chats.filter((c) => (c.title || "").toLowerCase().includes(filter))
    : state.chats;

  if (!visible.length) {
    list.innerHTML = `<div class="px-2.5 py-3 text-[11.5px] text-zinc-400 dark:text-zinc-500">${filter ? "Aucun résultat" : "Aucune discussion"}</div>`;
    return;
  }

  const groups = new Map();
  const pushGroup = (label, chat) => {
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(chat);
  };

  visible.filter((c) => c.pinned).forEach((c) => pushGroup("Épinglées", c));
  visible.filter((c) => !c.pinned).forEach((c) => pushGroup(dateBucketLabel(c.createdAt), c));

  list.innerHTML = "";
  for (const [grpLabel, items] of groups.entries()) {
    const hdr = document.createElement("div");
    hdr.className = "px-2 pt-2 pb-0.5 text-[10px] font-semibold uppercase tracking-wider text-zinc-400 dark:text-zinc-500";
    hdr.textContent = grpLabel;
    list.appendChild(hdr);

    items.forEach((chat) => {
      const isActive = chat.id === state.currentChatId && state.activeView === "chat";
      const item = document.createElement("div");
      item.className = `group flex items-center justify-between gap-1 rounded-xl px-2.5 py-1.5 text-xs cursor-pointer transition ${
        isActive
          ? "bg-emerald-600/12 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-medium"
          : "text-zinc-600 dark:text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800/70 hover:text-zinc-900 dark:hover:text-zinc-100"
      }`;
      item.innerHTML = `
        <span class="truncate flex-1">${escapeHtml(chat.title)}</span>
        <div class="hidden group-hover:flex items-center gap-0.5 shrink-0">
          <button type="button" class="hist-pin p-1 rounded hover:bg-zinc-200 dark:hover:bg-zinc-700 ${chat.pinned ? "text-emerald-500" : "text-zinc-400"}" title="${chat.pinned ? "Désépingler" : "Épingler"}">${icon("pin", "w-3 h-3")}</button>
          <button type="button" class="hist-rename p-1 rounded hover:bg-zinc-200 dark:hover:bg-zinc-700 text-zinc-400" title="Renommer">${icon("edit", "w-3 h-3")}</button>
          <button type="button" class="hist-del p-1 rounded hover:bg-rose-500/15 text-zinc-400 hover:text-rose-500" title="Supprimer">${icon("trash", "w-3 h-3")}</button>
        </div>`;

      item.addEventListener("click", async (e) => {
        if (e.target.closest(".hist-pin")) {
          e.stopPropagation();
          chat.pinned = !chat.pinned;
          persistChats();
          renderHistory();
          return;
        }
        if (e.target.closest(".hist-rename")) {
          e.stopPropagation();
          const next = window.prompt("Nouveau titre de la discussion :", chat.title);
          if (next && next.trim()) {
            chat.title = next.trim().slice(0, 80);
            persistChats();
            renderHistory();
          }
          return;
        }
        if (e.target.closest(".hist-del")) {
          e.stopPropagation();
          state.chats = state.chats.filter((c) => c.id !== chat.id);
          if (state.currentChatId === chat.id) {
            state.currentChatId = state.chats[0]?.id || null;
          }
          await fetch(`/api/chats/${encodeURIComponent(chat.id)}`, { method: "DELETE" }).catch(() => {});
          renderHistory();
          renderChat();
          return;
        }
        state.currentChatId = chat.id;
        switchView("chat");
        renderHistory();
        renderChat();
      });
      list.appendChild(item);
    });
  }
}

// ---------------------------------------------------------------------------
// Chat Rendering (Thinking Accordion, Version Alerts, Visuals, Draft/Slides)
// ---------------------------------------------------------------------------

function docBadgeClass(dt) {
  switch (dt) {
    case "pptx": return "bg-amber-500/15 text-amber-600 dark:text-amber-400";
    case "docx": return "bg-blue-500/15 text-blue-600 dark:text-blue-400";
    case "pdf": return "bg-rose-500/15 text-rose-600 dark:text-rose-400";
    case "excel": return "bg-teal-500/15 text-teal-600 dark:text-teal-400";
    case "mail": return "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400";
    default: return "bg-zinc-500/15 text-zinc-600 dark:text-zinc-400";
  }
}

function renderSourceCardsHtml(sources, msgUid, collapsed = false) {
  if (!sources || !sources.length) return "";
  const cards = sources.map((s, idx) => {
    const num = idx + 1;
    const dt = String(s.doc_type || "doc").toLowerCase();
    const meta = s.metadata || {};
    const unitInfo = meta.subject ? meta.subject : (s.unit_label || "");
    const datePart = meta.date
      ? String(meta.date).slice(0, 10)
      : (s.date_iso ? String(s.date_iso).slice(0, 10) : (s.mtime_iso ? String(s.mtime_iso).slice(0, 10) : ""));

    const tags = [];
    if (s.project) tags.push(`<span class="px-1.5 py-0.5 rounded-md bg-zinc-100 dark:bg-zinc-800 text-[10px] font-medium text-zinc-600 dark:text-zinc-300">${escapeHtml(s.project)}</span>`);
    if (s.has_attachments) tags.push(`<span class="px-1.5 py-0.5 rounded-md bg-zinc-100 dark:bg-zinc-800 text-[10px] font-medium text-zinc-600 dark:text-zinc-300">${(s.attachments || []).length || 1} PJ</span>`);
    const tagsHtml = tags.length ? `<div class="flex flex-wrap gap-1">${tags.join("")}</div>` : "";

    // B3: Automatic newer version alert
    const newerHtml = s.newer_version
      ? `<button type="button" data-action="open" data-path="${escapeHtml(s.newer_version.file_path)}" class="w-full text-left flex items-center gap-1.5 rounded-lg border border-amber-500/35 bg-amber-500/10 px-2 py-1 text-[10.5px] text-amber-700 dark:text-amber-300 hover:bg-amber-500/20 transition cursor-pointer" title="Cliquer pour ouvrir la version la plus récente">
          ${icon("alertTriangle", "w-3 h-3")}
          <span class="truncate">Version plus récente : ${escapeHtml(s.newer_version.file_name)}</span>
        </button>`
      : "";

    return `
      <div id="src_${msgUid}_${num}" class="source-card flex flex-col gap-1.5 rounded-xl border border-zinc-200/80 dark:border-zinc-800 bg-white dark:bg-zinc-900/90 hover:border-zinc-300 dark:hover:border-zinc-700 p-3 transition">
        <div class="flex items-center gap-1.5 text-[11px]">
          <span class="inline-flex h-5 min-w-5 items-center justify-center rounded-md bg-emerald-600/15 text-emerald-700 dark:text-emerald-300 font-bold text-[10.5px] px-1">${num}</span>
          <span class="px-1.5 py-0.5 rounded text-[10px] font-bold uppercase ${docBadgeClass(dt)}">${escapeHtml(dt)}</span>
          <span class="ml-auto text-zinc-400 dark:text-zinc-500 text-[10.5px] truncate">${datePart ? escapeHtml(datePart) + " · " : ""}${Number(s.score || 0).toFixed(2)}</span>
        </div>
        <div class="text-xs font-semibold text-zinc-900 dark:text-zinc-100 truncate" title="${escapeHtml(s.file_name)}">${escapeHtml(s.file_name || "Document")}</div>
        <div class="text-[11px] text-zinc-500 dark:text-zinc-400 truncate" title="${escapeHtml(unitInfo)}">${escapeHtml(unitInfo)}</div>
        ${tagsHtml}
        ${newerHtml}
        <p class="text-[11.5px] text-zinc-500 dark:text-zinc-400 line-clamp-3 leading-relaxed">${escapeHtml((s.excerpt || "").slice(0, 240))}</p>
        <div class="mt-auto pt-1.5 flex items-center gap-1.5">
          <button type="button" class="flex-1 rounded-lg border border-emerald-600/30 bg-emerald-600/10 hover:bg-emerald-600/20 text-emerald-700 dark:text-emerald-300 py-1 text-[11px] font-medium transition cursor-pointer" data-action="open" data-path="${escapeHtml(s.file_path)}">Ouvrir</button>
          <button type="button" class="flex-1 rounded-lg border border-zinc-200 dark:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-800 text-zinc-700 dark:text-zinc-300 py-1 text-[11px] font-medium transition cursor-pointer" data-action="outline" data-path="${escapeHtml(s.file_path)}" data-name="${escapeHtml(s.file_name)}">Aperçu</button>
          <button type="button" class="rounded-lg border border-zinc-200 dark:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-800 px-2 py-1 text-zinc-500 transition cursor-pointer" data-action="reveal" data-path="${escapeHtml(s.file_path)}" title="Afficher dans l'Explorateur">${icon("folder", "w-3.5 h-3.5")}</button>
        </div>
      </div>`;
  }).join("");

  return `
    <div class="flex flex-col gap-2">
      <button type="button" class="self-start inline-flex items-center gap-1.5 rounded-full border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 hover:bg-zinc-100 dark:hover:bg-zinc-800 px-3 py-1 text-xs font-medium text-zinc-600 dark:text-zinc-300 transition cursor-pointer" data-toggle-sources="${msgUid}">
        ${icon("fileText", "w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400")}
        <span>${sources.length} source${sources.length > 1 ? "s" : ""}</span>
        <span class="toggle-arrow text-zinc-400">${collapsed ? "▸" : "▾"}</span>
      </button>
      <div id="grid_${msgUid}" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5 ${collapsed ? "hidden" : ""}">
        ${cards}
      </div>
    </div>`;
}

function buildStepsAccordionHtml(msg) {
  // Antigravity-style Live Execution Trace showing automatic query-driven intent routing
  const steps = [];
  if (Array.isArray(msg.intentLabels) && msg.intentLabels.length) {
    steps.push({ done: true, label: `Intention détectée : ${msg.intentLabels.join(" · ")}` });
  }
  if (msg.searchMs != null) {
    steps.push({
      done: true,
      label: `Recherche hybride Qdrant · ${(msg.sources || []).length} source(s) (${msg.searchMs} ms)`,
    });
  } else if (msg.streaming && !msg.content && !msg.intentLabels?.length) {
    steps.push({ done: false, label: "Analyse de votre demande & routage automatique…" });
  }
  if (msg.filterLabel && !(msg.intentLabels || []).includes(msg.filterLabel)) {
    steps.push({ done: true, label: `Contexte : ${msg.filterLabel}` });
  }
  const llmLabel = [msg.providerLabel, msg.model].filter(Boolean).join(" · ");
  steps.push({
    done: !msg.streaming,
    label: msg.streaming
      ? `Rédaction en cours (${llmLabel})…`
      : `Synthèse ${llmLabel}${msg.llmMs != null ? ` (${(msg.llmMs / 1000).toFixed(1)} s)` : ""}`,
  });

  const summaryRight = [
    msg.providerLabel && msg.model ? `${msg.providerLabel} · ${msg.model}` : (msg.model || ""),
    msg.llmMs != null ? `${(msg.llmMs / 1000).toFixed(1)} s` : (msg.searchMs != null ? `${msg.searchMs} ms` : ""),
  ].filter(Boolean).join(" · ");

  const traceRows = steps
    .map(
      (st) => `
      <div class="flex items-center gap-2 text-[11px] ${st.done ? "text-zinc-600 dark:text-zinc-300" : "text-[#628d17] dark:text-[#eaf066] font-medium"}">
        <span class="inline-flex h-4 w-4 items-center justify-center rounded-full ${st.done ? "bg-[#628d17]/18 text-[#628d17] dark:text-[#eaf066]" : "border border-[#ee8c00] text-[#ee8c00] animate-pulse"}">${st.done ? "✓" : "•"}</span>
        <span class="truncate">${escapeHtml(st.label)}</span>
      </div>`
    )
    .join("");

  const thinkingHtml = msg.thinking
    ? `<div class="mt-2 pt-2 border-t border-zinc-200/70 dark:border-obsidian-800 text-[11px] text-zinc-500 dark:text-zinc-400 whitespace-pre-wrap leading-relaxed">${escapeHtml(msg.thinking)}</div>`
    : "";

  return `
    <details class="trace-card rounded-xl px-3 py-2 text-xs" ${msg.streaming ? "open" : ""}>
      <summary class="flex items-center justify-between gap-2 cursor-pointer select-none list-none">
        <span class="inline-flex items-center gap-2 min-w-0">
          <span class="h-2 w-2 rounded-full shrink-0 ${msg.streaming ? "bg-[#ee8c00] animate-ping" : "bg-[#628d17] dark:bg-[#eaf066]"}"></span>
          <span class="font-medium text-[#2a2a2a] dark:text-zinc-200 truncate">${escapeHtml(msg.statusText || (msg.streaming ? "Analyse en cours…" : "Terminé"))}</span>
        </span>
        <span class="text-[10.5px] font-mono text-zinc-500 dark:text-[#e7c275] shrink-0">${escapeHtml(summaryRight)}</span>
      </summary>
      <div class="mt-2 space-y-1.5 pl-1">${traceRows}${thinkingHtml}</div>
    </details>`;
}

function buildAssistantInnerHtml(msg) {
  const isThinking = !!msg.streaming;
  const answerContent = msg.content
    ? `${renderMarkdown(msg.content, msg.uid, { streaming: isThinking })}${isThinking ? '<span class="typing-cursor"></span>' : ""}`
    : (isThinking && msg.mode !== "search" ? '<span class="typing-cursor"></span>' : "");

  const errHtml = msg.error
    ? `<div class="rounded-xl border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-600 dark:text-rose-300 whitespace-pre-wrap">${escapeHtml(msg.error)}</div>`
    : "";

  const showDraftBtn = !isThinking && msg.content && (msg.enableDraftAction || msg.slashCommand === "/brouillon");

  const actionsHtml = !isThinking && (msg.content || (msg.sources && msg.sources.length))
    ? `<div class="flex flex-wrap items-center gap-1 pt-1.5">
        ${showDraftBtn ? `<button type="button" class="inline-flex items-center gap-1.5 rounded-full bg-emerald-700 hover:bg-emerald-600 text-white px-3 py-1 text-xs font-medium shadow-2xs transition cursor-pointer" data-create-draft="${msg.uid}">${icon("mail", "w-3.5 h-3.5")}<span>Enregistrer dans Brouillons Outlook</span></button>` : ""}
        ${msg.content ? `<button type="button" class="visual-btn" data-copy-msg="${msg.uid}" title="Copier Markdown">${icon("copy", "w-3.5 h-3.5")}<span>Copier</span></button>` : ""}
        ${msg.content ? `<button type="button" class="visual-btn" data-copy-rich="${msg.uid}" title="Copier formaté pour Word / Outlook">${icon("fileText", "w-3.5 h-3.5")}<span>Word/Mail</span></button>` : ""}
        ${msg.content ? `<button type="button" class="visual-btn" data-export-md="${msg.uid}" title="Exporter .md">${icon("download", "w-3.5 h-3.5")}<span>.md</span></button>` : ""}
        <button type="button" class="visual-btn" data-regen-msg="${msg.uid}" title="Régénérer la réponse avec le modèle actif">${icon("refresh", "w-3.5 h-3.5")}<span>Régénérer</span></button>
        ${msg.sources && msg.sources.length ? `<button type="button" class="visual-btn" data-copy-ctx="${msg.uid}" title="Copier les extraits RAG">${icon("sparkles", "w-3.5 h-3.5")}<span>Contexte</span></button>` : ""}
      </div>`
    : "";

  return `
    <div class="shrink-0 mt-0.5 flex h-8 w-8 items-center justify-center rounded-xl bg-emerald-600/12 border border-emerald-600/25 ${isThinking ? "animate-pulse" : ""}">
      <img src="/static/favicon.png" alt="Assistant" class="h-5 w-5 rounded" />
    </div>
    <div class="flex-1 min-w-0 flex flex-col gap-2.5">
      <div id="status_${msg.uid}">${buildStepsAccordionHtml(msg)}</div>
      <div id="sources_${msg.uid}">${renderSourceCardsHtml(msg.sources, msg.uid, false)}</div>
      <div id="answer_${msg.uid}" class="md-prose text-zinc-900 dark:text-zinc-100 ${answerContent ? "" : "hidden"}">${answerContent}</div>
      <div id="error_${msg.uid}">${errHtml}</div>
      <div id="actions_${msg.uid}">${actionsHtml}</div>
    </div>`;
}

function renderChat() {
  const chat = getCurrentChat();
  const welcome = $("welcomeScreen");
  const list = $("messagesList");
  if (!welcome || !list) return;

  if (!chat || !chat.messages.length) {
    welcome.classList.remove("hidden");
    welcome.classList.add("flex");
    list.classList.add("hidden");
    list.classList.remove("flex");
    list.innerHTML = "";
    return;
  }

  welcome.classList.add("hidden");
  welcome.classList.remove("flex");
  list.classList.remove("hidden");
  list.classList.add("flex");
  list.innerHTML = "";

  chat.messages.forEach((msg, idx) => {
    if (msg.role === "user") {
      const el = document.createElement("div");
      el.className = "group flex flex-col items-end gap-1";
      const attChips = (msg.attachmentsMeta || []).length
        ? `<div class="flex flex-wrap justify-end gap-1 mb-0.5">${msg.attachmentsMeta
            .map((a) => `<span class="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-0.5 text-[11px] text-zinc-600 dark:text-zinc-300">${icon(a.kind === "image" ? "image" : "paperclip", "w-3 h-3")}${escapeHtml(a.name)}</span>`)
            .join("")}</div>`
        : "";
      el.innerHTML = `
        ${attChips}
        <div class="flex items-center gap-1.5 max-w-[85%]">
          <button type="button" data-edit-user-idx="${idx}" class="opacity-0 group-hover:opacity-100 inline-flex h-7 w-7 items-center justify-center rounded-lg text-zinc-400 hover:bg-zinc-200/70 dark:hover:bg-obsidian-800 hover:text-zinc-800 dark:hover:text-zinc-100 transition cursor-pointer" title="Modifier et relancer">${icon("edit", "w-3.5 h-3.5")}</button>
          <div class="rounded-2xl rounded-br-sm bg-[#628d17] text-white px-4 py-2.5 text-[15px] leading-relaxed whitespace-pre-wrap break-words shadow-xs">${escapeHtml(msg.content)}</div>
        </div>`;
      list.appendChild(el);
    } else {
      const el = document.createElement("div");
      el.className = "flex items-start gap-3";
      el.id = "msg_" + msg.uid;
      el.innerHTML = buildAssistantInnerHtml(msg);
      list.appendChild(el);
    }
  });

  hydrateVisuals(list);
  scrollToBottom();
}

let _rafPending = false;
function scheduleAnswerUpdate(msg) {
  if (_rafPending) return;
  _rafPending = true;
  requestAnimationFrame(() => {
    _rafPending = false;
    const ansEl = $("answer_" + msg.uid);
    if (ansEl) {
      ansEl.classList.remove("hidden");
      ansEl.innerHTML = `${renderMarkdown(msg.content, msg.uid, { streaming: !!msg.streaming })}${msg.streaming ? '<span class="typing-cursor"></span>' : ""}`;
      hydrateVisuals(ansEl);
    }
    scrollToBottom(true);
  });
}

function refreshAssistantFull(msg) {
  const el = $("msg_" + msg.uid);
  if (el) {
    el.innerHTML = buildAssistantInnerHtml(msg);
    hydrateVisuals(el);
  }
  scrollToBottom();
}

function scrollToBottom(onlyIfNearBottom = false) {
  const sc = $("chatScroll");
  if (!sc) return;
  if (onlyIfNearBottom) {
    const dist = sc.scrollHeight - sc.scrollTop - sc.clientHeight;
    if (dist > 180) return;
  }
  sc.scrollTop = sc.scrollHeight;
}

// ---------------------------------------------------------------------------
// Sending Queries (SSE with Thinking, Visuals, Attachments, Quick Model)
// ---------------------------------------------------------------------------

async function sendQuery(overrideText = null, { attachmentsOverride = null } = {}) {
  const input = $("promptInput");
  const query = (overrideText ?? input.value).trim();
  if (!query || state.streaming) return;

  if (state.activeView !== "chat") switchView("chat");
  hideSlashMenu();

  let chat = getCurrentChat();
  if (!chat) {
    chat = createNewChat(query.slice(0, 60));
  } else if (!chat.messages.length) {
    chat.title = query.slice(0, 60);
    renderHistory();
  }

  const historyPayload = chat.messages
    .filter((m) => m.content)
    .slice(-6)
    .map((m) => ({ role: m.role, content: m.content }));

  const attachedNow = attachmentsOverride ?? [...state.pendingAttachments];
  state.pendingAttachments = [];
  renderPendingAttachments();

  chat.messages.push({
    role: "user",
    content: query,
    attachmentsMeta: attachedNow.map((a) => ({ name: a.name, kind: a.kind })),
  });

  const disp = getActiveModelDisplay(state.providersData);
  const assistantMsg = {
    uid: "m_" + Date.now(),
    role: "assistant",
    mode: "auto",
    content: "",
    thinking: "",
    sources: [],
    intentLabels: [],
    streaming: true,
    statusText: "Analyse de votre demande…",
    provider: disp.providerId || "agy",
    providerLabel: disp.providerLabel,
    model: disp.modelLabel,
    searchMs: null,
    llmMs: null,
    error: null,
    slashCommand: null,
    enableDraftAction: false,
    enableSlidesAction: false,
    enableDocxAction: false,
  };
  chat.messages.push(assistantMsg);

  input.value = "";
  autoResize();
  renderChat();

  state.streaming = true;
  state.abortController = new AbortController();
  updateSendButton();

  const project = $("projectSelect")?.value || "all";

  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query,
        project: project === "all" ? null : project,
        mode: "auto",
        provider: disp.providerId,
        model: disp.modelId,
        enable_visuals: true,
        attachments: attachedNow,
        history: historyPayload,
      }),
      signal: state.abortController.signal,
    });

    if (!resp.ok) throw new Error("Erreur serveur HTTP " + resp.status);

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";

      for (const block of blocks) {
        let evtName = "message";
        let dataStr = "";
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) evtName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataStr += line.slice(5).trim();
        }
        if (!dataStr) continue;
        let payload;
        try { payload = JSON.parse(dataStr); } catch { continue; }

        if (evtName === "sources") {
          assistantMsg.sources = payload.sources || [];
          assistantMsg.searchMs = payload.search_ms;
          assistantMsg.filterLabel = payload.filter_label || null;
          assistantMsg.intentLabels = payload.intent_labels || [];
          assistantMsg.slashCommand = payload.slash_command || null;
          assistantMsg.enableDraftAction = Boolean(payload.enable_draft_action);
          assistantMsg.enableSlidesAction = Boolean(payload.enable_slides_action);
          assistantMsg.enableDocxAction = Boolean(payload.enable_docx_action);
          assistantMsg.statusText = assistantMsg.intentLabels.length
            ? `${assistantMsg.intentLabels.join(" · ")} — rédaction…`
            : `${assistantMsg.providerLabel} rédige la réponse…`;
          refreshAssistantFull(assistantMsg);
        } else if (evtName === "meta") {
          if (payload.model) assistantMsg.model = payload.model;
          if (payload.provider_label) assistantMsg.providerLabel = payload.provider_label;
          const stEl = $("status_" + assistantMsg.uid);
          if (stEl) stEl.innerHTML = buildStepsAccordionHtml(assistantMsg);
        } else if (evtName === "thinking") {
          assistantMsg.thinking += payload.text || "";
          const stEl = $("status_" + assistantMsg.uid);
          if (stEl) stEl.innerHTML = buildStepsAccordionHtml(assistantMsg);
        } else if (evtName === "delta") {
          assistantMsg.content += payload.text || "";
          scheduleAnswerUpdate(assistantMsg);
        } else if (evtName === "error") {
          assistantMsg.error = payload.message || "Erreur inconnue.";
          refreshAssistantFull(assistantMsg);
        } else if (evtName === "done") {
          assistantMsg.streaming = false;
          if (payload.mode) assistantMsg.mode = payload.mode;
          if (payload.model) assistantMsg.model = payload.model;
          if (payload.provider_label) assistantMsg.providerLabel = payload.provider_label;
          if (payload.llm_ms != null) assistantMsg.llmMs = payload.llm_ms;
          if (Array.isArray(payload.intent_labels) && payload.intent_labels.length) assistantMsg.intentLabels = payload.intent_labels;
          if (payload.enable_draft_action != null) assistantMsg.enableDraftAction = Boolean(payload.enable_draft_action);
          if (payload.enable_slides_action != null) assistantMsg.enableSlidesAction = Boolean(payload.enable_slides_action);
          if (payload.enable_docx_action != null) assistantMsg.enableDocxAction = Boolean(payload.enable_docx_action);
          assistantMsg.statusText = assistantMsg.error
            ? "Terminé avec avertissement"
            : (assistantMsg.intentLabels?.length
              ? assistantMsg.intentLabels.join(" · ")
              : (assistantMsg.sources?.length ? "Réponse sourcée" : "Réponse directe"));
          refreshAssistantFull(assistantMsg);
        }
      }
    }
  } catch (err) {
    if (err.name === "AbortError") {
      assistantMsg.statusText = "Génération interrompue";
    } else {
      assistantMsg.error = err.message;
      assistantMsg.statusText = "Erreur";
    }
  } finally {
    assistantMsg.streaming = false;
    state.streaming = false;
    state.abortController = null;
    refreshAssistantFull(assistantMsg);
    updateSendButton();
    persistChats();
  }
}

function updateSendButton() {
  const btn = $("btnSend");
  if (!btn) return;
  if (state.streaming) {
    btn.disabled = false;
    btn.classList.remove("bg-[#628d17]", "hover:bg-[#537813]");
    btn.classList.add("bg-[#ee8c00]", "hover:bg-[#d87e00]");
    btn.title = "Arrêter la génération";
    btn.innerHTML = icon("stop", "w-4 h-4");
  } else {
    btn.classList.remove("bg-[#ee8c00]", "hover:bg-[#d87e00]");
    btn.classList.add("bg-[#628d17]", "hover:bg-[#537813]");
    btn.disabled = !$("promptInput")?.value.trim();
    btn.title = "Envoyer (Entrée)";
    btn.innerHTML = icon("send", "w-4 h-4");
  }
}

function autoResize() {
  const el = $("promptInput");
  if (!el) return;
  el.style.height = "32px";
  const next = Math.min(Math.max(el.scrollHeight, 32), 176);
  el.style.height = next + "px";
  el.style.overflowY = el.scrollHeight > 176 ? "auto" : "hidden";
  updateSendButton();
}

// ---------------------------------------------------------------------------
// Chat Ephemeral Attachments (Drag & Drop or Paperclip)
// ---------------------------------------------------------------------------

async function handleChatAttachFiles(fileList, saveToRag = false) {
  if (!fileList || !fileList.length) return;
  const form = new FormData();
  form.append("save_to_rag", saveToRag ? "1" : "0");
  for (const f of fileList) form.append("files", f);
  showToast(`Analyse de ${fileList.length} pièce(s) jointe(s)…`);
  try {
    const resp = await fetch("/api/chat/attach", { method: "POST", body: form });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "Erreur pièce jointe");
    for (const item of data.attachments || []) {
      state.pendingAttachments.push(item);
    }
    renderPendingAttachments();
    showToast(`${(data.attachments || []).length} fichier(s) prêt(s) pour votre message.`);
  } catch (err) {
    showToast("Erreur pièce jointe : " + err.message);
  }
}

function renderPendingAttachments() {
  const bar = $("pendingAttachmentsBar");
  if (!bar) return;
  if (!state.pendingAttachments.length) {
    bar.classList.add("hidden");
    bar.classList.remove("flex");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  bar.classList.add("flex");
  bar.innerHTML = state.pendingAttachments
    .map(
      (a, idx) => `
      <span class="inline-flex items-center gap-1.5 rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-2.5 py-1 text-[11px] text-emerald-800 dark:text-emerald-200">
        ${icon(a.kind === "image" ? "image" : "fileText", "w-3.5 h-3.5")}
        <span class="max-w-[160px] truncate font-medium">${escapeHtml(a.name)}</span>
        <span class="text-[10px] opacity-70">${a.size_kb} Ko</span>
        <button type="button" data-rm-att="${idx}" class="hover:text-rose-500 cursor-pointer ml-0.5">✕</button>
      </span>`
    )
    .join("");
  bar.querySelectorAll("[data-rm-att]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.pendingAttachments.splice(Number(btn.dataset.rmAtt), 1);
      renderPendingAttachments();
    });
  });
}

// ---------------------------------------------------------------------------
// 1-Click Quick Model Picker (Composer & Topbar Popovers)
// ---------------------------------------------------------------------------

function closeAllModelPopovers() {
  $("composerModelPopover")?.classList.add("hidden");
  $("topModelPopover")?.classList.add("hidden");
}

function toggleModelPopover(popoverId) {
  const pop = $(popoverId);
  if (!pop || !state.providersData) return;
  const wasOpen = !pop.classList.contains("hidden");
  closeAllModelPopovers();
  if (wasOpen) return;

  renderModelPickerPopover(pop, state.providersData, {
    onPick: async (providerId, modelId) => {
      closeAllModelPopovers();
      await quickSwitchProviderModel(providerId, modelId);
    },
    onOpenSettings: () => {
      closeAllModelPopovers();
      openSettingsModal("providers");
    },
  });
  pop.classList.remove("hidden");
  pop.querySelector("#modelPickerSearch")?.focus();
}

async function quickSwitchProviderModel(providerId, modelId) {
  try {
    const resp = await fetch("/api/providers/quick-switch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider: providerId, model: modelId }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "Erreur changement de modèle");
    state.providersData = data;
    updateProviderHeaderUI();
    const disp = getActiveModelDisplay(data);
    showToast(`Modèle actif : ${disp.providerLabel} · ${disp.modelLabel}`);
  } catch (err) {
    showToast("Erreur : " + err.message);
  }
}

function updateProviderHeaderUI() {
  const disp = getActiveModelDisplay(state.providersData);
  const label = `${disp.providerLabel} · ${disp.modelLabel}`;
  if ($("providerPillLabel")) $("providerPillLabel").textContent = label;
  if ($("composerModelLabel")) $("composerModelLabel").textContent = disp.modelLabel;
  if ($("welcomeModelBadge")) $("welcomeModelBadge").textContent = `${label} · Base locale + Sorties graphiques`;
  const dotCls = `h-2 w-2 rounded-full shrink-0 ${disp.available ? "bg-emerald-500" : "bg-amber-400"}`;
  if ($("providerDot")) $("providerDot").className = dotCls;
  if ($("composerModelDot")) $("composerModelDot").className = `h-1.5 w-1.5 rounded-full shrink-0 ${disp.available ? "bg-emerald-500" : "bg-amber-400"}`;
}

// ---------------------------------------------------------------------------
// Background Silent Sync Polling (Zero CMD/PowerShell popup, non-blocking)
// ---------------------------------------------------------------------------

async function triggerBackgroundSync(mode = "full") {
  try {
    const resp = await fetch("/api/sync/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    });
    const data = await resp.json();
    if (resp.status === 409) {
      showToast("Une synchronisation silencieuse est déjà en cours.");
      pollSyncStatus();
      return;
    }
    if (!resp.ok) throw new Error(data.error || "Erreur démarrage synchro");
    showToast(`Synchronisation silencieuse (${mode}) lancée en arrière-plan.`);
    pollSyncStatus();
  } catch (err) {
    showToast("Erreur synchro : " + err.message);
  }
}

async function pollSyncStatus() {
  try {
    const resp = await fetch("/api/sync/status");
    if (!resp.ok) return;
    const st = await resp.json();
    const banner = $("bgSyncBanner");
    if (!banner) return;

    if (st.running) {
      state.wasSyncRunning = true;
      banner.classList.remove("hidden");
      if ($("bgSyncMessage")) $("bgSyncMessage").textContent = st.message || "Synchronisation en cours…";
      const pct = Math.max(8, Math.min(99, Number(st.progress_pct || 15)));
      if ($("bgSyncPct")) $("bgSyncPct").textContent = `${pct}%`;
      if ($("bgSyncBar")) $("bgSyncBar").style.width = `${pct}%`;
      clearTimeout(state.syncPollTimer);
      state.syncPollTimer = setTimeout(pollSyncStatus, 1800);
    } else {
      banner.classList.add("hidden");
      if (state.wasSyncRunning) {
        state.wasSyncRunning = false;
        if (st.last_error) showToast("Erreur synchro : " + st.last_error, 5000);
        else showToast(st.message || "Synchronisation silencieuse terminée.");
        refreshStats();
      }
      clearTimeout(state.syncPollTimer);
      state.syncPollTimer = setTimeout(pollSyncStatus, 15000);
    }
  } catch {}
}

// ---------------------------------------------------------------------------
// Stats, Providers & Settings Modal
// ---------------------------------------------------------------------------

async function refreshStats() {
  try {
    const resp = await fetch("/api/stats");
    const s = await resp.json();
    state.stats = s;
    const byType = s.files_by_type || {};
    if ($("cntPptx")) $("cntPptx").textContent = byType.pptx || 0;
    if ($("cntDocx")) $("cntDocx").textContent = byType.docx || 0;
    if ($("cntPdf")) $("cntPdf").textContent = byType.pdf || 0;
    if ($("cntExcel")) $("cntExcel").textContent = byType.excel || 0;
    if ($("cntMail")) $("cntMail").textContent = byType.mail || 0;
    if ($("cntTotal")) $("cntTotal").textContent = s.total_files || 0;
    if ($("metaTotal")) $("metaTotal").textContent = `${s.total_files || 0} docs · ${s.total_units || 0} u.`;
    if ($("metaSync")) {
      $("metaSync").textContent = s.last_sync
        ? "Maj : " + new Date(s.last_sync).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" })
        : "Jamais synchronisé";
    }

    if (Array.isArray(s.projects)) {
      const sel = $("projectSelect");
      if (sel) {
        const prev = sel.value || "all";
        sel.innerHTML = `<option value="all">Projet : Auto</option>` + s.projects
          .map((p) => `<option value="${escapeHtml(p.name)}">${escapeHtml(p.name)} (${p.count})</option>`)
          .join("");
        if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
      }
      const dl = $("existingProjectsList");
      if (dl) dl.innerHTML = s.projects.map((p) => `<option value="${escapeHtml(p.name)}"></option>`).join("");
    }

    const st = $("engineStatus");
    if (st) {
      if (s.embedder_error) {
        st.innerHTML = `<span class="h-1.5 w-1.5 rounded-full bg-rose-500"></span><span>Erreur moteur</span>`;
      } else if (s.embedder_ready) {
        st.innerHTML = `<span class="h-1.5 w-1.5 rounded-full bg-emerald-500"></span><span>Moteur prêt</span>`;
      } else {
        st.innerHTML = `<span class="h-1.5 w-1.5 rounded-full bg-amber-400 animate-pulse"></span><span>Préchauffage…</span>`;
        setTimeout(refreshStats, 2500);
      }
    }
  } catch {
    if ($("engineStatus")) $("engineStatus").innerHTML = `<span class="h-1.5 w-1.5 rounded-full bg-rose-500"></span><span>Hors ligne</span>`;
  }
}

async function refreshProviders() {
  try {
    const resp = await fetch("/api/providers");
    state.providersData = await resp.json();
    updateProviderHeaderUI();
  } catch {}
}

function switchSettingsTab(tab) {
  document.querySelectorAll(".cfg-tab").forEach((b) => {
    const active = b.dataset.cfgTab === tab;
    b.classList.toggle("border-emerald-600", active);
    b.classList.toggle("text-emerald-700", active);
    b.classList.toggle("dark:text-emerald-400", active);
    b.classList.toggle("border-transparent", !active);
    b.classList.toggle("text-zinc-500", !active);
  });
  document.querySelectorAll("[data-cfg-panel]").forEach((p) => {
    p.classList.toggle("hidden", p.dataset.cfgPanel !== tab);
  });
  if (tab === "automations" || tab === "diagnostics") {
    loadAutomationsAndDiagnostics();
  }
}

function openSettingsModal(initialTab = "providers") {
  if (!state.providersData) return;
  state.selectedProviderInModal = state.providersData.active_provider;
  renderProvidersModal();
  if (state.stats) {
    if ($("cfgRerankMode")) $("cfgRerankMode").value = state.stats.rerank_mode || "lexical";
    if ($("cfgQdrantBadge")) {
      $("cfgQdrantBadge").textContent = state.stats.qdrant_mode === "server"
        ? "Qdrant natif (mmap, 0 verrou)"
        : "Qdrant embarqué";
    }
  }
  switchSettingsTab(initialTab);
  const modal = $("settingsModal");
  modal.classList.remove("hidden");
  modal.classList.add("flex");
}

function renderProvidersModal() {
  const data = state.providersData;
  if (!data) return;
  const grid = $("providersGrid");
  grid.innerHTML = "";

  data.providers.forEach((p) => {
    const isSel = p.id === state.selectedProviderInModal;
    const isActive = p.id === data.active_provider;
    const card = document.createElement("button");
    card.type = "button";
    card.className = `text-left rounded-xl border p-2.5 transition cursor-pointer flex flex-col gap-0.5 ${
      isSel
        ? "border-emerald-600 bg-emerald-600/8 dark:bg-emerald-500/12 ring-1 ring-emerald-600/40"
        : "border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950/50 hover:border-zinc-300 dark:hover:border-zinc-700"
    }`;
    card.innerHTML = `
      <div class="flex items-center justify-between gap-2">
        <span class="text-xs font-semibold text-zinc-900 dark:text-zinc-100 truncate">${escapeHtml(p.short_label)}</span>
        <span class="inline-flex items-center gap-1 text-[10px] font-medium ${p.available ? "text-emerald-600 dark:text-emerald-400" : "text-amber-500"}">
          <span class="h-1.5 w-1.5 rounded-full ${p.available ? "bg-emerald-500" : "bg-amber-400"}"></span>
          ${isActive ? "Actif" : (p.available ? "Prêt" : "Config")}
        </span>
      </div>
      <span class="text-[10.5px] text-zinc-500 dark:text-zinc-400 truncate">${escapeHtml(p.status_text)}</span>`;
    card.addEventListener("click", () => {
      state.selectedProviderInModal = p.id;
      renderProvidersModal();
    });
    grid.appendChild(card);
  });

  const sel = data.providers.find((p) => p.id === state.selectedProviderInModal) || data.providers[0];
  if (!sel) return;

  $("cfgProviderTitle").textContent = sel.label;
  const badge = $("cfgProviderBadge");
  badge.textContent = sel.status_text;
  badge.className = `text-[11px] font-medium px-2.5 py-0.5 rounded-full ${
    sel.available ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" : "bg-amber-500/15 text-amber-700 dark:text-amber-300"
  }`;
  $("cfgProviderHint").textContent = sel.hint;

  const mSel = $("cfgModelSelect");
  if (sel.models?.length) {
    mSel.innerHTML = sel.models.map((m) => `<option value="${escapeHtml(m.id)}">${escapeHtml(m.label)}</option>`).join("");
    mSel.disabled = false;
    if (sel.selected_model && sel.models.some((m) => m.id === sel.selected_model)) mSel.value = sel.selected_model;
  } else {
    mSel.innerHTML = `<option value="">(Aucun modèle détecté)</option>`;
    mSel.disabled = true;
  }
  $("cfgCustomModel").value = "";

  const urlWrap = $("cfgBaseUrlWrap");
  if (sel.needs_base_url) {
    urlWrap.classList.remove("hidden");
    $("cfgBaseUrl").value = sel.base_url || "";
    const presetsEl = $("cfgUrlPresets");
    if (sel.id === "openai_compat") {
      presetsEl.innerHTML = URL_PRESETS.map(
        (pr) => `<button type="button" class="url-preset rounded-full border border-zinc-200 dark:border-zinc-700 px-2.5 py-0.5 text-[11px] hover:bg-zinc-100 dark:hover:bg-zinc-800 cursor-pointer" data-url="${escapeHtml(pr.url)}" data-model="${escapeHtml(pr.model)}">${escapeHtml(pr.label)}</button>`
      ).join("");
      presetsEl.querySelectorAll(".url-preset").forEach((btn) => {
        btn.addEventListener("click", () => {
          $("cfgBaseUrl").value = btn.dataset.url;
          $("cfgCustomModel").value = btn.dataset.model;
        });
      });
    } else presetsEl.innerHTML = "";
  } else {
    urlWrap.classList.add("hidden");
  }

  const keyWrap = $("cfgApiKeyWrap");
  if (sel.needs_api_key) {
    keyWrap.classList.remove("hidden");
    $("cfgApiKey").value = "";
    $("cfgApiKey").dataset.clearFlag = "";
    $("cfgApiKeyStatus").textContent = sel.has_api_key ? `Clé enregistrée (${sel.api_key_masked})` : "Aucune clé enregistrée";
  } else {
    keyWrap.classList.add("hidden");
  }
}

async function saveProviderSettings() {
  const pid = state.selectedProviderInModal;
  const customModel = $("cfgCustomModel").value.trim();
  const chosenModel = customModel || $("cfgModelSelect").value || "auto";
  const provPatch = { model: chosenModel };
  const sel = state.providersData?.providers?.find((p) => p.id === pid);
  if (sel?.needs_base_url) provPatch.base_url = $("cfgBaseUrl").value.trim();
  if (sel?.needs_api_key) {
    const rawKey = $("cfgApiKey").value.trim();
    if ($("cfgApiKey").dataset.clearFlag === "1") provPatch.api_key = "__CLEAR__";
    else if (rawKey) provPatch.api_key = rawKey;
  }

  try {
    const resp = await fetch("/api/providers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        active_provider: pid,
        active_model: chosenModel,
        providers: { [pid]: provPatch },
      }),
    });
    state.providersData = await resp.json();
    if ($("cfgRerankMode")) {
      await fetch("/api/rag-settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rerank_mode: $("cfgRerankMode").value }),
      });
    }
    updateProviderHeaderUI();
    closeModal("settingsModal");
    await refreshStats();
    showToast(`Paramètres enregistrés (${sel?.short_label || pid} · ${chosenModel}).`);
  } catch (err) {
    showToast("Erreur sauvegarde : " + err.message);
  }
}

// ---------------------------------------------------------------------------
// Slash Autocomplete & Quick Skills Bar
// ---------------------------------------------------------------------------

async function loadSkills() {
  try {
    const resp = await fetch("/api/skills");
    const data = await resp.json();
    state.skills = (data.skills || []).filter((s) => s.kind === "builtin");
    const bar = $("slashSkillsBar");
    if (bar) {
      bar.innerHTML = state.skills
        .slice(0, 6)
        .map(
          (s) =>
            `<button type="button" data-cmd="${escapeHtml(s.command)}" title="${escapeHtml(s.description)}" class="shrink-0 rounded-full border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 hover:border-emerald-500/50 hover:text-emerald-700 dark:hover:text-emerald-300 px-2 py-0.5 text-zinc-600 dark:text-zinc-300 transition cursor-pointer font-mono">${escapeHtml(s.command)}</button>`
        )
        .join("");
      bar.querySelectorAll("button").forEach((btn) => {
        btn.addEventListener("click", () => {
          const input = $("promptInput");
          const cmd = btn.dataset.cmd;
          input.value = cmd === "/brief" ? "/brief" : `${cmd} `;
          autoResize();
          input.focus();
        });
      });
    }
  } catch {}
}

function updateSlashMenu() {
  const input = $("promptInput");
  const menu = $("slashMenu");
  if (!input || !menu) return;
  const val = input.value;
  if (!val.startsWith("/") || val.includes(" ")) {
    hideSlashMenu();
    return;
  }
  const q = val.toLowerCase();
  const matches = state.skills.filter((s) => s.command.toLowerCase().startsWith(q));
  if (!matches.length) {
    hideSlashMenu();
    return;
  }
  state.slashMenuIndex = Math.min(state.slashMenuIndex, matches.length - 1);
  menu.innerHTML = matches
    .map(
      (s, i) => `
      <button type="button" data-slash-pick="${escapeHtml(s.command)}" class="w-full text-left flex items-center justify-between gap-3 px-3.5 py-2 text-xs cursor-pointer transition ${
        i === state.slashMenuIndex ? "bg-emerald-600/12 text-emerald-700 dark:text-emerald-300" : "hover:bg-zinc-100 dark:hover:bg-zinc-800 text-zinc-800 dark:text-zinc-200"
      }">
        <div class="min-w-0">
          <div class="font-mono font-semibold">${escapeHtml(s.command)} <span class="font-sans font-normal text-zinc-500">— ${escapeHtml(s.title)}</span></div>
          <div class="text-[11px] text-zinc-500 truncate">${escapeHtml(s.description)}</div>
        </div>
      </button>`
    )
    .join("");
  menu.classList.remove("hidden");
  menu.querySelectorAll("[data-slash-pick]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cmd = btn.dataset.slashPick;
      input.value = cmd === "/brief" ? "/brief" : `${cmd} `;
      hideSlashMenu();
      autoResize();
      input.focus();
    });
  });
}

function hideSlashMenu() {
  $("slashMenu")?.classList.add("hidden");
  state.slashMenuIndex = 0;
}

// ---------------------------------------------------------------------------
// Command Palette (Ctrl+K)
// ---------------------------------------------------------------------------

function openCommandPalette() {
  const modal = $("cmdPaletteModal");
  if (!modal) return;
  modal.classList.remove("hidden");
  modal.classList.add("flex");
  const inp = $("cmdPaletteInput");
  inp.value = "";
  renderCommandPalette("");
  inp.focus();
}

function renderCommandPalette(filter = "") {
  const list = $("cmdPaletteList");
  if (!list) return;
  const q = filter.trim().toLowerCase();
  const actions = [
    { label: "Nouvelle discussion", hint: "Ctrl+N", run: () => { state.currentChatId = null; switchView("chat"); renderHistory(); renderChat(); $("promptInput")?.focus(); } },
    { label: "Aller au Briefing & Agenda Outlook", hint: "Vue", run: () => switchView("briefing") },
    { label: "Ouvrir le Graphe de connaissances interactif", hint: "LightRAG", run: () => switchView("graph") },
    { label: "Gérer les Sources & Synchronisation", hint: "Vue", run: () => switchView("sources") },
    { label: "Rechercher dans Zotero", hint: "Vue", run: () => switchView("zotero") },
    { label: "Gérer la Mémoire persistante", hint: "Vue", run: () => switchView("memory") },
    { label: "Lancer une synchronisation complète silencieuse", hint: "0 popup", run: () => triggerBackgroundSync("full") },
    { label: "Synchroniser les mails Outlook en arrière-plan", hint: "0 popup", run: () => triggerBackgroundSync("outlook") },
    { label: "Ouvrir l'Audit qualité du corpus", hint: "Rapport", run: () => openAuditDrawer() },
    { label: "Paramètres IA, Automations & Santé système", hint: "Config", run: () => openSettingsModal("providers") },
  ];
  for (const p of state.providersData?.providers || []) {
    if (!p.available) continue;
    for (const m of p.models || []) {
      actions.push({
        label: `Modèle : ${p.short_label} · ${m.label}`,
        hint: "Switch IA",
        run: () => quickSwitchProviderModel(p.id, m.id),
      });
    }
  }
  const filtered = q ? actions.filter((a) => (a.label + " " + a.hint).toLowerCase().includes(q)) : actions.slice(0, 14);
  list.innerHTML = filtered
    .map(
      (a, idx) =>
        `<button type="button" data-cmd-idx="${idx}" class="w-full text-left flex items-center justify-between gap-2 rounded-xl px-3 py-2 text-xs text-zinc-800 dark:text-zinc-200 hover:bg-emerald-600/12 hover:text-emerald-700 dark:hover:text-emerald-300 transition cursor-pointer">
          <span class="truncate font-medium">${escapeHtml(a.label)}</span>
          <span class="text-[10.5px] font-mono text-zinc-400 shrink-0">${escapeHtml(a.hint)}</span>
        </button>`
    )
    .join("") || `<div class="p-4 text-center text-xs text-zinc-400">Aucune commande trouvée.</div>`;
  list.querySelectorAll("[data-cmd-idx]").forEach((btn) => {
    btn.addEventListener("click", () => {
      closeModal("cmdPaletteModal");
      filtered[Number(btn.dataset.cmdIdx)]?.run();
    });
  });
}

// ---------------------------------------------------------------------------
// Right Split-Screen Panel (Canvas Visuals + Document Outline / Audit)
// ---------------------------------------------------------------------------

function showRightPanel(kicker, title, { showOpen = false, showExport = false } = {}) {
  if ($("rightPanelKicker")) $("rightPanelKicker").textContent = kicker;
  if ($("drawerTitle")) $("drawerTitle").textContent = title;
  $("drawerOpenBtn")?.classList.toggle("hidden", !showOpen);
  $("drawerExportBtn")?.classList.toggle("hidden", !showExport);
  const rp = $("rightPanel");
  rp?.classList.remove("hidden");
  rp?.classList.add("flex");
}

function closeRightPanel() {
  const rp = $("rightPanel");
  rp?.classList.add("hidden");
  rp?.classList.remove("flex");
  state.drawerCanvasMeta = null;
}

async function openLocalFile(filePath, reveal = false) {
  try {
    const resp = await fetch("/api/open-file", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file_path: filePath, reveal }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "Erreur ouverture");
    showToast(reveal ? "Dossier ouvert dans l'Explorateur." : "Ouverture du fichier…");
  } catch (err) {
    showToast("Impossible d'ouvrir : " + err.message);
  }
}

async function openOutlineDrawer(filePath, fileName) {
  state.drawerFilePath = filePath;
  state.drawerRawText = "";
  state.drawerCanvasMeta = null;
  showRightPanel("Aperçu structuré", fileName || "Document", { showOpen: true, showExport: false });
  $("drawerBody").innerHTML = `<p class="text-xs text-zinc-500">Extraction du texte structuré…</p>`;
  try {
    const resp = await fetch("/api/outline", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ file_path: filePath }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "Erreur extraction");
    const text = data.markdown || data.outline_markdown || data.text || JSON.stringify(data, null, 2);
    state.drawerRawText = text;
    $("drawerBody").innerHTML = renderMarkdown(text, null);
  } catch (err) {
    $("drawerBody").innerHTML = `<div class="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-500">${escapeHtml(err.message)}</div>`;
  }
}

async function openAuditDrawer() {
  state.drawerFilePath = null;
  state.drawerRawText = "";
  state.drawerCanvasMeta = null;
  showRightPanel("Qualité du corpus", "Audit de la base RAG", { showOpen: false, showExport: false });
  $("drawerBody").innerHTML = `<p class="text-xs text-zinc-500">Analyse du corpus…</p>`;
  try {
    const resp = await fetch("/api/audit");
    const a = await resp.json();
    const ds = a.date_sources || {};
    const projRows = (a.projects || []).map((p) => `| ${p.name} | ${p.count} |`).join("\n");
    const dupList = (a.duplicate_sample || []).slice(0, 10).map((g) => `- ${g.map((x) => x.file_name).join(" ↔ ")}`).join("\n");
    const md = [
      `## Synthèse qualité`,
      `- **Fichiers exploitables indexés** : ${a.total_files} (${a.total_units} unités)`,
      `- **PDF scannés masqués** : **${a.hidden_scanned_pdfs_count || 0}**`,
      `- **Groupes de versions / doublons** : **${a.duplicate_groups_count}** (${a.extra_duplicate_files} copies dédoublonnées)`,
      `- **Mails avec pièces jointes** : **${a.mails_with_attachments}**`,
      `- **Origine des dates** : Mail=${ds.mail || 0}, Propriétés=${ds.doc_prop || 0}, Nom=${ds.filename || 0}, Disque=${ds.mtime || 0}`,
      ``,
      `## Répartition par projet`,
      `| Projet | Fichiers |\n|---|---|\n${projRows || "| (Aucun) | 0 |"}`,
      ``,
      `## Doublons détectés`,
      dupList || "_Aucun doublon détecté._",
    ].join("\n");
    state.drawerRawText = md;
    $("drawerBody").innerHTML = renderMarkdown(md, null);
  } catch (err) {
    $("drawerBody").innerHTML = `<div class="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-500">${escapeHtml(err.message)}</div>`;
  }
}

function openVisualInCanvas(widget) {
  showRightPanel("Canvas interactif", "Visuel", { showOpen: false, showExport: true });
  const meta = renderCanvasPanel(widget, $("drawerTitle"), $("drawerBody"));
  state.drawerCanvasMeta = meta;
  state.drawerRawText = meta?.raw || "";
}

// ---------------------------------------------------------------------------
// Modals, Sidebar, Theme, Filters
// ---------------------------------------------------------------------------

function closeModal(id) {
  const m = $(id);
  m?.classList.add("hidden");
  m?.classList.remove("flex");
}

function toggleSidebar() {
  const sb = $("sidebar");
  const bd = $("sidebarBackdrop");
  if (window.innerWidth < 1024) {
    const isOpen = !sb.classList.contains("-translate-x-full");
    sb.classList.toggle("-translate-x-full", isOpen);
    bd.classList.toggle("hidden", isOpen);
  } else {
    sb.classList.toggle("lg:hidden");
  }
}

function closeMobileSidebar() {
  if (window.innerWidth < 1024) {
    $("sidebar")?.classList.add("-translate-x-full");
    $("sidebarBackdrop")?.classList.add("hidden");
  }
}

function syncFilterChipStyles() {
  document.querySelectorAll("#typeFilters .type-chip").forEach((c) => {
    const t = c.dataset.type;
    const active = t === "all" ? state.selectedTypes.size === 0 : state.selectedTypes.has(t);
    c.className = `type-chip px-2.5 py-0.5 rounded-full text-[11.5px] font-medium border transition cursor-pointer ${
      active
        ? "bg-[#628d17]/16 border-[#628d17]/45 text-[#4b6e10] dark:text-[#eaf066]"
        : "bg-white dark:bg-obsidian-900 border-zinc-200 dark:border-obsidian-800 text-zinc-600 dark:text-zinc-400 hover:text-[#2a2a2a] dark:hover:text-zinc-100"
    }`;
  });
}

function syncModeButtonStyles() {
  document.querySelectorAll(".mode-btn").forEach((b) => {
    const active = b.dataset.mode === state.mode;
    b.className = `mode-btn px-2.5 py-0.5 rounded-full text-[11px] font-medium transition cursor-pointer ${
      active
        ? "bg-[#628d17]/20 text-[#4b6e10] dark:text-[#eaf066]"
        : "text-zinc-500 dark:text-zinc-400 hover:text-[#2a2a2a] dark:hover:text-zinc-100"
    }`;
  });
  const isDirect = state.mode === "direct";
  $("typeFilters")?.classList.toggle("opacity-40", isDirect);
  $("typeFilters")?.classList.toggle("pointer-events-none", isDirect);
  const input = $("promptInput");
  if (input) {
    input.placeholder = isDirect
      ? "Discutez directement avec le modèle sélectionné (sans recherche RAG)…"
      : state.mode === "search"
        ? "Rechercher des extraits dans la base documentaire…"
        : "Posez une question ou tapez / (/visuel, /slides, /docx, /brief, /brouillon)…";
  }
}

function syncVisualToggleStyle() {
  const btn = $("btnToggleVisuals");
  if (!btn) return;
  btn.className = state.enableVisuals
    ? "inline-flex h-7 items-center gap-1.5 rounded-full border border-[#628d17]/40 bg-[#628d17]/15 px-2.5 text-[11px] font-medium text-[#4b6e10] dark:text-[#eaf066] transition cursor-pointer"
    : "inline-flex h-7 items-center gap-1.5 rounded-full border border-zinc-200 dark:border-obsidian-800 bg-transparent px-2.5 text-[11px] font-medium text-zinc-500 dark:text-zinc-400 transition cursor-pointer";
}

function applyTheme(theme) {
  document.documentElement.classList.toggle("dark", theme === "dark");
  localStorage.setItem(THEME_KEY, theme);
  const btn = $("btnTheme");
  if (btn) btn.innerHTML = icon(theme === "dark" ? "sun" : "moon", "w-4 h-4");
  rehydrateAllVisualsOnThemeChange();
}

// ---------------------------------------------------------------------------
// Event Wiring
// ---------------------------------------------------------------------------

function bindEvents() {
  // Navigation views
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });
  $("btnPulseOpenBrief")?.addEventListener("click", () => switchView("briefing"));

  // Messages delegation (citations, visuals, copy, regenerate, edit, draft, slides)
  $("messagesList")?.addEventListener("click", async (e) => {
    // Visual widget actions (PNG, CSV, SVG, Code toggle, Canvas, Build PPTX)
    const vBtn = e.target.closest("[data-vaction]");
    if (vBtn) {
      const action = vBtn.dataset.vaction;
      const widget = vBtn.closest(".visual-widget");
      if (!widget) return;
      const vid = widget.dataset.visualId;
      const raw = decodeURIComponent(widget.dataset.visualRaw || "");

      if (action === "toggle-code") {
        widget.querySelector(".visual-code")?.classList.toggle("hidden");
        return;
      }
      if (action === "png") {
        if (exportChartPng(vid)) showToast("Graphique PNG téléchargé.");
        return;
      }
      if (action === "csv") {
        const csv = chartToCsv(vid);
        if (csv) {
          await navigator.clipboard.writeText(csv);
          showToast("Données CSV copiées (prêtes à coller dans Excel).");
        }
        return;
      }
      if (action === "svg") {
        const svg = widget.querySelector(".mermaid-svg-wrap svg")?.outerHTML;
        if (svg) {
          const blob = new Blob([svg], { type: "image/svg+xml;charset=utf-8" });
          const u = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = u;
          a.download = `diagramme_${new Date().toISOString().slice(0, 10)}.svg`;
          a.click();
          URL.revokeObjectURL(u);
          showToast("Diagramme SVG téléchargé.");
        }
        return;
      }
      if (action === "download-html") {
        const isSvg = widget.dataset.visualKind === "svg";
        const blob = new Blob([raw], { type: isSvg ? "image/svg+xml" : "text/html;charset=utf-8" });
        const u = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = u;
        a.download = `visuel_${new Date().toISOString().slice(0, 10)}.${isSvg ? "svg" : "html"}`;
        a.click();
        URL.revokeObjectURL(u);
        showToast("Visuel exporté.");
        return;
      }
      if (action === "canvas") {
        openVisualInCanvas(widget);
        return;
      }
      if (action === "build-pptx") {
        vBtn.disabled = true;
        const prevHtml = vBtn.innerHTML;
        vBtn.textContent = "Génération…";
        try {
          const parsed = JSON.parse(raw.replace(/,\s*([}\]])/g, "$1"));
          const slides = Array.isArray(parsed) ? parsed : (parsed.slides || []);
          const filename = parsed.filename || `Presentation_RAG_${new Date().toISOString().slice(0, 10)}.pptx`;
          const resp = await fetch("/api/slides/build", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ slides, filename }),
          });
          const data = await resp.json();
          if (!resp.ok) throw new Error(data.error || "Échec génération PPTX");
          showToast(`PowerPoint généré (${data.slide_count} slides, ${data.validation?.warning_count || 0} alerte).`);
          const stage = widget.querySelector(".visual-stage");
          if (stage) {
            const box = document.createElement("div");
            box.className = "mt-2 rounded-xl border border-[#ee8c00]/45 bg-[#ee8c00]/12 px-3 py-2 flex items-center justify-between gap-2 text-xs";
            box.innerHTML = `<span class="truncate font-medium text-[#b46800] dark:text-[#eaf066]">${escapeHtml(data.output_path)}</span>
              <button type="button" data-action="open" data-path="${escapeHtml(data.output_path)}" class="shrink-0 rounded-lg bg-[#ee8c00] hover:bg-[#d87e00] text-white px-2.5 py-1 text-[11px] font-semibold cursor-pointer">Ouvrir PowerPoint</button>`;
            stage.appendChild(box);
          }
        } catch (err) {
          showToast("Erreur PPTX : " + err.message, 4500);
        } finally {
          vBtn.disabled = false;
          vBtn.innerHTML = prevHtml;
        }
        return;
      }
      if (action === "build-docx") {
        vBtn.disabled = true;
        const prevHtml = vBtn.innerHTML;
        vBtn.textContent = "Génération…";
        try {
          const parsed = JSON.parse(raw.replace(/,\s*([}\]])/g, "$1"));
          const resp = await fetch("/api/docs/build", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(parsed),
          });
          const data = await resp.json();
          if (!resp.ok) throw new Error(data.error || "Échec génération Word");
          showToast(`Document Word généré (${data.file_name}).`);
          const stage = widget.querySelector(".visual-stage");
          if (stage) {
            const box = document.createElement("div");
            box.className = "mt-2 rounded-xl border border-[#628d17]/45 bg-[#628d17]/12 px-3 py-2 flex items-center justify-between gap-2 text-xs";
            box.innerHTML = `<span class="truncate font-medium text-[#4b6e10] dark:text-[#eaf066]">${escapeHtml(data.output_path)}</span>
              <button type="button" data-action="open" data-path="${escapeHtml(data.output_path)}" class="shrink-0 rounded-lg bg-[#628d17] hover:bg-[#537813] text-white px-2.5 py-1 text-[11px] font-semibold cursor-pointer">Ouvrir dans Word</button>`;
            stage.appendChild(box);
          }
        } catch (err) {
          showToast("Erreur Word : " + err.message, 4500);
        } finally {
          vBtn.disabled = false;
          vBtn.innerHTML = prevHtml;
        }
        return;
      }
    }

    // Copy code block
    const copyCodeBtn = e.target.closest("[data-copy-code]");
    if (copyCodeBtn) {
      await navigator.clipboard.writeText(decodeURIComponent(copyCodeBtn.dataset.copyCode || ""));
      showToast("Code copié.");
      return;
    }

    // Table CSV export
    const csvBtn = e.target.closest("[data-table-csv]");
    if (csvBtn) {
      const csv = "\uFEFF" + decodeURIComponent(csvBtn.dataset.tableCsv || "");
      const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
      const u = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = u;
      a.download = `tableau_rag_${new Date().toISOString().slice(0, 10)}.csv`;
      a.click();
      URL.revokeObjectURL(u);
      showToast("Tableau CSV téléchargé.");
      return;
    }

    // Citations
    const citeBtn = e.target.closest(".cite-chip");
    if (citeBtn) {
      const { msg: msgUid, src: srcNum } = citeBtn.dataset;
      $("grid_" + msgUid)?.classList.remove("hidden");
      const card = $(`src_${msgUid}_${srcNum}`);
      if (card) {
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
        card.classList.add("ring-2", "ring-emerald-500");
        setTimeout(() => card.classList.remove("ring-2", "ring-emerald-500"), 2200);
      }
      return;
    }

    // Toggle sources grid
    const toggleBtn = e.target.closest("[data-toggle-sources]");
    if (toggleBtn) {
      const grid = $("grid_" + toggleBtn.dataset.toggleSources);
      if (grid) {
        const isHidden = grid.classList.toggle("hidden");
        toggleBtn.querySelector(".toggle-arrow").textContent = isHidden ? "▸" : "▾";
      }
      return;
    }

    // 1-click Outlook draft from /brouillon
    const draftBtn = e.target.closest("[data-create-draft]");
    if (draftBtn) {
      const msg = getCurrentChat()?.messages.find((m) => m.uid === draftBtn.dataset.createDraft);
      if (msg?.content) openDraftEditorWithText(msg.content);
      return;
    }

    // Copy Markdown
    const copyBtn = e.target.closest("[data-copy-msg]");
    if (copyBtn) {
      const msg = getCurrentChat()?.messages.find((m) => m.uid === copyBtn.dataset.copyMsg);
      if (msg?.content) {
        await navigator.clipboard.writeText(msg.content);
        showToast("Réponse Markdown copiée.");
      }
      return;
    }

    // Copy Rich HTML (for Outlook/Word)
    const copyRichBtn = e.target.closest("[data-copy-rich]");
    if (copyRichBtn) {
      const ansEl = $("answer_" + copyRichBtn.dataset.copyRich);
      if (ansEl) {
        try {
          const htmlBlob = new Blob([ansEl.innerHTML], { type: "text/html" });
          const txtBlob = new Blob([ansEl.innerText], { type: "text/plain" });
          await navigator.clipboard.write([new ClipboardItem({ "text/html": htmlBlob, "text/plain": txtBlob })]);
          showToast("Mise en forme copiée (prête à coller dans Word / Outlook).");
        } catch {
          await navigator.clipboard.writeText(ansEl.innerText);
          showToast("Texte copié.");
        }
      }
      return;
    }

    // Export .md
    const exportBtn = e.target.closest("[data-export-md]");
    if (exportBtn) {
      const msg = getCurrentChat()?.messages.find((m) => m.uid === exportBtn.dataset.exportMd);
      if (msg?.content) {
        const blob = new Blob([msg.content], { type: "text/markdown;charset=utf-8" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `synthese_rag_${new Date().toISOString().slice(0, 10)}.md`;
        a.click();
        URL.revokeObjectURL(url);
        showToast("Export Markdown téléchargé.");
      }
      return;
    }

    // Regenerate answer with currently active model
    const regenBtn = e.target.closest("[data-regen-msg]");
    if (regenBtn && !state.streaming) {
      const chat = getCurrentChat();
      const idx = chat?.messages.findIndex((m) => m.uid === regenBtn.dataset.regenMsg) ?? -1;
      if (idx > 0 && chat.messages[idx - 1]?.role === "user") {
        const prevPrompt = chat.messages[idx - 1].content;
        chat.messages.splice(idx - 1, 2);
        renderChat();
        sendQuery(prevPrompt);
      }
      return;
    }

    // Edit user message
    const editUserBtn = e.target.closest("[data-edit-user-idx]");
    if (editUserBtn && !state.streaming) {
      const chat = getCurrentChat();
      const idx = Number(editUserBtn.dataset.editUserIdx);
      const uMsg = chat?.messages[idx];
      if (uMsg) {
        chat.messages = chat.messages.slice(0, idx);
        renderChat();
        $("promptInput").value = uMsg.content;
        autoResize();
        $("promptInput").focus();
      }
      return;
    }

    // Copy RAG context
    const copyCtxBtn = e.target.closest("[data-copy-ctx]");
    if (copyCtxBtn) {
      const chat = getCurrentChat();
      const idx = chat?.messages.findIndex((m) => m.uid === copyCtxBtn.dataset.copyCtx) ?? -1;
      const msg = idx >= 0 ? chat.messages[idx] : null;
      const prevUser = idx > 0 ? chat.messages[idx - 1] : null;
      if (msg?.sources?.length) {
        const blocks = msg.sources
          .map((s, i) => `[${i + 1}] ${s.file_name} (${String(s.doc_type || "").toUpperCase()} — ${s.unit_label || ""})\n${s.excerpt || ""}`)
          .join("\n\n---\n\n");
        const promptText = `Réponds en français uniquement à partir des extraits ci-dessous et cite [1], [2], etc.\n\nQuestion : ${prevUser?.content || ""}\n\nExtraits :\n${blocks}`;
        await navigator.clipboard.writeText(promptText);
        showToast("Contexte RAG copié.");
      }
      return;
    }

    // Open / Outline / Reveal local file
    const srcBtn = e.target.closest("[data-action]");
    if (srcBtn) {
      const { action, path, name } = srcBtn.dataset;
      if (action === "open" || action === "reveal") await openLocalFile(path, action === "reveal");
      else if (action === "outline") await openOutlineDrawer(path, name);
    }
  });

  // Composer input + Slash Autocomplete keyboard navigation
  const input = $("promptInput");
  input?.addEventListener("input", () => {
    autoResize();
    updateSlashMenu();
  });
  input?.addEventListener("keydown", (e) => {
    const menuOpen = !$("slashMenu")?.classList.contains("hidden");
    if (menuOpen) {
      const items = $("slashMenu").querySelectorAll("[data-slash-pick]");
      if (e.key === "ArrowDown") {
        e.preventDefault();
        state.slashMenuIndex = (state.slashMenuIndex + 1) % items.length;
        updateSlashMenu();
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        state.slashMenuIndex = (state.slashMenuIndex - 1 + items.length) % items.length;
        updateSlashMenu();
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        items[state.slashMenuIndex]?.click();
        return;
      }
      if (e.key === "Escape") {
        hideSlashMenu();
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendQuery();
    }
  });

  $("btnSend")?.addEventListener("click", () => {
    if (state.streaming && state.abortController) state.abortController.abort();
    else sendQuery();
  });

  // Chat attachment paperclip
  $("btnChatAttach")?.addEventListener("click", () => $("chatAttachInput")?.click());
  $("chatAttachInput")?.addEventListener("change", () => {
    const files = $("chatAttachInput").files;
    if (files?.length) {
      handleChatAttachFiles(files, false);
      $("chatAttachInput").value = "";
    }
  });

  // Global drag & drop onto the chat window
  let dragDepth = 0;
  window.addEventListener("dragenter", (e) => {
    if (state.activeView !== "chat") return;
    if (!e.dataTransfer?.types?.includes("Files")) return;
    e.preventDefault();
    dragDepth++;
    $("globalDropOverlay")?.classList.remove("hidden");
    $("globalDropOverlay")?.classList.add("flex");
  });
  window.addEventListener("dragover", (e) => {
    if (state.activeView === "chat" && e.dataTransfer?.types?.includes("Files")) e.preventDefault();
  });
  window.addEventListener("dragleave", () => {
    if (dragDepth > 0) dragDepth--;
    if (dragDepth === 0) {
      $("globalDropOverlay")?.classList.add("hidden");
      $("globalDropOverlay")?.classList.remove("flex");
    }
  });
  window.addEventListener("drop", (e) => {
    dragDepth = 0;
    $("globalDropOverlay")?.classList.add("hidden");
    $("globalDropOverlay")?.classList.remove("flex");
    if (state.activeView === "chat" && e.dataTransfer?.files?.length) {
      e.preventDefault();
      handleChatAttachFiles(e.dataTransfer.files, false);
    }
  });

  // 1-Click Model Picker triggers (composer + topbar)
  $("btnComposerModel")?.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleModelPopover("composerModelPopover");
  });
  $("btnProviderPill")?.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleModelPopover("topModelPopover");
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#composerModelPopover") && !e.target.closest("#topModelPopover") && !e.target.closest("#btnComposerModel") && !e.target.closest("#btnProviderPill")) {
      closeAllModelPopovers();
    }
  });

  // Visual toggle
  $("btnToggleVisuals")?.addEventListener("click", () => {
    state.enableVisuals = !state.enableVisuals;
    syncVisualToggleStyle();
    showToast(state.enableVisuals ? "Sorties graphiques (Chart.js, Mermaid, Canvas) activées." : "Mode texte uniquement.");
  });

  // Sidebar & Quick Silent Background Sync buttons (0 popup)
  $("btnNewChat")?.addEventListener("click", () => {
    state.currentChatId = null;
    switchView("chat");
    renderHistory();
    renderChat();
    $("promptInput")?.focus();
  });
  $("historySearch")?.addEventListener("input", (e) => {
    state.historyFilter = e.target.value;
    renderHistory();
  });
  $("btnToggleSidebar")?.addEventListener("click", toggleSidebar);
  $("btnCloseSidebarMobile")?.addEventListener("click", closeMobileSidebar);
  $("sidebarBackdrop")?.addEventListener("click", closeMobileSidebar);

  $("btnBgQuickSync")?.addEventListener("click", () => triggerBackgroundSync("quick"));
  $("btnBgOutlookSync")?.addEventListener("click", () => triggerBackgroundSync("outlook"));
  $("btnBgFullSync")?.addEventListener("click", () => triggerBackgroundSync("full"));
  $("bgSyncBanner")?.addEventListener("click", () => {
    switchView("sources");
    switchSourcesTab("index");
  });
  $("btnAudit")?.addEventListener("click", openAuditDrawer);

  // Starters
  document.querySelectorAll(".starter-card").forEach((card) => {
    card.addEventListener("click", () => sendQuery(card.dataset.prompt));
  });

  // Filters & Mode switch
  $("typeFilters")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".type-chip");
    if (!btn) return;
    const t = btn.dataset.type;
    if (t === "all") state.selectedTypes.clear();
    else if (state.selectedTypes.has(t)) state.selectedTypes.delete(t);
    else state.selectedTypes.add(t);
    syncFilterChipStyles();
  });
  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.mode = btn.dataset.mode;
      syncModeButtonStyles();
    });
  });

  // Right Split-Screen Drawer / Canvas
  $("drawerCloseBtn")?.addEventListener("click", closeRightPanel);
  $("drawerOpenBtn")?.addEventListener("click", () => {
    if (state.drawerFilePath) openLocalFile(state.drawerFilePath, false);
  });
  $("drawerCopyBtn")?.addEventListener("click", async () => {
    if (state.drawerRawText) {
      await navigator.clipboard.writeText(state.drawerRawText);
      showToast("Contenu copié.");
    }
  });
  $("drawerExportBtn")?.addEventListener("click", () => {
    const meta = state.drawerCanvasMeta;
    if (!meta) return;
    if (meta.kind === "chart") {
      exportChartPng("__canvas__");
      showToast("Graphique PNG téléchargé.");
    } else {
      const ext = meta.kind === "svg" ? "svg" : meta.kind === "mermaid" ? "mmd" : "html";
      const blob = new Blob([meta.raw], { type: "text/plain;charset=utf-8" });
      const u = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = u;
      a.download = `canvas_${new Date().toISOString().slice(0, 10)}.${ext}`;
      a.click();
      URL.revokeObjectURL(u);
      showToast("Export Canvas téléchargé.");
    }
  });

  // Settings modal & tabs
  $("btnOpenSettings")?.addEventListener("click", () => openSettingsModal("providers"));
  $("btnSaveProvider")?.addEventListener("click", saveProviderSettings);
  $("btnTestProvider")?.addEventListener("click", async () => {
    const btn = $("btnTestProvider");
    btn.disabled = true;
    btn.textContent = "Test…";
    try {
      const r = await fetch("/api/providers/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: state.selectedProviderInModal }),
      });
      const d = await r.json();
      showToast(`${d.ok ? "✓" : "✕"} ${d.detail} (${d.ms} ms)`);
    } catch (err) {
      showToast("Erreur test : " + err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Tester";
    }
  });
  $("btnClearApiKey")?.addEventListener("click", () => {
    $("cfgApiKey").value = "";
    $("cfgApiKey").dataset.clearFlag = "1";
    $("cfgApiKeyStatus").textContent = "Sera effacée à l'enregistrement";
  });
  document.querySelectorAll(".cfg-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchSettingsTab(btn.dataset.cfgTab));
  });

  // Command palette
  $("btnCmdPalette")?.addEventListener("click", openCommandPalette);
  $("cmdPaletteInput")?.addEventListener("input", (e) => renderCommandPalette(e.target.value));
  $("cmdPaletteInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      $("cmdPaletteList")?.querySelector("[data-cmd-idx]")?.click();
    }
  });

  // Close modals
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });
  ["settingsModal", "cmdPaletteModal"].forEach((id) => {
    $(id)?.addEventListener("click", (e) => {
      if (e.target.id === id) closeModal(id);
    });
  });

  // Global keyboard shortcuts (Ctrl+K, Ctrl+N, Escape)
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openCommandPalette();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "n") {
      e.preventDefault();
      state.currentChatId = null;
      switchView("chat");
      renderHistory();
      renderChat();
      $("promptInput")?.focus();
      return;
    }
    if (e.key === "Escape") {
      closeAllModelPopovers();
      hideSlashMenu();
      closeModal("settingsModal");
      closeModal("cmdPaletteModal");
      closeRightPanel();
    }
  });

  // Theme toggle
  $("btnTheme")?.addEventListener("click", () => {
    const next = document.documentElement.classList.contains("dark") ? "light" : "dark";
    applyTheme(next);
  });
}

// ---------------------------------------------------------------------------
// Bootstrap
// ---------------------------------------------------------------------------

async function init() {
  applyTheme(localStorage.getItem(THEME_KEY) || "dark");

  initViews({
    showToast,
    switchView,
    sendQuery,
    openLocalFile,
    refreshStats,
    triggerBackgroundSync,
  });

  bindEvents();
  await Promise.all([loadChats(), refreshProviders(), refreshStats(), loadSkills()]);
  renderChat();
  pollSyncStatus();
  loadWelcomePulse();
  $("promptInput")?.focus();
}

init();
