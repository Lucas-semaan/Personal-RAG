/* 1-click Gemini & multi-provider Model Picker popover directly inside the chat composer. */

import { escapeHtml } from "./markdown.js";
import { icon } from "./icons.js";

const TIER_BADGES = {
  auto: { label: "Auto", cls: "bg-[#628d17]/18 text-[#4b6e10] dark:text-[#eaf066]" },
  fast: { label: "Rapide", cls: "bg-[#67a5db]/18 text-[#2e6da4] dark:text-[#67a5db]" },
  balanced: { label: "Équilibré", cls: "bg-[#e7c275]/22 text-[#8c6414] dark:text-[#e7c275]" },
  deep: { label: "Approfondi", cls: "bg-[#ee8c00]/18 text-[#b46800] dark:text-[#ee8c00]" },
  local: { label: "Local", cls: "bg-[#628d17]/18 text-[#4b6e10] dark:text-[#eaf066]" },
  custom: { label: "Perso", cls: "bg-zinc-500/15 text-zinc-600 dark:text-zinc-300" },
};

export function getActiveModelDisplay(providersData) {
  if (!providersData) return { providerLabel: "IA", modelLabel: "Auto", available: true };
  const active = providersData.providers.find((p) => p.id === providersData.active_provider) || providersData.providers[0];
  if (!active) return { providerLabel: "IA", modelLabel: "Auto", available: false };
  const rawModel = providersData.active_model || active.selected_model || "auto";
  const found = (active.models || []).find((m) => m.id === rawModel);
  const modelLabel = found ? found.label : (rawModel === "auto" || rawModel === "default" ? "Auto" : rawModel);
  return {
    providerId: active.id,
    providerLabel: active.short_label,
    modelId: rawModel,
    modelLabel,
    available: active.available,
    supportsVision: !!active.supports_vision,
  };
}

export function renderModelPickerPopover(popoverEl, providersData, { onPick, onOpenSettings, filter = "" } = {}) {
  if (!popoverEl || !providersData) return;
  const q = filter.trim().toLowerCase();

  const sections = providersData.providers
    .map((p) => {
      const models = (p.models || []).filter((m) => {
        if (!q) return true;
        return (
          p.label.toLowerCase().includes(q) ||
          m.label.toLowerCase().includes(q) ||
          m.id.toLowerCase().includes(q) ||
          (m.desc || "").toLowerCase().includes(q)
        );
      });
      if (!models.length && q) return "";

      const itemsHtml = models.length
        ? models
            .map((m) => {
              const isSelected = p.id === providersData.active_provider && m.id === providersData.active_model;
              const tb = TIER_BADGES[m.tier] || null;
              return `
                <button type="button" data-pick-provider="${escapeHtml(p.id)}" data-pick-model="${escapeHtml(m.id)}"
                  class="w-full text-left flex items-center justify-between gap-2 rounded-xl px-2.5 py-2 text-xs transition cursor-pointer ${
                    isSelected
                      ? "bg-[#628d17]/18 text-[#4b6e10] dark:text-[#eaf066] ring-1 ring-[#628d17]/40 dark:ring-[#eaf066]/30"
                      : "hover:bg-zinc-100 dark:hover:bg-obsidian-800/80 text-[#2a2a2a] dark:text-zinc-200"
                  }">
                  <div class="min-w-0 flex-1">
                    <div class="flex items-center gap-1.5">
                      <span class="font-medium truncate">${escapeHtml(m.label)}</span>
                      ${tb ? `<span class="px-1.5 py-0.2 rounded-md text-[10px] font-semibold ${tb.cls}">${tb.label}</span>` : ""}
                      ${m.vision ? `<span class="px-1.5 py-0.2 rounded-md text-[10px] font-medium bg-[#67a5db]/18 text-[#67a5db]">Vision</span>` : ""}
                    </div>
                    ${m.desc ? `<div class="text-[11px] text-zinc-500 dark:text-zinc-400 truncate mt-0.5">${escapeHtml(m.desc)}</div>` : ""}
                  </div>
                  ${isSelected ? `<span class="text-[#628d17] dark:text-[#eaf066]">${icon("check", "w-3.5 h-3.5")}</span>` : ""}
                </button>`;
            })
            .join("")
        : `<div class="px-2.5 py-1.5 text-[11px] text-zinc-400 italic">${escapeHtml(p.status_text)}</div>`;

      return `
        <div class="space-y-1">
          <div class="flex items-center justify-between px-2 pt-1.5">
            <span class="text-[10.5px] font-semibold uppercase tracking-wider text-zinc-400 dark:text-zinc-500">${escapeHtml(p.label)}</span>
            <span class="inline-flex items-center gap-1 text-[10px] ${p.available ? "text-emerald-600 dark:text-emerald-400" : "text-amber-500"}">
              <span class="h-1.5 w-1.5 rounded-full ${p.available ? "bg-emerald-500" : "bg-amber-400"}"></span>
              ${p.available ? "Prêt" : "Config"}
            </span>
          </div>
          <div class="space-y-0.5">${itemsHtml}</div>
        </div>`;
    })
    .filter(Boolean)
    .join("");

  popoverEl.innerHTML = `
    <div class="p-2.5 border-b border-zinc-200/80 dark:border-zinc-800 flex items-center gap-2">
      <span class="text-zinc-400">${icon("search", "w-3.5 h-3.5")}</span>
      <input id="modelPickerSearch" type="text" value="${escapeHtml(filter)}" placeholder="Filtrer un modèle (Gemini, Claude, Ollama…)" class="flex-1 bg-transparent text-xs outline-none text-zinc-800 dark:text-zinc-100 placeholder:text-zinc-400" />
    </div>
    <div class="max-h-80 overflow-y-auto p-2 space-y-2.5">${sections || '<div class="p-4 text-center text-xs text-zinc-400">Aucun modèle correspondant.</div>'}</div>
    <div class="p-2 border-t border-zinc-200/80 dark:border-zinc-800 bg-zinc-50/80 dark:bg-zinc-950/60 flex items-center justify-between">
      <span class="text-[10.5px] text-zinc-400">Changement instantané</span>
      <button type="button" id="btnModelPickerSettings" class="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium text-emerald-700 dark:text-emerald-400 hover:bg-emerald-500/10 cursor-pointer">
        ${icon("settings", "w-3.5 h-3.5")}
        <span>Clés API &amp; fournisseurs…</span>
      </button>
    </div>`;

  const searchInput = popoverEl.querySelector("#modelPickerSearch");
  searchInput?.addEventListener("input", (e) => {
    renderModelPickerPopover(popoverEl, providersData, { onPick, onOpenSettings, filter: e.target.value });
    const nextInput = popoverEl.querySelector("#modelPickerSearch");
    if (nextInput) {
      nextInput.focus();
      nextInput.setSelectionRange(nextInput.value.length, nextInput.value.length);
    }
  });

  popoverEl.querySelectorAll("[data-pick-provider]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (onPick) onPick(btn.dataset.pickProvider, btn.dataset.pickModel);
    });
  });

  popoverEl.querySelector("#btnModelPickerSettings")?.addEventListener("click", () => {
    if (onOpenSettings) onOpenSettings();
  });
}
