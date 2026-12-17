"""Memoire agentique persistante (locale, JSON dans data/agent_memory.json).

Stocke les preferences utilisateur, decisions projets, roles d'interlocuteurs et
actions a suivre entre les sessions (interface web et serveur MCP).
"""

from __future__ import annotations

import json
import re
import threading
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings

VALID_CATEGORIES = {"preference", "decision", "project", "person", "action", "general"}
_LOCK = threading.Lock()


def _norm(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower().strip()


def _load_raw(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("memories"), list):
            return data["memories"]
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def _save_raw(path: Path, memories: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(memories),
        "memories": memories,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def remember_fact(
    settings: Settings,
    content: str,
    *,
    category: str = "general",
    project: str = "",
    tags: list[str] | None = None,
    source: str = "user",
) -> dict[str, Any]:
    """Enregistre ou met a jour un fait dans la memoire persistante."""
    clean = (content or "").strip()
    if not clean:
        raise ValueError("Le contenu a memoriser ne peut pas etre vide.")
    cat = (category or "general").strip().lower()
    if cat not in VALID_CATEGORIES:
        cat = "general"
    proj = (project or "").strip()
    clean_tags = sorted({t.strip() for t in (tags or []) if t and t.strip()})[:10]
    now = datetime.now(timezone.utc).isoformat()
    norm_clean = _norm(clean)

    with _LOCK:
        memories = _load_raw(settings.memory_path)
        # Deduplication simple sur contenu normalise identique
        for item in memories:
            if _norm(str(item.get("content", ""))) == norm_clean:
                item["category"] = cat
                if proj:
                    item["project"] = proj
                if clean_tags:
                    item["tags"] = sorted(set(item.get("tags") or []) | set(clean_tags))
                item["updated_at"] = now
                _save_raw(settings.memory_path, memories)
                return {"status": "updated", "memory": item}

        entry = {
            "id": f"mem_{uuid.uuid4().hex[:10]}",
            "category": cat,
            "content": clean,
            "project": proj,
            "tags": clean_tags,
            "source": (source or "user").strip(),
            "created_at": now,
            "updated_at": now,
        }
        memories.insert(0, entry)
        _save_raw(settings.memory_path, memories[:500])
        return {"status": "created", "memory": entry}


def list_memories(
    settings: Settings,
    *,
    category: str | None = None,
    project: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    with _LOCK:
        memories = _load_raw(settings.memory_path)
    cat_f = (category or "").strip().lower()
    proj_f = _norm(project or "")
    out: list[dict[str, Any]] = []
    for item in memories:
        if cat_f and str(item.get("category", "")).lower() != cat_f:
            continue
        if proj_f and proj_f not in _norm(str(item.get("project", ""))):
            continue
        out.append(item)
        if len(out) >= limit:
            break
    return out


def recall_memories(
    settings: Settings,
    query: str = "",
    *,
    project: str | None = None,
    limit: int = 8,
    include_preferences: bool = True,
) -> list[dict[str, Any]]:
    """Retrouve les souvenirs pertinents pour une requete / un projet."""
    with _LOCK:
        memories = _load_raw(settings.memory_path)
    if not memories:
        return []

    terms = [_norm(t) for t in re.findall(r"[A-Za-zÀ-ÿ0-9_-]{2,}", query or "")]
    proj_f = _norm(project or "")

    scored: list[tuple[float, dict[str, Any]]] = []
    for item in memories:
        score = 0.0
        cat = str(item.get("category", "general")).lower()
        item_proj = _norm(str(item.get("project", "")))
        haystack = _norm(
            " ".join(
                [
                    str(item.get("content", "")),
                    str(item.get("project", "")),
                    " ".join(item.get("tags") or []),
                ]
            )
        )
        if include_preferences and cat == "preference":
            score += 1.2
        if proj_f and item_proj and (proj_f in item_proj or item_proj in proj_f):
            score += 2.0
        for t in terms:
            if t in haystack:
                score += 1.5
        if not terms and not proj_f:
            score += 1.0
        if score > 0:
            scored.append((score, item))

    scored.sort(key=lambda x: (x[0], str(x[1].get("updated_at", ""))), reverse=True)
    return [item for _, item in scored[:limit]]


def forget_memory(settings: Settings, memory_id: str) -> dict[str, Any]:
    target = (memory_id or "").strip()
    if not target:
        raise ValueError("memory_id requis.")
    with _LOCK:
        memories = _load_raw(settings.memory_path)
        kept = [m for m in memories if m.get("id") != target]
        if len(kept) == len(memories):
            raise ValueError(f"Souvenir introuvable : {target}")
        _save_raw(settings.memory_path, kept)
    return {"status": "deleted", "id": target, "remaining": len(kept)}


def format_memory_context(
    settings: Settings,
    query: str,
    *,
    project: str | None = None,
    limit: int = 6,
) -> str:
    """Formate un bloc compact de memoire persistante pour injection dans un prompt."""
    items = recall_memories(settings, query=query, project=project, limit=limit)
    if not items:
        return ""
    lines = ["MÉMOIRE PERSISTANTE UTILISATEUR (faits/préférences validés) :"]
    for m in items:
        cat = str(m.get("category", "general")).upper()
        proj = f" [{m['project']}]" if m.get("project") else ""
        lines.append(f"- ({cat}){proj} {m.get('content', '')}")
    return "\n".join(lines)
