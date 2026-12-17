"""Briefings proactifs quotidiens : mails recents, detection d'actions/echeances, reunions Outlook & memoire."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .memory import list_memories
from .outlook_connectors import list_upcoming_meetings

logger = logging.getLogger(__name__)

_ACTION_PATTERNS = re.compile(
    r"\b("
    r"merci de|pourriez[- ]vous|peux[- ]tu|pouvez[- ]vous|relance|devis|valider|validation|"
    r"signer|signature|avant le|pour le \d|d['’]ici|echeance|deadline|urgent|action requise|"
    r"en attente de|retour attendu|merci d['’]avance|confirmer"
    r")\b",
    re.IGNORECASE,
)
_DATE_MENTION_RE = re.compile(
    r"\b(\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|\d{1,2}\s+(?:janvier|fevrier|février|mars|avril|mai|juin|juillet|aout|août|septembre|octobre|novembre|decembre|décembre))\b",
    re.IGNORECASE,
)
_EXCLUDED_MAIL_FOLDERS = {"elements_envoyes", "sent_items", "sent", "brouillons", "drafts"}


def _collect_recent_received_mails(settings: Settings, days_back: int) -> list[dict[str, Any]]:
    cutoff = (datetime.now() - timedelta(days=days_back)).strftime("%Y-%m-%d")
    collected: list[dict[str, Any]] = []

    for mail_root in settings.mails_dirs:
        outlook_dir = mail_root / "outlook"
        scan_root = outlook_dir if outlook_dir.exists() else mail_root
        if not scan_root.exists():
            continue
        for root, _, files in os.walk(scan_root):
            root_p = Path(root)
            if any(part.lower() in _EXCLUDED_MAIL_FOLDERS for part in root_p.parts):
                continue
            for fname in files:
                if not fname.lower().endswith(".json"):
                    continue
                # Prefiltrage ultra-rapide sur prefixe YYYY-MM-DD_ du nom de fichier
                if len(fname) >= 10 and fname[4] == "-" and fname[7] == "-":
                    if fname[:10] < cutoff:
                        continue
                fp = root_p / fname
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                rec_dt = str(data.get("receivedDateTime") or "")
                if rec_dt and rec_dt[:10] < cutoff:
                    continue
                body = str(data.get("body") or "")
                subject = str(data.get("subject") or "(Sans objet)")
                action_matches = list({m.group(0).lower() for m in _ACTION_PATTERNS.finditer(f"{subject}\n{body[:1800]}")})
                date_mentions = list({m.group(0) for m in _DATE_MENTION_RE.finditer(f"{subject}\n{body[:1200]}")})[:4]
                collected.append(
                    {
                        "entry_id": str(data.get("entry_id") or ""),
                        "file_path": str(fp.resolve()),
                        "mailbox": str(data.get("mailbox") or ""),
                        "folder": str(data.get("folder") or ""),
                        "received": rec_dt,
                        "from": str(data.get("from") or ""),
                        "subject": subject,
                        "attachments": data.get("attachments") or [],
                        "needs_action": bool(action_matches),
                        "action_signals": action_matches[:5],
                        "date_mentions": date_mentions,
                        "preview": re.sub(r"\s+", " ", body).strip()[:280],
                    }
                )

    collected.sort(key=lambda m: m.get("received", ""), reverse=True)
    return collected


def build_daily_briefing(
    settings: Settings,
    *,
    days_back: int = 2,
    days_ahead: int = 7,
    save: bool = True,
) -> dict[str, Any]:
    """Genere un briefing proactif combinant mails recents, actions detectees, calendrier Outlook et memoire."""
    days_back = max(1, min(int(days_back), 30))
    days_ahead = max(1, min(int(days_ahead), 30))

    recent_mails = _collect_recent_received_mails(settings, days_back=days_back)
    action_mails = [m for m in recent_mails if m["needs_action"]]

    calendar_status = "ok"
    meetings: list[dict[str, Any]] = []
    try:
        cal_res = list_upcoming_meetings(days_ahead=days_ahead, days_back=0, max_items=25)
        meetings = cal_res.get("meetings") or []
    except Exception as exc:
        calendar_status = f"indisponible ({exc})"

    pending_memories = list_memories(settings, category="action", limit=10)

    today_str = datetime.now().strftime("%Y-%m-%d")
    md_lines = [
        f"# Briefing quotidien — {today_str}",
        f"*Fenêtre : mails reçus sur {days_back} j · agenda sur {days_ahead} j*",
        "",
        f"## 1. Réunions à venir ({len(meetings)})",
    ]
    if meetings:
        for mtg in meetings[:12]:
            loc = f" · {mtg['location']}" if mtg.get("location") else ""
            md_lines.append(f"- **{mtg['start']}** — {mtg['subject']}{loc}")
    else:
        md_lines.append(f"- Aucune réunion détectée *(calendrier : {calendar_status})*.")

    md_lines.extend(["", f"## 2. Mails demandant une action / réponse ({len(action_mails)})"])
    if action_mails:
        for m in action_mails[:15]:
            sig = ", ".join(m["action_signals"][:3])
            att = f" · 📎 {len(m['attachments'])} PJ" if m.get("attachments") else ""
            md_lines.append(
                f"- **{m['received'][:16]}** | **{m['subject']}** *(de {m['from']}{att})* — signaux : `{sig}`"
            )
    else:
        md_lines.append("- Aucun signal d'action détecté sur la période.")

    md_lines.extend(["", f"## 3. Autres mails reçus ({len(recent_mails) - len(action_mails)})"])
    others = [m for m in recent_mails if not m["needs_action"]]
    if others:
        for m in others[:15]:
            md_lines.append(f"- **{m['received'][:16]}** | {m['subject']} *(de {m['from']})*")
    else:
        md_lines.append("- Aucun autre mail reçu.")

    if pending_memories:
        md_lines.extend(["", f"## 4. Actions en mémoire ({len(pending_memories)})"])
        for mem in pending_memories:
            proj = f"[{mem['project']}] " if mem.get("project") else ""
            md_lines.append(f"- {proj}{mem['content']}")

    markdown = "\n".join(md_lines)
    brief = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "date": today_str,
        "days_back": days_back,
        "days_ahead": days_ahead,
        "calendar_status": calendar_status,
        "meetings_count": len(meetings),
        "meetings": meetings,
        "recent_mails_count": len(recent_mails),
        "action_mails_count": len(action_mails),
        "action_mails": action_mails[:25],
        "recent_mails": recent_mails[:40],
        "pending_actions_memory": pending_memories,
        "markdown": markdown,
    }

    if save:
        try:
            settings.briefings_dir.mkdir(parents=True, exist_ok=True)
            out_file = settings.briefings_dir / f"{today_str}.json"
            out_file.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")
            brief["saved_path"] = str(out_file)
        except Exception as exc:
            logger.warning("Impossible de sauvegarder le briefing : %s", exc)

    return brief


def get_latest_briefing(settings: Settings) -> dict[str, Any] | None:
    """Retourne le dernier briefing sauvegarde sur disque s'il existe."""
    if not settings.briefings_dir.exists():
        return None
    files = sorted(settings.briefings_dir.glob("*.json"), reverse=True)
    for fp in files:
        try:
            return json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
    return None
