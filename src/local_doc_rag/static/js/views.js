/* Dedicated workspace views controller: Briefing/Agenda/Drafts, Interactive LightRAG Graph & Versions,
   Sources & Silent Sync, Zotero, Persistent Memory, Automations & System Diagnostics. */

import { escapeHtml } from "./markdown.js";
import { renderInteractiveGraph } from "./visuals.js";

const $ = (id) => document.getElementById(id);

let _ctx = null;

export function initViews(ctx) {
  _ctx = ctx;

  // Briefing
  $("btnRefreshBriefing")?.addEventListener("click", () => loadBriefing(true));
  $("btnBriefAskChat")?.addEventListener("click", () => {
    _ctx.switchView("chat");
    _ctx.sendQuery("/brief");
  });
  $("btnSaveDraft")?.addEventListener("click", saveOutlookDraft);

  // Zotero
  $("btnSearchZotero")?.addEventListener("click", runZoteroSearch);
  $("zoteroQuery")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") runZoteroSearch();
  });

  // Graph & Versions
  $("btnSearchGraph")?.addEventListener("click", () => loadGraph($("graphQuery")?.value || ""));
  $("btnResetGraph")?.addEventListener("click", () => {
    if ($("graphQuery")) $("graphQuery").value = "";
    loadGraph("");
  });
  $("graphQuery")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadGraph($("graphQuery")?.value || "");
  });
  $("btnRebuildGraph")?.addEventListener("click", async () => {
    const r = await fetch("/api/graph/rebuild", { method: "POST" });
    const d = await r.json();
    _ctx.showToast(`Graphe reconstruit (${d.total_nodes || 0} nœuds, ${d.elapsed_ms || 0} ms).`);
    loadGraph($("graphQuery")?.value || "");
  });
  $("btnCheckVersions")?.addEventListener("click", loadVersions);

  // Memory
  $("btnAddMemory")?.addEventListener("click", addMemory);
  $("memContent")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") addMemory();
  });

  // Sources sub-tabs
  document.querySelectorAll(".src-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchSourcesTab(btn.dataset.tab));
  });
  switchSourcesTab("upload");

  // Sources upload dropzone
  const dropZone = $("dropZone");
  const fileInput = $("fileUploadInput");
  dropZone?.addEventListener("click", () => fileInput?.click());
  fileInput?.addEventListener("change", () => {
    if (fileInput.files?.length) {
      handleSourcesUpload(fileInput.files);
      fileInput.value = "";
    }
  });
  ["dragenter", "dragover"].forEach((evt) => {
    dropZone?.addEventListener(evt, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropZone.classList.add("border-emerald-500", "bg-emerald-500/5");
    });
  });
  ["dragleave", "drop"].forEach((evt) => {
    dropZone?.addEventListener(evt, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropZone.classList.remove("border-emerald-500", "bg-emerald-500/5");
    });
  });
  dropZone?.addEventListener("drop", (e) => {
    if (e.dataTransfer?.files?.length) handleSourcesUpload(e.dataTransfer.files);
  });

  // Manual files open / delete
  $("manualFilesList")?.addEventListener("click", async (e) => {
    const openBtn = e.target.closest("[data-manual-open]");
    if (openBtn) {
      await _ctx.openLocalFile(openBtn.dataset.manualOpen, false);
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
        renderSourcesData(data.sources);
        _ctx.showToast("Fichier retiré. Lancez une indexation rapide pour purger l'index.");
      } catch (err) {
        _ctx.showToast("Erreur : " + err.message);
      }
    }
  });

  // Folder mode radio
  document.querySelectorAll('input[name="folderMode"]').forEach((r) => {
    r.addEventListener("change", () => {
      $("folderExcludesWrap")?.classList.toggle("hidden", r.value !== "mirror" || !r.checked);
    });
  });

  // Native Windows Explorer folder picker
  $("btnPickFolder")?.addEventListener("click", async () => {
    const btn = $("btnPickFolder");
    const prev = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Ouverture…";
    try {
      const resp = await fetch("/api/sources/pick-folder", { method: "POST" });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Erreur HTTP " + resp.status);
      if (data.path) {
        $("addFolderPath").value = data.path;
        _ctx.showToast("Dossier sélectionné.");
      }
    } catch (err) {
      _ctx.showToast("Sélecteur indisponible : " + err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = prev;
    }
  });

  // Add folder
  $("btnAddFolder")?.addEventListener("click", async () => {
    const pathVal = $("addFolderPath").value.trim();
    const mode = document.querySelector('input[name="folderMode"]:checked')?.value || "direct";
    const excludes = $("addFolderExcludes").value.trim();
    if (!pathVal) {
      _ctx.showToast("Indiquez un chemin de dossier ou utilisez Parcourir…");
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
      renderSourcesData(data.sources);
      $("addFolderPath").value = "";
      $("addFolderExcludes").value = "";
      _ctx.showToast("Dossier ajouté avec succès.");
    } catch (err) {
      _ctx.showToast("Erreur : " + err.message);
    }
  });

  // Toggle / remove folders
  ["directDirsList", "mirrorDirsList"].forEach((listId) => {
    $(listId)?.addEventListener("click", async (e) => {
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
        renderSourcesData(data.sources);
        _ctx.showToast("Source mise à jour.");
      } catch (err) {
        _ctx.showToast("Erreur : " + err.message);
      }
    });
  });

  // Live streaming sync triggers in Sources -> Sync tab
  document.querySelectorAll(".idx-trigger").forEach((btn) => {
    btn.addEventListener("click", () => runLiveIndexing(btn.dataset.indexMode));
  });

  // Automations & Scheduled Task Migration in Settings Modal
  $("btnSaveAutomation")?.addEventListener("click", saveAutomation);
  $("btnMigrateTask")?.addEventListener("click", migrateWindowsTaskSilent);
}

export function onViewActivated(viewName) {
  if (viewName === "briefing") loadBriefing(false);
  if (viewName === "graph") loadGraph($("graphQuery")?.value || "");
  if (viewName === "sources") loadSourcesData();
  if (viewName === "zotero") loadZoteroStats();
  if (viewName === "memory") loadMemories();
}

export function switchSourcesTab(tabName) {
  document.querySelectorAll(".src-tab").forEach((btn) => {
    const active = btn.dataset.tab === tabName;
    btn.classList.toggle("border-emerald-600", active);
    btn.classList.toggle("text-emerald-700", active);
    btn.classList.toggle("dark:text-emerald-400", active);
    btn.classList.toggle("border-transparent", !active);
    btn.classList.toggle("text-zinc-500", !active);
  });
  $("tabUpload")?.classList.toggle("hidden", tabName !== "upload");
  $("tabFolders")?.classList.toggle("hidden", tabName !== "folders");
  $("tabIndex")?.classList.toggle("hidden", tabName !== "index");
}

// --- Briefing & Outlook Drafts ---

export async function loadBriefing(refresh = true) {
  const box = $("hubBriefingContent");
  if (!box) return;
  box.innerHTML = `<span class="text-zinc-400">Génération du briefing (mails + agenda Outlook)…</span>`;
  try {
    const resp = await fetch(`/api/briefing?refresh=${refresh ? 1 : 0}`);
    const b = await resp.json();
    if (!resp.ok) throw new Error(b.error || "Erreur briefing");

    // Also update Welcome Pulse Strip
    updateWelcomePulse(b);

    const meetingsHtml = (b.meetings || []).length
      ? b.meetings
          .slice(0, 8)
          .map(
            (m) =>
              `<li class="flex items-start justify-between gap-2 py-1 border-b border-zinc-200/50 dark:border-zinc-800/50 last:border-0">
                <span><strong class="text-zinc-900 dark:text-zinc-100">${escapeHtml(m.start)}</strong> — ${escapeHtml(m.subject)}${m.location ? ` <em class="text-zinc-500">(${escapeHtml(m.location)})</em>` : ""}</span>
                <button type="button" data-prep-topic="${escapeHtml(m.subject)}" class="prep-mtg-btn shrink-0 rounded-md border border-emerald-500/35 px-2 py-0.5 text-[10.5px] font-medium text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10 cursor-pointer">Préparer</button>
              </li>`
          )
          .join("")
      : `<li class="text-zinc-400">Aucune réunion détectée (${escapeHtml(b.calendar_status)}).</li>`;

    const actionsHtml = (b.action_mails || []).length
      ? b.action_mails
          .slice(0, 12)
          .map(
            (m) =>
              `<li class="flex items-center justify-between gap-2 py-1.5 border-b border-zinc-200/50 dark:border-zinc-800/50 last:border-0">
                <div class="min-w-0">
                  <div class="font-medium text-zinc-900 dark:text-zinc-100 truncate">${escapeHtml(m.subject)}</div>
                  <div class="text-[11px] text-zinc-500">${escapeHtml((m.received || "").slice(0, 16))} · ${escapeHtml(m.from)} · signaux : <code>${escapeHtml((m.action_signals || []).join(", "))}</code></div>
                </div>
                <button type="button" data-reply-to="${escapeHtml(m.from)}" data-reply-subj="${escapeHtml(m.subject)}" class="prefill-draft shrink-0 rounded-lg border border-emerald-500/40 px-2.5 py-1 text-[11px] font-medium text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10 cursor-pointer">Répondre</button>
              </li>`
          )
          .join("")
      : `<li class="text-zinc-400">Aucun mail demandant d'action sur les ${b.days_back} derniers jours.</li>`;

    box.innerHTML = `
      <div class="flex flex-wrap gap-2 text-[11px]">
        <span class="rounded-full bg-emerald-500/15 px-3 py-1 font-semibold text-emerald-700 dark:text-emerald-300">${b.meetings_count} réunion(s)</span>
        <span class="rounded-full bg-amber-500/15 px-3 py-1 font-semibold text-amber-700 dark:text-amber-300">${b.action_mails_count} mail(s) à traiter</span>
        <span class="rounded-full bg-zinc-500/15 px-3 py-1 text-zinc-600 dark:text-zinc-300">${b.recent_mails_count} mails reçus (${b.days_back}j)</span>
      </div>
      <div class="space-y-1.5"><div class="font-semibold text-zinc-900 dark:text-zinc-100">Agenda à venir</div><ul>${meetingsHtml}</ul></div>
      <div class="space-y-1.5"><div class="font-semibold text-zinc-900 dark:text-zinc-100">Mails demandant une action</div><ul>${actionsHtml}</ul></div>
    `;

    box.querySelectorAll(".prefill-draft").forEach((btn) => {
      btn.addEventListener("click", () => {
        const rawFrom = btn.dataset.replyTo || "";
        const m = rawFrom.match(/<([^>]+)>/);
        $("draftTo").value = m ? m[1] : rawFrom;
        const subj = btn.dataset.replySubj || "";
        $("draftSubject").value = subj.toLowerCase().startsWith("re:") ? subj : `RE: ${subj}`;
        $("draftBody").focus();
      });
    });

    box.querySelectorAll(".prep-mtg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        _ctx.switchView("chat");
        _ctx.sendQuery(`/prep ${btn.dataset.prepTopic || ""}`);
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="text-rose-500">${escapeHtml(err.message)}</div>`;
  }
}

export async function loadWelcomePulse() {
  try {
    const resp = await fetch("/api/briefing?refresh=0");
    if (!resp.ok) return;
    const b = await resp.json();
    updateWelcomePulse(b);
  } catch {}
}

function updateWelcomePulse(b) {
  const strip = $("welcomePulseStrip");
  if (!strip || !b) return;
  const mtgs = b.meetings_count || 0;
  const acts = b.action_mails_count || 0;
  if (mtgs === 0 && acts === 0) return;
  $("pulseMeetings").textContent = `${mtgs} réunion(s) cette semaine`;
  $("pulseActions").textContent = `${acts} mail(s) à traiter`;
  strip.classList.remove("hidden");
  strip.classList.add("flex");
}

export async function saveOutlookDraft() {
  const to = ($("draftTo")?.value || "").trim();
  const subject = ($("draftSubject")?.value || "").trim();
  const body = ($("draftBody")?.value || "").trim();
  const open_window = Boolean($("draftOpenWindow")?.checked);
  if (!to || !body) {
    _ctx.showToast("Précisez un destinataire et un message.");
    return;
  }
  try {
    const resp = await fetch("/api/outlook/draft", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ to, subject, body, open_window }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "Erreur création brouillon");
    _ctx.showToast("Brouillon enregistré dans Outlook (non envoyé).");
  } catch (err) {
    _ctx.showToast("Erreur : " + err.message);
  }
}

export function openDraftEditorWithText(rawMarkdown) {
  const toMatch = rawMarkdown.match(/\*\*À\s*:\*\*\s*(.+)/i) || rawMarkdown.match(/^À\s*:\s*(.+)/im);
  const subjMatch = rawMarkdown.match(/\*\*Objet\s*:\*\*\s*(.+)/i) || rawMarkdown.match(/^Objet\s*:\s*(.+)/im);
  const cleanedBody = rawMarkdown
    .replace(/^\*\*À\s*:\*\*.*$/gim, "")
    .replace(/^\*\*Objet\s*:\*\*.*$/gim, "")
    .replace(/^À\s*:.*$/gim, "")
    .replace(/^Objet\s*:.*$/gim, "")
    .trim();
  _ctx.switchView("briefing");
  if ($("draftTo") && toMatch) $("draftTo").value = toMatch[1].replace(/[*`<>]/g, "").trim();
  if ($("draftSubject") && subjMatch) $("draftSubject").value = subjMatch[1].replace(/[*`]/g, "").trim();
  if ($("draftBody")) {
    $("draftBody").value = cleanedBody;
    $("draftBody").scrollIntoView({ behavior: "smooth", block: "center" });
    $("draftBody").focus();
  }
  _ctx.showToast("Brouillon pré-rempli — relisez et cliquez sur « Enregistrer dans Brouillons ».");
}

// --- Interactive LightRAG Knowledge Graph & Versions ---

export async function loadGraph(entity) {
  const box = $("hubGraphResults");
  const visualBox = $("interactiveGraphBox");
  if (!box) return;
  box.innerHTML = `<span class="text-zinc-400">Lecture du graphe SQLite…</span>`;
  try {
    const [respText, respVis] = await Promise.all([
      fetch(`/api/graph?entity=${encodeURIComponent(entity || "")}`),
      fetch(`/api/graph/visual?entity=${encodeURIComponent(entity || "")}&limit=55`),
    ]);
    const g = await respText.json();
    const vis = await respVis.json();

    if (visualBox) {
      renderInteractiveGraph(visualBox, vis, {
        onSelectNode: (label) => {
          if ($("graphQuery")) $("graphQuery").value = label;
          loadGraph(label);
        },
        onAskNode: (label) => {
          _ctx.switchView("chat");
          _ctx.sendQuery(`/graphe ${label}`);
        },
      });
    }

    if (!respText.ok) throw new Error(g.error || "Erreur graphe");
    if (!entity) {
      const renderPills = (arr) =>
        (arr || [])
          .map(
            (n) =>
              `<button type="button" data-gnode="${escapeHtml(n.label)}" class="graph-pill rounded-full border border-zinc-300 dark:border-zinc-700 hover:border-emerald-500 px-2.5 py-0.5 text-[11px] cursor-pointer transition">${escapeHtml(n.label)} <span class="text-zinc-400">(${n.weight})</span></button>`
          )
          .join(" ");
      box.innerHTML = `
        <div class="text-[11px] text-zinc-500"><strong>${g.total_nodes || 0}</strong> nœuds · <strong>${g.total_edges || 0}</strong> relations</div>
        <div><div class="font-semibold mb-1.5 text-zinc-800 dark:text-zinc-200">Projets</div><div class="flex flex-wrap gap-1.5">${renderPills(g.projects)}</div></div>
        <div><div class="font-semibold mb-1.5 text-zinc-800 dark:text-zinc-200">Principaux interlocuteurs</div><div class="flex flex-wrap gap-1.5">${renderPills(g.people)}</div></div>
        <div><div class="font-semibold mb-1.5 text-zinc-800 dark:text-zinc-200">Organisations / domaines</div><div class="flex flex-wrap gap-1.5">${renderPills(g.organizations)}</div></div>
      `;
    } else {
      const nbs = g.neighbors || {};
      const sections = Object.entries(nbs)
        .map(
          ([kind, items]) => `
        <div>
          <div class="font-semibold uppercase text-[10.5px] text-zinc-500 mb-1">${escapeHtml(kind)} (${items.length})</div>
          <ul class="space-y-0.5">${items
            .slice(0, 12)
            .map(
              (it) =>
                `<li>• <strong>${escapeHtml(it.label)}</strong> <span class="text-zinc-400">[${escapeHtml(it.relation)}${it.last_date ? ` · ${escapeHtml(it.last_date)}` : ""}]</span></li>`
            )
            .join("")}</ul>
        </div>`
        )
        .join("");
      box.innerHTML = sections || `<div class="text-zinc-400">Aucune relation trouvée pour « ${escapeHtml(entity)} ».</div>`;
    }
    box.querySelectorAll(".graph-pill").forEach((p) => {
      p.addEventListener("click", () => {
        if ($("graphQuery")) $("graphQuery").value = p.dataset.gnode;
        loadGraph(p.dataset.gnode);
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="text-rose-500">${escapeHtml(err.message)}</div>`;
  }
}

export async function loadVersions() {
  const box = $("hubVersionsResults");
  if (!box) return;
  const q = ($("graphQuery")?.value || "").trim();
  box.innerHTML = "Analyse des versions…";
  try {
    const resp = await fetch(`/api/versions?query=${encodeURIComponent(q)}`);
    const data = await resp.json();
    if (!data.version_groups?.length) {
      box.innerHTML = `<span class="text-zinc-400">Aucun groupe de versions multiples détecté.</span>`;
      return;
    }
    box.innerHTML = data.version_groups
      .slice(0, 15)
      .map(
        (g) => `
      <div class="rounded-xl border border-zinc-200 dark:border-zinc-800 px-3 py-2 flex items-center justify-between gap-2">
        <div class="min-w-0">
          <div class="truncate"><span class="text-emerald-600 dark:text-emerald-400 font-semibold">Dernière :</span> ${escapeHtml(g.latest.file_name)} <span class="text-zinc-400">(${escapeHtml(g.latest.date_iso)} · ${escapeHtml(g.latest.project)})</span></div>
          <div class="text-[11px] text-zinc-500 truncate">Anciennes (${g.older_versions.length}) : ${g.older_versions.slice(0, 3).map((o) => `${escapeHtml(o.file_name)} (${escapeHtml(o.date_iso)})`).join(", ")}</div>
        </div>
        <button type="button" data-open-ver="${escapeHtml(g.latest.file_path)}" class="open-ver-btn shrink-0 rounded-lg border border-emerald-500/35 px-2.5 py-1 text-[11px] text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10 cursor-pointer">Ouvrir</button>
      </div>`
      )
      .join("");
    box.querySelectorAll(".open-ver-btn").forEach((b) => {
      b.addEventListener("click", () => _ctx.openLocalFile(b.dataset.openVer, false));
    });
  } catch (err) {
    box.innerHTML = `<span class="text-rose-500">${escapeHtml(err.message)}</span>`;
  }
}

// --- Zotero ---

export async function loadZoteroStats() {
  const el = $("hubZoteroStats");
  if (!el) return;
  try {
    const resp = await fetch("/api/zotero/stats");
    const s = await resp.json();
    if (!s.available) {
      el.textContent = s.reason || "Base Zotero non détectée.";
      return;
    }
    el.innerHTML = `Base Zotero connectée (lecture seule) : <strong>${s.total_references.toLocaleString("fr-FR")}</strong> références · <strong>${s.total_pdf_attachments.toLocaleString("fr-FR")}</strong> PDF · <strong>${s.collections_count}</strong> collections.`;
  } catch (err) {
    el.textContent = "Erreur Zotero : " + err.message;
  }
}

async function runZoteroSearch() {
  const q = ($("zoteroQuery")?.value || "").trim();
  const box = $("hubZoteroResults");
  if (!q || !box) return;
  box.innerHTML = `<span class="text-zinc-400">Recherche dans Zotero…</span>`;
  try {
    const resp = await fetch("/api/zotero/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q, limit: 15 }),
    });
    const data = await resp.json();
    if (!data.available) throw new Error(data.reason || "Zotero indisponible");
    if (!data.results.length) {
      box.innerHTML = `<div class="text-zinc-400">Aucune référence trouvée pour « ${escapeHtml(q)} ».</div>`;
      return;
    }
    box.innerHTML = data.results
      .map(
        (r) => `
      <div class="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/70 p-4 space-y-1.5">
        <div class="font-semibold text-sm text-zinc-900 dark:text-zinc-100">${escapeHtml(r.title)} ${r.year ? `<span class="text-emerald-600 dark:text-emerald-400">(${r.year})</span>` : ""}</div>
        <div class="text-[11px] text-zinc-500">${escapeHtml((r.authors || []).slice(0, 4).join(" ; "))}${r.journal ? ` · <em>${escapeHtml(r.journal)}</em>` : ""}${r.doi ? ` · DOI: ${escapeHtml(r.doi)}` : ""}</div>
        ${r.abstract ? `<p class="text-[11.5px] text-zinc-600 dark:text-zinc-400 line-clamp-2">${escapeHtml(r.abstract)}</p>` : ""}
        <div class="flex items-center gap-2 pt-1">
          ${(r.pdf_paths || []).length ? `<button type="button" data-open-pdf="${escapeHtml(r.pdf_paths[0])}" class="zotero-pdf-btn rounded-lg border border-emerald-500/40 px-2.5 py-1 text-[11px] font-medium text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10 cursor-pointer">Ouvrir le PDF local</button>` : ""}
          <button type="button" data-ask-zotero="${escapeHtml(r.title)}" class="zotero-ask-btn rounded-lg border border-zinc-300 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium hover:bg-zinc-100 dark:hover:bg-zinc-800 cursor-pointer">Croiser dans le chat</button>
        </div>
      </div>`
      )
      .join("");
    box.querySelectorAll(".zotero-pdf-btn").forEach((b) => {
      b.addEventListener("click", () => _ctx.openLocalFile(b.dataset.openPdf, false));
    });
    box.querySelectorAll(".zotero-ask-btn").forEach((b) => {
      b.addEventListener("click", () => {
        _ctx.switchView("chat");
        _ctx.sendQuery(`/zotero ${b.dataset.askZotero}`);
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="text-rose-500">${escapeHtml(err.message)}</div>`;
  }
}

// --- Memory ---

export async function loadMemories() {
  const box = $("hubMemoryList");
  if (!box) return;
  try {
    const resp = await fetch("/api/memory");
    const data = await resp.json();
    if (!data.memories?.length) {
      box.innerHTML = `<div class="rounded-xl border border-zinc-200 dark:border-zinc-800 p-4 text-zinc-400">Aucun souvenir enregistré. Ajoutez une préférence, décision ou règle ci-dessus.</div>`;
      return;
    }
    box.innerHTML = data.memories
      .map(
        (m) => `
      <div class="flex items-start justify-between gap-2 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/70 p-3">
        <div>
          <span class="rounded-md bg-emerald-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase text-emerald-700 dark:text-emerald-300">${escapeHtml(m.category)}</span>
          ${m.project ? `<span class="ml-1 rounded-md bg-zinc-500/15 px-2 py-0.5 text-[10px] text-zinc-600 dark:text-zinc-300">${escapeHtml(m.project)}</span>` : ""}
          <div class="mt-1.5 text-zinc-800 dark:text-zinc-200">${escapeHtml(m.content)}</div>
        </div>
        <button type="button" data-del-mem="${escapeHtml(m.id)}" class="del-mem-btn text-zinc-400 hover:text-rose-500 px-1.5 cursor-pointer" title="Supprimer">✕</button>
      </div>`
      )
      .join("");
    box.querySelectorAll(".del-mem-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        await fetch(`/api/memory/${encodeURIComponent(b.dataset.delMem)}`, { method: "DELETE" });
        _ctx.showToast("Souvenir supprimé.");
        loadMemories();
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="text-rose-500">${escapeHtml(err.message)}</div>`;
  }
}

async function addMemory() {
  const content = ($("memContent")?.value || "").trim();
  const category = $("memCategory")?.value || "general";
  const project = ($("memProject")?.value || "").trim();
  if (!content) return;
  const resp = await fetch("/api/memory", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, category, project }),
  });
  if (resp.ok) {
    $("memContent").value = "";
    _ctx.showToast("Souvenir enregistré.");
    loadMemories();
  }
}

// --- Sources & Live Indexing ---

export async function loadSourcesData() {
  try {
    const resp = await fetch("/api/sources");
    const data = await resp.json();
    renderSourcesData(data);
  } catch (err) {
    _ctx.showToast("Impossible de charger les sources : " + err.message);
  }
}

function renderSourcesData(data) {
  if (!data) return;
  if ($("manualFilesCount")) $("manualFilesCount").textContent = data.manual_files_count || 0;
  const mfList = $("manualFilesList");
  if (mfList) {
    mfList.innerHTML = !data.manual_files?.length
      ? `<div class="p-3 text-zinc-400">Aucun document importé manuellement.</div>`
      : data.manual_files
          .map(
            (f) => `
        <div class="flex items-center justify-between gap-2 px-3 py-2">
          <div class="min-w-0 flex-1">
            <div class="font-medium text-zinc-800 dark:text-zinc-200 truncate">${escapeHtml(f.name)}</div>
            <div class="text-[11px] text-zinc-500">${escapeHtml(f.folder)} · ${f.size_kb} Ko</div>
          </div>
          <div class="flex items-center gap-1.5 shrink-0">
            <button type="button" class="rounded-md border border-zinc-200 dark:border-zinc-700 px-2 py-0.5 text-[11px] hover:bg-zinc-100 dark:hover:bg-zinc-800 cursor-pointer" data-manual-open="${escapeHtml(f.file_path)}">Ouvrir</button>
            <button type="button" class="rounded-md border border-rose-500/30 text-rose-500 hover:bg-rose-500/10 px-2 py-0.5 text-[11px] cursor-pointer" data-manual-del="${escapeHtml(f.file_path)}">Suppr.</button>
          </div>
        </div>`
          )
          .join("");
  }

  const dList = $("directDirsList");
  if (dList) {
    dList.innerHTML = (data.direct_dirs || [])
      .map(
        (d) => `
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
      </div>`
      )
      .join("");
  }

  const mList = $("mirrorDirsList");
  if (mList) {
    mList.innerHTML = !data.mirror_sources?.length
      ? `<div class="p-3 text-zinc-400">Aucune entrée dans Sources.txt.</div>`
      : data.mirror_sources
          .map(
            (s) => `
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
        </div>`
          )
          .join("");
  }
}

async function handleSourcesUpload(fileList) {
  const form = new FormData();
  form.append("project_folder", ($("uploadProjectInput")?.value || "").trim());
  for (const f of fileList) form.append("files", f);
  _ctx.showToast(`Import de ${fileList.length} fichier(s)…`);
  try {
    const resp = await fetch("/api/sources/upload", { method: "POST", body: form });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "Erreur import");
    if (data.sources) renderSourcesData(data.sources);
    const count = (data.uploaded || []).length;
    _ctx.showToast(`${count} fichier(s) importé(s).`);
    if ($("uploadAutoIndex")?.checked && count > 0) {
      _ctx.triggerBackgroundSync("quick");
    }
  } catch (err) {
    _ctx.showToast("Échec import : " + err.message);
  }
}

export async function runLiveIndexing(mode = "quick") {
  const box = $("indexProgressBox");
  const label = $("indexProgressLabel");
  const pctEl = $("indexProgressPct");
  const bar = $("indexProgressBar");
  const counters = $("indexProgressCounters");
  const logEl = $("indexLogOutput");
  if (!box) return;

  box.classList.remove("hidden");
  label.textContent = mode === "full" ? "Synchro complète silencieuse en cours…" : "Indexation Qdrant en cours…";
  pctEl.textContent = "…";
  bar.style.width = "10%";
  counters.innerHTML = "";
  logEl.textContent = "";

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
            pctEl.textContent = `${pct} %`;
            bar.style.width = `${pct}%`;
          }
          if (payload.added != null) {
            counters.innerHTML = `<span>+${payload.added} ajouté(s)</span><span>↻ ${payload.updated} maj</span><span>↷ ${payload.skipped} inchangé(s)</span>`;
          }
          if (payload.file_name && payload.message) appendLog(payload.message);
        } else if (evtName === "log") {
          appendLog(payload.line || "");
        } else if (evtName === "error") {
          appendLog("ERREUR : " + (payload.message || "Inconnue"));
          _ctx.showToast("Erreur synchro : " + payload.message);
        } else if (evtName === "done") {
          bar.style.width = "100%";
          pctEl.textContent = payload.status === "ok" ? "100 %" : "Interrompu";
          if (payload.index_sync) {
            const s = payload.index_sync;
            label.textContent = `Terminé en ${s.elapsed_seconds} s (${s.total_indexed_files} fichiers)`;
            appendLog(`✓ Terminé : +${s.files_added} ajout(s), ${s.files_updated} maj, ${s.files_deleted} suppression(s).`);
          }
          _ctx.showToast("Synchronisation terminée.");
          await _ctx.refreshStats();
        }
      }
    }
  } catch (err) {
    appendLog("ERREUR : " + err.message);
    _ctx.showToast("Échec synchro : " + err.message);
  }
}

// --- Automations & Diagnostics inside Settings Modal ---

export async function loadAutomationsAndDiagnostics() {
  try {
    const [aResp, dResp] = await Promise.all([fetch("/api/automation"), fetch("/api/system/diagnostics")]);
    const st = await aResp.json();
    const diag = await dResp.json();

    if ($("autoWatcherToggle")) $("autoWatcherToggle").checked = Boolean(st.watcher_enabled);
    if ($("autoOutlookPoll")) $("autoOutlookPoll").value = String(st.outlook_poll_minutes || 0);
    if ($("autoFullSync")) $("autoFullSync").value = String(st.full_sync_minutes || 0);

    const evBox = $("hubAutoEvents");
    if (evBox) {
      evBox.innerHTML = (st.recent_events || []).length
        ? st.recent_events.slice(0, 8).map((e) => `<div>[${escapeHtml((e.ts || "").slice(11, 19))}] ${escapeHtml(e.message)}</div>`).join("")
        : `<div>Aucun événement récent.</div>`;
    }

    const tasksEl = $("scheduledTasksList");
    if (tasksEl) {
      const tasks = diag?.scheduled_tasks?.tasks || [];
      if (!tasks.length) {
        tasksEl.innerHTML = `<span class="text-zinc-500">Aucune tâche planifiée détectée. Cliquez sur « Configurer en mode silencieux » pour en créer une sans popup.</span>`;
      } else {
        tasksEl.innerHTML = tasks
          .map(
            (t) =>
              `<div class="flex items-center justify-between gap-2 py-1">
                <span class="truncate">${escapeHtml(t.Name)} (${escapeHtml(t.State)})</span>
                <span class="shrink-0 px-2 py-0.5 rounded-full text-[10px] font-semibold ${t.is_silent ? "bg-emerald-500/15 text-emerald-600 dark:text-emerald-400" : "bg-amber-500/15 text-amber-600 dark:text-amber-400"}">${t.is_silent ? "Silencieux (0 popup)" : "PowerShell (popup !)"}</span>
              </div>`
          )
          .join("");
      }
    }

    const diagBox = $("diagnosticsBox");
    if (diagBox) {
      const cards = [
        { k: "Moteur Qdrant", v: diag.qdrant_mode === "server" ? "Natif Rust (0 verrou)" : "Embarqué", ok: true },
        { k: "Embedders CPU", v: diag.embedder_ready ? "Préchargés (prêt)" : "Chargement…", ok: diag.embedder_ready },
        { k: "Stockage data/", v: `${diag.data_size_mb} Mo`, ok: true },
        { k: "Journal synchro", v: `${diag.sync_log_kb} Ko`, ok: true },
        { k: "OCR PDF (RapidOCR)", v: diag.enable_pdf_ocr ? "Activé" : "Désactivé", ok: diag.enable_pdf_ocr },
        { k: "Zotero local", v: diag.zotero_available ? "Connecté" : "Non détecté", ok: diag.zotero_available },
      ];
      diagBox.innerHTML = cards
        .map(
          (c) => `
        <div class="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950/60 p-3">
          <div class="text-[10.5px] text-zinc-500">${escapeHtml(c.k)}</div>
          <div class="mt-1 font-semibold text-xs ${c.ok ? "text-zinc-900 dark:text-zinc-100" : "text-amber-600 dark:text-amber-400"}">${escapeHtml(c.v)}</div>
        </div>`
        )
        .join("");
    }
  } catch {}
}

async function saveAutomation() {
  const watcher_enabled = Boolean($("autoWatcherToggle")?.checked);
  const outlook_poll_minutes = Number($("autoOutlookPoll")?.value || 0);
  const full_sync_minutes = Number($("autoFullSync")?.value || 0);
  const resp = await fetch("/api/automation", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ watcher_enabled, outlook_poll_minutes, full_sync_minutes }),
  });
  if (resp.ok) {
    _ctx.showToast("Automations mises à jour.");
    loadAutomationsAndDiagnostics();
  }
}

async function migrateWindowsTaskSilent() {
  const btn = $("btnMigrateTask");
  if (btn) btn.disabled = true;
  try {
    const resp = await fetch("/api/system/migrate-task", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ interval_minutes: 60 }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.message || data.error || "Erreur migration");
    _ctx.showToast(data.message || "Tâche Windows migrée en mode 100 % silencieux !");
    loadAutomationsAndDiagnostics();
  } catch (err) {
    _ctx.showToast("Erreur : " + err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}
