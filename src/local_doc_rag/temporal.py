"""French temporal intent parser and exact date-aware retrieval for local mails and docs."""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .config import Settings

WEEKDAYS_FR = {
    "lundi": 0,
    "mardi": 1,
    "mercredi": 2,
    "jeudi": 3,
    "vendredi": 4,
    "samedi": 5,
    "dimanche": 6,
}

WEEKDAY_NAMES_FR = [
    "lundi",
    "mardi",
    "mercredi",
    "jeudi",
    "vendredi",
    "samedi",
    "dimanche",
]

MONTHS_FR = {
    "janvier": 1,
    "janv": 1,
    "fevrier": 2,
    "fevr": 2,
    "mars": 3,
    "avril": 4,
    "avr": 4,
    "mai": 5,
    "juin": 6,
    "juillet": 7,
    "juil": 7,
    "aout": 8,
    "septembre": 9,
    "sept": 9,
    "octobre": 10,
    "oct": 10,
    "novembre": 11,
    "nov": 11,
    "decembre": 12,
    "dec": 12,
}

MONTH_NAMES_FR = [
    "",
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
]

SENT_FOLDER_MARKERS = (
    "elements_envoyes",
    "elements envoyes",
    "sent_items",
    "sent items",
    "envoyes",
    "sent",
)

DRAFT_FOLDER_MARKERS = (
    "brouillons",
    "drafts",
)

BOILERPLATE_STOPWORDS = {
    "le", "la", "les", "un", "une", "des", "du", "de", "d", "l", "et", "ou", "a", "au", "aux",
    "en", "dans", "sur", "pour", "par", "avec", "sans", "ce", "cet", "cette", "ces", "mon", "ma",
    "mes", "nos", "notre", "vos", "votre", "que", "qui", "quoi", "quel", "quelle", "quels", "quelles",
    "est", "sont", "ont", "ai", "as", "ete", "fait", "faire", "fais", "moi", "me", "te", "nous",
    "vous", "je", "tu", "il", "elle", "on", "ils", "elles", "tout", "tous", "toute", "toutes",
    "synthese", "resume", "resumer", "bilan", "point", "liste", "lister", "recap", "recapitulatif",
    "mail", "mails", "email", "emails", "courriel", "courriels", "message", "messages", "outlook",
    "recu", "recus", "recue", "recues", "envoye", "envoyes", "envoyee", "envoyees",
    "depuis", "partir", "entre", "jusqu", "jusqua", "pendant", "durant", "hier", "aujourdhui",
    "aujourd", "hui", "avant", "semaine", "mois", "jour", "jours", "heure", "heures", "dernier",
    "derniers", "derniere", "dernieres", "recent", "recents", "recente", "recentes", "nouveau",
    "nouveaux", "nouvelle", "nouvelles", "passe", "passee", "courant", "cours", "matin", "soir",
    "boite", "reception", "inbox", "doc", "docs", "document", "documents", "fichier", "fichiers",
    "lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche",
    "janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet", "aout",
    "septembre", "octobre", "novembre", "decembre", "donne", "donner", "montre", "montrer",
    "trouve", "trouver", "cherche", "chercher", "quels", "sont", "y", "a-t-il", "t-il", "eu",
}

DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_")


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", _strip_accents(text).lower()).strip()


def format_french_date(d: date) -> str:
    return f"{WEEKDAY_NAMES_FR[d.weekday()]} {d.day} {MONTH_NAMES_FR[d.month]} {d.year}"


@dataclass(slots=True)
class TemporalPlan:
    date_from: date | None = None
    date_to: date | None = None
    recency_only: bool = False
    mail_intent: bool = False
    apply_to_docs: bool = False
    mail_direction: str = "all"  # "received" | "sent" | "all"
    wants_attachments: bool = False
    topic_terms: list[str] | None = None
    label: str | None = None

    @property
    def is_temporal(self) -> bool:
        return self.date_from is not None or self.date_to is not None or self.recency_only

    @property
    def date_from_ymd(self) -> int | None:
        return (self.date_from.year * 10000 + self.date_from.month * 100 + self.date_from.day) if self.date_from else None

    @property
    def date_to_ymd(self) -> int | None:
        return (self.date_to.year * 10000 + self.date_to.month * 100 + self.date_to.day) if self.date_to else None


def _last_weekday(ref: date, target_wd: int, force_prev_week: bool = False) -> date:
    delta = (ref.weekday() - target_wd) % 7
    if delta == 0 and force_prev_week:
        delta = 7
    return ref - timedelta(days=delta)


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    if month == 12:
        end = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        end = date(year, month + 1, 1) - timedelta(days=1)
    return start, end


def _parse_single_date(token: str, ref: date) -> date | None:
    token = token.strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", token)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.match(r"^(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?$", token)
    if m:
        day = int(m.group(1))
        month = int(m.group(2))
        yr_raw = m.group(3)
        if yr_raw:
            year = int(yr_raw)
            if year < 100:
                year += 2000
        else:
            year = ref.year
            try:
                cand = date(year, month, day)
                if cand > ref + timedelta(days=30):
                    year -= 1
            except ValueError:
                return None
        try:
            return date(year, month, day)
        except ValueError:
            return None
    return None


def _extract_topic_terms(query_norm: str) -> list[str]:
    # Remove explicit numeric dates and standalone small numbers
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", query_norm)
    cleaned = re.sub(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", " ", cleaned)
    tokens = re.findall(r"[a-z0-9@._-]{2,}", cleaned)
    terms: list[str] = []
    for tok in tokens:
        if tok in BOILERPLATE_STOPWORDS:
            continue
        if tok.isdigit() and len(tok) <= 2:
            continue
        if tok not in terms:
            terms.append(tok)
    return terms


def parse_temporal_query(query: str, today: date | None = None) -> TemporalPlan:
    """Detect French date ranges, recency intent, and mail direction from a natural query."""
    ref = today or datetime.now().date()
    q = _norm(query)

    mail_intent = bool(
        re.search(
            r"\b(mails?|e-?mails?|courriels?|messages?|outlook|boite de reception|inbox)\b",
            q,
        )
    )
    mail_direction = "all"
    if re.search(r"\b(recus?|recues?|boite de reception|inbox|arrives?)\b", q):
        mail_direction = "received"
    elif re.search(r"\b(envoyes?|envoyees?|sent)\b", q):
        mail_direction = "sent"

    wants_attachments = bool(
        re.search(r"\b(pieces?\s+jointes?|fichiers?\s+joints?|pj|attachements?)\b", q)
    )

    date_from: date | None = None
    date_to: date | None = None
    recency_only = False

    # 1. Explicit range: "entre le DD/MM(/YYYY) et le DD/MM(/YYYY)" or "du ... au ..."
    m_range = re.search(
        r"(?:entre(?:\s+le)?|du)\s+(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\s+(?:et(?:\s+le)?|au)\s+(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)",
        q,
    )
    if m_range:
        d1 = _parse_single_date(m_range.group(1), ref)
        d2 = _parse_single_date(m_range.group(2), ref)
        if d1 and d2:
            date_from, date_to = (d1, d2) if d1 <= d2 else (d2, d1)

    # 2. "depuis le DD/MM(/YYYY)" or "depuis YYYY-MM-DD"
    if date_from is None:
        m_since_num = re.search(
            r"(?:depuis|a partir du?)\s+(?:le\s+)?(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)",
            q,
        )
        if m_since_num:
            d1 = _parse_single_date(m_since_num.group(1), ref)
            if d1:
                date_from, date_to = d1, ref

    # 3. "depuis le 10 decembre [2026]" or "le 10 decembre [2026]"
    if date_from is None:
        months_pat = "|".join(MONTHS_FR.keys())
        m_fr_date = re.search(
            rf"(depuis|a partir du?|le|du)?\s*(\d{{1,2}})\s+({months_pat})(?:\s+(\d{{4}}))?\b",
            q,
        )
        if m_fr_date:
            prefix = (m_fr_date.group(1) or "").strip()
            day = int(m_fr_date.group(2))
            month = MONTHS_FR[m_fr_date.group(3)]
            year = int(m_fr_date.group(4)) if m_fr_date.group(4) else ref.year
            try:
                d1 = date(year, month, day)
                if not m_fr_date.group(4) and d1 > ref + timedelta(days=30):
                    d1 = date(year - 1, month, day)
                if prefix in {"depuis", "a partir du", "a partir de", "du"}:
                    date_from, date_to = d1, ref
                else:
                    date_from, date_to = d1, d1
            except ValueError:
                pass

    # 4. Relative durations: "depuis/ces/des N jours|semaines|heures"
    if date_from is None:
        m_dur = re.search(
            r"(?:depuis|ces|des|les|sur les)?\s*(\d{1,3})\s*(?:derniers?\s+|dernieres?\s+)?(jours?|j|semaines?|heures?|h)\b",
            q,
        )
        if m_dur and re.search(r"\b(depuis|dernier|derniers|derniere|dernieres|ces|passe|passes)\b", q):
            n = int(m_dur.group(1))
            unit = m_dur.group(2)
            if unit.startswith(("h",)):
                days = max(1, (n + 23) // 24)
            elif unit.startswith("semaine"):
                days = n * 7
            else:
                days = n
            date_from = ref - timedelta(days=days)
            date_to = ref

    # 5. Relative keywords: aujourd'hui, hier, avant-hier, cette semaine, semaine derniere, ce mois
    if date_from is None:
        if re.search(r"\b(depuis|a partir d)\s+avant[\s-]hier\b", q):
            date_from, date_to = ref - timedelta(days=2), ref
        elif re.search(r"\bavant[\s-]hier\b", q):
            d = ref - timedelta(days=2)
            date_from, date_to = d, d
        elif re.search(r"\b(depuis|a partir d)\s+hier\b", q):
            date_from, date_to = ref - timedelta(days=1), ref
        elif re.search(r"\bhier\b", q):
            d = ref - timedelta(days=1)
            date_from, date_to = d, d
        elif re.search(r"\b(aujourd['\s]?hui|ce matin)\b", q):
            date_from, date_to = ref, ref
        elif re.search(r"\b(cette semaine|semaine en cours|de la semaine)\b", q):
            monday = ref - timedelta(days=ref.weekday())
            date_from, date_to = monday, ref
        elif re.search(r"\b(semaine derniere|semaine passee)\b", q):
            last_mon = ref - timedelta(days=ref.weekday() + 7)
            date_from, date_to = last_mon, last_mon + timedelta(days=6)
        elif re.search(r"\b(ce mois|mois en cours|ce mois-ci)\b", q):
            date_from, date_to = date(ref.year, ref.month, 1), ref
        elif re.search(r"\b(mois dernier|mois passe)\b", q):
            first_this = date(ref.year, ref.month, 1)
            last_prev = first_this - timedelta(days=1)
            date_from, date_to = date(last_prev.year, last_prev.month, 1), last_prev

    # 6. Weekday expressions: "depuis lundi", "a partir de vendredi dernier", "lundi dernier"
    if date_from is None:
        wd_pat = "|".join(WEEKDAYS_FR.keys())
        m_wd = re.search(
            rf"(depuis|a partir de|a partir du)?\s*(?:le\s+)?\b({wd_pat})\b(\s+dernier)?",
            q,
        )
        if m_wd:
            prefix = (m_wd.group(1) or "").strip()
            wd_num = WEEKDAYS_FR[m_wd.group(2)]
            explicit_last = bool(m_wd.group(3))
            d_target = _last_weekday(ref, wd_num, force_prev_week=explicit_last)
            if prefix:
                date_from, date_to = d_target, ref
            else:
                date_from, date_to = d_target, d_target

    # 7. Month-only: "en decembre 2026" / "de novembre"
    if date_from is None:
        months_pat = "|".join(MONTHS_FR.keys())
        m_mon = re.search(rf"\b(?:en|de|du mois de|mois de)\s+({months_pat})(?:\s+(\d{{4}}))?\b", q)
        if m_mon:
            month = MONTHS_FR[m_mon.group(1)]
            year = int(m_mon.group(2)) if m_mon.group(2) else ref.year
            if not m_mon.group(2) and month > ref.month:
                year -= 1
            date_from, date_to = _month_bounds(year, month)

    # 8. Standalone date: "le 14/12" or "2026-12-14"
    if date_from is None:
        m_single = re.search(r"\b(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\b", q)
        if m_single:
            d1 = _parse_single_date(m_single.group(1), ref)
            if d1:
                date_from, date_to = d1, d1

    # 9. Recency intent without explicit bounds ("derniers mails", "mails recents")
    if date_from is None and re.search(
        r"\b(derniers?|dernieres?|recents?|recentes?|nouveaux?|nouvelles?)\b", q
    ):
        recency_only = True

    topic_terms = _extract_topic_terms(q)

    # Only apply a hard file-date filter on non-mail documents when the user explicitly
    # filters documents by creation/modification date (e.g. "rapports recents", "docs de 2025",
    # "fichiers modifies depuis lundi"), NOT when a month/date is part of the topic ("FA en janvier").
    apply_to_docs = False
    if not mail_intent and (date_from or date_to or recency_only):
        explicit_doc_date = bool(
            re.search(
                r"\b(documents?|fichiers?|rapports?|presentations?|slides?|pptx|docx|pdf|excels?|tableurs?)\s+"
                r"(?:crees?|modifies?|ajoutes?|publies?|rediges?|datant|recents?|recentes?|derniers?|dernieres?|de|du|en|depuis)\b",
                q,
            )
            or re.search(
                r"\b(derniers?|dernieres?|recents?|recentes?|nouveaux?|nouvelles?)\s+"
                r"(documents?|fichiers?|rapports?|presentations?|slides?|protocoles?|comptes?[\s-]rendus?)\b",
                q,
            )
            or re.search(r"\b(crees?|modifies?|ajoutes?|enregistres?)\s+(depuis|en|le|hier|cette|ce|entre)\b", q)
        )
        apply_to_docs = explicit_doc_date

    # Build human-readable French label (only when a temporal filter will actually be applied)
    label: str | None = None
    if (date_from or date_to or recency_only) and (mail_intent or apply_to_docs):
        scope = "Mails reçus" if (mail_intent and mail_direction == "received") else (
            "Mails envoyés" if (mail_intent and mail_direction == "sent") else (
                "Mails" if mail_intent else "Documents"
            )
        )
        if date_from and date_to:
            if date_from == date_to:
                label = f"{scope} · {date_from.strftime('%d/%m/%Y')}"
            else:
                label = f"{scope} · {date_from.strftime('%d/%m/%Y')} → {date_to.strftime('%d/%m/%Y')}"
        elif recency_only:
            label = f"{scope} les plus récents"

    return TemporalPlan(
        date_from=date_from,
        date_to=date_to,
        recency_only=recency_only,
        mail_intent=mail_intent,
        apply_to_docs=apply_to_docs,
        mail_direction=mail_direction,
        wants_attachments=wants_attachments,
        topic_terms=topic_terms,
        label=label,
    )


def _is_sent_or_draft(folder_str: str, path_str: str) -> tuple[bool, bool]:
    combined = _norm(f"{folder_str} {path_str}")
    is_sent = any(m in combined for m in SENT_FOLDER_MARKERS)
    is_draft = any(m in combined for m in DRAFT_FOLDER_MARKERS)
    return is_sent, is_draft


def _parse_mail_date_from_json(data: dict[str, Any], file_name: str, mtime_ts: float) -> tuple[date, str]:
    raw_dt = str(data.get("receivedDateTime") or data.get("date") or data.get("Date") or "").strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", raw_dt)
    if m:
        try:
            d = date.fromisoformat(m.group(1))
            return d, raw_dt
        except ValueError:
            pass
    m_fn = DATE_PREFIX_RE.match(file_name)
    if m_fn:
        try:
            d = date.fromisoformat(m_fn.group(1))
            return d, m_fn.group(1)
        except ValueError:
            pass
    dt_fallback = datetime.fromtimestamp(mtime_ts)
    return dt_fallback.date(), dt_fallback.strftime("%Y-%m-%d %H:%M:%S")


def search_mails_by_date(
    settings: Settings,
    plan: TemporalPlan,
    limit: int = 25,
    project: str | None = None,
) -> list[dict[str, Any]]:
    """Fast exact chronological mail retrieval directly from MAILS_DIRS JSON exports (< 40 ms)."""
    if not settings.mails_dirs:
        return []

    candidates: list[tuple[str, Path]] = []
    from_str = plan.date_from.isoformat() if plan.date_from else None
    to_str = plan.date_to.isoformat() if plan.date_to else None

    for root in settings.mails_dirs:
        if not root.exists():
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            for fname in filenames:
                if not fname.lower().endswith(".json"):
                    continue
                m_fn = DATE_PREFIX_RE.match(fname)
                if m_fn:
                    fdate = m_fn.group(1)
                    if from_str and fdate < from_str:
                        continue
                    if to_str and fdate > to_str:
                        continue
                    sort_key = fdate
                else:
                    sort_key = "0000-00-00"
                candidates.append((sort_key, Path(dirpath) / fname))

    # Pre-sort newest first so recency_only only opens the newest files
    candidates.sort(key=lambda pair: (pair[0], pair[1].name), reverse=True)
    if plan.recency_only and not plan.topic_terms:
        candidates = candidates[: max(limit * 3, 60)]

    matched: list[tuple[int, str, dict[str, Any]]] = []
    topic_terms = plan.topic_terms or []

    for _sort_hint, fpath in candidates:
        try:
            stat = fpath.stat()
            data = json.loads(fpath.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue

        folder_label = str(data.get("folder") or "")
        is_sent, is_draft = _is_sent_or_draft(folder_label, str(fpath))
        if plan.mail_direction == "received" and (is_sent or is_draft):
            continue
        if plan.mail_direction == "sent" and not is_sent:
            continue

        mail_date, dt_str = _parse_mail_date_from_json(data, fpath.name, stat.st_mtime)
        if plan.date_from and mail_date < plan.date_from:
            continue
        if plan.date_to and mail_date > plan.date_to:
            continue

        subject = str(data.get("subject") or data.get("Subject") or fpath.stem).strip()
        sender = str(data.get("from") or data.get("From") or data.get("sender") or "").strip()
        recipients = str(data.get("to") or data.get("To") or "").strip()
        mailbox = str(data.get("mailbox") or "").strip()
        raw_body = data.get("body") or data.get("Body") or ""
        if isinstance(raw_body, dict):
            raw_body = raw_body.get("content", "")
        body = re.sub(r"\s+", " ", str(raw_body)).strip()
        raw_atts = data.get("attachments") or []
        attachments = [str(a).strip() for a in raw_atts if str(a).strip()] if isinstance(raw_atts, list) else []

        if plan.wants_attachments and not attachments:
            continue

        if project and project.strip():
            proj_norm = _norm(project)
            if proj_norm not in _norm(f"{folder_label} {subject} {body[:2000]}"):
                continue

        # Topic scoring if user also specified a keyword/person alongside the date
        topic_hits = 0
        if topic_terms:
            haystack = _norm(f"{subject} {sender} {recipients} {folder_label} {' '.join(attachments)} {body[:3000]}")
            for term in topic_terms:
                if term in haystack:
                    topic_hits += 1

        header_lines = [
            f"Sujet : {subject}",
            f"De : {sender}" if sender else "",
            f"À : {recipients}" if recipients else "",
            f"Date : {dt_str}",
            f"Boîte / Dossier : {mailbox} / {folder_label}" if (mailbox or folder_label) else "",
            f"Pièces jointes : {', '.join(attachments[:8])}" if attachments else "",
        ]
        header = "\n".join(line for line in header_lines if line)
        excerpt = f"{header}\n\n{body[:1200]}"

        item = {
            "score": round(1.0 if not topic_terms else min(1.0, 0.5 + 0.15 * topic_hits), 4),
            "doc_type": "mail",
            "file_name": fpath.name,
            "file_path": os.path.abspath(str(fpath)),
            "unit_index": 1,
            "unit_label": f"{dt_str[:16]} · {subject[:75]}",
            "mtime_iso": dt_str,
            "date_iso": dt_str[:10],
            "project": project or "",
            "folder_rel": f"{mailbox}/{folder_label}".strip("/"),
            "author_or_sender": sender,
            "has_attachments": bool(attachments),
            "attachments": attachments[:15],
            "is_scanned": False,
            "metadata": {
                "subject": subject,
                "sender": sender,
                "recipients": recipients,
                "date": dt_str,
                "folder": folder_label,
                "mailbox": mailbox,
                "attachments": attachments[:15],
                "has_attachments": bool(attachments),
            },
            "excerpt": excerpt,
        }
        matched.append((topic_hits, dt_str, item))

    # If user gave topic terms AND some mails matched those terms, prioritize them
    if topic_terms:
        with_hits = [m for m in matched if m[0] > 0]
        if with_hits:
            matched = with_hits

    # Sort by topic relevance (if any), then newest date first
    matched.sort(key=lambda tup: (tup[0], tup[1]), reverse=True)
    return [tup[2] for tup in matched[:limit]]
