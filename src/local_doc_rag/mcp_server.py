"""Local Stdio MCP server exposing Qdrant CPU RAG tools to Antigravity."""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

# Keep stdio clean for MCP JSON-RPC and avoid hf-xet hangs on Windows
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("TQDM_DISABLE", "1")

from mcp.server.mcpserver import MCPServer

from .config import load_settings
from .outlook_sync import sync_outlook_to_dir as _sync_outlook_to_dir
from .parsers import extract_structured_text as _extract_structured_text
from .parsers import inspect_source as _inspect_source
from .pptx_builder import build_pptx as _build_pptx
from .pptx_builder import list_templates as _list_templates
from .pptx_builder import validate_pptx as _validate_pptx
from .store import LocalDocStore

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

    Pour un .pptx: renvoie le layout, les zones de texte avec leur budget de caracteres, positions (cm), tailles de police et tableaux.
    Pour un .docx: renvoie les styles disponibles, les paragraphes avec leurs styles Word exacts et les tableaux.
    Si unit_index est omis, renvoie le plan complet du document (liste des slides ou sections).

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
    """Lance une synchronisation incrementale de l'index Qdrant local depuis DOCS_DIRS et MAILS_DIRS.

    Args:
        force_reindex: Mettre a True pour reconstruire entierement l'index depuis zero.
    """
    return _get_store().sync(force=force_reindex)


@mcp.tool()
def extract_text_outline(file_path: str, max_chars: int = 35000) -> dict[str, Any]:
    """Extrait uniquement le texte structure (Markdown : titres, puces, tableaux, notes) d'un document source (.pptx, .docx, .pdf, mail).

    Ideal pour la lecture seule rapide du fond sans coordonnees visuelles ni export PNG.

    Args:
        file_path: Chemin absolu du document source (retourne par search_corpus).
        max_chars: Limite de caracteres retournee (defaut: 35000).
    """
    return _extract_structured_text(file_path=file_path, max_chars=max_chars)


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
        template_name: Nom du modele dans templates/ (ex: "MAICAL_COPIL", voir list_templates).
        slides: Liste ordonnee de specifications de slides (types: cover, agenda, bullets, two_columns, table, kpi_two_columns, process, steps_cards, table_and_card, closing).
        output_filename: Nom du fichier .pptx a enregistrer dans OUTPUTS_DIR (Bureau par defaut, optionnel).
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
def sync_outlook_mails(
    since_date: str | None = None,
    reindex: bool = True,
    force: bool = False,
    prune_deleted: bool = True,
) -> dict[str, Any]:
    """Synchronise en lecture seule les mails d'Outlook Classique (toutes boites, tous dossiers sauf corbeille/spam/systeme) vers MAILS_DIRS, purge les mails supprimes/corbeille, puis met a jour l'index Qdrant.

    Args:
        since_date: Date minimale YYYY-MM-DD optionnelle (defaut: tout l'historique).
        reindex: Lance automatiquement sync_index apres l'export (defaut: True).
        force: Re-exporte aussi les mails deja presents (defaut: False).
        prune_deleted: Supprime les exports locaux des mails envoyes a la corbeille/spam ou supprimes (defaut: True).
    """
    settings = load_settings()
    outlook_res = _sync_outlook_to_dir(
        settings=settings,
        since_date=since_date,
        force=force,
        prune_deleted=prune_deleted,
    )
    result: dict[str, Any] = {"outlook_export": outlook_res}
    if reindex:
        result["index_sync"] = _get_store().sync(force=False)
    return result


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
