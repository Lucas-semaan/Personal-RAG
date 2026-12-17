"""CLI for indexing local SharePoint/OneDrive folders and testing search."""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import load_settings
from .store import LocalDocStore


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        stream=sys.stderr,
    )

    parser = argparse.ArgumentParser(
        description="Indexeur et outil de test pour le mini-RAG local Qdrant CPU."
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-indexe entierement tous les fichiers (reconstruit la collection).",
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        help="Affiche les statistiques de l'index actuel sans re-indexer.",
    )
    parser.add_argument(
        "--query",
        type=str,
        default=None,
        help="Execute une requete de test hybride apres (ou sans) indexation.",
    )
    parser.add_argument(
        "--type",
        dest="doc_types",
        action="append",
        choices=["pptx", "docx", "pdf", "excel", "mail"],
        help="Filtre la requete sur un ou plusieurs types de documents.",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=5,
        help="Nombre de resultats a retourner pour --query (defaut: 5).",
    )
    args = parser.parse_args()

    settings = load_settings()
    store = LocalDocStore(settings)

    if args.stats:
        print(json.dumps(store.stats(), ensure_ascii=False, indent=2))
        return

    if args.query:
        results = store.search(query=args.query, doc_types=args.doc_types, top_k=args.top_k)
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return

    summary = store.sync(force=args.force)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
