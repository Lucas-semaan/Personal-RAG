/* Connected Hub UI controller: Slash Skills bar, Briefing/Agenda/Drafts, Zotero, Graph/Versions, Memory, Automations */

const $h = (id) => document.getElementById(id);

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(msg) {
  const el = $h("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("opacity-0", "translate-y-2");
  el.classList.add("opacity-100", "translate-y-0");
  clearTimeout(window.__hubToastTimer);
  window.__hubToastTimer = setTimeout(() => {
    el.classList.add("opacity-0", "translate-y-2");
    el.classList.remove("opacity-100", "translate-y-0");
  }, 3000);
}

async function openFile(path) {
  const resp = await fetch("/api/open-file", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ file_path: path, reveal: false }),
  });
  const data = await resp.json();
  if (!resp.ok) toast(data.error || "Erreur ouverture");
  else toast("Ouverture du fichier…");
}

// --- Slash Skills Quick Bar ---

async function initSlashSkillsBar() {
  const bar = $h("slashSkillsBar");
  const input = $h("promptInput");
  if (!bar || !input) return;
  try {
    const resp = await fetch("/api/skills");
    const data = await resp.json();
    const skills = (data.skills || []).filter((s) => s.kind === "builtin");
    bar.innerHTML = skills
      .map(
        (s) =>
          `<button type="button" data-cmd="${esc(s.command)}" data-placeholder="${esc(s.placeholder)}" title="${esc(s.description)}" class="shrink-0 inline-flex items-center gap-1 rounded-full border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 hover:border-emerald-500/50 hover:text-emerald-700 dark:hover:text-emerald-300 px-2.5 py-0.5 text-zinc-600 dark:text-zinc-300 transition cursor-pointer">${esc(s.icon)} <span>${esc(s.command)}</span></button>`
      )
      .join("");
    bar.querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cmd = btn.dataset.cmd;
        input.value = cmd === "/brief" ? "/brief" : `${cmd} `;
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.focus();
      });
    });
  } catch {
    // Non-blocking
  }
}

// --- Hub Modal & Tabs ---

function openHubModal(defaultTab = "briefing") {
  const m = $h("hubModal");
  if (!m) return;
  m.classList.remove("hidden");
  m.classList.add("flex");
  switchHubTab(defaultTab);
}

function closeHubModal() {
  const m = $h("hubModal");
  if (!m) return;
  m.classList.add("hidden");
  m.classList.remove("flex");
}

function switchHubTab(tabName) {
  document.querySelectorAll(".hub-tab").forEach((btn) => {
    const active = btn.dataset.hubTab === tabName;
    btn.classList.toggle("bg-emerald-600", active);
    btn.classList.toggle("text-white", active);
    btn.classList.toggle("text-zinc-600", !active);
    btn.classList.toggle("dark:text-zinc-300", !active);
  });
  document.querySelectorAll("[data-hub-panel]").forEach((panel) => {
    panel.classList.toggle("hidden", panel.dataset.hubPanel !== tabName);
  });
  if (tabName === "briefing") loadBriefing(false);
  if (tabName === "zotero") loadZoteroStats();
  if (tabName === "graph") loadGraph("");
  if (tabName === "memory") loadMemories();
  if (tabName === "automation") loadAutomation();
}

// --- Tab 1: Briefing & Drafts ---

async function loadBriefing(refresh = true) {
  const box = $h("hubBriefingContent");
  if (!box) return;
  box.innerHTML = `<span class="text-zinc-400">Génération du briefing (mails + agenda Outlook)…</span>`;
  try {
    const resp = await fetch(`/api/briefing?refresh=${refresh ? 1 : 0}`);
    const b = await resp.json();
    if (!resp.ok) throw new Error(b.error || "Erreur briefing");
    const meetingsHtml = (b.meetings || []).length
      ? b.meetings
          .slice(0, 8)
          .map(
            (m) =>
              `<li class="flex items-start justify-between gap-2"><span><strong>${esc(m.start)}</strong> — ${esc(m.subject)}${m.location ? ` <em>(${esc(m.location)})</em>` : ""}</span></li>`
          )
          .join("")
      : `<li class="text-zinc-400">Aucune réunion détectée (${esc(b.calendar_status)}).</li>`;

    const actionsHtml = (b.action_mails || []).length
      ? b.action_mails
          .slice(0, 10)
          .map(
            (m) =>
              `<li class="flex items-center justify-between gap-2 py-1 border-b border-zinc-200/50 dark:border-zinc-800/60">
                <div class="min-w-0">
                  <div class="font-medium text-zinc-900 dark:text-zinc-100 truncate">${esc(m.subject)}</div>
                  <div class="text-[11px] text-zinc-500">${esc((m.received || "").slice(0, 16))} · ${esc(m.from)} · signaux : <code>${esc((m.action_signals || []).join(", "))}</code></div>
                </div>
                <button type="button" data-reply-to="${esc(m.from)}" data-reply-subj="${esc(m.subject)}" class="prefill-draft shrink-0 rounded-md border border-emerald-500/40 px-2 py-1 text-[11px] text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10 cursor-pointer">Répondre</button>
              </li>`
          )
          .join("")
      : `<li class="text-zinc-400">Aucun mail demandant d'action sur les ${b.days_back} derniers jours.</li>`;

    box.innerHTML = `
      <div class="flex flex-wrap gap-3 text-[11px]">
        <span class="rounded-full bg-emerald-500/15 px-2.5 py-0.5 font-semibold text-emerald-700 dark:text-emerald-300">${b.meetings_count} réunion(s)</span>
        <span class="rounded-full bg-amber-500/15 px-2.5 py-0.5 font-semibold text-amber-700 dark:text-amber-300">${b.action_mails_count} mail(s) avec action</span>
        <span class="rounded-full bg-zinc-500/15 px-2.5 py-0.5 text-zinc-600 dark:text-zinc-300">${b.recent_mails_count} mails reçus (${b.days_back}j)</span>
      </div>
      <div><div class="font-semibold mb-1">🗓️ Agenda à venir</div><ul class="space-y-1">${meetingsHtml}</ul></div>
      <div><div class="font-semibold mb-1">⚡ Mails à traiter</div><ul class="space-y-1">${actionsHtml}</ul></div>
    `;
    box.querySelectorAll(".prefill-draft").forEach((btn) => {
      btn.addEventListener("click", () => {
        const rawFrom = btn.dataset.replyTo || "";
        const m = rawFrom.match(/<([^>]+)>/);
        $h("draftTo").value = m ? m[1] : rawFrom;
        const subj = btn.dataset.replySubj || "";
        $h("draftSubject").value = subj.toLowerCase().startsWith("re:") ? subj : `RE: ${subj}`;
        $h("draftBody").focus();
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="text-rose-500">${esc(err.message)}</div>`;
  }
}

async function saveOutlookDraft() {
  const to = ($h("draftTo")?.value || "").trim();
  const subject = ($h("draftSubject")?.value || "").trim();
  const body = ($h("draftBody")?.value || "").trim();
  const open_window = Boolean($h("draftOpenWindow")?.checked);
  if (!to || !body) {
    toast("Précisez un destinataire et un message.");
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
    toast("Brouillon enregistré dans Outlook (non envoyé).");
  } catch (err) {
    toast("Erreur : " + err.message);
  }
}

// --- Tab 2: Zotero ---

async function loadZoteroStats() {
  const el = $h("hubZoteroStats");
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
  const q = ($h("zoteroQuery")?.value || "").trim();
  const box = $h("hubZoteroResults");
  if (!q || !box) return;
  box.innerHTML = `<span class="text-zinc-400">Recherche dans Zotero…</span>`;
  try {
    const resp = await fetch("/api/zotero/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q, limit: 12 }),
    });
    const data = await resp.json();
    if (!data.available) throw new Error(data.reason || "Zotero indisponible");
    if (!data.results.length) {
      box.innerHTML = `<div class="text-zinc-400">Aucune référence trouvée pour « ${esc(q)} ».</div>`;
      return;
    }
    box.innerHTML = data.results
      .map(
        (r) => `
      <div class="rounded-xl border border-zinc-200 dark:border-zinc-800 p-3 space-y-1">
        <div class="font-semibold text-zinc-900 dark:text-zinc-100">${esc(r.title)} ${r.year ? `<span class="text-emerald-600 dark:text-emerald-400">(${r.year})</span>` : ""}</div>
        <div class="text-[11px] text-zinc-500">${esc((r.authors || []).slice(0, 4).join(" ; "))}${r.journal ? ` · <em>${esc(r.journal)}</em>` : ""}${r.doi ? ` · DOI: ${esc(r.doi)}` : ""}</div>
        ${r.abstract ? `<p class="text-[11px] text-zinc-600 dark:text-zinc-400 line-clamp-2">${esc(r.abstract)}</p>` : ""}
        ${(r.pdf_paths || []).length ? `<button type="button" data-open-pdf="${esc(r.pdf_paths[0])}" class="zotero-pdf-btn mt-1 rounded-md border border-emerald-500/40 px-2 py-0.5 text-[11px] text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10 cursor-pointer">📄 Ouvrir PDF local</button>` : ""}
      </div>`
      )
      .join("");
    box.querySelectorAll(".zotero-pdf-btn").forEach((b) => {
      b.addEventListener("click", () => openFile(b.dataset.openPdf));
    });
  } catch (err) {
    box.innerHTML = `<div class="text-rose-500">${esc(err.message)}</div>`;
  }
}

// --- Tab 3: Knowledge Graph & Versions ---

async function loadGraph(entity) {
  const box = $h("hubGraphResults");
  if (!box) return;
  box.innerHTML = `<span class="text-zinc-400">Lecture du graphe SQLite…</span>`;
  try {
    const resp = await fetch(`/api/graph?entity=${encodeURIComponent(entity || "")}`);
    const g = await resp.json();
    if (!resp.ok) throw new Error(g.error || "Erreur graphe");
    if (!entity) {
      const renderPills = (arr) =>
        (arr || [])
          .map(
            (n) =>
              `<button type="button" data-gnode="${esc(n.label)}" class="graph-pill rounded-full border border-zinc-300 dark:border-zinc-700 hover:border-emerald-500 px-2.5 py-0.5 text-[11px] cursor-pointer">${esc(n.label)} <span class="text-zinc-400">(${n.weight})</span></button>`
          )
          .join(" ");
      box.innerHTML = `
        <div class="text-[11px] text-zinc-500"><strong>${g.total_nodes || 0}</strong> nœuds · <strong>${g.total_edges || 0}</strong> relations</div>
        <div><div class="font-semibold mb-1">Projets</div><div class="flex flex-wrap gap-1.5">${renderPills(g.projects)}</div></div>
        <div><div class="font-semibold mb-1">Principaux interlocuteurs</div><div class="flex flex-wrap gap-1.5">${renderPills(g.people)}</div></div>
        <div><div class="font-semibold mb-1">Organisations / domaines</div><div class="flex flex-wrap gap-1.5">${renderPills(g.organizations)}</div></div>
      `;
    } else {
      const nbs = g.neighbors || {};
      const sections = Object.entries(nbs)
        .map(
          ([kind, items]) => `
        <div>
          <div class="font-semibold uppercase text-[10.5px] text-zinc-500 mb-1">${esc(kind)} (${items.length})</div>
          <ul class="space-y-0.5">${items
            .slice(0, 10)
            .map(
              (it) =>
                `<li>• <strong>${esc(it.label)}</strong> <span class="text-zinc-400">[${esc(it.relation)}${it.last_date ? ` · ${esc(it.last_date)}` : ""}]</span></li>`
            )
            .join("")}</ul>
        </div>`
        )
        .join("");
      box.innerHTML = sections || `<div class="text-zinc-400">Aucune relation trouvée pour « ${esc(entity)} ».</div>`;
    }
    box.querySelectorAll(".graph-pill").forEach((p) => {
      p.addEventListener("click", () => {
        $h("graphQuery").value = p.dataset.gnode;
        loadGraph(p.dataset.gnode);
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="text-rose-500">${esc(err.message)}</div>`;
  }
}

async function loadVersions() {
  const box = $h("hubVersionsResults");
  if (!box) return;
  const q = ($h("graphQuery")?.value || "").trim();
  box.innerHTML = "Analyse des versions…";
  try {
    const resp = await fetch(`/api/versions?query=${encodeURIComponent(q)}`);
    const data = await resp.json();
    if (!data.version_groups?.length) {
      box.innerHTML = `<span class="text-zinc-400">Aucun groupe de versions multiples détecté.</span>`;
      return;
    }
    box.innerHTML = data.version_groups
      .slice(0, 12)
      .map(
        (g) => `
      <div class="rounded-lg border border-zinc-200 dark:border-zinc-800 px-3 py-2">
        <div><span class="text-emerald-600 dark:text-emerald-400 font-semibold">Dernière :</span> ${esc(g.latest.file_name)} <span class="text-zinc-400">(${esc(g.latest.date_iso)} · ${esc(g.latest.project)})</span></div>
        <div class="text-[11px] text-zinc-500">Anciennes (${g.older_versions.length}) : ${g.older_versions.slice(0, 3).map((o) => `${esc(o.file_name)} (${esc(o.date_iso)})`).join(", ")}</div>
      </div>`
      )
      .join("");
  } catch (err) {
    box.innerHTML = `<span class="text-rose-500">${esc(err.message)}</span>`;
  }
}

// --- Tab 4: Memory ---

async function loadMemories() {
  const box = $h("hubMemoryList");
  if (!box) return;
  try {
    const resp = await fetch("/api/memory");
    const data = await resp.json();
    if (!data.memories?.length) {
      box.innerHTML = `<div class="text-zinc-400">Aucun souvenir enregistré. Ajoutez une préférence, décision ou règle ci-dessus.</div>`;
      return;
    }
    box.innerHTML = data.memories
      .map(
        (m) => `
      <div class="flex items-start justify-between gap-2 rounded-xl border border-zinc-200 dark:border-zinc-800 p-2.5">
        <div>
          <span class="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-emerald-700 dark:text-emerald-300">${esc(m.category)}</span>
          ${m.project ? `<span class="ml-1 rounded bg-zinc-500/15 px-1.5 py-0.5 text-[10px] text-zinc-600 dark:text-zinc-300">${esc(m.project)}</span>` : ""}
          <div class="mt-1 text-zinc-800 dark:text-zinc-200">${esc(m.content)}</div>
        </div>
        <button type="button" data-del-mem="${esc(m.id)}" class="del-mem-btn text-zinc-400 hover:text-rose-500 px-1.5 cursor-pointer" title="Supprimer">✕</button>
      </div>`
      )
      .join("");
    box.querySelectorAll(".del-mem-btn").forEach((b) => {
      b.addEventListener("click", async () => {
        await fetch(`/api/memory/${encodeURIComponent(b.dataset.delMem)}`, { method: "DELETE" });
        toast("Souvenir supprimé.");
        loadMemories();
      });
    });
  } catch (err) {
    box.innerHTML = `<div class="text-rose-500">${esc(err.message)}</div>`;
  }
}

async function addMemory() {
  const content = ($h("memContent")?.value || "").trim();
  const category = $h("memCategory")?.value || "general";
  const project = ($h("memProject")?.value || "").trim();
  if (!content) return;
  const resp = await fetch("/api/memory", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, category, project }),
  });
  if (resp.ok) {
    $h("memContent").value = "";
    toast("Souvenir enregistré.");
    loadMemories();
  }
}

// --- Tab 5: Automation ---

async function loadAutomation() {
  try {
    const resp = await fetch("/api/automation");
    const st = await resp.json();
    $h("autoWatcherToggle").checked = Boolean(st.watcher_enabled);
    $h("autoOutlookPoll").value = String(st.outlook_poll_minutes || 0);
    const evBox = $h("hubAutoEvents");
    if (evBox) {
      evBox.innerHTML = (st.recent_events || []).length
        ? st.recent_events.slice(0, 8).map((e) => `<div>[${esc((e.ts || "").slice(11, 19))}] ${esc(e.message)}</div>`).join("")
        : `<div>Aucun événement récent.</div>`;
    }
  } catch {
    // ignore
  }
}

async function saveAutomation() {
  const watcher_enabled = Boolean($h("autoWatcherToggle")?.checked);
  const outlook_poll_minutes = Number($h("autoOutlookPoll")?.value || 0);
  const resp = await fetch("/api/automation", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ watcher_enabled, outlook_poll_minutes }),
  });
  if (resp.ok) {
    toast("Automations mises à jour.");
    loadAutomation();
  }
}

// --- Bootstrap ---

document.addEventListener("DOMContentLoaded", () => {
  initSlashSkillsBar();
  $h("btnOpenHub")?.addEventListener("click", () => openHubModal("briefing"));
  $h("hubCloseBtn")?.addEventListener("click", closeHubModal);
  $h("hubModal")?.addEventListener("click", (e) => {
    if (e.target === $h("hubModal")) closeHubModal();
  });
  document.querySelectorAll(".hub-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchHubTab(btn.dataset.hubTab));
  });
  $h("btnRefreshBriefing")?.addEventListener("click", () => loadBriefing(true));
  $h("btnSaveDraft")?.addEventListener("click", saveOutlookDraft);
  $h("btnSearchZotero")?.addEventListener("click", runZoteroSearch);
  $h("zoteroQuery")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") runZoteroSearch();
  });
  $h("btnSearchGraph")?.addEventListener("click", () => loadGraph($h("graphQuery")?.value || ""));
  $h("graphQuery")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadGraph($h("graphQuery")?.value || "");
  });
  $h("btnRebuildGraph")?.addEventListener("click", async () => {
    const r = await fetch("/api/graph/rebuild", { method: "POST" });
    const d = await r.json();
    toast(`Graphe reconstruit (${d.total_nodes || 0} nœuds, ${d.elapsed_ms || 0} ms).`);
    loadGraph($h("graphQuery")?.value || "");
  });
  $h("btnCheckVersions")?.addEventListener("click", loadVersions);
  $h("btnAddMemory")?.addEventListener("click", addMemory);
  $h("btnSaveAutomation")?.addEventListener("click", saveAutomation);
});
