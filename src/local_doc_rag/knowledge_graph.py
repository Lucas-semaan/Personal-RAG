"""Graphe leger d'entites (LightRAG local en SQLite, 0 Docker) & detecteur de versions.

Construit un graphe relationnel (Projets <-> Personnes <-> Organisations <-> Documents/Mails)
directement depuis data/manifest.json pour repondre en < 20 ms aux requetes transversales
et identifier les doublons / versions multiples d'un meme document.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .config import Settings

_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_GENERIC_DOMAINS = {
    "gmail.com",
    "outlook.com",
    "hotmail.com",
    "hotmail.fr",
    "orange.fr",
    "free.fr",
    "yahoo.fr",
    "yahoo.com",
    "laposte.net",
}


def _norm(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return re.sub(r"\s+", " ", "".join(c for c in nfkd if not unicodedata.combining(c))).lower().strip()


def _parse_person_and_org(raw: str) -> tuple[str, str, str]:
    """Extract (clean_person_label, email, org_domain) from a sender/author string."""
    s = (raw or "").strip()
    if not s:
        return "", "", ""
    m = _EMAIL_RE.search(s)
    email_addr = m.group(1).lower() if m else ""
    org = ""
    if email_addr and "@" in email_addr:
        dom = email_addr.split("@", 1)[1].lower()
        if dom not in _GENERIC_DOMAINS:
            org = dom
    # Remove <email> to keep human display name
    name_part = _EMAIL_RE.sub("", s).replace("<", "").replace(">", "").strip(' "\',;()')
    if not name_part and email_addr:
        local = email_addr.split("@", 1)[0]
        name_part = " ".join(part.capitalize() for part in re.split(r"[._-]+", local) if part)
    if len(name_part) < 2 or name_part.lower() in {"unknown", "user", "utilisateur", "admin", "microsoft"}:
        return "", email_addr, org
    return name_part[:80], email_addr, org


def _init_schema(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS nodes (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            label TEXT NOT NULL,
            norm_label TEXT NOT NULL,
            weight INTEGER NOT NULL DEFAULT 1,
            meta_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS edges (
            src TEXT NOT NULL,
            dst TEXT NOT NULL,
            relation TEXT NOT NULL,
            weight INTEGER NOT NULL DEFAULT 1,
            last_date TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (src, dst, relation)
        );
        CREATE INDEX IF NOT EXISTS idx_nodes_kind ON nodes(kind);
        CREATE INDEX IF NOT EXISTS idx_nodes_norm ON nodes(norm_label);
        CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src);
        CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst);
        """
    )


def _load_manifest_files(settings: Settings) -> tuple[dict[str, Any], float]:
    mp = settings.manifest_path
    if not mp.exists():
        return {}, 0.0
    try:
        mtime = mp.stat().st_mtime
        data = json.loads(mp.read_text(encoding="utf-8"))
        return dict(data.get("files") or {}), mtime
    except Exception:
        return {}, 0.0


def rebuild_knowledge_graph(settings: Settings) -> dict[str, Any]:
    """Construit ou met a jour le graphe d'entites SQLite depuis manifest.json."""
    t0 = time.perf_counter()
    files_map, manifest_mtime = _load_manifest_files(settings)

    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[tuple[str, str, str], dict[str, Any]] = {}

    def _add_node(nid: str, kind: str, label: str, extra: dict[str, Any] | None = None) -> None:
        if nid in nodes:
            nodes[nid]["weight"] += 1
            if extra:
                nodes[nid]["meta"].update({k: v for k, v in extra.items() if v})
        else:
            nodes[nid] = {
                "id": nid,
                "kind": kind,
                "label": label,
                "norm_label": _norm(label),
                "weight": 1,
                "meta": dict(extra or {}),
            }

    def _add_edge(src: str, dst: str, relation: str, date_iso: str = "") -> None:
        if not src or not dst or src == dst:
            return
        key = (src, dst, relation)
        if key in edges:
            edges[key]["weight"] += 1
            if date_iso and date_iso > edges[key]["last_date"]:
                edges[key]["last_date"] = date_iso
        else:
            edges[key] = {"weight": 1, "last_date": date_iso or ""}

    for fpath, info in files_map.items():
        if not isinstance(info, dict):
            continue
        uc = int(info.get("unit_count", 0))
        dt = str(info.get("doc_type", "unknown"))
        if uc == 0 or (dt == "pdf" and info.get("is_scanned")):
            continue

        fname = Path(fpath).name
        date_iso = str(info.get("date_iso") or "")
        proj = str(info.get("project") or "").strip()
        author_raw = str(info.get("author_or_sender") or "").strip()
        folder_rel = str(info.get("folder_rel") or "").strip()
        attachments = list(info.get("attachments") or [])
        recipients_raw = ""

        # Enrichir les mails .json depuis leurs en-tetes (from/to/attachments/subject) sans reindexation
        if dt == "mail" and fpath.lower().endswith(".json") and (not author_raw or not attachments):
            try:
                mp_file = Path(fpath)
                if mp_file.exists():
                    mdata = json.loads(mp_file.read_text(encoding="utf-8"))
                    if isinstance(mdata, dict):
                        author_raw = author_raw or str(mdata.get("from") or "").strip()
                        recipients_raw = str(mdata.get("to") or "").strip()
                        if not attachments and isinstance(mdata.get("attachments"), list):
                            attachments = [str(a) for a in mdata["attachments"] if a]
                        subj = str(mdata.get("subject") or "").strip()
                        if subj:
                            fname = subj[:110]
            except Exception:
                pass

        doc_kind = "mail" if dt == "mail" else "document"
        doc_nid = f"{doc_kind}:{fpath}"
        _add_node(
            doc_nid,
            doc_kind,
            fname,
            {
                "file_path": fpath,
                "doc_type": dt,
                "date_iso": date_iso,
                "project": proj,
                "folder_rel": folder_rel,
            },
        )

        proj_nid = ""
        if proj:
            proj_nid = f"project:{_norm(proj)}"
            _add_node(proj_nid, "project", proj)
            _add_edge(doc_nid, proj_nid, "BELONGS_TO_PROJECT", date_iso)

        person_label, email_addr, org = _parse_person_and_org(author_raw)
        person_nid = ""
        if person_label:
            person_key = _norm(email_addr or person_label)
            person_nid = f"person:{person_key}"
            _add_node(
                person_nid,
                "person",
                person_label,
                {"email": email_addr, "org": org},
            )
            rel = "SENT_BY" if doc_kind == "mail" else "AUTHORED_BY"
            _add_edge(doc_nid, person_nid, rel, date_iso)
            if proj_nid:
                _add_edge(person_nid, proj_nid, "PARTICIPATES_IN", date_iso)

        if org:
            org_nid = f"organization:{org}"
            _add_node(org_nid, "organization", org)
            if person_nid:
                _add_edge(person_nid, org_nid, "FROM_ORG", date_iso)
            if proj_nid:
                _add_edge(org_nid, proj_nid, "INVOLVED_IN", date_iso)

        if recipients_raw:
            for rec_part in re.split(r"[;,]", recipients_raw)[:6]:
                r_label, r_email, r_org = _parse_person_and_org(rec_part)
                if r_label:
                    r_nid = f"person:{_norm(r_email or r_label)}"
                    _add_node(r_nid, "person", r_label, {"email": r_email, "org": r_org})
                    _add_edge(doc_nid, r_nid, "SENT_TO", date_iso)
                    if proj_nid:
                        _add_edge(r_nid, proj_nid, "PARTICIPATES_IN", date_iso)
                    if r_org:
                        r_org_nid = f"organization:{r_org}"
                        _add_node(r_org_nid, "organization", r_org)
                        _add_edge(r_nid, r_org_nid, "FROM_ORG", date_iso)

        for att_name in attachments[:6]:
            if att_name:
                att_nid = f"attachment:{_norm(str(att_name))}"
                _add_node(att_nid, "attachment", str(att_name)[:100])
                _add_edge(doc_nid, att_nid, "HAS_ATTACHMENT", date_iso)

    db_path = settings.graph_db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        _init_schema(con)
        with con:
            con.execute("DELETE FROM edges")
            con.execute("DELETE FROM nodes")
            con.executemany(
                "INSERT INTO nodes (id, kind, label, norm_label, weight, meta_json) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        n["id"],
                        n["kind"],
                        n["label"],
                        n["norm_label"],
                        n["weight"],
                        json.dumps(n["meta"], ensure_ascii=False),
                    )
                    for n in nodes.values()
                ],
            )
            con.executemany(
                "INSERT INTO edges (src, dst, relation, weight, last_date) VALUES (?, ?, ?, ?, ?)",
                [(s, d, r, v["weight"], v["last_date"]) for (s, d, r), v in edges.items()],
            )
            con.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('manifest_mtime', ?)",
                (str(manifest_mtime),),
            )
    finally:
        con.close()

    by_kind = Counter(n["kind"] for n in nodes.values())
    by_rel = Counter(r for _, _, r in edges.keys())
    return {
        "status": "ok",
        "db_path": str(db_path),
        "total_nodes": len(nodes),
        "total_edges": len(edges),
        "nodes_by_kind": dict(by_kind),
        "edges_by_relation": dict(by_rel),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000),
    }


def ensure_graph_fresh(settings: Settings) -> None:
    """Reconstruit automatiquement le graphe si manifest.json a ete mis a jour."""
    db_path = settings.graph_db_path
    mp = settings.manifest_path
    if not mp.exists():
        return
    manifest_mtime = str(mp.stat().st_mtime)
    if not db_path.exists():
        rebuild_knowledge_graph(settings)
        return
    try:
        con = sqlite3.connect(str(db_path), timeout=3.0)
        try:
            row = con.execute("SELECT value FROM meta WHERE key='manifest_mtime'").fetchone()
            if not row or row[0] != manifest_mtime:
                con.close()
                rebuild_knowledge_graph(settings)
                return
        finally:
            try:
                con.close()
            except Exception:
                pass
    except Exception:
        rebuild_knowledge_graph(settings)


def get_graph_overview(settings: Settings, top_n: int = 12) -> dict[str, Any]:
    """Vue d'ensemble du graphe : top projets, personnes et organisations."""
    ensure_graph_fresh(settings)
    db_path = settings.graph_db_path
    if not db_path.exists():
        return {"total_nodes": 0, "total_edges": 0, "projects": [], "people": [], "organizations": []}

    con = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        cur = con.cursor()
        total_nodes = cur.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        total_edges = cur.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        counts = dict(cur.execute("SELECT kind, COUNT(*) FROM nodes GROUP BY kind").fetchall())

        def _top(kind: str) -> list[dict[str, Any]]:
            rows = cur.execute(
                "SELECT id, label, weight, meta_json FROM nodes WHERE kind=? ORDER BY weight DESC LIMIT ?",
                (kind, top_n),
            ).fetchall()
            return [
                {"id": r[0], "label": r[1], "weight": r[2], "meta": json.loads(r[3] or "{}")}
                for r in rows
            ]

        return {
            "total_nodes": total_nodes,
            "total_edges": total_edges,
            "nodes_by_kind": counts,
            "projects": _top("project"),
            "people": _top("person"),
            "organizations": _top("organization"),
        }
    finally:
        con.close()


def query_knowledge_graph(
    settings: Settings,
    entity: str,
    *,
    limit: int = 25,
) -> dict[str, Any]:
    """Explore le voisinage d'une entite (projet, personne, organisation ou document)."""
    ensure_graph_fresh(settings)
    db_path = settings.graph_db_path
    if not db_path.exists():
        return {"entity": entity, "matches": [], "neighbors": {}}

    q_norm = _norm(entity)
    if not q_norm:
        return {"entity": entity, "matches": [], "neighbors": {}}

    con = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        cur = con.cursor()
        matched_rows = cur.execute(
            """
            SELECT id, kind, label, weight, meta_json
            FROM nodes
            WHERE norm_label LIKE ?
               OR LOWER(meta_json) LIKE ?
            ORDER BY
                CASE kind WHEN 'project' THEN 0 WHEN 'person' THEN 1 WHEN 'organization' THEN 2 ELSE 3 END,
                weight DESC
            LIMIT 8
            """,
            (f"%{q_norm}%", f"%{q_norm}%"),
        ).fetchall()

        if not matched_rows:
            return {"entity": entity, "matches": [], "neighbors": {}}

        matches = [
            {"id": r[0], "kind": r[1], "label": r[2], "weight": r[3], "meta": json.loads(r[4] or "{}")}
            for r in matched_rows
        ]
        seed_ids = [m["id"] for m in matches[:4]]
        placeholders = ",".join("?" for _ in seed_ids)

        edge_rows = cur.execute(
            f"""
            SELECT e.src, e.dst, e.relation, e.weight, e.last_date,
                   n.id, n.kind, n.label, n.weight, n.meta_json
            FROM edges e
            JOIN nodes n ON (
                (e.src IN ({placeholders}) AND n.id = e.dst)
                OR
                (e.dst IN ({placeholders}) AND n.id = e.src)
            )
            WHERE n.id NOT IN ({placeholders})
            ORDER BY e.last_date DESC, e.weight DESC
            LIMIT ?
            """,
            [*seed_ids, *seed_ids, *seed_ids, limit * 3],
        ).fetchall()

        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        seen_nb: set[tuple[str, str]] = set()
        for src, dst, rel, ew, ldate, nid, nkind, nlabel, nw, nmeta in edge_rows:
            if (nid, rel) in seen_nb:
                continue
            seen_nb.add((nid, rel))
            if len(grouped[nkind]) >= limit:
                continue
            grouped[nkind].append(
                {
                    "id": nid,
                    "label": nlabel,
                    "relation": rel,
                    "edge_weight": ew,
                    "last_date": ldate,
                    "node_weight": nw,
                    "meta": json.loads(nmeta or "{}"),
                }
            )

        return {
            "entity": entity,
            "matches": matches,
            "neighbors": dict(grouped),
        }
    finally:
        con.close()


def find_document_versions(
    settings: Settings,
    *,
    query: str = "",
    project: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Detecte les documents ayant plusieurs versions / doublons (via doc_stem_norm)."""
    files_map, _ = _load_manifest_files(settings)
    q_norm = _norm(query)
    proj_norm = _norm(project or "")

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fpath, info in files_map.items():
        if not isinstance(info, dict):
            continue
        dt = str(info.get("doc_type", ""))
        if dt == "mail" or int(info.get("unit_count", 0)) == 0:
            continue
        stem = str(info.get("doc_stem_norm") or "").strip()
        if not stem or len(stem) < 4:
            continue
        proj = str(info.get("project") or "")
        if proj_norm and proj_norm not in _norm(proj):
            continue
        fname = Path(fpath).name
        if q_norm and q_norm not in _norm(fname) and q_norm not in stem:
            continue
        groups[f"{dt}::{stem}"].append(
            {
                "file_name": fname,
                "file_path": fpath,
                "doc_type": dt,
                "project": proj,
                "folder_rel": str(info.get("folder_rel") or ""),
                "date_iso": str(info.get("date_iso") or ""),
                "size_kb": round(int(info.get("size", 0)) / 1024, 1),
            }
        )

    version_sets: list[dict[str, Any]] = []
    for key, items in groups.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (x["date_iso"], x["size_kb"]), reverse=True)
        version_sets.append(
            {
                "group_key": key,
                "count": len(items),
                "latest": items[0],
                "older_versions": items[1:],
            }
        )

    version_sets.sort(key=lambda g: (g["count"], g["latest"]["date_iso"]), reverse=True)
    return {
        "query": query,
        "project": project or "",
        "groups_found": len(version_sets),
        "version_groups": version_sets[:limit],
    }


def build_outdated_versions_map(settings: Settings) -> dict[str, dict[str, Any]]:
    """Return a map {normalized_old_file_path: latest_info} for fast O(1) version alerts on RAG cards."""
    res = find_document_versions(settings, query="", project=None, limit=500)
    out: dict[str, dict[str, Any]] = {}
    for g in res.get("version_groups") or []:
        latest = g.get("latest") or {}
        for old in g.get("older_versions") or []:
            fp = str(old.get("file_path") or "")
            if fp:
                out[fp.lower()] = {
                    "file_name": latest.get("file_name", ""),
                    "file_path": latest.get("file_path", ""),
                    "date_iso": latest.get("date_iso", ""),
                    "group_count": g.get("count", 2),
                }
    return out


def get_graph_visual_data(
    settings: Settings,
    *,
    entity: str = "",
    limit: int = 55,
) -> dict[str, Any]:
    """Return {nodes, edges} for interactive force-directed graph visualization."""
    ensure_graph_fresh(settings)
    db_path = settings.graph_db_path
    if not db_path.exists():
        return {"nodes": [], "edges": [], "center_id": None}

    con = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        cur = con.cursor()
        q_norm = _norm(entity)
        selected_ids: set[str] = set()
        center_id: str | None = None

        if q_norm:
            seeds = cur.execute(
                """
                SELECT id FROM nodes
                WHERE norm_label LIKE ? OR LOWER(meta_json) LIKE ?
                ORDER BY CASE kind WHEN 'project' THEN 0 WHEN 'person' THEN 1 WHEN 'organization' THEN 2 ELSE 3 END, weight DESC
                LIMIT 3
                """,
                (f"%{q_norm}%", f"%{q_norm}%"),
            ).fetchall()
            seed_ids = [r[0] for r in seeds]
            if not seed_ids:
                return {"nodes": [], "edges": [], "center_id": None}
            center_id = seed_ids[0]
            selected_ids.update(seed_ids)
            ph = ",".join("?" for _ in seed_ids)
            nb_rows = cur.execute(
                f"""
                SELECT CASE WHEN src IN ({ph}) THEN dst ELSE src END AS nb_id
                FROM edges
                WHERE src IN ({ph}) OR dst IN ({ph})
                ORDER BY weight DESC, last_date DESC
                LIMIT ?
                """,
                [*seed_ids, *seed_ids, *seed_ids, max(10, limit)],
            ).fetchall()
            for (nid,) in nb_rows:
                selected_ids.add(nid)
        else:
            # Top projects + people + organizations
            for kind, lim in (("project", 14), ("person", 22), ("organization", 14)):
                rows = cur.execute(
                    "SELECT id FROM nodes WHERE kind = ? ORDER BY weight DESC LIMIT ?",
                    (kind, lim),
                ).fetchall()
                for (nid,) in rows:
                    selected_ids.add(nid)

        if not selected_ids:
            return {"nodes": [], "edges": [], "center_id": None}

        id_list = list(selected_ids)[: max(15, limit + 10)]
        ph = ",".join("?" for _ in id_list)
        node_rows = cur.execute(
            f"SELECT id, kind, label, weight, meta_json FROM nodes WHERE id IN ({ph})",
            id_list,
        ).fetchall()
        nodes = [
            {
                "id": r[0],
                "kind": r[1],
                "label": r[2],
                "weight": int(r[3] or 1),
                "meta": json.loads(r[4] or "{}"),
            }
            for r in node_rows
        ]
        valid_ids = {n["id"] for n in nodes}
        edge_rows = cur.execute(
            f"""
            SELECT src, dst, relation, weight, last_date
            FROM edges
            WHERE src IN ({ph}) AND dst IN ({ph})
            ORDER BY weight DESC
            LIMIT 160
            """,
            [*id_list, *id_list],
        ).fetchall()
        edges = [
            {
                "src": r[0],
                "dst": r[1],
                "relation": r[2],
                "weight": int(r[3] or 1),
                "last_date": r[4] or "",
            }
            for r in edge_rows
            if r[0] in valid_ids and r[1] in valid_ids and r[0] != r[1]
        ]
        return {"nodes": nodes, "edges": edges, "center_id": center_id}
    finally:
        con.close()
