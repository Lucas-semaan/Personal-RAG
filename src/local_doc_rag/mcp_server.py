"""Serveur MCP local (stdio & Streamable HTTP) exposant le RAG Qdrant, Outlook, Zotero, Memoire et LightRAG."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Any

# Keep stdio clean for MCP JSON-RPC and avoid hf-xet hangs on Windows
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("TQDM_DISABLE", "1")

from mcp.server.mcpserver import MCPServer

from .briefings import build_daily_briefing as _build_daily_briefing
from .config import load_settings
from .knowledge_graph import (
    find_document_versions as _find_document_versions,
    get_graph_overview as _get_graph_overview,
    query_knowledge_graph as _query_knowledge_graph,
    rebuild_knowledge_graph as _rebuild_knowledge_graph,
)
from .memory import (
    forget_memory as _forget_memory,
    recall_memories as _recall_memories,
    remember_fact as _remember_fact,
)
from .outlook_connectors import (
    create_outlook_draft as _create_outlook_draft,
    list_upcoming_meetings as _list_upcoming_meetings,
)
from .outlook_sync import sync_outlook_to_dir as _sync_outlook_to_dir
from .parsers import extract_structured_text as _extract_structured_text
from .parsers import inspect_source as _inspect_source
from .docx_builder import build_docx as _build_docx
from .pptx_builder import build_pptx as _build_pptx
from .pptx_builder import list_templates as _list_templates
from .pptx_builder import validate_pptx as _validate_pptx
from .store import LocalDocStore
from .zotero_connector import (
    get_zotero_stats as _get_zotero_stats,
    search_zotero as _search_zotero,
)

# IMPORTANT: For stdio MCP servers, all logs MUST go to stderr (never stdout).
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,
)

mcp = MCPServer("local-doc-rag")
_store: LocalDocStore | None = None


def _get_store() -> LocalDocStore:
    global _store
    if _store is None:
        _store = LocalDocStore(load_settings())
    return _store


# ---------------------------------------------------------------------------
# Corpus & RAG tools
# ---------------------------------------------------------------------------


@mcp.tool()
def search_corpus(
    query: str,
    doc_types: list[str] | None = None,
    top_k: int = 5,
    project: str | None = None,
    date_from_ymd: int | None = None,
    date_to_ymd: int | None = None,
    mail_direction: str | None = None,
    has_attachments: bool | None = None,
) -> list[dict[str, Any]]:
    """Recherche hybride (semantique + mots-cles BM25) avec filtres natifs (type, projet, dates YYYYMMDD, PJ, direction mail) et dedoublonnage.

    Args:
        query: Question, theme ou passage similaire a rechercher.
        doc_types: Liste optionnelle de types a filtrer parmi ["pptx", "docx", "pdf", "excel", "mail"].
        top_k: Nombre de resultats a retourner (1 a 25, defaut: 5).
        project: Filtre optionnel sur le nom du projet (ex: "MAICAL", "CLIMHANS", "JUBILO").
        date_from_ymd: Date minimale entiere YYYYMMDD optionnelle (ex: 20261201).
        date_to_ymd: Date maximale entiere YYYYMMDD optionnelle (ex: 20261215).
        mail_direction: Filtre optionnel pour les mails ("received" | "sent" | "draft").
        has_attachments: Si True, ne retourne que les mails avec pieces jointes.
    """
    return _get_store().search(
        query=query,
        doc_types=doc_types,
        top_k=top_k,
        date_from_ymd=date_from_ymd,
        date_to_ymd=date_to_ymd,
        project=project,
        mail_direction=mail_direction,
        has_attachments=has_attachments,
    )


@mcp.tool()
def inspect_source(
    file_path: str,
    unit_index: int | None = None,
) -> dict[str, Any]:
    """Inspecte en direct un fichier source (.pptx, .docx, .pdf ou mail) pour recuperer sa mise en page exacte.

    Args:
        file_path: Chemin absolu retourne par search_corpus.
        unit_index: Numero 1-based de la slide (.pptx), section (.docx) ou page (.pdf). Optionnel.
    """
    return _inspect_source(file_path=file_path, unit_index=unit_index)


@mcp.tool()
def list_corpus_stats() -> dict[str, Any]:
    """Affiche les statistiques du corpus local indexe (dossiers, nombre de fichiers par type, templates editables)."""
    return _get_store().stats()


@mcp.tool()
def audit_corpus() -> dict[str, Any]:
    """Audit qualite du corpus (projets, origine des dates, PDF scannes sans OCR, doublons, mails avec PJ)."""
    return _get_store().audit()


@mcp.tool()
def sync_index(force_reindex: bool = False) -> dict[str, Any]:
    """Lance une synchronisation incrementale de l'index Qdrant local et rafraichit le graphe d'entites SQLite.

    Args:
        force_reindex: Mettre a True pour reconstruire entierement l'index depuis zero.
    """
    res = _get_store().sync(force=force_reindex)
    try:
        res["knowledge_graph"] = _rebuild_knowledge_graph(load_settings())
    except Exception as exc:
        res["knowledge_graph_error"] = str(exc)
    return res


@mcp.tool()
def extract_text_outline(file_path: str, max_chars: int = 35000) -> dict[str, Any]:
    """Extrait uniquement le texte structure (Markdown : titres, puces, tableaux, notes) d'un document source (.pptx, .docx, .pdf, mail).

    Args:
        file_path: Chemin absolu du document source (retourne par search_corpus).
        max_chars: Limite de caracteres retournee (defaut: 35000).
    """
    return _extract_structured_text(file_path=file_path, max_chars=max_chars)


# ---------------------------------------------------------------------------
# PPTX generation tools
# ---------------------------------------------------------------------------


@mcp.tool()
def list_templates() -> dict[str, Any]:
    """Liste les modeles PowerPoint maitres (.pptx) enregistres dans le dossier templates/ et les types de slides supportes."""
    settings = load_settings()
    return _list_templates(settings.templates_dir)


@mcp.tool()
def build_pptx(
    template_name: str,
    slides: list[dict[str, Any]],
    output_filename: str | None = None,
    output_path: str | None = None,
) -> dict[str, Any]:
    """Genere une presentation .pptx propre a partir d'un modele maitre enregistre et lance une validation geometrique/ZIP automatique (sans PowerPoint COM ni PNG).

    Args:
        template_name: Nom du modele dans templates/ (voir list_templates).
        slides: Liste ordonnee de specifications de slides.
        output_filename: Nom du fichier .pptx a enregistrer dans OUTPUTS_DIR (optionnel).
        output_path: Chemin absolu de sortie alternatif (optionnel, prioritaire sur output_filename).
    """
    settings = load_settings()
    return _build_pptx(
        templates_dir=settings.templates_dir,
        outputs_dir=settings.outputs_dir,
        template_name=template_name,
        slides=slides,
        output_filename=output_filename,
        output_path=output_path,
    )


@mcp.tool()
def validate_pptx(file_path: str) -> dict[str, Any]:
    """Valide un fichier .pptx en Python pur (< 0,5 s, zero PNG) : integrite ZIP, debordements texte (Pillow TrueType) et zone utile.

    Args:
        file_path: Chemin absolu du fichier .pptx a controler.
    """
    return _validate_pptx(file_path=file_path)


@mcp.tool()
def build_docx(
    title: str,
    sections: list[dict[str, Any]],
    subtitle: str = "",
    project: str = "",
    summary: str = "",
    output_filename: str | None = None,
    output_path: str | None = None,
) -> dict[str, Any]:
    """Genere un document Word (.docx) structure conforme a la charte graphique (Charte.txt : Abel/Roboto, vert #628d17, orange #ee8c00).

    Args:
        title: Titre principal du document.
        sections: Liste ordonnee de sections (heading, paragraph, bullets, numbered, table, callout, kpis, page_break).
        subtitle: Sous-titre optionnel.
        project: Nom du projet optionnel affiche dans le bandeau et l'en-tete.
        summary: Synthese executive optionnelle affichee en encadre d'ouverture.
        output_filename: Nom du fichier .docx a enregistrer dans OUTPUTS_DIR (optionnel).
        output_path: Chemin absolu alternatif (optionnel).
    """
    settings = load_settings()
    return _build_docx(
        outputs_dir=settings.outputs_dir,
        title=title,
        sections=sections,
        subtitle=subtitle,
        project=project,
        summary=summary,
        output_filename=output_filename,
        output_path=output_path,
    )


# ---------------------------------------------------------------------------
# Pillar 2 : Outlook (Sync + Attachments + Calendar + Drafts HITL) & Zotero
# ---------------------------------------------------------------------------


@mcp.tool()
def sync_outlook_mails(
    since_date: str | None = None,
    reindex: bool = True,
    force: bool = False,
    prune_deleted: bool = True,
    extract_attachments: bool | None = None,
) -> dict[str, Any]:
    """Synchronise en lecture seule les mails d'Outlook Classique (avec extraction texte des PJ), purge les mails supprimes/corbeille, puis met a jour Qdrant et le graphe.

    Args:
        since_date: Date minimale YYYY-MM-DD optionnelle (defaut: tout l'historique).
        reindex: Lance automatiquement sync_index apres l'export (defaut: True).
        force: Re-exporte aussi les mails deja presents (defaut: False).
        prune_deleted: Supprime les exports locaux des mails envoyes a la corbeille/spam ou supprimes (defaut: True).
        extract_attachments: Extrait le texte des PJ supportees (.pdf, .docx, .pptx, .xlsx, .csv) dans le mail exporte.
    """
    settings = load_settings()
    outlook_res = _sync_outlook_to_dir(
        settings=settings,
        since_date=since_date,
        force=force,
        prune_deleted=prune_deleted,
        extract_attachments=extract_attachments,
    )
    result: dict[str, Any] = {"outlook_export": outlook_res}
    if reindex:
        result["index_sync"] = _get_store().sync(force=False)
        try:
            result["knowledge_graph"] = _rebuild_knowledge_graph(settings)
        except Exception:
            pass
    return result


@mcp.tool()
def list_outlook_meetings(
    days_ahead: int = 7,
    days_back: int = 0,
    max_items: int = 40,
) -> dict[str, Any]:
    """Lit les reunions a venir (ou recentes) dans le calendrier Outlook Classique (lecture seule).

    Args:
        days_ahead: Nombre de jours a venir a consulter (defaut: 7).
        days_back: Nombre de jours passes a inclure (defaut: 0).
        max_items: Nombre maximum de reunions retournees (defaut: 40).
    """
    return _list_upcoming_meetings(days_ahead=days_ahead, days_back=days_back, max_items=max_items)


@mcp.tool()
def create_outlook_draft(
    to: str,
    subject: str,
    body: str,
    cc: str = "",
    reply_to_entry_id: str | None = None,
    reply_all: bool = False,
    open_window: bool = False,
) -> dict[str, Any]:
    """Cree un BROUILLON dans Outlook Classique (Human-in-the-Loop : sauvegarde uniquement, JAMAIS d'envoi automatique).

    Args:
        to: Destinataire(s) separes par ';' (peut etre vide si reply_to_entry_id est fourni).
        subject: Objet du mail.
        body: Corps texte du brouillon.
        cc: Destinataire(s) en copie (optionnel).
        reply_to_entry_id: EntryID d'un mail existant pour creer un brouillon de reponse (optionnel).
        reply_all: Repondre a tous si reply_to_entry_id est fourni (defaut: False).
        open_window: Ouvrir la fenetre Outlook pour relecture/envoi manuel (defaut: False).
    """
    return _create_outlook_draft(
        to=to,
        subject=subject,
        body=body,
        cc=cc,
        reply_to_entry_id=reply_to_entry_id,
        reply_all=reply_all,
        open_window=open_window,
    )


@mcp.tool()
def search_zotero(
    query: str,
    collection: str | None = None,
    year_from: int | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Recherche en lecture seule dans la bibliotheque scientifique Zotero locale (titres, auteurs, resumes, DOI, tags, PDF locaux).

    Args:
        query: Mots-cles, auteur, DOI ou sujet scientifique.
        collection: Nom partiel de collection Zotero (optionnel).
        year_from: Annee minimale de publication (optionnel).
        limit: Nombre maximal de references retournees (1 a 30, defaut: 10).
    """
    return _search_zotero(
        query=query,
        settings=load_settings(),
        collection=collection,
        year_from=year_from,
        limit=limit,
    )


@mcp.tool()
def get_zotero_stats() -> dict[str, Any]:
    """Retourne les statistiques et la liste des collections de la bibliotheque Zotero locale."""
    return _get_zotero_stats(settings=load_settings())


# ---------------------------------------------------------------------------
# Pillar 3 : Proactive Daily Briefing
# ---------------------------------------------------------------------------


@mcp.tool()
def get_daily_briefing(
    days_back: int = 2,
    days_ahead: int = 7,
    save: bool = True,
) -> dict[str, Any]:
    """Genere un briefing proactif (mails recents, actions/echeances detectees, reunions Outlook a venir et actions en memoire).

    Args:
        days_back: Fenetre passee en jours pour les mails recus (defaut: 2).
        days_ahead: Fenetre future en jours pour le calendrier Outlook (defaut: 7).
        save: Enregistre le briefing du jour dans data/briefings/ (defaut: True).
    """
    return _build_daily_briefing(
        load_settings(),
        days_back=days_back,
        days_ahead=days_ahead,
        save=save,
    )


# ---------------------------------------------------------------------------
# Pillar 4 : Persistent Agent Memory & LightRAG Knowledge Graph + Versions
# ---------------------------------------------------------------------------


@mcp.tool()
def remember_fact(
    content: str,
    category: str = "general",
    project: str = "",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Enregistre un fait, une preference, une decision projet ou une action dans la memoire agentique persistante.

    Args:
        content: Fait ou regle a retenir.
        category: Categorie parmi ["preference", "decision", "project", "person", "action", "general"].
        project: Nom du projet associe (optionnel).
        tags: Mots-cles optionnels.
    """
    return _remember_fact(
        load_settings(),
        content=content,
        category=category,
        project=project,
        tags=tags,
        source="mcp",
    )


@mcp.tool()
def recall_memory(
    query: str = "",
    project: str | None = None,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Retrouve les souvenirs pertinents dans la memoire agentique persistante.

    Args:
        query: Mots-cles ou question (optionnel : vide retourne les souvenirs recents/preferences).
        project: Filtre projet optionnel.
        limit: Nombre max de souvenirs (defaut: 8).
    """
    return _recall_memories(load_settings(), query=query, project=project, limit=limit)


@mcp.tool()
def forget_memory(memory_id: str) -> dict[str, Any]:
    """Supprime une entree de la memoire persistante par son identifiant (`mem_...`)."""
    return _forget_memory(load_settings(), memory_id=memory_id)


@mcp.tool()
def query_knowledge_graph(
    entity: str = "",
    limit: int = 25,
) -> dict[str, Any]:
    """Interroge le graphe d'entites LightRAG SQLite (Projets <-> Personnes <-> Organisations <-> Documents/Mails).

    Args:
        entity: Nom d'un projet, d'une personne, d'une organisation ou d'un document. Si vide, renvoie la vue globale du graphe.
        limit: Nombre max de voisins par type (defaut: 25).
    """
    settings = load_settings()
    if not (entity or "").strip():
        return _get_graph_overview(settings, top_n=min(limit, 20))
    return _query_knowledge_graph(settings, entity=entity, limit=limit)


@mcp.tool()
def find_document_versions(
    query: str = "",
    project: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Detecte les documents existant en plusieurs versions / doublons et identifie la version la plus recente.

    Args:
        query: Filtre optionnel sur le nom du document.
        project: Filtre optionnel sur le nom du projet.
        limit: Nombre maximal de groupes retournes (defaut: 20).
    """
    return _find_document_versions(load_settings(), query=query, project=project, limit=limit)


def main() -> None:
    parser = argparse.ArgumentParser(description="Serveur MCP local-doc-rag (stdio ou streamable-http).")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="Transport MCP (defaut: stdio).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Hote HTTP pour streamable-http (defaut: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8766, help="Port HTTP pour streamable-http (defaut: 8766).")
    args = parser.parse_args()

    if args.transport == "streamable-http":
        import uvicorn

        http_app = mcp.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, host=args.host)
        uvicorn.run(http_app, host=args.host, port=args.port, log_level="warning")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
