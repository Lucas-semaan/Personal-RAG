const LEGACY_STORAGE_KEY = "local_doc_rag_chats_v1";
const THEME_KEY = "local_doc_rag_theme_v2";

const URL_PRESETS = [
  { label: "OpenAI", url: "https://api.openai.com/v1", model: "gpt-4.1-mini" },
  { label: "Mistral", url: "https://api.mistral.ai/v1", model: "mistral-large-latest" },
  { label: "OpenRouter", url: "https://openrouter.ai/api/v1", model: "anthropic/claude-sonnet-4" },
  { label: "Groq", url: "https://api.groq.com/openai/v1", model: "llama-3.3-70b-versatile" },
  { label: "LM Studio", url: "http://127.0.0.1:1234/v1", model: "local-model" },
];

const state = {
  chats: [],
  currentChatId: null,
  historyFilter: "",
  selectedTypes: new Set(), // empty = all
  mode: "llm", // "llm" | "direct" | "search"
  streaming: false,
  abortController: null,
  drawerFilePath: null,
  drawerRawText: "",
  providersData: null,
  selectedProviderInModal: "agy",
  sourcesData: null,
  indexing: false,
  stats: null,
};

const $ = (id) => document.getElementById(id);

function showToast(msg, duration = 3400) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.remove("opacity-0", "translate-y-2", "pointer-events-none");
  t.classList.add("opacity-100", "translate-y-0");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    t.classList.add("opacity-0", "translate-y-2", "pointer-events-none");
    t.classList.remove("opacity-100", "translate-y-0");
  }, duration);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// ---------------------------------------------------------------------------
// Offline-safe Markdown renderer with responsive table wrapper & [N] citations
// ---------------------------------------------------------------------------

function inlineFormat(raw, msgUid) {
  let s = escapeHtml(raw);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/\*([^*]+)\*/g, "<em>$1</em>");
  if (msgUid) {
    s = s.replace(/\[(\d{1,2})\]/g, (_, num) =>
      `<button type="button" class="cite-chip inline-flex items-center justify-center px-1.5 mx-0.5 rounded bg-emerald-600/15 dark:bg-emerald-500/20 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-600 hover:text-white text-[11.5px] font-semibold transition cursor-pointer" data-msg="${msgUid}" data-src="${num}" title="Voir la source [${num}]">[${num}]</button>`
    );
  }
  return s;
}

function renderMarkdown(md, msgUid) {
  if (!md) return "";
  const codeBlocks = [];
  const text = md.replace(/```(\w*)\n([\s\S]*?)```/g, (_, _lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push(`<pre><code>${escapeHtml(code.replace(/\n$/, ""))}</code></pre>`);
    return `@@CODEBLOCK_${idx}@@`;
  });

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
    let html = `<div class="md-table-wrap"><table>`;
    tableRows.forEach((row, i) => {
      const cells = row.replace(/^\||\|$/g, "").split("|").map((c) => inlineFormat(c.trim(), msgUid));
      if (i === 1 && cells.every((c) => /^:?-{2,}:?$/.test(c.replace(/<[^>]+>/g, "").trim()))) return;
      const tag = i === 0 ? "th" : "td";
      html += "<tr>" + cells.map((c) => `<${tag}>${c}</${tag}>`).join("") + "</tr>";
    });
    html += "</table></div>";
    out.push(html);
    inTable = false;
    tableRows = [];
  };

  for (let i = 0; i < lines.length; i++) {
    const trimmed = lines[i].trim();

    if (/^@@CODEBLOCK_\d+@@$/.test(trimmed)) {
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

    const hMatch = trimmed.match(/^(#{1,3})\s+(.*)$/);
    if (hMatch) {
      closeLists();
      const lvl = hMatch[1].length;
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
  codeBlocks.forEach((block, idx) => {
    html = html.replace(`@@CODEBLOCK_${idx}@@`, block);
  });
  return html;
}

// ---------------------------------------------------------------------------
// Chat Persistence (Server-side data/chats.json + automatic localStorage migration)
// ---------------------------------------------------------------------------

async function loadChats() {
  try {
    const resp = await fetch("/api/chats");
    const data = await resp.json();
    let serverChats = Array.isArray(data.chats) ? data.chats : [];

    // Migrate legacy browser localStorage chats once if server is empty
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

function renderHistory() {
  const list = $("historyList");
  const filter = state.historyFilter.trim().toLowerCase();
  const visible = filter
    ? state.chats.filter((c) => (c.title || "").toLowerCase().includes(filter))
    : state.chats;

  if (!visible.length) {
    list.innerHTML = `<div class="px-3 py-2 text-xs text-zinc-400 dark:text-zinc-500">${filter ? "Aucun résultat" : "Aucune discussion enregistrée"}</div>`;
    return;
  }

  list.innerHTML = "";
  visible.forEach((chat) => {
    const isActive = chat.id === state.currentChatId;
    const item = document.createElement("div");
    item.className = `group flex items-center justify-between gap-1.5 rounded-xl px-3 py-2 text-xs cursor-pointer transition ${
      isActive
        ? "bg-emerald-600/12 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-medium"
        : "text-zinc-600 dark:text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800/70 hover:text-zinc-900 dark:hover:text-zinc-100"
    }`;
    item.innerHTML = `
      <span class="truncate flex-1">${escapeHtml(chat.title)}</span>
      <button type="button" class="history-del opacity-0 group-hover:opacity-100 px-1 rounded text-zinc-400 hover:text-rose-500 transition cursor-pointer" title="Supprimer">×</button>
    `;
    item.addEventListener("click", async (e) => {
      if (e.target.classList.contains("history-del")) {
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
      renderHistory();
      renderChat();
      closeMobileSidebar();
    });
    list.appendChild(item);
  });
}

// ---------------------------------------------------------------------------
// Chat Rendering & Smooth Streaming Updates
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
    if (s.has_attachments) tags.push(`<span class="px-1.5 py-0.5 rounded-md bg-zinc-100 dark:bg-zinc-800 text-[10px] font-medium text-zinc-600 dark:text-zinc-300">📎 ${(s.attachments || []).length || 1} PJ</span>`);
    const tagsHtml = tags.length ? `<div class="flex flex-wrap gap-1">${tags.join("")}</div>` : "";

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
        <p class="text-[11.5px] text-zinc-500 dark:text-zinc-400 line-clamp-3 leading-relaxed">${escapeHtml((s.excerpt || "").slice(0, 260))}</p>
        <div class="mt-auto pt-1.5 flex items-center gap-1.5">
          <button type="button" class="flex-1 rounded-lg border border-emerald-600/30 bg-emerald-600/10 hover:bg-emerald-600/20 text-emerald-700 dark:text-emerald-300 py-1 text-[11px] font-medium transition cursor-pointer" data-action="open" data-path="${escapeHtml(s.file_path)}">Ouvrir</button>
          <button type="button" class="flex-1 rounded-lg border border-zinc-200 dark:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-800 text-zinc-700 dark:text-zinc-300 py-1 text-[11px] font-medium transition cursor-pointer" data-action="outline" data-path="${escapeHtml(s.file_path)}" data-name="${escapeHtml(s.file_name)}">Aperçu</button>
          <button type="button" class="rounded-lg border border-zinc-200 dark:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-800 px-2 py-1 text-[11px] transition cursor-pointer" data-action="reveal" data-path="${escapeHtml(s.file_path)}" title="Afficher dans l'Explorateur">📁</button>
        </div>
      </div>`;
  }).join("");

  return `
    <div class="flex flex-col gap-2">
      <button type="button" class="self-start inline-flex items-center gap-1.5 rounded-full border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 hover:bg-zinc-100 dark:hover:bg-zinc-800 px-3 py-1 text-xs font-medium text-zinc-600 dark:text-zinc-300 transition cursor-pointer" data-toggle-sources="${msgUid}">
        <span>📚 ${sources.length} source${sources.length > 1 ? "s" : ""} trouvée${sources.length > 1 ? "s" : ""}</span>
        <span class="toggle-arrow">${collapsed ? "▸" : "▾"}</span>
      </button>
      <div id="grid_${msgUid}" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5 ${collapsed ? "hidden" : ""}">
        ${cards}
      </div>
    </div>`;
}

function buildStatusPillsHtml(msg) {
  const parts = [];
  if (msg.statusText) parts.push(`<span class="text-xs text-zinc-500 dark:text-zinc-400">${escapeHtml(msg.statusText)}</span>`);
  if (msg.filterLabel) {
    const icon = msg.mode === "direct" ? "💬" : "📅";
    parts.push(`<span class="px-2 py-0.5 rounded-full bg-emerald-500/12 border border-emerald-500/30 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">${icon} ${escapeHtml(msg.filterLabel)}</span>`);
  }
  if (msg.providerLabel || msg.model) {
    const label = [msg.providerLabel, msg.model].filter(Boolean).join(" · ");
    parts.push(`<span class="px-2 py-0.5 rounded-full bg-zinc-100 dark:bg-zinc-800 border border-zinc-200 dark:border-zinc-700 text-[11px] text-zinc-600 dark:text-zinc-300">${escapeHtml(label)}</span>`);
  }
  if (msg.mode !== "direct" && msg.searchMs != null) parts.push(`<span class="px-2 py-0.5 rounded-full bg-zinc-100 dark:bg-zinc-800 text-[11px] text-zinc-500 dark:text-zinc-400">RAG ${msg.searchMs} ms</span>`);
  if (msg.llmMs != null) parts.push(`<span class="px-2 py-0.5 rounded-full bg-zinc-100 dark:bg-zinc-800 text-[11px] text-zinc-500 dark:text-zinc-400">IA ${(msg.llmMs / 1000).toFixed(1)} s</span>`);
  return parts.join("");
}

function buildAssistantInnerHtml(msg) {
  const isThinking = !!msg.streaming;
  const answerContent = msg.content
    ? `${renderMarkdown(msg.content, msg.uid)}${isThinking ? '<span class="typing-cursor"></span>' : ""}`
    : (isThinking && msg.mode !== "search" ? '<span class="typing-cursor"></span>' : "");

  const errHtml = msg.error
    ? `<div class="rounded-xl border border-rose-500/40 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-600 dark:text-rose-300 whitespace-pre-wrap">${escapeHtml(msg.error)}</div>`
    : "";

  const actionsHtml = !isThinking && (msg.content || (msg.sources && msg.sources.length))
    ? `<div class="flex flex-wrap items-center gap-1.5 pt-1">
        ${msg.content ? `<button type="button" class="inline-flex items-center gap-1 rounded-full border border-transparent hover:border-zinc-200 dark:hover:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-800 px-2.5 py-1 text-xs text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100 transition cursor-pointer" data-copy-msg="${msg.uid}">📋 Copier</button>` : ""}
        ${msg.content ? `<button type="button" class="inline-flex items-center gap-1 rounded-full border border-transparent hover:border-zinc-200 dark:hover:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-800 px-2.5 py-1 text-xs text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100 transition cursor-pointer" data-export-md="${msg.uid}">⬇ Export .md</button>` : ""}
        ${msg.sources && msg.sources.length ? `<button type="button" class="inline-flex items-center gap-1 rounded-full border border-transparent hover:border-zinc-200 dark:hover:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-800 px-2.5 py-1 text-xs text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100 transition cursor-pointer" data-copy-ctx="${msg.uid}">✦ Copier contexte (LLM externe)</button>` : ""}
      </div>`
    : "";

  return `
    <div class="shrink-0 mt-0.5 flex h-8 w-8 items-center justify-center rounded-xl bg-emerald-600/15 border border-emerald-600/25 ${isThinking ? "animate-pulse" : ""}">
      <img src="/static/favicon.png" alt="Assistant" class="h-5 w-5 rounded" />
    </div>
    <div class="flex-1 min-w-0 flex flex-col gap-3">
      <div id="status_${msg.uid}" class="flex flex-wrap items-center gap-1.5">${buildStatusPillsHtml(msg)}</div>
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

  chat.messages.forEach((msg) => {
    if (msg.role === "user") {
      const el = document.createElement("div");
      el.className = "flex justify-end";
      el.innerHTML = `<div class="max-w-[82%] rounded-2xl rounded-br-sm bg-emerald-700 text-white px-4 py-2.5 text-[15px] leading-relaxed whitespace-pre-wrap break-words shadow-xs">${escapeHtml(msg.content)}</div>`;
      list.appendChild(el);
    } else {
      const el = document.createElement("div");
      el.className = "flex items-start gap-3";
      el.id = "msg_" + msg.uid;
      el.innerHTML = buildAssistantInnerHtml(msg);
      list.appendChild(el);
    }
  });
  scrollToBottom();
}

// Targeted RAF-throttled streaming update (zero flicker, preserves source cards & selection!)
let _rafPending = false;
function scheduleAnswerUpdate(msg) {
  if (_rafPending) return;
  _rafPending = true;
  requestAnimationFrame(() => {
    _rafPending = false;
    const ansEl = $("answer_" + msg.uid);
    if (ansEl) {
      ansEl.classList.remove("hidden");
      ansEl.innerHTML = `${renderMarkdown(msg.content, msg.uid)}${msg.streaming ? '<span class="typing-cursor"></span>' : ""}`;
    }
    scrollToBottom(true);
  });
}

function refreshAssistantFull(msg) {
  const el = $("msg_" + msg.uid);
  if (el) {
    el.innerHTML = buildAssistantInnerHtml(msg);
  }
  scrollToBottom();
}

function scrollToBottom(onlyIfNearBottom = false) {
  const sc = $("chatScroll");
  if (onlyIfNearBottom) {
    const dist = sc.scrollHeight - sc.scrollTop - sc.clientHeight;
    if (dist > 160) return;
  }
  sc.scrollTop = sc.scrollHeight;
}

// ---------------------------------------------------------------------------
// Sending Queries (Provider-agnostic SSE)
// ---------------------------------------------------------------------------

async function sendQuery(overrideText = null) {
  const input = $("promptInput");
  const query = (overrideText ?? input.value).trim();
  if (!query || state.streaming) return;

  let chat = getCurrentChat();
  if (!chat) {
    chat = createNewChat(query.slice(0, 56));
  } else if (!chat.messages.length) {
    chat.title = query.slice(0, 56);
    renderHistory();
  }

  const historyPayload = chat.messages
    .filter((m) => m.content)
    .slice(-6)
    .map((m) => ({ role: m.role, content: m.content }));

  chat.messages.push({ role: "user", content: query });

  const activeProvider = state.providersData?.active_provider || "agy";
  const activeProvObj = state.providersData?.providers?.find((p) => p.id === activeProvider);
  const activeModel = state.providersData?.active_model || activeProvObj?.selected_model || "auto";

  const assistantMsg = {
    uid: "m_" + Date.now(),
    role: "assistant",
    mode: state.mode,
    content: "",
    sources: [],
    streaming: true,
    statusText: state.mode === "direct"
      ? `${activeProvObj?.short_label || activeProvider} répond en direct…`
      : "Recherche hybride dans Qdrant…",
    provider: activeProvider,
    providerLabel: activeProvObj?.short_label || activeProvider,
    model: null,
    searchMs: null,
    llmMs: null,
    error: null,
  };
  chat.messages.push(assistantMsg);

  input.value = "";
  autoResize();
  renderChat();

  state.streaming = true;
  state.abortController = new AbortController();
  updateSendButton();

  const docTypes = state.selectedTypes.size ? Array.from(state.selectedTypes) : null;
  const project = $("projectSelect").value || "all";
  const topK = parseInt($("topKSelect").value, 10) || 6;

  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query,
        doc_types: docTypes,
        project: project === "all" ? null : project,
        top_k: topK,
        mode: state.mode,
        provider: activeProvider,
        model: activeModel,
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
          assistantMsg.statusText = state.mode === "search"
            ? `${assistantMsg.sources.length} extrait(s) trouvé(s)`
            : `${assistantMsg.providerLabel} rédige la réponse…`;
          refreshAssistantFull(assistantMsg);
        } else if (evtName === "meta") {
          if (payload.model) assistantMsg.model = payload.model;
          if (payload.provider_label) assistantMsg.providerLabel = payload.provider_label;
          const stEl = $("status_" + assistantMsg.uid);
          if (stEl) stEl.innerHTML = buildStatusPillsHtml(assistantMsg);
        } else if (evtName === "delta") {
          assistantMsg.content += payload.text || "";
          scheduleAnswerUpdate(assistantMsg);
        } else if (evtName === "error") {
          assistantMsg.error = payload.message || "Erreur inconnue.";
          refreshAssistantFull(assistantMsg);
        } else if (evtName === "done") {
          assistantMsg.streaming = false;
          if (payload.model) assistantMsg.model = payload.model;
          if (payload.provider_label) assistantMsg.providerLabel = payload.provider_label;
          if (payload.llm_ms != null) assistantMsg.llmMs = payload.llm_ms;
          assistantMsg.statusText = state.mode === "search"
            ? "Recherche terminée"
            : (assistantMsg.error
              ? "Terminé avec avertissement"
              : (state.mode === "direct" ? "Chat direct" : "Réponse sourcée"));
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
  if (state.streaming) {
    btn.disabled = false;
    btn.classList.remove("bg-emerald-700", "hover:bg-emerald-600");
    btn.classList.add("bg-rose-600", "hover:bg-rose-500");
    btn.title = "Arrêter la génération";
    btn.innerHTML = `<svg class="w-4 h-4" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>`;
  } else {
    btn.classList.remove("bg-rose-600", "hover:bg-rose-500");
    btn.classList.add("bg-emerald-700", "hover:bg-emerald-600");
    btn.disabled = !$("promptInput").value.trim();
    btn.title = "Envoyer (Entrée)";
    btn.innerHTML = `<svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path stroke-linecap="round" stroke-linejoin="round" d="M22 2 11 13M22 2l-7 20-4-9-9-4 20-7Z"/></svg>`;
  }
}

function autoResize() {
  const el = $("promptInput");
  el.style.height = "40px";
  const next = Math.min(Math.max(el.scrollHeight, 40), 176);
  el.style.height = next + "px";
  el.style.overflowY = el.scrollHeight > 176 ? "auto" : "hidden";
  updateSendButton();
}

// ---------------------------------------------------------------------------
// Stats & Provider Management
// ---------------------------------------------------------------------------

async function refreshStats() {
  try {
    const resp = await fetch("/api/stats");
    const s = await resp.json();
    state.stats = s;
    const byType = s.files_by_type || {};
    $("cntPptx").textContent = byType.pptx || 0;
    $("cntDocx").textContent = byType.docx || 0;
    $("cntPdf").textContent = byType.pdf || 0;
    if ($("cntExcel")) $("cntExcel").textContent = byType.excel || 0;
    $("cntMail").textContent = byType.mail || 0;
    if ($("cntTotal")) $("cntTotal").textContent = s.total_files || 0;
    $("metaTotal").textContent = `${s.total_files || 0} fichiers · ${s.total_units || 0} unités`;
    $("metaSync").textContent = s.last_sync
      ? "Synchro : " + new Date(s.last_sync).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" })
      : "Synchro : jamais";
    $("metaProvider").textContent = `IA : ${s.active_provider_label || s.active_provider} (${s.active_provider_available ? "prêt" : "à configurer"})`;

    if (Array.isArray(s.projects)) {
      const sel = $("projectSelect");
      const prev = sel.value || "all";
      sel.innerHTML = `<option value="all">Projet : Tous</option>` + s.projects.map((p) =>
        `<option value="${escapeHtml(p.name)}">${escapeHtml(p.name)} (${p.count})</option>`
      ).join("");
      if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;

      const dl = $("existingProjectsList");
      if (dl) {
        dl.innerHTML = s.projects.map((p) => `<option value="${escapeHtml(p.name)}"></option>`).join("");
      }
    }

    const st = $("engineStatus");
    if (s.embedder_error) {
      st.innerHTML = `<span class="h-2 w-2 rounded-full bg-rose-500"></span>Erreur`;
    } else if (s.embedder_ready) {
      st.innerHTML = `<span class="h-2 w-2 rounded-full bg-emerald-500"></span>Prêt`;
    } else {
      st.innerHTML = `<span class="h-2 w-2 rounded-full bg-amber-400 animate-pulse"></span>Préchauffage…`;
      setTimeout(refreshStats, 2500);
    }
  } catch {
    $("engineStatus").innerHTML = `<span class="h-2 w-2 rounded-full bg-rose-500"></span>Hors ligne`;
  }
}

async function refreshProviders() {
  try {
    const resp = await fetch("/api/providers");
    const data = await resp.json();
    state.providersData = data;
    updateProviderHeaderUI();
  } catch {}
}

function updateProviderHeaderUI() {
  const data = state.providersData;
  if (!data) return;
  const active = data.providers.find((p) => p.id === data.active_provider) || data.providers[0];
  if (!active) return;

  const modelLabel = data.active_model && data.active_model !== "auto" && data.active_model !== "default"
    ? data.active_model
    : "Auto";
  $("providerPillLabel").textContent = `${active.short_label} · ${modelLabel}`;
  const dot = $("providerDot");
  dot.className = `h-2 w-2 rounded-full shrink-0 ${active.available ? "bg-emerald-500" : "bg-amber-400"}`;
  $("composerHint").textContent = `Fournisseur actif : ${active.label} (${modelLabel}) + Qdrant CPU local · Cliquez sur le sélecteur en haut à droite pour basculer.`;
}

function openSettingsModal() {
  const data = state.providersData;
  if (!data) return;
  state.selectedProviderInModal = data.active_provider;
  renderProvidersModal();
  if (state.stats) {
    if ($("cfgRerankMode")) $("cfgRerankMode").value = state.stats.rerank_mode || "lexical";
    if ($("cfgQdrantBadge")) {
      $("cfgQdrantBadge").textContent = state.stats.qdrant_mode === "server"
        ? "Qdrant natif (mmap, 0 verrou)"
        : "Qdrant embarqué (fichier local)";
    }
  }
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
    card.className = `text-left rounded-xl border p-3 transition cursor-pointer flex flex-col gap-1 ${
      isSel
        ? "border-emerald-600 bg-emerald-600/8 dark:bg-emerald-500/12 ring-1 ring-emerald-600/40"
        : "border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-950/50 hover:border-zinc-300 dark:hover:border-zinc-700"
    }`;
    card.innerHTML = `
      <div class="flex items-center justify-between gap-2">
        <span class="text-xs font-semibold text-zinc-900 dark:text-zinc-100">${escapeHtml(p.label)}</span>
        <span class="inline-flex items-center gap-1 text-[10.5px] font-medium ${p.available ? "text-emerald-600 dark:text-emerald-400" : "text-amber-600 dark:text-amber-400"}">
          <span class="h-1.5 w-1.5 rounded-full ${p.available ? "bg-emerald-500" : "bg-amber-400"}"></span>
          ${isActive ? "Actif" : (p.available ? "Prêt" : "Config")}
        </span>
      </div>
      <span class="text-[11px] text-zinc-500 dark:text-zinc-400 truncate">${escapeHtml(p.status_text)}</span>
    `;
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
    sel.available
      ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
      : "bg-amber-500/15 text-amber-700 dark:text-amber-300"
  }`;
  $("cfgProviderHint").textContent = sel.hint;

  const mSel = $("cfgModelSelect");
  if (sel.models && sel.models.length) {
    mSel.innerHTML = sel.models.map((m) =>
      `<option value="${escapeHtml(m.id)}">${escapeHtml(m.label)}</option>`
    ).join("");
    mSel.disabled = false;
    if (sel.selected_model && sel.models.some((m) => m.id === sel.selected_model)) {
      mSel.value = sel.selected_model;
    }
  } else {
    mSel.innerHTML = `<option value="">(Aucun modèle détecté — saisissez un nom)</option>`;
    mSel.disabled = true;
  }
  $("cfgCustomModel").value = "";

  const urlWrap = $("cfgBaseUrlWrap");
  if (sel.needs_base_url) {
    urlWrap.classList.remove("hidden");
    $("cfgBaseUrl").value = sel.base_url || "";
    const presetsEl = $("cfgUrlPresets");
    if (sel.id === "openai_compat") {
      presetsEl.innerHTML = URL_PRESETS.map((pr) =>
        `<button type="button" class="url-preset rounded-full border border-zinc-200 dark:border-zinc-700 px-2.5 py-0.5 text-[11px] text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 cursor-pointer" data-url="${escapeHtml(pr.url)}" data-model="${escapeHtml(pr.model)}">${escapeHtml(pr.label)}</button>`
      ).join("");
      presetsEl.querySelectorAll(".url-preset").forEach((btn) => {
        btn.addEventListener("click", () => {
          $("cfgBaseUrl").value = btn.dataset.url;
          $("cfgCustomModel").value = btn.dataset.model;
        });
      });
    } else {
      presetsEl.innerHTML = "";
    }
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
  if (sel?.needs_base_url) {
    provPatch.base_url = $("cfgBaseUrl").value.trim();
  }
  if (sel?.needs_api_key) {
    const rawKey = $("cfgApiKey").value.trim();
    if ($("cfgApiKey").dataset.clearFlag === "1") {
      provPatch.api_key = "__CLEAR__";
    } else if (rawKey) {
      provPatch.api_key = rawKey;
    }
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

    // Also persist RAG reranker setting
    if ($("cfgRerankMode")) {
      await fetch("/api/rag-settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          rerank_mode: $("cfgRerankMode").value,
        }),
      });
    }

    updateProviderHeaderUI();
    closeModal("settingsModal");
    await refreshStats();
    showToast(`Paramètres enregistrés (${sel?.short_label || pid} · ${chosenModel}).`);
  } catch (err) {
    showToast("Erreur sauvegarde fournisseur : " + err.message);
  }
}

// ---------------------------------------------------------------------------
// In-App Sources & Indexing Manager
// ---------------------------------------------------------------------------

async function openSourcesModal(initialTab = "upload") {
  const modal = $("sourcesModal");
  modal.classList.remove("hidden");
  modal.classList.add("flex");
  switchSourcesTab(initialTab);
  await loadSourcesData();
}

function switchSourcesTab(tabName) {
  document.querySelectorAll(".src-tab").forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("border-emerald-600", active);
    btn.classList.toggle("text-emerald-700", active);
    btn.classList.toggle("dark:text-emerald-400", active);
    btn.classList.toggle("border-transparent", !active);
    btn.classList.toggle("text-zinc-500", !active);
  });
  $("tabUpload").classList.toggle("hidden", tabName !== "upload");
  $("tabFolders").classList.toggle("hidden", tabName !== "folders");
  $("tabIndex").classList.toggle("hidden", tabName !== "index");
}

async function loadSourcesData() {
  try {
    const resp = await fetch("/api/sources");
    state.sourcesData = await resp.json();
    renderSourcesData();
  } catch (err) {
    showToast("Impossible de charger les sources : " + err.message);
  }
}

function renderSourcesData() {
  const data = state.sourcesData;
  if (!data) return;

  // Manual uploaded files
  $("manualFilesCount").textContent = data.manual_files_count || 0;
  const mfList = $("manualFilesList");
  if (!data.manual_files || !data.manual_files.length) {
    mfList.innerHTML = `<div class="p-3 text-zinc-400 dark:text-zinc-500">Aucun document importé manuellement pour l'instant.</div>`;
  } else {
    mfList.innerHTML = data.manual_files.map((f) => `
      <div class="flex items-center justify-between gap-2 px-3 py-2">
        <div class="min-w-0 flex-1">
          <div class="font-medium text-zinc-800 dark:text-zinc-200 truncate">${escapeHtml(f.name)}</div>
          <div class="text-[11px] text-zinc-500">${escapeHtml(f.folder)} · ${f.size_kb} Ko</div>
        </div>
        <div class="flex items-center gap-1.5 shrink-0">
          <button type="button" class="rounded-md border border-zinc-200 dark:border-zinc-700 px-2 py-0.5 text-[11px] hover:bg-zinc-100 dark:hover:bg-zinc-800 cursor-pointer" data-manual-open="${escapeHtml(f.file_path)}">Ouvrir</button>
          <button type="button" class="rounded-md border border-rose-500/30 text-rose-500 hover:bg-rose-500/10 px-2 py-0.5 text-[11px] cursor-pointer" data-manual-del="${escapeHtml(f.file_path)}">Suppr.</button>
        </div>
      </div>
    `).join("");
  }

  // Direct DOCS_DIRS
  const dList = $("directDirsList");
  dList.innerHTML = (data.direct_dirs || []).map((d) => `
    <div class="flex items-center justify-between gap-2 px-3 py-2.5">
      <div class="min-w-0 flex-1">
        <div class="flex items-center gap-1.5">
          <span class="h-2 w-2 rounded-full ${d.exists ? "bg-emerald-500" : "bg-rose-500"}"></span>
          <span class="font-medium text-zinc-800 dark:text-zinc-200 truncate">${escapeHtml(d.name)}</span>
          ${d.is_mirror_target ? `<span class="px-1.5 py-0.5 rounded bg-zinc-100 dark:bg-zinc-800 text-[10px] text-zinc-500">Miroir SharePoint</span>` : ""}
          ${d.is_uploads ? `<span class="px-1.5 py-0.5 rounded bg-emerald-500/12 text-[10px] text-emerald-700 dark:text-emerald-300">Imports manuels</span>` : ""}
        </div>
        <div class="text-[11px] text-zinc-500 truncate">${escapeHtml(d.path)}</div>
      </div>
      ${d.removable ? `<button type="button" class="rounded-lg border border-rose-500/30 text-rose-500 hover:bg-rose-500/10 px-2.5 py-1 text-[11px] cursor-pointer" data-folder-action="remove" data-folder-mode="direct" data-folder-path="${escapeHtml(d.path)}">Retirer</button>` : ""}
    </div>
  `).join("");

  // Mirror Sources.txt
  const mList = $("mirrorDirsList");
  if (!data.mirror_sources || !data.mirror_sources.length) {
    mList.innerHTML = `<div class="p-3 text-zinc-400">Aucune entrée dans Sources.txt.</div>`;
  } else {
    mList.innerHTML = data.mirror_sources.map((s) => `
      <div class="flex items-center justify-between gap-2 px-3 py-2.5 ${s.enabled ? "" : "opacity-55"}">
        <div class="min-w-0 flex-1">
          <div class="flex items-center gap-1.5">
            <span class="h-2 w-2 rounded-full ${s.exists ? (s.enabled ? "bg-emerald-500" : "bg-zinc-400") : "bg-rose-500"}"></span>
            <span class="font-medium text-zinc-800 dark:text-zinc-200 truncate">${escapeHtml(s.name)}</span>
            ${!s.enabled ? `<span class="px-1.5 py-0.5 rounded bg-zinc-200 dark:bg-zinc-800 text-[10px]">Désactivé</span>` : ""}
            ${s.excludes?.length ? `<span class="px-1.5 py-0.5 rounded bg-amber-500/15 text-[10px] text-amber-600 dark:text-amber-400">${s.excludes.length} excl.</span>` : ""}
          </div>
          <div class="text-[11px] text-zinc-500 truncate">${escapeHtml(s.path)}</div>
        </div>
        <div class="flex items-center gap-1.5 shrink-0">
          <button type="button" class="rounded-lg border border-zinc-200 dark:border-zinc-700 hover:bg-zinc-100 dark:hover:bg-zinc-800 px-2 py-1 text-[11px] cursor-pointer" data-folder-action="toggle" data-folder-mode="mirror" data-folder-path="${escapeHtml(s.path)}">${s.enabled ? "Désactiver" : "Activer"}</button>
          <button type="button" class="rounded-lg border border-rose-500/30 text-rose-500 hover:bg-rose-500/10 px-2 py-1 text-[11px] cursor-pointer" data-folder-action="remove" data-folder-mode="mirror" data-folder-path="${escapeHtml(s.path)}">Retirer</button>
        </div>
      </div>
    `).join("");
  }
}

async function handleFilesUpload(fileList) {
  if (!fileList || !fileList.length) return;
  const form = new FormData();
  form.append("project_folder", $("uploadProjectInput").value.trim());
  for (const f of fileList) {
    form.append("files", f);
  }

  showToast(`Import de ${fileList.length} fichier(s)…`);
  try {
    const resp = await fetch("/api/sources/upload", { method: "POST", body: form });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "Erreur import");
    if (data.sources) {
      state.sourcesData = data.sources;
      renderSourcesData();
    }
    const count = (data.uploaded || []).length;
    showToast(`${count} fichier(s) importé(s) dans Imports_Manuels.`);
    if (data.errors?.length) {
      showToast("Certains fichiers ignorés : " + data.errors.join(" ; "), 5000);
    }
    if ($("uploadAutoIndex").checked && count > 0) {
      switchSourcesTab("index");
      await runLiveIndexing("quick");
    }
  } catch (err) {
    showToast("Échec import : " + err.message, 4500);
  }
}

async function runLiveIndexing(mode = "quick") {
  if (state.indexing) {
    showToast("Une indexation est déjà en cours.");
    return;
  }
  state.indexing = true;
  const box = $("indexProgressBox");
  const label = $("indexProgressLabel");
  const pctEl = $("indexProgressPct");
  const bar = $("indexProgressBar");
  const counters = $("indexProgressCounters");
  const logEl = $("indexLogOutput");

  box.classList.remove("hidden");
  label.textContent = mode === "full" ? "Synchronisation complète en cours…" : "Indexation Qdrant en cours…";
  pctEl.textContent = "…";
  bar.style.width = "8%";
  counters.innerHTML = "";
  logEl.textContent = "";

  document.querySelectorAll(".idx-trigger, #btnQuickSync, #btnSyncOutlook").forEach((b) => { b.disabled = true; });

  const appendLog = (txt) => {
    logEl.textContent += (logEl.textContent ? "\n" : "") + txt;
    logEl.scrollTop = logEl.scrollHeight;
  };

  try {
    const resp = await fetch("/api/index-stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    });
    if (!resp.ok) throw new Error("HTTP " + resp.status);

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

        if (evtName === "progress") {
          if (payload.message) label.textContent = payload.message;
          if (payload.total > 0 && payload.current != null) {
            const pct = Math.min(100, Math.round((payload.current / payload.total) * 100));
            pctEl.textContent = `${pct} % (${payload.current}/${payload.total})`;
            bar.style.width = `${pct}%`;
          }
          if (payload.added != null) {
            counters.innerHTML = `
              <span>+${payload.added} ajouté(s)</span>
              <span>↻ ${payload.updated} maj</span>
              <span>↷ ${payload.skipped} inchangé(s)</span>
              ${payload.deleted ? `<span>− ${payload.deleted} supprimé(s)</span>` : ""}
              ${payload.errors ? `<span class="text-rose-500">⚠ ${payload.errors} erreur(s)</span>` : ""}
            `;
          }
          if (payload.file_name && payload.message) {
            appendLog(payload.message);
          }
        } else if (evtName === "log") {
          appendLog(payload.line || "");
        } else if (evtName === "error") {
          appendLog("ERREUR : " + (payload.message || "Inconnue"));
          showToast("Erreur indexation : " + payload.message, 5000);
        } else if (evtName === "done") {
          bar.style.width = "100%";
          pctEl.textContent = payload.status === "ok" ? "100 %" : "Interrompu";
          if (payload.index_sync) {
            const s = payload.index_sync;
            label.textContent = `Terminé en ${s.elapsed_seconds} s (${s.total_indexed_files} fichiers, ${s.total_indexed_units} unités)`;
            appendLog(`✓ Indexation terminée : +${s.files_added} ajout(s), ${s.files_updated} maj, ${s.files_deleted} suppression(s).`);
            showToast(`Indexation terminée : +${s.files_added} ajout(s), ${s.files_updated} maj.`);
          } else if (payload.status === "ok") {
            label.textContent = "Synchronisation complète terminée.";
            appendLog("✓ Synchronisation complète terminée avec succès.");
            showToast("Synchronisation complète terminée.");
          }
          await refreshStats();
        }
      }
    }
  } catch (err) {
    appendLog("ERREUR : " + err.message);
    showToast("Échec indexation : " + err.message, 4500);
  } finally {
    state.indexing = false;
    document.querySelectorAll(".idx-trigger, #btnQuickSync, #btnSyncOutlook").forEach((b) => { b.disabled = false; });
  }
}

// ---------------------------------------------------------------------------
// File Open & Outline / Audit Drawer
// ---------------------------------------------------------------------------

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

function showDrawer(title, showOpenBtn = true) {
  $("drawerTitle").textContent = title;
  $("drawerOpenBtn").classList.toggle("hidden", !showOpenBtn);
  $("drawerBackdrop").classList.remove("hidden");
  $("outlineDrawer").classList.remove("translate-x-full");
}

function closeDrawer() {
  $("drawerBackdrop").classList.add("hidden");
  $("outlineDrawer").classList.add("translate-x-full");
}

async function openOutlineDrawer(filePath, fileName) {
  state.drawerFilePath = filePath;
  state.drawerRawText = "";
  showDrawer(fileName || "Aperçu du document", true);
  $("drawerBody").innerHTML = `<p class="text-zinc-500">Extraction du texte structuré…</p>`;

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
  showDrawer("Audit qualité de la base RAG", false);
  $("drawerBody").innerHTML = `<p class="text-zinc-500">Analyse du corpus…</p>`;

  try {
    const resp = await fetch("/api/audit");
    const a = await resp.json();
    const ds = a.date_sources || {};
    const projRows = (a.projects || []).map((p) => `| ${p.name} | ${p.count} |`).join("\n");
    const dupList = (a.duplicate_sample || []).slice(0, 10).map((g) => `- ${g.map((x) => x.file_name).join(" ↔ ")}`).join("\n");
    const md = [
      `## Synthèse qualité`,
      `- **Fichiers exploitables indexés** : ${a.total_files} (${a.total_units} unités)`,
      `- **PDF sans texte masqués (ignorés)** : **${a.hidden_scanned_pdfs_count || 0}**`,
      `- **Groupes de doublons / versions proches** : **${a.duplicate_groups_count}** (${a.extra_duplicate_files} copies dédoublonnées automatiquement)`,
      `- **Mails avec pièces jointes** : **${a.mails_with_attachments}**`,
      `- **Origine des dates** : Mail=${ds.mail || 0}, Propriétés doc=${ds.doc_prop || 0}, Nom de fichier=${ds.filename || 0}, Disque=${ds.mtime || 0}`,
      ``,
      `## Répartition par projet`,
      `| Projet | Fichiers |\n|---|---|\n${projRows || "| (Aucun) | 0 |"}`,
      ``,
      `## Exemples de doublons dédoublonnés`,
      dupList || "_Aucun doublon détecté._",
    ].join("\n");
    state.drawerRawText = md;
    $("drawerBody").innerHTML = renderMarkdown(md, null);
  } catch (err) {
    $("drawerBody").innerHTML = `<div class="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-500">${escapeHtml(err.message)}</div>`;
  }
}

// ---------------------------------------------------------------------------
// Sidebar, Modals, Theme & Filter Styling
// ---------------------------------------------------------------------------

function closeModal(id) {
  const m = $(id);
  m.classList.add("hidden");
  m.classList.remove("flex");
}

function toggleSidebar() {
  const sb = $("sidebar");
  const bd = $("sidebarBackdrop");
  const isMobile = window.innerWidth < 1024;
  if (isMobile) {
    const isOpen = !sb.classList.contains("-translate-x-full");
    sb.classList.toggle("-translate-x-full", isOpen);
    bd.classList.toggle("hidden", isOpen);
  } else {
    sb.classList.toggle("lg:hidden");
  }
}

function closeMobileSidebar() {
  if (window.innerWidth < 1024) {
    $("sidebar").classList.add("-translate-x-full");
    $("sidebarBackdrop").classList.add("hidden");
  }
}

function syncFilterChipStyles() {
  document.querySelectorAll("#typeFilters .type-chip").forEach((c) => {
    const t = c.dataset.type;
    const active = t === "all" ? state.selectedTypes.size === 0 : state.selectedTypes.has(t);
    c.className = `type-chip px-3 py-1 rounded-full text-xs font-medium border transition cursor-pointer ${
      active
        ? "bg-emerald-600/15 border-emerald-600/40 text-emerald-700 dark:text-emerald-300"
        : "bg-white dark:bg-zinc-900 border-zinc-200 dark:border-zinc-800 text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100"
    }`;
  });
}

function syncModeButtonStyles() {
  document.querySelectorAll(".mode-btn").forEach((b) => {
    const active = b.dataset.mode === state.mode;
    b.className = `mode-btn px-3 py-1 rounded-full text-xs font-medium transition cursor-pointer ${
      active
        ? "bg-emerald-600/15 text-emerald-700 dark:text-emerald-300"
        : "text-zinc-500 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100"
    }`;
  });
  const isDirect = state.mode === "direct";
  const filtersEl = $("typeFilters");
  if (filtersEl) {
    filtersEl.classList.toggle("opacity-40", isDirect);
    filtersEl.classList.toggle("pointer-events-none", isDirect);
  }
  const input = $("promptInput");
  if (input) {
    input.placeholder = isDirect
      ? "Discutez directement avec l'IA sélectionnée (sans recherche RAG)…"
      : state.mode === "search"
        ? "Rechercher des extraits dans votre base documentaire locale…"
        : "Posez une question à votre base documentaire locale…";
  }
}

function applyTheme(theme) {
  document.documentElement.classList.toggle("dark", theme === "dark");
  localStorage.setItem(THEME_KEY, theme);
}

// ---------------------------------------------------------------------------
// Event Wiring
// ---------------------------------------------------------------------------

function bindEvents() {
  // Messages delegation
  $("messagesList").addEventListener("click", async (e) => {
    const citeBtn = e.target.closest(".cite-chip");
    if (citeBtn) {
      const { msg: msgUid, src: srcNum } = citeBtn.dataset;
      const grid = $("grid_" + msgUid);
      if (grid) grid.classList.remove("hidden");
      const card = $(`src_${msgUid}_${srcNum}`);
      if (card) {
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
        card.classList.add("ring-2", "ring-emerald-500");
        setTimeout(() => card.classList.remove("ring-2", "ring-emerald-500"), 2200);
      }
      return;
    }

    const toggleBtn = e.target.closest("[data-toggle-sources]");
    if (toggleBtn) {
      const grid = $("grid_" + toggleBtn.dataset.toggleSources);
      if (grid) {
        const isHidden = grid.classList.toggle("hidden");
        toggleBtn.querySelector(".toggle-arrow").textContent = isHidden ? "▸" : "▾";
      }
      return;
    }

    const copyBtn = e.target.closest("[data-copy-msg]");
    if (copyBtn) {
      const msg = getCurrentChat()?.messages.find((m) => m.uid === copyBtn.dataset.copyMsg);
      if (msg?.content) {
        await navigator.clipboard.writeText(msg.content);
        showToast("Réponse copiée dans le presse-papiers.");
      }
      return;
    }

    const exportBtn = e.target.closest("[data-export-md]");
    if (exportBtn) {
      const chat = getCurrentChat();
      const msg = chat?.messages.find((m) => m.uid === exportBtn.dataset.exportMd);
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

    const copyCtxBtn = e.target.closest("[data-copy-ctx]");
    if (copyCtxBtn) {
      const chat = getCurrentChat();
      const idx = chat?.messages.findIndex((m) => m.uid === copyCtxBtn.dataset.copyCtx) ?? -1;
      const msg = idx >= 0 ? chat.messages[idx] : null;
      const prevUser = idx > 0 ? chat.messages[idx - 1] : null;
      if (msg?.sources?.length) {
        const blocks = msg.sources.map((s, i) =>
          `[${i + 1}] ${s.file_name} (${String(s.doc_type || "").toUpperCase()} — ${s.unit_label || ""})\n${s.excerpt || ""}`
        ).join("\n\n---\n\n");
        const promptText = `Réponds en français uniquement à partir des extraits ci-dessous et cite [1], [2], etc.\n\nQuestion : ${prevUser?.content || ""}\n\nExtraits :\n${blocks}`;
        await navigator.clipboard.writeText(promptText);
        showToast("Contexte + question copiés ! Collez-les dans le LLM de votre choix.");
      }
      return;
    }

    const srcBtn = e.target.closest("[data-action]");
    if (srcBtn) {
      const { action, path, name } = srcBtn.dataset;
      if (action === "open" || action === "reveal") await openLocalFile(path, action === "reveal");
      else if (action === "outline") await openOutlineDrawer(path, name);
    }
  });

  // Composer
  $("promptInput").addEventListener("input", autoResize);
  $("promptInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendQuery();
    }
  });
  $("btnSend").addEventListener("click", () => {
    if (state.streaming && state.abortController) state.abortController.abort();
    else sendQuery();
  });
  $("btnQuickAttach").addEventListener("click", () => openSourcesModal("upload"));

  // Sidebar & Navigation
  $("btnNewChat").addEventListener("click", () => {
    state.currentChatId = null;
    renderHistory();
    renderChat();
    closeMobileSidebar();
    $("promptInput").focus();
  });
  $("historySearch").addEventListener("input", (e) => {
    state.historyFilter = e.target.value;
    renderHistory();
  });
  $("btnToggleSidebar").addEventListener("click", toggleSidebar);
  $("btnCloseSidebarMobile").addEventListener("click", closeMobileSidebar);
  $("sidebarBackdrop").addEventListener("click", closeMobileSidebar);

  // Starters
  document.querySelectorAll(".starter-card").forEach((card) => {
    card.addEventListener("click", () => sendQuery(card.dataset.prompt));
  });

  // Type filters & Mode switch
  $("typeFilters").addEventListener("click", (e) => {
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

  // Quick sync buttons in sidebar
  $("btnQuickSync").addEventListener("click", () => {
    openSourcesModal("index");
    runLiveIndexing("quick");
  });
  $("btnSyncOutlook").addEventListener("click", () => {
    openSourcesModal("index");
    runLiveIndexing("outlook");
  });
  $("btnAudit").addEventListener("click", openAuditDrawer);

  // Drawer
  $("drawerBackdrop").addEventListener("click", closeDrawer);
  $("drawerCloseBtn").addEventListener("click", closeDrawer);
  $("drawerOpenBtn").addEventListener("click", () => {
    if (state.drawerFilePath) openLocalFile(state.drawerFilePath, false);
  });
  $("drawerCopyBtn").addEventListener("click", async () => {
    if (state.drawerRawText) {
      await navigator.clipboard.writeText(state.drawerRawText);
      showToast("Contenu copié.");
    }
  });

  // Provider settings modal
  $("btnProviderPill").addEventListener("click", openSettingsModal);
  $("btnOpenSettings").addEventListener("click", openSettingsModal);
  $("btnSaveProvider").addEventListener("click", saveProviderSettings);
  $("btnClearApiKey").addEventListener("click", () => {
    $("cfgApiKey").value = "";
    $("cfgApiKey").dataset.clearFlag = "1";
    $("cfgApiKeyStatus").textContent = "Sera effacée à l'enregistrement";
  });

  // Sources modal
  $("btnOpenSources").addEventListener("click", () => openSourcesModal("upload"));
  document.querySelectorAll(".src-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchSourcesTab(btn.dataset.tab));
  });

  // Drag & drop + file input
  const dropZone = $("dropZone");
  const fileInput = $("fileUploadInput");
  dropZone.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    if (fileInput.files?.length) {
      handleFilesUpload(fileInput.files);
      fileInput.value = "";
    }
  });
  ["dragenter", "dragover"].forEach((evt) => {
    dropZone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropZone.classList.add("border-emerald-500", "bg-emerald-500/5");
    });
  });
  ["dragleave", "drop"].forEach((evt) => {
    dropZone.addEventListener(evt, (e) => {
      e.preventDefault();
      dropZone.classList.remove("border-emerald-500", "bg-emerald-500/5");
    });
  });
  dropZone.addEventListener("drop", (e) => {
    if (e.dataTransfer?.files?.length) handleFilesUpload(e.dataTransfer.files);
  });

  // Manual files open/delete
  $("manualFilesList").addEventListener("click", async (e) => {
    const openBtn = e.target.closest("[data-manual-open]");
    if (openBtn) {
      await openLocalFile(openBtn.dataset.manualOpen, false);
      return;
    }
    const delBtn = e.target.closest("[data-manual-del]");
    if (delBtn) {
      try {
        const resp = await fetch("/api/sources/delete-file", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ file_path: delBtn.dataset.manualDel }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || "Erreur suppression");
        state.sourcesData = data.sources;
        renderSourcesData();
        showToast("Fichier retiré. Lancez une indexation rapide pour purger l'index.");
      } catch (err) {
        showToast("Erreur : " + err.message);
      }
    }
  });

  // Folder mode radio toggle
  document.querySelectorAll('input[name="folderMode"]').forEach((r) => {
    r.addEventListener("change", () => {
      $("folderExcludesWrap").classList.toggle("hidden", r.value !== "mirror" || !r.checked);
    });
  });

  // Native folder picker
  $("btnPickFolder").addEventListener("click", async () => {
    const btn = $("btnPickFolder");
    const prevLabel = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Ouverture…";
    try {
      const resp = await fetch("/api/sources/pick-folder", { method: "POST" });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Erreur HTTP " + resp.status);
      if (data.path) {
        $("addFolderPath").value = data.path;
        showToast("Dossier sélectionné : " + data.path);
      }
    } catch (err) {
      showToast("Sélecteur indisponible : " + err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = prevLabel;
    }
  });

  // Add folder
  $("btnAddFolder").addEventListener("click", async () => {
    const pathVal = $("addFolderPath").value.trim();
    const mode = document.querySelector('input[name="folderMode"]:checked')?.value || "direct";
    const excludes = $("addFolderExcludes").value.trim();
    if (!pathVal) {
      showToast("Indiquez un chemin de dossier ou utilisez Parcourir…");
      return;
    }
    try {
      const resp = await fetch("/api/sources/folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: pathVal, mode, excludes }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Erreur ajout dossier");
      state.sourcesData = data.sources;
      renderSourcesData();
      $("addFolderPath").value = "";
      $("addFolderExcludes").value = "";
      showToast(
        mode === "mirror"
          ? "Dossier ajouté à Sources.txt. Lancez 'Sync complète' pour le copier et l'indexer."
          : "Dossier ajouté à DOCS_DIRS. Lancez 'Indexation rapide' pour l'indexer."
      );
    } catch (err) {
      showToast("Erreur : " + err.message, 4500);
    }
  });

  // Toggle / Remove folder
  ["directDirsList", "mirrorDirsList"].forEach((listId) => {
    $(listId).addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-folder-action]");
      if (!btn) return;
      try {
        const resp = await fetch("/api/sources/folder-action", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            path: btn.dataset.folderPath,
            mode: btn.dataset.folderMode,
            action: btn.dataset.folderAction,
          }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || "Erreur modification");
        state.sourcesData = data.sources;
        renderSourcesData();
        showToast("Source mise à jour.");
      } catch (err) {
        showToast("Erreur : " + err.message);
      }
    });
  });

  // Indexing buttons inside modal
  document.querySelectorAll(".idx-trigger").forEach((btn) => {
    btn.addEventListener("click", () => runLiveIndexing(btn.dataset.indexMode));
  });

  // Close modals
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });
  ["settingsModal", "sourcesModal"].forEach((id) => {
    $(id).addEventListener("click", (e) => {
      if (e.target.id === id) closeModal(id);
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeModal("settingsModal");
      closeModal("sourcesModal");
      closeDrawer();
    }
  });

  // Theme toggle
  $("btnTheme").addEventListener("click", () => {
    const isDark = document.documentElement.classList.contains("dark");
    applyTheme(isDark ? "light" : "dark");
  });
}

// ---------------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------------

applyTheme(localStorage.getItem(THEME_KEY) || "dark");
syncFilterChipStyles();
syncModeButtonStyles();
bindEvents();
loadChats();
refreshProviders();
refreshStats();
autoResize();
$("promptInput").focus();
