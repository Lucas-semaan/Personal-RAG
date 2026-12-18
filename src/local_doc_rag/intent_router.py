"""Routeur d'intention en langage naturel (0 bouton requis).

Analyse la requete utilisateur en < 2 ms pour determiner automatiquement :
- Faut-il interroger le RAG local (mails, documents, projets, agenda) ou repondre en chat direct ?
- Quels types de sources cibler (mails, docs, Zotero, calendrier Outlook, graphe LightRAG, versions) ?
- Quel livrable ou format produire automatiquement (PowerPoint .pptx, Word .docx, graphique/diagramme, brouillon Outlook) ?
- Quel nombre de sources (top_k) et quel niveau de synthese appliquer ?
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any


def _norm(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return re.sub(r"\s+", " ", "".join(c for c in nfkd if not unicodedata.combining(c))).lower().strip()


# --- Deliverable & Output Intent Patterns ---

_PPTX_GEN_RE = re.compile(
    r"\b(fais|fait|cree|creer|genere|generer|prepare|preparer|construis|construire|produis|produire|redige|rediger|exporte|exporter|transforme|transformer|mets|mettre|sors|sortir)\b"
    r".{0,45}\b(powerpoint|pptx|slides?|diapos?|diaporama|presentation|deck)\b"
    r"|\b(un|une|des)\s+(powerpoint|pptx|diaporama|presentation\s+powerpoint|slides?\s+sur)\b"
    r"|\ben\s+(pptx|powerpoint|slides?)\b",
    re.IGNORECASE,
)

_DOCX_GEN_RE = re.compile(
    r"\b(fais|fait|cree|creer|genere|generer|prepare|preparer|produis|produire|redige|rediger|ecris|ecrire|exporte|exporter|sors|sortir)\b"
    r".{0,45}\b(word|docx|compte[\s-]?rendu|rapport\s+word|note\s+word|document\s+word|fiche\s+word)\b"
    r"|\b(un|une)\s+(document\s+word|fichier\s+word|docx|rapport\s+docx|note\s+docx)\b"
    r"|\ben\s+(word|docx)\b",
    re.IGNORECASE,
)

_VISUAL_GEN_RE = re.compile(
    r"\b(graphique|graphe\s+de|courbe|histogramme|diagramme|camembert|donut|radar|nuage\s+de\s+points|schema|organigramme|gantt|frise|timeline|mindmap|carte\s+mentale|tableau\s+de\s+bord|dashboard|visuel|visualise|visualiser|trace|tracer|dessine|dessiner|plot|chart|mermaid|kpi)\b",
    re.IGNORECASE,
)

_DRAFT_GEN_RE = re.compile(
    r"\b(redige|rediger|ecris|ecrire|prepare|preparer|fais|fait|cree|creer)\b.{0,35}\b(mail|email|e-mail|courriel|brouillon|reponse|relance)\b"
    r"|\b(reponds?|repondre)\s+(au\s+mail|a\s+ce\s+mail|a\s+l'email|a\s+[a-z]+)\b"
    r"|\bbrouillon\s+(outlook|de\s+mail)\b",
    re.IGNORECASE,
)

# --- Local Corpus / RAG Intent Patterns ---

_MAIL_SEARCH_RE = re.compile(
    r"\b(mails?|emails?|e-mails?|courriels?|outlook|boite\s+de\s+reception|messagerie|echanges?\s+mails?|qui\s+m'?a\s+ecrit|recus?|envoyes?|pieces?\s+jointes?|pj)\b",
    re.IGNORECASE,
)

_LOCAL_DOCS_RE = re.compile(
    r"\b(mes\s+docs?|mes\s+documents?|mes\s+fichiers?|nos\s+documents?|nos\s+fichiers?|mon\s+pc|mon\s+ordinateur|sur\s+mon\s+ordi|base\s+locale|base\s+documentaire|sharepoint|bibliotheque|dans\s+(mes|nos|les)\s+(dossiers?|fichiers?|docs?|documents?|rapports?|comptes?[\s-]?rendus?|protocoles?|presentations?|slides?|powerpoints?|pdfs?|excels?|tableurs?|notes?|obsidian)|copil|devis|facture|convention\s+collective|planning|suivi\s+stocks?|essai|essais|lot\s+\w+|ifpc|inrae)\b",
    re.IGNORECASE,
)

_DOC_TYPE_SEARCH_HINTS: dict[str, re.Pattern[str]] = {
    "pdf": re.compile(r"\b(dans\s+(mes|nos|les)\s+pdf|fichier\s+pdf|rapport\s+pdf|pdfs?)\b", re.IGNORECASE),
    "excel": re.compile(r"\b(excel|xlsx?|csv|tableur|classeur|feuille\s+de\s+calcul)\b", re.IGNORECASE),
    "pptx": re.compile(r"\b(dans\s+(mes|nos|les)\s+(powerpoints?|pptx|slides?|presentations?)|retrouve.{0,25}(slides?|powerpoint|presentation))\b", re.IGNORECASE),
    "docx": re.compile(r"\b(dans\s+(mes|nos|les)\s+(word|docx)|fichier\s+word)\b", re.IGNORECASE),
}

_CALENDAR_RE = re.compile(
    r"\b(agenda|calendrier|reunions?|rdv|rendez[\s-]?vous|prochaine\s+reunion|cette\s+semaine.{0,20}reunion|preparer?\s+(la|ma)\s+reunion|briefing|quoi\s+de\s+neuf|point\s+du\s+matin)\b",
    re.IGNORECASE,
)

_ZOTERO_RE = re.compile(
    r"\b(zotero|bibliographie|biblio|articles?\s+scientifiques?|publications?\s+scientifiques?|litterature\s+scientifique|references?\s+scientifiques?|etudes?\s+publiees?|doi)\b",
    re.IGNORECASE,
)

_GRAPH_RE = re.compile(
    r"\b(interlocuteurs?|qui\s+travaille\s+sur|partenaires?\s+(du|de)|connexions?\s+(sur|avec)|reseau\s+de|organisations?\s+liees?)\b",
    re.IGNORECASE,
)

_VERSIONS_RE = re.compile(
    r"\b(derniere\s+version|versions?\s+multiples?|doublons?|quelle\s+version|plus\s+recente\s+version)\b",
    re.IGNORECASE,
)

# Clearly pure general-knowledge / chitchat prompts that don't need local RAG
_PURE_GENERAL_RE = re.compile(
    r"^(bonjour|salut|hello|coucou|merci|ca\s+va|qui\s+es[\s-]?tu|comment\s+tu\s+fonctionnes?)\b"
    r"|^(traduis|traduire|corrige\s+l'orthographe|reformule\s+ce\s+texte|ecris\s+un\s+script|ecris\s+une\s+fonction|explique[\s-]?moi\s+(le\s+principe|comment\s+fonctionne|ce\s+qu'est)|quelle\s+est\s+la\s+(capitale|definition|formule|difference\s+entre))\b",
    re.IGNORECASE,
)

_SYNTHESIS_BROAD_RE = re.compile(
    r"\b(synthese|synthetise|resume|resumer|bilan|point\s+complet|tous\s+les|liste\s+tous|compare|comparatif|evolution|historique|chronologie|ensemble)\b",
    re.IGNORECASE,
)


@dataclass(slots=True)
class QueryIntent:
    use_rag: bool = True
    rag_mode: str = "auto"  # "forced" | "probe" | "skip"
    doc_types: list[str] | None = None
    detected_project: str | None = None
    top_k: int = 6
    want_pptx: bool = False
    want_docx: bool = False
    want_visual: bool = False
    want_draft: bool = False
    want_briefing: bool = False
    want_calendar: bool = False
    want_zotero: bool = False
    want_graph: bool = False
    want_versions: bool = False
    labels: list[str] = field(default_factory=list)


def analyze_query_intent(
    query: str,
    *,
    known_projects: list[str] | None = None,
    explicit_project: str | None = None,
    has_attachments: bool = False,
) -> QueryIntent:
    """Infer RAG usage, connectors, doc types, project, and Office/Visual deliverables purely from the prompt."""
    q_raw = (query or "").strip()
    qn = _norm(q_raw)
    intent = QueryIntent()

    # 1. Deliverables & formats
    if _PPTX_GEN_RE.search(qn):
        intent.want_pptx = True
        intent.labels.append("Livrable PowerPoint (.pptx)")
    if _DOCX_GEN_RE.search(qn):
        intent.want_docx = True
        intent.labels.append("Livrable Word (.docx)")
    if _VISUAL_GEN_RE.search(qn):
        intent.want_visual = True
        intent.labels.append("Sortie graphique")
    if _DRAFT_GEN_RE.search(qn):
        intent.want_draft = True
        intent.labels.append("Brouillon Outlook")

    # 2. Connected local tools (Calendar, Briefing, Zotero, Graph, Versions)
    if _CALENDAR_RE.search(qn):
        intent.want_calendar = True
        if any(k in qn for k in ("briefing", "quoi de neuf", "point du matin", "actions a traiter")):
            intent.want_briefing = True
            intent.labels.append("Briefing + Agenda")
        else:
            intent.labels.append("Agenda Outlook")
    if _ZOTERO_RE.search(qn):
        intent.want_zotero = True
        intent.labels.append("Zotero")
    if _GRAPH_RE.search(qn):
        intent.want_graph = True
        intent.labels.append("Graphe entités")
    if _VERSIONS_RE.search(qn):
        intent.want_versions = True
        intent.labels.append("Contrôle versions")

    # 3. Project detection from known indexed projects
    if explicit_project and explicit_project.strip() and explicit_project.strip().lower() != "all":
        intent.detected_project = explicit_project.strip()
    elif known_projects:
        # Sort longest first so multi-word projects match before short substrings
        for proj in sorted(known_projects, key=len, reverse=True):
            pn = _norm(proj)
            if len(pn) < 3:
                continue
            if re.search(rf"(?<![a-z0-9]){re.escape(pn)}(?![a-z0-9])", qn):
                intent.detected_project = proj
                break

    # 4. Mail vs Local Document detection
    mentions_mail = bool(_MAIL_SEARCH_RE.search(qn))
    mentions_local_docs = bool(_LOCAL_DOCS_RE.search(qn))
    explicit_types: set[str] = set()

    for dt, pat in _DOC_TYPE_SEARCH_HINTS.items():
        if pat.search(qn):
            # Avoid confusing "fais-moi un PowerPoint" with searching only PPTX files
            if dt == "pptx" and intent.want_pptx and not re.search(r"\bdans\s+(mes|nos|les)\s+(powerpoints?|pptx|slides?)", qn):
                continue
            if dt == "docx" and intent.want_docx and not re.search(r"\bdans\s+(mes|nos|les)\s+(word|docx)", qn):
                continue
            explicit_types.add(dt)

    if mentions_mail and not (mentions_local_docs or explicit_types or intent.want_pptx or intent.want_docx):
        explicit_types.add("mail")
    elif mentions_mail and explicit_types:
        explicit_types.add("mail")

    if explicit_types:
        intent.doc_types = sorted(explicit_types)

    # 5. Decide RAG mode: forced vs smart probe vs direct chat
    strong_local_signal = any(
        [
            mentions_mail,
            mentions_local_docs,
            bool(explicit_types),
            bool(intent.detected_project),
            intent.want_briefing,
            intent.want_calendar,
            intent.want_draft,
            intent.want_graph,
            intent.want_versions,
        ]
    )

    if strong_local_signal:
        intent.use_rag = True
        intent.rag_mode = "forced"
        scope = intent.detected_project or (
            "Mails" if intent.doc_types == ["mail"] else "Base locale"
        )
        intent.labels.insert(0, f"RAG ({scope})")
    elif has_attachments and not strong_local_signal:
        # User dropped a file/image directly: answer from the attachment (still allow probe if needed)
        intent.use_rag = False
        intent.rag_mode = "skip"
        intent.labels.insert(0, "Analyse pièce jointe")
    elif _PURE_GENERAL_RE.search(qn) and not intent.want_zotero:
        intent.use_rag = False
        intent.rag_mode = "skip"
        intent.labels.insert(0, "Réponse directe")
    else:
        # Ambiguous query (e.g. "Quels résultats sur la fermentation ?" or "Fais un graphique sur...")
        # -> Smart probe: run fast Qdrant search (<35 ms), use RAG automatically if relevant hits exist!
        intent.use_rag = True
        intent.rag_mode = "probe"

    # 6. Auto-tune top_k based on breadth of request (no manual dropdown needed)
    if intent.want_pptx or intent.want_docx or intent.want_briefing or _SYNTHESIS_BROAD_RE.search(qn):
        intent.top_k = 10
    elif intent.want_visual:
        intent.top_k = 8
    else:
        intent.top_k = 6

    return intent
