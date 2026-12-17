"""Connecteur Zotero local (lecture seule sur zotero.sqlite, zero verrou).

Permet d'interroger la bibliotheque scientifique Zotero locale (titres, auteurs,
resumes, DOI, revues, collections, tags, notes et chemins PDF locaux) sans jamais
modifier ni bloquer la base Zotero ouverte.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

from .config import Settings

logger = logging.getLogger(__name__)


def _strip_accents_lower(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower().strip()


def _resolve_zotero_db(settings: Settings | None = None, zotero_dir: Path | None = None) -> Path | None:
    if zotero_dir is not None:
        db = Path(zotero_dir) / "zotero.sqlite"
        return db if db.exists() else None
    if settings is not None and settings.zotero_dir is not None:
        db = settings.zotero_dir / "zotero.sqlite"
        return db if db.exists() else None
    default_db = Path.home() / "Zotero" / "zotero.sqlite"
    return default_db if default_db.exists() else None


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    # immutable=1 evite tout blocage meme si Zotero est ouvert en ecriture WAL
    uri = f"file:{db_path.resolve().as_posix()}?mode=ro&immutable=1"
    return sqlite3.connect(uri, uri=True, timeout=3.0)


def get_zotero_stats(settings: Settings | None = None, zotero_dir: Path | None = None) -> dict[str, Any]:
    """Retourne les statistiques generales de la bibliotheque Zotero locale."""
    db_path = _resolve_zotero_db(settings, zotero_dir)
    if db_path is None:
        return {"available": False, "reason": "Base Zotero introuvable (definir ZOTERO_DATA_DIR dans .env)."}

    con = _connect_readonly(db_path)
    try:
        cur = con.cursor()
        total_refs = cur.execute(
            """
            SELECT COUNT(*) FROM items i
            JOIN itemTypes it ON i.itemTypeID = it.itemTypeID
            WHERE it.typeName NOT IN ('attachment', 'note', 'annotation')
              AND i.itemID NOT IN (SELECT itemID FROM deletedItems)
            """
        ).fetchone()[0]
        total_pdfs = cur.execute(
            """
            SELECT COUNT(*) FROM itemAttachments
            WHERE contentType = 'application/pdf'
            """
        ).fetchone()[0]
        collections = [
            {"id": r[0], "name": r[1]}
            for r in cur.execute(
                "SELECT collectionID, collectionName FROM collections ORDER BY collectionName ASC"
            ).fetchall()
        ]
        return {
            "available": True,
            "db_path": str(db_path),
            "total_references": int(total_refs),
            "total_pdf_attachments": int(total_pdfs),
            "collections_count": len(collections),
            "collections": collections[:100],
        }
    finally:
        con.close()


def _resolve_attachment_path(zotero_root: Path, item_key: str, raw_path: str | None) -> str:
    if not raw_path:
        return ""
    if raw_path.startswith("storage:"):
        fname = raw_path[len("storage:") :]
        candidate = zotero_root / "storage" / item_key / fname
        return str(candidate) if candidate.exists() else ""
    p = Path(raw_path)
    return str(p) if p.exists() else ""


def search_zotero(
    query: str,
    *,
    settings: Settings | None = None,
    zotero_dir: Path | None = None,
    collection: str | None = None,
    year_from: int | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Recherche rapide en lecture seule dans la bibliotheque Zotero locale."""
    db_path = _resolve_zotero_db(settings, zotero_dir)
    if db_path is None:
        return {
            "available": False,
            "results": [],
            "reason": "Base Zotero introuvable (definir ZOTERO_DATA_DIR dans .env).",
        }

    limit = max(1, min(int(limit), 30))
    zotero_root = db_path.parent
    raw_terms = [t for t in re.findall(r"[A-Za-zÀ-ÿ0-9_-]{2,}", query or "") if len(t) >= 2]
    terms_norm = [_strip_accents_lower(t) for t in raw_terms]
    col_filter = (collection or "").strip()

    con = _connect_readonly(db_path)
    try:
        cur = con.cursor()
        # 1. Filtrer d'abord en SQL sur les valeurs de champs, auteurs ou tags (tres rapide meme sur 77k items)
        where_clauses = [
            "it.typeName NOT IN ('attachment', 'note', 'annotation')",
            "i.itemID NOT IN (SELECT itemID FROM deletedItems)",
        ]
        params: list[Any] = []

        if col_filter:
            where_clauses.append(
                """
                i.itemID IN (
                    SELECT ci.itemID FROM collectionItems ci
                    JOIN collections c ON ci.collectionID = c.collectionID
                    WHERE LOWER(c.collectionName) LIKE LOWER(?)
                )
                """
            )
            params.append(f"%{col_filter}%")

        if raw_terms:
            term_or_parts: list[str] = []
            for t in raw_terms[:6]:
                like_p = f"%{t}%"
                term_or_parts.append(
                    """
                    (
                        i.itemID IN (
                            SELECT id.itemID FROM itemData id
                            JOIN itemDataValues idv ON id.valueID = idv.valueID
                            WHERE idv.value LIKE ?
                        )
                        OR i.itemID IN (
                            SELECT ic.itemID FROM itemCreators ic
                            JOIN creators cr ON ic.creatorID = cr.creatorID
                            WHERE cr.lastName LIKE ? OR cr.firstName LIKE ?
                        )
                        OR i.itemID IN (
                            SELECT itg.itemID FROM itemTags itg
                            JOIN tags tg ON itg.tagID = tg.tagID
                            WHERE tg.name LIKE ?
                        )
                    )
                    """
                )
                params.extend([like_p, like_p, like_p, like_p])
            where_clauses.append("(" + " OR ".join(term_or_parts) + ")")

        sql = f"""
            SELECT i.itemID, i.key, it.typeName, i.dateModified
            FROM items i
            JOIN itemTypes it ON i.itemTypeID = it.itemTypeID
            WHERE {' AND '.join(where_clauses)}
            ORDER BY i.dateModified DESC
            LIMIT 250
        """
        candidate_rows = cur.execute(sql, params).fetchall()
        if not candidate_rows:
            return {"available": True, "query": query, "count": 0, "results": []}

        item_ids = [r[0] for r in candidate_rows]
        placeholders = ",".join("?" for _ in item_ids)

        # 2. Hydrater les champs cles en batch
        field_map: dict[int, dict[str, str]] = {iid: {} for iid in item_ids}
        for iid, fname, val in cur.execute(
            f"""
            SELECT id.itemID, f.fieldName, idv.value
            FROM itemData id
            JOIN fields f ON id.fieldID = f.fieldID
            JOIN itemDataValues idv ON id.valueID = idv.valueID
            WHERE id.itemID IN ({placeholders})
              AND f.fieldName IN ('title', 'date', 'DOI', 'abstractNote', 'publicationTitle', 'url', 'bookTitle')
            """,
            item_ids,
        ):
            field_map[iid][fname] = str(val or "")

        creators_map: dict[int, list[str]] = {iid: [] for iid in item_ids}
        for iid, last_n, first_n in cur.execute(
            f"""
            SELECT ic.itemID, cr.lastName, cr.firstName
            FROM itemCreators ic
            JOIN creators cr ON ic.creatorID = cr.creatorID
            WHERE ic.itemID IN ({placeholders})
            ORDER BY ic.itemID, ic.orderIndex
            """,
            item_ids,
        ):
            full = f"{last_n}, {first_n}".strip(", ") if first_n else str(last_n or "")
            if full:
                creators_map[iid].append(full)

        tags_map: dict[int, list[str]] = {iid: [] for iid in item_ids}
        for iid, tname in cur.execute(
            f"""
            SELECT itg.itemID, tg.name
            FROM itemTags itg
            JOIN tags tg ON itg.tagID = tg.tagID
            WHERE itg.itemID IN ({placeholders})
            """,
            item_ids,
        ):
            if tname:
                tags_map[iid].append(str(tname))

        cols_map: dict[int, list[str]] = {iid: [] for iid in item_ids}
        for iid, cname in cur.execute(
            f"""
            SELECT ci.itemID, c.collectionName
            FROM collectionItems ci
            JOIN collections c ON ci.collectionID = c.collectionID
            WHERE ci.itemID IN ({placeholders})
            """,
            item_ids,
        ):
            if cname:
                cols_map[iid].append(str(cname))

        pdfs_map: dict[int, list[str]] = {iid: [] for iid in item_ids}
        for parent_id, att_key, att_path in cur.execute(
            f"""
            SELECT ia.parentItemID, ai.key, ia.path
            FROM itemAttachments ia
            JOIN items ai ON ia.itemID = ai.itemID
            WHERE ia.parentItemID IN ({placeholders})
              AND ia.contentType = 'application/pdf'
            """,
            item_ids,
        ):
            resolved = _resolve_attachment_path(zotero_root, str(att_key), att_path)
            if resolved:
                pdfs_map[parent_id].append(resolved)

        # 3. Scorer par pertinence multi-termes (titre > auteurs/tags > resume)
        scored: list[tuple[float, dict[str, Any]]] = []
        for iid, ikey, itype, dmod in candidate_rows:
            flds = field_map.get(iid, {})
            title = flds.get("title", "").strip()
            date_str = flds.get("date", "").strip()
            m_yr = re.search(r"(19|20)\d{2}", date_str)
            year_int = int(m_yr.group(0)) if m_yr else None
            if year_from is not None and (year_int is None or year_int < year_from):
                continue

            abstract = flds.get("abstractNote", "").strip()
            journal = (flds.get("publicationTitle") or flds.get("bookTitle") or "").strip()
            doi = flds.get("DOI", "").strip()
            url = flds.get("url", "").strip()
            authors = creators_map.get(iid, [])
            tags = tags_map.get(iid, [])
            cols = cols_map.get(iid, [])
            pdfs = pdfs_map.get(iid, [])

            title_norm = _strip_accents_lower(title)
            meta_norm = _strip_accents_lower(" ".join(authors + tags + cols + [journal, doi]))
            abs_norm = _strip_accents_lower(abstract)

            score = 0.0
            matched_terms = 0
            for tn in terms_norm:
                hit = False
                if tn in title_norm:
                    score += 3.0
                    hit = True
                if tn in meta_norm:
                    score += 1.5
                    hit = True
                if tn in abs_norm:
                    score += 0.8
                    hit = True
                if hit:
                    matched_terms += 1
            if terms_norm and matched_terms == len(terms_norm):
                score += 2.5
            if year_int:
                score += (year_int - 1980) * 0.005

            scored.append(
                (
                    score,
                    {
                        "zotero_key": ikey,
                        "item_type": itype,
                        "title": title or "(Sans titre)",
                        "authors": authors[:8],
                        "year": year_int,
                        "date": date_str,
                        "journal": journal,
                        "doi": doi,
                        "url": url,
                        "collections": cols,
                        "tags": tags[:10],
                        "pdf_paths": pdfs,
                        "abstract": abstract[:800],
                        "score": round(score, 3),
                    },
                )
            )

        scored.sort(key=lambda x: x[0], reverse=True)
        top_results = [item for _, item in scored[:limit]]
        return {
            "available": True,
            "query": query,
            "count": len(top_results),
            "results": top_results,
        }
    finally:
        con.close()
