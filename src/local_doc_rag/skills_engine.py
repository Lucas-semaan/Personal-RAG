"""Moteur de Skills / Slash Workflows (/brief, /prep, /zotero, /graphe, /versions, /brouillon, /memoire)."""

from __future__ import annotations

import json
from typing import Any

from .briefings import build_daily_briefing
from .config import PROJECT_ROOT, Settings
from .knowledge_graph import find_document_versions, query_knowledge_graph
from .memory import recall_memories, remember_fact
from .outlook_connectors import list_upcoming_meetings
from .zotero_connector import search_zotero

BUILTIN_SKILLS: list[dict[str, str]] = [
    {
        "command": "/brief",
        "title": "Briefing du matin",
        "description": "Synthèse des mails récents, actions/échéances détectées et réunions Outlook à venir.",
        "placeholder": "/brief",
        "icon": "☀️",
    },
    {
        "command": "/prep",
        "title": "Préparer une réunion",
        "description": "Croise l'agenda Outlook, les mails récents et les docs RAG sur un sujet ou projet.",
        "placeholder": "/prep MAICAL COPIL",
        "icon": "🗓️",
    },
    {
        "command": "/brouillon",
        "title": "Rédiger un brouillon Outlook",
        "description": "Rédige un mail sourcé avec bouton 1-clic pour l'enregistrer dans Brouillons Outlook (sans envoi).",
        "placeholder": "/brouillon relance devis LABEO",
        "icon": "✉️",
    },
    {
        "command": "/zotero",
        "title": "Croiser avec Zotero",
        "description": "Interroge ta bibliothèque scientifique Zotero locale + ton corpus interne RAG.",
        "placeholder": "/zotero Hanseniaspora fermentation cidre",
        "icon": "📚",
    },
    {
        "command": "/graphe",
        "title": "Explorer le graphe (LightRAG)",
        "description": "Vue transversale d'un projet, d'une personne ou d'une organisation (interlocuteurs, docs, mails).",
        "placeholder": "/graphe MAICAL",
        "icon": "🕸️",
    },
    {
        "command": "/versions",
        "title": "Vérifier les versions / doublons",
        "description": "Repère les documents existant en plusieurs versions et identifie la plus récente.",
        "placeholder": "/versions protocole",
        "icon": "🗂️",
    },
    {
        "command": "/memoire",
        "title": "Mémoriser un fait",
        "description": "Enregistre une préférence, décision ou règle dans la mémoire agentique persistante.",
        "placeholder": "/memoire Toujours privilégier les protocoles 2026 validés",
        "icon": "🧠",
    },
    {
        "command": "/visuel",
        "title": "Générer un graphique ou schéma",
        "description": "Produit un graphique Chart.js, diagramme Mermaid ou tableau de bord visuel Canvas depuis vos données.",
        "placeholder": "/visuel compare les résultats pH et densité par lot",
        "icon": "📊",
    },
    {
        "command": "/slides",
        "title": "Générer un PowerPoint (.pptx)",
        "description": "Génère une présentation sourcée prête à exporter en .pptx en 1 clic sur votre modèle maître.",
        "placeholder": "/slides point avancement MAICAL 5 slides",
        "icon": "🎞️",
    },
    {
        "command": "/docx",
        "title": "Générer un document Word (.docx)",
        "description": "Rédige une note, un compte-rendu ou un rapport Word aux couleurs de la charte (export 1-clic).",
        "placeholder": "/docx compte-rendu COPIL MAICAL",
        "icon": "📄",
    },
]


def list_all_skills(settings: Settings) -> list[dict[str, Any]]:
    """Retourne les skills slash integres + d'eventuels skills Markdown locaux."""
    skills: list[dict[str, Any]] = [dict(s, kind="builtin") for s in BUILTIN_SKILLS]
    custom_dirs = [
        PROJECT_ROOT / ".agents" / "skills",
        settings.data_dir / "custom_skills",
    ]
    for base in custom_dirs:
        if not base.exists():
            continue
        for md in sorted(base.rglob("*.md")):
            name = md.parent.name if md.name.upper() == "SKILL.MD" else md.stem
            skills.append(
                {
                    "command": f"/{name}",
                    "title": name,
                    "description": f"Skill Markdown ({md.name})",
                    "placeholder": f"/{name} ",
                    "icon": "⚡",
                    "kind": "markdown",
                    "path": str(md),
                }
            )
    return skills


def resolve_slash_command(
    settings: Settings,
    raw_query: str,
    *,
    project: str | None = None,
) -> dict[str, Any] | None:
    """Detecte et prepare le contexte enrichi pour une commande /skill dans le chat.

    Retourne None si la requete n'est pas une commande slash connue, sinon un dict :
      - command: str
      - effective_query: str (pour la recherche RAG)
      - extra_context: str (injecte dans le prompt LLM)
      - direct_markdown: str | None (si reponse immediate sans besoin de LLM, ex. /memoire)
      - enable_draft_action: bool (affiche le bouton 1-clic 'Enregistrer dans Brouillons Outlook')
      - meta: dict (donnees structurees optionnelles)
    """
    q = (raw_query or "").strip()
    if not q.startswith("/"):
        return None

    parts = q.split(None, 1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "/brief":
        days = 2
        if arg.isdigit():
            days = max(1, min(14, int(arg)))
        brief = build_daily_briefing(settings, days_back=days, days_ahead=7, save=True)
        return {
            "command": "/brief",
            "effective_query": "derniers mails reçus actions urgentes réunions",
            "extra_context": (
                "DONNÉES TEMPS RÉEL DU BRIEFING QUOTIDIEN (Outlook + Calendrier + Mémoire) :\n"
                + brief["markdown"]
                + "\n\nProduis une synthèse claire, priorisée (Urgent / À suivre / Réunions à préparer) "
                "avec des recommandations concrètes."
            ),
            "direct_markdown": None,
            "enable_draft_action": False,
            "meta": {
                "meetings_count": brief["meetings_count"],
                "action_mails_count": brief["action_mails_count"],
                "recent_mails_count": brief["recent_mails_count"],
            },
        }

    if cmd == "/prep":
        topic = arg or project or "prochaine réunion"
        cal_text = ""
        try:
            cal = list_upcoming_meetings(days_ahead=14, days_back=1, max_items=30)
            mtgs = cal.get("meetings") or []
            matched = [
                m for m in mtgs if not arg or arg.lower() in (m["subject"] + " " + m["body_preview"]).lower()
            ]
            shown = matched[:5] if matched else mtgs[:5]
            if shown:
                cal_text = "RÉUNIONS OUTLOOK DÉTECTÉES :\n" + "\n".join(
                    f"- {m['start']} | {m['subject']} (Org: {m['organizer']}, Participants: {m['required_attendees'][:120]})"
                    for m in shown
                )
        except Exception:
            cal_text = ""
        graph_res = query_knowledge_graph(settings, topic, limit=10)
        graph_json = json.dumps(graph_res.get("neighbors") or {}, ensure_ascii=False)[:1800]
        return {
            "command": "/prep",
            "effective_query": topic,
            "extra_context": (
                f"PRÉPARATION DE RÉUNION SUR : {topic}\n{cal_text}\n\n"
                f"VOISINAGE GRAPHE D'ENTITÉS :\n{graph_json}\n\n"
                "Structure une fiche de préparation : 1) Contexte & derniers échanges, "
                "2) Points ouverts / blocages, 3) Interlocuteurs clés, 4) Questions à poser."
            ),
            "direct_markdown": None,
            "enable_draft_action": False,
            "meta": {"topic": topic},
        }

    if cmd == "/brouillon":
        topic = arg or "réponse au dernier mail"
        return {
            "command": "/brouillon",
            "effective_query": topic,
            "extra_context": (
                "MODE RÉDACTION DE BROUILLON OUTLOOK (Human-in-the-Loop — aucun envoi automatique).\n"
                "Rédige le mail en t'appuyant strictement sur les sources fournies, au format exact :\n"
                "**À :** <adresse(s) email si connue(s)>\n"
                "**Objet :** <objet clair>\n\n"
                "<Corps du mail professionnel, concis et prêt à relire>\n"
            ),
            "direct_markdown": None,
            "enable_draft_action": True,
            "meta": {"topic": topic},
        }

    if cmd == "/zotero":
        topic = arg or project or ""
        z_res = search_zotero(topic, settings=settings, limit=8)
        z_lines: list[str] = []
        for idx, item in enumerate(z_res.get("results") or [], start=1):
            authors = ", ".join(item.get("authors") or [])[:100]
            z_lines.append(
                f"[Z{idx}] {item['title']} ({item.get('year') or 's.d.'}) — {authors} — "
                f"{item.get('journal', '')} DOI:{item.get('doi', '')}\n"
                f"Résumé : {item.get('abstract', '')[:350]}"
            )
        z_block = "\n\n".join(z_lines) if z_lines else "Aucune référence Zotero trouvée."
        return {
            "command": "/zotero",
            "effective_query": topic or "bibliographie",
            "extra_context": (
                f"RÉFÉRENCES SCIENTIFIQUES ZOTERO LOCALES ({z_res.get('count', 0)} résultats) :\n"
                f"{z_block}\n\n"
                "Croise ces références bibliographiques Zotero ([Z1], [Z2]…) avec les documents internes ([1], [2]…)."
            ),
            "direct_markdown": None,
            "enable_draft_action": False,
            "meta": {"zotero_count": z_res.get("count", 0), "zotero_results": z_res.get("results") or []},
        }

    if cmd == "/graphe":
        target = arg or project or ""
        if not target:
            return {
                "command": "/graphe",
                "effective_query": "",
                "extra_context": "",
                "direct_markdown": "Précise une entité après `/graphe` (ex. `/graphe MAICAL` ou `/graphe nom`).",
                "enable_draft_action": False,
                "meta": {},
            }
        g = query_knowledge_graph(settings, target, limit=15)
        return {
            "command": "/graphe",
            "effective_query": target,
            "extra_context": (
                f"RÉSULTAT DU GRAPHE D'ENTITÉS (LightRAG SQLite) POUR '{target}' :\n"
                + json.dumps(g, ensure_ascii=False, indent=2)[:4000]
                + "\n\nSynthétise les connexions clés (projets, interlocuteurs, organisations, derniers documents/mails)."
            ),
            "direct_markdown": None,
            "enable_draft_action": False,
            "meta": {"graph": g},
        }

    if cmd == "/versions":
        v = find_document_versions(settings, query=arg, project=project, limit=15)
        if not v["version_groups"]:
            return {
                "command": "/versions",
                "effective_query": arg,
                "extra_context": "",
                "direct_markdown": f"Aucun groupe de versions multiples détecté pour `{arg or 'tout le corpus'}`.",
                "enable_draft_action": False,
                "meta": v,
            }
        lines = [f"### Versions multiples détectées ({v['groups_found']} groupe(s))"]
        for g in v["version_groups"]:
            lat = g["latest"]
            lines.append(
                f"- **{lat['file_name']}** *(plus récente : {lat['date_iso']} · {lat['project'] or lat['folder_rel']})* — "
                f"{g['count'] - 1} ancienne(s) version(s) : "
                + ", ".join(f"`{o['file_name']}` ({o['date_iso']})" for o in g["older_versions"][:4])
            )
        return {
            "command": "/versions",
            "effective_query": arg,
            "extra_context": "",
            "direct_markdown": "\n".join(lines),
            "enable_draft_action": False,
            "meta": v,
        }

    if cmd == "/memoire":
        if not arg:
            mems = recall_memories(settings, query="", project=project, limit=15)
            if not mems:
                return {
                    "command": "/memoire",
                    "effective_query": "",
                    "extra_context": "",
                    "direct_markdown": "La mémoire persistante est vide. Utilise `/memoire <fait à retenir>`.",
                    "enable_draft_action": False,
                    "meta": {},
                }
            lines = ["### Mémoire agentique persistante"]
            for m in mems:
                proj = f" [{m['project']}]" if m.get("project") else ""
                lines.append(f"- `{m['id']}` **({m['category']})**{proj} {m['content']}")
            return {
                "command": "/memoire",
                "effective_query": "",
                "extra_context": "",
                "direct_markdown": "\n".join(lines),
                "enable_draft_action": False,
                "meta": {"memories": mems},
            }
        saved = remember_fact(settings, arg, category="general", project=project or "", source="slash_command")
        mem = saved["memory"]
        return {
            "command": "/memoire",
            "effective_query": "",
            "extra_context": "",
            "direct_markdown": f"Mémoire enregistrée (`{mem['id']}`) : **{mem['content']}**",
            "enable_draft_action": False,
            "meta": saved,
        }

    if cmd == "/visuel":
        topic = arg or project or "synthèse visuelle du projet"
        return {
            "command": "/visuel",
            "effective_query": topic,
            "extra_context": (
                "MODE SORTIE GRAPHIQUE PRIORITAIRE (façon Gemini Visuel / Canvas) :\n"
                "L'utilisateur demande explicitement une visualisation claire et exploitable.\n"
                "- Produis au moins un bloc graphique adapté aux données trouvées :\n"
                "  * ```chart (JSON Chart.js valide : type bar/line/doughnut/radar/scatter, title, labels, datasets)\n"
                "  * OU ```mermaid (flowchart, gantt, timeline, mindmap, sequenceDiagram)\n"
                "  * OU ```html-artifact (carte KPI / tableau de bord HTML/CSS autonome moderne, responsive, lisible en thème sombre et clair)\n"
                "- Ajoute une courte légende analytique sourcée ([1], [2]…) sous le visuel."
            ),
            "direct_markdown": None,
            "enable_draft_action": False,
            "meta": {"topic": topic, "force_visual": True},
        }

    if cmd == "/slides":
        topic = arg or project or "synthèse projet"
        return {
            "command": "/slides",
            "effective_query": topic,
            "extra_context": (
                "MODE GÉNÉRATION DE PRÉSENTATION POWERPOINT (.pptx sur modèle maître) :\n"
                "1. Rédige d'abord un bref résumé du plan de la présentation.\n"
                "2. Fournis OBLIGATOIREMENT un bloc ```slides-json contenant un objet JSON valide avec `filename` et `slides` "
                "(types supportés : cover, agenda, bullets, two_columns, table, kpi_two_columns, process, steps_cards, closing).\n"
                "Exemple :\n"
                "```slides-json\n"
                "{\n"
                '  "filename": "Synthese_Projet.pptx",\n'
                '  "slides": [\n'
                '    {"type": "cover", "title": "Titre", "subtitle": "Sous-titre", "date": "2026"},\n'
                '    {"type": "bullets", "title": "Points clés", "bullets": ["Point 1", "Point 2"]},\n'
                '    {"type": "closing", "text": "Merci pour votre attention"}\n'
                "  ]\n"
                "}\n"
                "```\n"
                "Appuie-toi strictement sur les extraits sources fournis et cite-les dans les notes présentateur (`notes`)."
            ),
            "direct_markdown": None,
            "enable_draft_action": False,
            "enable_slides_action": True,
            "meta": {"topic": topic},
        }

    if cmd in {"/docx", "/word"}:
        topic = arg or project or "note de synthèse"
        return {
            "command": "/docx",
            "effective_query": topic,
            "extra_context": (
                "MODE GÉNÉRATION DE DOCUMENT WORD (.docx conforme Charte IFPC) :\n"
                "1. Rédige un court résumé du document.\n"
                "2. Fournis OBLIGATOIREMENT un bloc ```docx-json contenant un JSON strict valide avec : "
                "`filename`, `title`, `subtitle`, `project`, `summary`, et `sections` "
                "(types supportés : heading [level 1-3, text], paragraph [text], bullets [items], numbered [items], "
                "table [headers, rows], callout [title, text, tone: primary|accent|gold|info], kpis [items: {label,value,detail}]).\n"
                "Exemple :\n"
                "```docx-json\n"
                "{\n"
                '  "filename": "Note_Synthese_Projet.docx",\n'
                '  "title": "Note de synthèse",\n'
                '  "subtitle": "Point d\'avancement",\n'
                '  "project": "MAICAL",\n'
                '  "summary": "Résumé exécutif en 2 phrases.",\n'
                '  "sections": [\n'
                '    {"type": "heading", "level": 1, "text": "1. Contexte"},\n'
                '    {"type": "paragraph", "text": "Texte avec **mots clés en gras**."},\n'
                '    {"type": "table", "headers": ["Action", "Responsable", "Échéance"], "rows": [["Validation", "Équipe", "Q1"]]}\n'
                "  ]\n"
                "}\n"
                "```\n"
                "Appuie-toi uniquement sur les extraits sources fournis."
            ),
            "direct_markdown": None,
            "enable_draft_action": False,
            "enable_docx_action": True,
            "meta": {"topic": topic},
        }

    return None
