"""Provider-agnostic local web interface backed by Qdrant CPU RAG."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, AsyncIterator

# Avoid hf-xet hangs on Windows/corporate proxies and noisy symlink warnings
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("TQDM_DISABLE", "1")

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .automation import BackgroundAutomationManager
from .briefings import build_daily_briefing, get_latest_briefing
from .config import PROJECT_ROOT, Settings, load_settings
from .knowledge_graph import (
    find_document_versions,
    get_graph_overview,
    query_knowledge_graph,
    rebuild_knowledge_graph,
)
from .mcp_server import mcp as mcp_server_instance
from .memory import forget_memory, format_memory_context, list_memories, remember_fact
from .outlook_connectors import create_outlook_draft, list_upcoming_meetings
from .providers import (
    PROVIDER_METADATA,
    get_providers_status,
    load_llm_config,
    save_llm_config,
    stream_llm_answer,
)
from .skills_engine import list_all_skills, resolve_slash_command
from .sources_manager import (
    add_source_folder,
    delete_manual_file,
    get_manual_uploads_dir,
    get_sync_script_path,
    list_all_sources,
    pick_folder_native,
    save_uploaded_file,
    toggle_or_remove_source_folder,
)
from .temporal import TemporalPlan, format_french_date, parse_temporal_query, search_mails_by_date
from .zotero_connector import get_zotero_stats, search_zotero

logger = logging.getLogger("local_doc_rag.web")

STATIC_DIR = Path(__file__).resolve().parent / "static"
CHATS_FILE = PROJECT_ROOT / "data" / "chats.json"

_settings: Settings | None = None
_store: Any = None
_sync_lock = asyncio.Lock()
_store_lock = threading.Lock()
_chats_lock = threading.Lock()
_embedder_ready = False
_embedder_error: str | None = None


def _get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def _reload_settings() -> Settings:
    global _settings, _store
    _settings = load_settings()
    with _store_lock:
        if _store is not None:
            _store.settings = _settings
    return _settings


def _get_store() -> Any:
    global _store
    if _store is None:
        from .store import LocalDocStore

        # Keep Qdrant warm for 25s across consecutive queries, then auto-release lock
        _store = LocalDocStore(_get_settings(), keep_open_seconds=25.0)
    return _store


def _fast_manifest_stats() -> dict[str, Any]:
    """Read manifest.json directly (< 10 ms) without waiting for fastembed/qdrant_client imports."""
    from collections import Counter

    settings = _get_settings()
    manifest: dict[str, Any] = {"files": {}, "last_sync": None}
    if settings.manifest_path.exists():
        try:
            manifest = json.loads(settings.manifest_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    files_map: dict[str, Any] = manifest.get("files", {})
    by_type: dict[str, int] = {}
    units_by_type: dict[str, int] = {}
    projects: Counter[str] = Counter()
    hidden_scanned = 0
    for info in files_map.values():
        dt = str(info.get("doc_type", "unknown"))
        uc = int(info.get("unit_count", 0))
        if uc == 0 or (dt == "pdf" and info.get("is_scanned")):
            if dt == "pdf":
                hidden_scanned += 1
            continue
        by_type[dt] = by_type.get(dt, 0) + 1
        units_by_type[dt] = units_by_type.get(dt, 0) + uc
        proj = str(info.get("project") or "").strip()
        if proj:
            projects[proj] += 1
    return {
        "docs_dirs": [str(d) for d in settings.docs_dirs],
        "mails_dirs": [str(d) for d in settings.mails_dirs],
        "qdrant_path": str(settings.qdrant_path),
        "qdrant_url": settings.qdrant_url,
        "qdrant_mode": "server" if settings.qdrant_url else "embedded",
        "dense_model": settings.dense_model,
        "sparse_model": settings.sparse_model,
        "rerank_mode": settings.rerank_mode,
        "last_sync": manifest.get("last_sync"),
        "files_by_type": by_type,
        "units_by_type": units_by_type,
        "total_files": sum(by_type.values()),
        "total_units": sum(units_by_type.values()),
        "projects": [{"name": name, "count": cnt} for name, cnt in projects.most_common()],
        "hidden_scanned_pdfs_count": hidden_scanned,
    }


def _warm_embedders() -> None:
    """Pre-load FastEmbed dense + BM25 models in background so first query is instant."""
    global _embedder_ready, _embedder_error
    try:
        with _store_lock:
            store = _get_store()
            store._get_dense_embedder()
            store._get_sparse_embedder()
        _embedder_ready = True
        logger.info("Modeles FastEmbed + BM25 precharges en memoire.")
    except Exception as exc:
        _embedder_error = str(exc)
        logger.exception("Echec du prechargement des modeles FastEmbed: %s", exc)


def _safe_search(
    query: str,
    doc_types: list[str] | None,
    top_k: int,
    date_from_ymd: int | None = None,
    date_to_ymd: int | None = None,
    project: str | None = None,
    mail_direction: str | None = None,
    has_attachments: bool | None = None,
) -> list[dict[str, Any]]:
    with _store_lock:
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


def _smart_retrieve(
    query: str,
    doc_types: list[str] | None,
    top_k: int,
    project: str | None = None,
) -> tuple[list[dict[str, Any]], TemporalPlan]:
    """Combine exact date-based mail filtering with natively filtered hybrid Qdrant search."""
    settings = _get_settings()
    plan = parse_temporal_query(query)
    clean_project = project.strip() if project and project.strip() and project.strip() != "all" else None

    effective_types = list(doc_types) if doc_types else None
    if effective_types is None and plan.mail_intent:
        effective_types = ["mail"]

    label_parts: list[str] = []
    if clean_project:
        label_parts.append(f"Projet {clean_project}")
    if plan.label:
        label_parts.append(plan.label)
    if plan.wants_attachments:
        label_parts.append("Avec PJ")
    if label_parts:
        plan.label = " · ".join(label_parts)

    # 1. Exact chronological retrieval for temporal/recency mail queries (< 40 ms)
    if plan.is_temporal and (
        effective_types == ["mail"] or (plan.mail_intent and effective_types and "mail" in effective_types)
    ):
        mail_limit = max(top_k, 20) if (plan.date_from or plan.date_to) else max(top_k, 12)
        mails = search_mails_by_date(settings, plan, limit=mail_limit, project=clean_project)
        if effective_types == ["mail"]:
            return mails, plan
        other_types = [t for t in effective_types if t != "mail"]
        other_docs = (
            _safe_search(
                query,
                other_types,
                top_k,
                date_from_ymd=plan.date_from_ymd,
                date_to_ymd=plan.date_to_ymd,
                project=clean_project,
            )
            if other_types
            else []
        )
        return mails + other_docs, plan

    # 2. Native Qdrant filtered hybrid search (only apply date range on docs if explicitly requested)
    use_date_filter = plan.mail_intent or plan.apply_to_docs
    results = _safe_search(
        query,
        effective_types,
        top_k,
        date_from_ymd=plan.date_from_ymd if use_date_filter else None,
        date_to_ymd=plan.date_to_ymd if use_date_filter else None,
        project=clean_project,
        mail_direction=plan.mail_direction if (plan.mail_intent and plan.mail_direction != "all") else None,
        has_attachments=True if plan.wants_attachments else None,
    )
    return results, plan


def _is_path_allowed(target: Path, settings: Settings) -> bool:
    """Only allow opening files inside configured RAG directories."""
    try:
        resolved = target.resolve(strict=True)
    except OSError:
        return False
    allowed_roots = [
        *settings.docs_dirs,
        *settings.mails_dirs,
        get_manual_uploads_dir(settings),
        settings.templates_dir,
        settings.outputs_dir,
    ]
    if settings.zotero_dir is not None:
        allowed_roots.append(settings.zotero_dir)
    for root in allowed_roots:
        try:
            resolved.relative_to(root.resolve())
            return True
        except Exception:
            continue
    return False


def _build_rag_prompts(
    question: str,
    sources: list[dict[str, Any]],
    history: list[dict[str, str]],
    plan: TemporalPlan | None = None,
    *,
    memory_context: str = "",
    extra_context: str = "",
) -> tuple[str, str, str]:
    """Return (system_prompt, user_prompt, combined_prompt) for API and CLI providers."""
    from datetime import datetime as _dt

    now = _dt.now()
    today_fr = format_french_date(now.date())
    today_iso = now.date().isoformat()

    sys_lines: list[str] = [
        "Tu es un assistant documentaire francophone expert travaillant sur la base documentaire locale de l'utilisateur (documents PPTX, DOCX, PDF, tableurs Excel/CSV et mails Outlook).",
        f"DATE ACTUELLE : {today_fr} ({today_iso}), {now.strftime('%H:%M')}.",
    ]
    if plan and plan.label:
        sys_lines.append(
            f"FILTRE APPLIQUE PAR LE RAG : {plan.label} "
            f"({len(sources)} element(s) trouve(s) dans la base locale)."
        )
    if memory_context:
        sys_lines.append("")
        sys_lines.append(memory_context)
    sys_lines.extend(
        [
            "REGLES STRICTES :",
            "1. Reponds en francais clair, structure (titres courts, puces, tableaux Markdown si utile) et concis.",
            "2. Appuie-toi UNIQUEMENT sur les EXTRAITS SOURCES (et le contexte connecte fourni) pour les faits, chiffres, dates, noms et decisions.",
            "3. Cite systematiquement tes sources avec des crochets numerotes correspondant aux extraits : [1], [2], etc. (ou [Z1] pour Zotero).",
            "4. Si aucun extrait ne correspond a la periode ou au sujet demande, dis-le clairement et invite l'utilisateur a synchroniser les sources ou mails depuis le panneau lateral.",
            "5. N'utilise aucun outil externe, ne lis pas de fichiers locaux et n'execute aucune commande : tout le contexte necessaire est deja fourni.",
        ]
    )
    system_prompt = "\n".join(sys_lines)

    user_lines: list[str] = []
    if extra_context:
        user_lines.append("=== CONTEXTE CONNECTÉ (WORKFLOW / OUTLOOK / ZOTERO / GRAPHE) ===")
        user_lines.append(extra_context.strip())
        user_lines.append("")
    if history:
        user_lines.append("=== HISTORIQUE RECENT DE LA CONVERSATION ===")
        for turn in history[-6:]:
            role = "Utilisateur" if turn.get("role") == "user" else "Assistant"
            content = str(turn.get("content", "")).strip()
            if content:
                user_lines.append(f"{role} : {content[:1200]}")
        user_lines.append("")

    user_lines.append("=== EXTRAITS SOURCES TROUVES DANS LA BASE LOCALE ===")
    if not sources:
        user_lines.append("(Aucun extrait pertinent trouve dans l'index local pour cette requete.)")
    else:
        for idx, src in enumerate(sources, start=1):
            meta = src.get("metadata") or {}
            extra_parts: list[str] = []
            if src.get("project"):
                extra_parts.append(f"Projet: {src['project']}")
            if src.get("folder_rel"):
                extra_parts.append(f"Dossier: {src['folder_rel']}")
            if meta.get("subject"):
                extra_parts.append(f"Objet: {meta['subject']}")
            if src.get("author_or_sender") or meta.get("sender") or meta.get("author"):
                who = src.get("author_or_sender") or meta.get("sender") or meta.get("author")
                extra_parts.append(f"Auteur/De: {who}")
            if meta.get("date"):
                extra_parts.append(f"Date: {meta['date']}")
            elif src.get("date_iso"):
                extra_parts.append(f"Date: {src['date_iso']}")
            elif src.get("mtime_iso"):
                extra_parts.append(f"Modifie: {str(src['mtime_iso'])[:10]}")
            if src.get("attachments"):
                extra_parts.append(f"PJ: {', '.join(src['attachments'][:5])}")
            extra_str = f" | {' | '.join(extra_parts)}" if extra_parts else ""
            user_lines.append(
                f"[{idx}] {src.get('file_name', 'Document')} "
                f"({str(src.get('doc_type', '')).upper()} — {src.get('unit_label', '')}"
                f" — score {src.get('score', 0):.3f}{extra_str})"
            )
            user_lines.append(f"Chemin: {src.get('file_path', '')}")
            user_lines.append(str(src.get("excerpt", "")).strip())
            user_lines.append("---")

    user_lines.append("")
    user_lines.append("=== QUESTION DE L'UTILISATEUR ===")
    user_lines.append(question.strip())

    user_prompt = "\n".join(user_lines)
    combined_prompt = f"{system_prompt}\n\n{user_prompt}"
    return system_prompt, user_prompt, combined_prompt


def _build_direct_chat_prompts(
    question: str,
    history: list[dict[str, str]],
    *,
    memory_context: str = "",
    extra_context: str = "",
) -> tuple[str, str, str]:
    """Return (system_prompt, user_prompt, combined_prompt) for direct LLM chat WITHOUT RAG."""
    from datetime import datetime as _dt

    now = _dt.now()
    today_fr = format_french_date(now.date())
    today_iso = now.date().isoformat()

    sys_lines: list[str] = [
        "Tu es un assistant IA francophone polyvalent, clair, precis et utile.",
        f"DATE ACTUELLE : {today_fr} ({today_iso}), {now.strftime('%H:%M')}.",
        "Reponds directement a l'utilisateur (mode Chat direct, sans recherche RAG dans la base documentaire).",
    ]
    if memory_context:
        sys_lines.append("")
        sys_lines.append(memory_context)
    system_prompt = "\n".join(sys_lines)

    user_lines: list[str] = []
    if extra_context:
        user_lines.append(extra_context.strip())
        user_lines.append("")
    if history:
        user_lines.append("=== HISTORIQUE RECENT DE LA CONVERSATION ===")
        for turn in history[-10:]:
            role = "Utilisateur" if turn.get("role") == "user" else "Assistant"
            content = str(turn.get("content", "")).strip()
            if content:
                user_lines.append(f"{role} : {content[:1500]}")
        user_lines.append("")
    user_lines.append(question.strip())
    user_prompt = "\n".join(user_lines)
    combined_prompt = f"{system_prompt}\n\n{user_prompt}"
    return system_prompt, user_prompt, combined_prompt


def _sse(event: str, payload: dict[str, Any]) -> bytes:
    data = json.dumps(payload, ensure_ascii=False)
    return f"event: {event}\ndata: {data}\n\n".encode("utf-8")


# --- Persistent Server-Side Chat Storage ---


def _load_chats_disk() -> list[dict[str, Any]]:
    with _chats_lock:
        if not CHATS_FILE.exists():
            return []
        try:
            data = json.loads(CHATS_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []


def _save_chats_disk(chats: list[dict[str, Any]]) -> None:
    with _chats_lock:
        CHATS_FILE.parent.mkdir(parents=True, exist_ok=True)
        CHATS_FILE.write_text(
            json.dumps(chats[:50], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


# --- Route Handlers ---


async def index_page(request: Request) -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


async def favicon_ico(request: Request) -> FileResponse:
    ico = STATIC_DIR / "app.ico"
    if ico.exists():
        return FileResponse(ico, media_type="image/x-icon")
    return FileResponse(STATIC_DIR / "favicon.png", media_type="image/png")


async def api_health(request: Request) -> JSONResponse:
    cfg = load_llm_config()
    return JSONResponse(
        {
            "status": "ok",
            "embedder_ready": _embedder_ready,
            "embedder_error": _embedder_error,
            "active_provider": cfg.get("active_provider", "agy"),
            "active_model": cfg.get("active_model", "auto"),
        }
    )


async def api_stats(request: Request) -> JSONResponse:
    stats = await asyncio.to_thread(_fast_manifest_stats)
    prov_status = await get_providers_status()
    stats["embedder_ready"] = _embedder_ready
    stats["embedder_error"] = _embedder_error
    stats["active_provider"] = prov_status["active_provider"]
    stats["active_model"] = prov_status["active_model"]
    active_p = next(
        (p for p in prov_status["providers"] if p["id"] == prov_status["active_provider"]),
        None,
    )
    stats["active_provider_available"] = bool(active_p and active_p["available"])
    stats["active_provider_label"] = active_p["short_label"] if active_p else prov_status["active_provider"]
    stats["active_provider_status"] = active_p["status_text"] if active_p else ""
    return JSONResponse(stats)


async def api_audit(request: Request) -> JSONResponse:
    report = await asyncio.to_thread(lambda: _get_store().audit())
    return JSONResponse(report)


# --- Providers API ---


async def api_get_providers(request: Request) -> JSONResponse:
    return JSONResponse(await get_providers_status())


async def api_update_providers(request: Request) -> JSONResponse:
    body = await request.json()
    save_llm_config(body if isinstance(body, dict) else {})
    return JSONResponse(await get_providers_status())


def _update_env_vars(updates: dict[str, str]) -> None:
    env_path = PROJECT_ROOT / ".env"
    lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines() if env_path.exists() else []
    remaining = dict(updates)
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        replaced = False
        for k in list(remaining.keys()):
            if stripped.startswith(f"{k}="):
                out.append(f"{k}={remaining.pop(k)}")
                replaced = True
                break
        if not replaced:
            out.append(line)
    for k, v in remaining.items():
        out.append(f"{k}={v}")
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")
    for k, v in updates.items():
        os.environ[k] = v


async def api_update_rag_settings(request: Request) -> JSONResponse:
    body = await request.json()
    updates: dict[str, str] = {}
    if "rerank_mode" in body:
        rm = str(body["rerank_mode"]).strip().lower()
        if rm in {"lexical", "cross_encoder", "none"}:
            updates["RERANK_MODE"] = rm
    if updates:
        await asyncio.to_thread(_update_env_vars, updates)
        _reload_settings()
    s = _get_settings()
    return JSONResponse(
        {
            "status": "ok",
            "rerank_mode": s.rerank_mode,
            "qdrant_mode": "server" if s.qdrant_url else "embedded",
        }
    )


# --- Sources & Indexing Management API ---


async def api_get_sources(request: Request) -> JSONResponse:
    data = await asyncio.to_thread(list_all_sources, _get_settings())
    return JSONResponse(data)


async def api_add_folder(request: Request) -> JSONResponse:
    body = await request.json()
    folder_path = str(body.get("path", "")).strip()
    mode = str(body.get("mode", "direct")).strip().lower()
    if mode not in {"direct", "mirror"}:
        mode = "direct"
    raw_excludes = body.get("excludes") or []
    if isinstance(raw_excludes, str):
        excludes = [line.strip() for line in raw_excludes.splitlines() if line.strip()]
    elif isinstance(raw_excludes, list):
        excludes = [str(x).strip() for x in raw_excludes if str(x).strip()]
    else:
        excludes = []
    try:
        res = await asyncio.to_thread(add_source_folder, _get_settings(), folder_path, mode, excludes)
        _reload_settings()
        return JSONResponse({**res, "sources": await asyncio.to_thread(list_all_sources, _get_settings())})
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_folder_action(request: Request) -> JSONResponse:
    body = await request.json()
    folder_path = str(body.get("path", "")).strip()
    mode = str(body.get("mode", "direct")).strip().lower()
    action = str(body.get("action", "remove")).strip().lower()
    try:
        res = await asyncio.to_thread(
            toggle_or_remove_source_folder, _get_settings(), folder_path, mode, action
        )
        _reload_settings()
        return JSONResponse({**res, "sources": await asyncio.to_thread(list_all_sources, _get_settings())})
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_pick_folder(request: Request) -> JSONResponse:
    try:
        chosen = await asyncio.to_thread(pick_folder_native)
        return JSONResponse({"path": chosen})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_upload_files(request: Request) -> JSONResponse:
    try:
        form = await request.form()
        project_folder = str(form.get("project_folder", "") or "").strip()
        uploaded_items: list[dict[str, Any]] = []
        errors: list[str] = []

        for key, value in form.multi_items():
            if key != "files":
                continue
            if not hasattr(value, "read"):
                continue
            content = await value.read()
            fname = getattr(value, "filename", "document")
            try:
                saved = await asyncio.to_thread(
                    save_uploaded_file, _get_settings(), fname, content, project_folder
                )
                uploaded_items.append(saved)
            except ValueError as exc:
                errors.append(f"{fname} : {exc}")

        _reload_settings()
        if not uploaded_items and errors:
            return JSONResponse({"error": " | ".join(errors)}, status_code=400)
        return JSONResponse(
            {
                "status": "ok",
                "uploaded": uploaded_items,
                "errors": errors,
                "sources": await asyncio.to_thread(list_all_sources, _get_settings()),
            }
        )
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_delete_manual_file(request: Request) -> JSONResponse:
    body = await request.json()
    file_path = str(body.get("file_path", "")).strip()
    try:
        res = await asyncio.to_thread(delete_manual_file, _get_settings(), file_path)
        return JSONResponse({**res, "sources": await asyncio.to_thread(list_all_sources, _get_settings())})
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_index_stream(request: Request) -> StreamingResponse:
    """Stream real-time indexing / sync progress over SSE."""
    body = await request.json()
    mode = str(body.get("mode", "quick")).strip().lower()  # quick | force | outlook | full

    async def event_gen() -> AsyncIterator[bytes]:
        if _sync_lock.locked():
            yield _sse("error", {"message": "Une synchronisation ou indexation est déjà en cours."})
            yield _sse("done", {"status": "busy"})
            return

        async with _sync_lock:
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

            def _push(evt: str, payload: dict[str, Any]) -> None:
                loop.call_soon_threadsafe(queue.put_nowait, (evt, payload))

            if mode == "full":
                script_path = get_sync_script_path(_get_settings())
                if not script_path.exists():
                    yield _sse("error", {"message": f"Script introuvable : {script_path}"})
                    yield _sse("done", {"status": "error"})
                    return

                # Release warm Qdrant lock before launching external sync_rag.ps1
                with _store_lock:
                    if _store is not None:
                        _store.close_cached_client()

                yield _sse(
                    "progress",
                    {"stage": "mirror", "message": "Lancement du miroir SharePoint + Outlook + Qdrant…"},
                )
                creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                proc = await asyncio.create_subprocess_exec(
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(script_path),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    creationflags=creationflags,
                )
                assert proc.stdout is not None
                lines_count = 0
                while True:
                    raw = await proc.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").strip()
                    if line:
                        lines_count += 1
                        yield _sse("log", {"line": line})
                rc = await proc.wait()
                if rc != 0:
                    yield _sse("error", {"message": f"sync_rag.ps1 terminé avec le code {rc}."})
                    yield _sse("done", {"status": "error"})
                else:
                    yield _sse("done", {"status": "ok", "mode": "full", "lines": lines_count})
                return

            # In-process modes: quick | force | outlook
            def _worker() -> None:
                try:
                    settings = _reload_settings()
                    outlook_res = None
                    if mode == "outlook":
                        _push("progress", {"stage": "outlook", "message": "Export des mails Outlook Classique…"})
                        from .outlook_sync import sync_outlook_to_dir

                        outlook_res = sync_outlook_to_dir(settings=settings, force=False)
                        pruned_count = outlook_res.get("pruned_deleted", 0)
                        pruned_txt = f", -{pruned_count} supprimé(s)" if pruned_count else ""
                        _push(
                            "log",
                            {
                                "line": (
                                    f"Outlook : +{outlook_res.get('exported_new', 0)} nouveau(x) mail(s){pruned_txt}, "
                                    f"{outlook_res.get('skipped_existing', 0)} déjà exportés."
                                )
                            },
                        )

                    _push("progress", {"stage": "scan", "message": "Analyse des dossiers configurés…"})
                    with _store_lock:
                        store = _get_store()
                        summary = store.sync(
                            force=(mode == "force"),
                            progress_callback=lambda p: _push("progress", p),
                        )
                    _push(
                        "done",
                        {
                            "status": "ok",
                            "mode": mode,
                            "outlook_export": outlook_res,
                            "index_sync": summary,
                        },
                    )
                except Exception as exc:
                    logger.exception("Erreur indexation (%s)", mode)
                    _push("error", {"message": str(exc)})
                    _push("done", {"status": "error"})
                finally:
                    loop.call_soon_threadsafe(queue.put_nowait, None)

            thread = threading.Thread(target=_worker, daemon=True, name=f"rag-sync-{mode}")
            thread.start()

            while True:
                item = await queue.get()
                if item is None:
                    break
                evt_name, payload = item
                yield _sse(evt_name, payload)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


# --- Chats persistence API ---


async def api_get_chats(request: Request) -> JSONResponse:
    chats = await asyncio.to_thread(_load_chats_disk)
    return JSONResponse({"chats": chats})


async def api_save_chats(request: Request) -> JSONResponse:
    body = await request.json()
    chats = body.get("chats") if isinstance(body, dict) else None
    if not isinstance(chats, list):
        return JSONResponse({"error": "Format chats invalide."}, status_code=400)
    await asyncio.to_thread(_save_chats_disk, chats)
    return JSONResponse({"status": "ok", "count": min(len(chats), 50)})


async def api_delete_chat(request: Request) -> JSONResponse:
    chat_id = request.path_params.get("chat_id", "")
    chats = await asyncio.to_thread(_load_chats_disk)
    updated = [c for c in chats if c.get("id") != chat_id]
    await asyncio.to_thread(_save_chats_disk, updated)
    return JSONResponse({"status": "ok", "count": len(updated)})


# --- Search & Chat API ---


async def api_search(request: Request) -> JSONResponse:
    body = await request.json()
    query = str(body.get("query", "")).strip()
    doc_types = body.get("doc_types") or None
    project = body.get("project") or None
    top_k = int(body.get("top_k", 6))
    if not query:
        return JSONResponse({"results": [], "elapsed_ms": 0})

    t0 = time.perf_counter()
    results, plan = await asyncio.to_thread(_smart_retrieve, query, doc_types, top_k, project)
    elapsed_ms = round((time.perf_counter() - t0) * 1000)
    return JSONResponse({"results": results, "elapsed_ms": elapsed_ms, "filter_label": plan.label})


async def api_chat(request: Request) -> StreamingResponse:
    body = await request.json()
    query = str(body.get("query", "")).strip()
    doc_types = body.get("doc_types") or None
    project = body.get("project") or None
    top_k = max(1, min(int(body.get("top_k", 6)), 15))
    mode = str(body.get("mode", "llm")).strip().lower()
    if mode == "gemini":  # Backward compatibility
        mode = "llm"
    provider_id = str(body.get("provider", "") or "").strip().lower() or None
    model = str(body.get("model", "") or "").strip() or None
    history = body.get("history") or []

    async def event_generator() -> AsyncIterator[bytes]:
        if not query:
            yield _sse("error", {"message": "La question est vide."})
            yield _sse("done", {})
            return

        t0 = time.perf_counter()
        settings = _get_settings()
        slash_res = await asyncio.to_thread(resolve_slash_command, settings, query, project=project)
        if slash_res is not None and slash_res.get("direct_markdown"):
            yield _sse(
                "sources",
                {"sources": [], "search_ms": round((time.perf_counter() - t0) * 1000), "filter_label": slash_res["command"]},
            )
            yield _sse("meta", {"provider": "skill", "provider_label": f"Skill {slash_res['command']}", "model": "local"})
            yield _sse("delta", {"text": slash_res["direct_markdown"]})
            yield _sse(
                "done",
                {
                    "mode": "skill",
                    "provider": "skill",
                    "provider_label": f"Skill {slash_res['command']}",
                    "model": "local",
                    "search_ms": round((time.perf_counter() - t0) * 1000),
                    "llm_ms": 0,
                    "slash_command": slash_res["command"],
                    "enable_draft_action": False,
                },
            )
            return

        effective_query = slash_res["effective_query"] if slash_res else query
        extra_context = slash_res["extra_context"] if slash_res else ""

        if mode == "direct" and slash_res is None:
            sources = []
            plan = None
            search_ms = 0
            yield _sse(
                "sources",
                {
                    "sources": [],
                    "search_ms": None,
                    "filter_label": "Chat direct (sans RAG)",
                    "slash_command": None,
                    "enable_draft_action": False,
                },
            )
            mem_ctx = await asyncio.to_thread(format_memory_context, settings, query, project=project)
            system_prompt, user_prompt, combined_prompt = _build_direct_chat_prompts(
                query,
                history,
                memory_context=mem_ctx,
                extra_context=extra_context,
            )
        else:
            try:
                sources, plan = await asyncio.to_thread(_smart_retrieve, effective_query, doc_types, top_k, project)
            except Exception as exc:
                yield _sse("error", {"message": f"Erreur de recherche RAG : {exc}"})
                yield _sse("done", {})
                return

            search_ms = round((time.perf_counter() - t0) * 1000)
            filter_lbl = plan.label
            if slash_res:
                filter_lbl = f"{slash_res['command']}" + (f" · {filter_lbl}" if filter_lbl else "")
            yield _sse(
                "sources",
                {
                    "sources": sources,
                    "search_ms": search_ms,
                    "filter_label": filter_lbl,
                    "slash_command": slash_res["command"] if slash_res else None,
                    "enable_draft_action": bool(slash_res and slash_res.get("enable_draft_action")),
                },
            )

            if mode == "search":
                yield _sse("done", {"mode": "search", "search_ms": search_ms})
                return

            mem_ctx = await asyncio.to_thread(format_memory_context, settings, effective_query, project=project)
            system_prompt, user_prompt, combined_prompt = _build_rag_prompts(
                query,
                sources,
                history,
                plan=plan,
                memory_context=mem_ctx,
                extra_context=extra_context,
            )
        t_llm = time.perf_counter()
        cfg = load_llm_config()
        eff_provider = provider_id or cfg.get("active_provider") or "agy"
        final_provider_label = PROVIDER_METADATA.get(eff_provider, {}).get("short_label", eff_provider)
        final_model = model or cfg.get("active_model") or "auto"
        final_stats: dict[str, Any] = {}

        async for evt_name, evt_data in stream_llm_answer(
            provider_id=eff_provider,
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            combined_prompt=combined_prompt,
        ):
            if evt_name == "meta":
                final_model = evt_data.get("model") or final_model
                final_provider_label = evt_data.get("provider_label") or final_provider_label
                yield _sse(
                    "meta",
                    {
                        "provider": evt_data.get("provider", eff_provider),
                        "provider_label": final_provider_label,
                        "model": final_model,
                    },
                )
            elif evt_name == "delta":
                yield _sse("delta", evt_data)
            elif evt_name == "error":
                yield _sse("error", evt_data)
            elif evt_name == "llm_done":
                final_model = evt_data.get("model") or final_model
                final_stats = evt_data.get("stats") or {}

        llm_ms = round((time.perf_counter() - t_llm) * 1000)
        yield _sse(
            "done",
            {
                "mode": "direct" if (mode == "direct" and slash_res is None) else "llm",
                "provider": eff_provider,
                "provider_label": final_provider_label,
                "model": final_model,
                "search_ms": None if (mode == "direct" and slash_res is None) else search_ms,
                "llm_ms": llm_ms,
                "stats": final_stats,
                "slash_command": slash_res["command"] if slash_res else None,
                "enable_draft_action": bool(slash_res and slash_res.get("enable_draft_action")),
            },
        )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def api_outline(request: Request) -> JSONResponse:
    body = await request.json()
    raw_path = str(body.get("file_path", "")).strip()
    if not raw_path:
        return JSONResponse({"error": "Chemin manquant."}, status_code=400)

    target = Path(raw_path)
    if not _is_path_allowed(target, _get_settings()):
        return JSONResponse(
            {"error": "Fichier hors des dossiers RAG autorisés ou introuvable."},
            status_code=403,
        )

    try:
        from .parsers import extract_structured_text

        outline = await asyncio.to_thread(extract_structured_text, str(target), 40000)
        return JSONResponse(outline)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_open_file(request: Request) -> JSONResponse:
    body = await request.json()
    raw_path = str(body.get("file_path", "")).strip()
    reveal = bool(body.get("reveal", False))
    if not raw_path:
        return JSONResponse({"error": "Chemin manquant."}, status_code=400)

    target = Path(raw_path)
    if not _is_path_allowed(target, _get_settings()):
        return JSONResponse(
            {"error": "Fichier hors des dossiers RAG autorisés ou introuvable."},
            status_code=403,
        )

    try:
        if sys.platform == "win32":
            if reveal:
                subprocess.Popen(["explorer", "/select,", str(target)])
            else:
                os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(target.parent if reveal else target)])
        return JSONResponse({"status": "ok", "file_path": str(target)})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_sync(request: Request) -> JSONResponse:
    if _sync_lock.locked():
        return JSONResponse({"error": "Une synchronisation est déjà en cours."}, status_code=409)
    async with _sync_lock:
        try:
            settings = _reload_settings()
            summary = await asyncio.to_thread(lambda: _get_store().sync(False))
            try:
                summary["knowledge_graph"] = await asyncio.to_thread(rebuild_knowledge_graph, settings)
            except Exception:
                pass
            return JSONResponse(summary)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)


async def api_sync_outlook(request: Request) -> JSONResponse:
    if _sync_lock.locked():
        return JSONResponse({"error": "Une synchronisation est déjà en cours."}, status_code=409)
    async with _sync_lock:
        try:
            from .outlook_sync import sync_outlook_to_dir

            settings = _reload_settings()
            outlook_res = await asyncio.to_thread(lambda: sync_outlook_to_dir(settings=settings, force=False))
            index_res = await asyncio.to_thread(lambda: _get_store().sync(False))
            try:
                await asyncio.to_thread(rebuild_knowledge_graph, settings)
            except Exception:
                pass
            return JSONResponse({"outlook_export": outlook_res, "index_sync": index_res})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)


# --- Pillar 2 : Outlook Calendar & Drafts (HITL), Zotero, OpenAI API, Webhooks ---


async def api_outlook_meetings(request: Request) -> JSONResponse:
    days_ahead = int(request.query_params.get("days_ahead", "7"))
    days_back = int(request.query_params.get("days_back", "0"))
    try:
        res = await asyncio.to_thread(list_upcoming_meetings, days_ahead, days_back)
        return JSONResponse(res)
    except Exception as exc:
        return JSONResponse({"error": str(exc), "meetings": [], "count": 0}, status_code=500)


async def api_outlook_draft(request: Request) -> JSONResponse:
    body = await request.json()
    try:
        res = await asyncio.to_thread(
            create_outlook_draft,
            str(body.get("to", "") or ""),
            str(body.get("subject", "") or ""),
            str(body.get("body", "") or ""),
            cc=str(body.get("cc", "") or ""),
            reply_to_entry_id=str(body.get("reply_to_entry_id", "") or "") or None,
            reply_all=bool(body.get("reply_all", False)),
            open_window=bool(body.get("open_window", True)),
        )
        return JSONResponse(res)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_zotero_stats(request: Request) -> JSONResponse:
    try:
        res = await asyncio.to_thread(get_zotero_stats, _get_settings())
        return JSONResponse(res)
    except Exception as exc:
        return JSONResponse({"available": False, "error": str(exc)}, status_code=500)


async def api_zotero_search(request: Request) -> JSONResponse:
    body = await request.json()
    query = str(body.get("query", "") or "").strip()
    collection = str(body.get("collection", "") or "").strip() or None
    year_from = body.get("year_from")
    limit = int(body.get("limit", 10))
    try:
        res = await asyncio.to_thread(
            search_zotero,
            query,
            settings=_get_settings(),
            collection=collection,
            year_from=int(year_from) if year_from else None,
            limit=limit,
        )
        return JSONResponse(res)
    except Exception as exc:
        return JSONResponse({"available": False, "results": [], "error": str(exc)}, status_code=500)


# --- Pillar 3 : Proactive Briefings, Skills & Background Automations ---


async def api_briefing(request: Request) -> JSONResponse:
    days_back = int(request.query_params.get("days_back", "2"))
    days_ahead = int(request.query_params.get("days_ahead", "7"))
    refresh = request.query_params.get("refresh", "1") != "0"
    settings = _get_settings()
    try:
        if not refresh:
            cached = await asyncio.to_thread(get_latest_briefing, settings)
            if cached is not None:
                return JSONResponse(cached)
        brief = await asyncio.to_thread(
            build_daily_briefing, settings, days_back=days_back, days_ahead=days_ahead, save=True
        )
        return JSONResponse(brief)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_skills(request: Request) -> JSONResponse:
    return JSONResponse({"skills": list_all_skills(_get_settings())})


def _auto_sync_cb() -> dict[str, Any]:
    with _store_lock:
        return _get_store().sync(force=False)


def _auto_outlook_cb() -> dict[str, Any]:
    from .outlook_sync import sync_outlook_to_dir

    settings = _reload_settings()
    ol = sync_outlook_to_dir(settings=settings, force=False)
    with _store_lock:
        idx = _get_store().sync(force=False)
    return {"outlook_export": ol, "index_sync": idx}


_automation = BackgroundAutomationManager(
    settings_getter=_get_settings,
    sync_callback=_auto_sync_cb,
    outlook_callback=_auto_outlook_cb,
)


async def api_get_automation(request: Request) -> JSONResponse:
    return JSONResponse(_automation.status())


async def api_update_automation(request: Request) -> JSONResponse:
    body = await request.json()
    watcher_enabled = body.get("watcher_enabled")
    poll_minutes = body.get("outlook_poll_minutes")
    try:
        status = await asyncio.to_thread(
            _automation.configure,
            watcher_enabled=bool(watcher_enabled) if watcher_enabled is not None else None,
            outlook_poll_minutes=int(poll_minutes) if poll_minutes is not None else None,
            persist=True,
        )
        return JSONResponse(status)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


# --- Pillar 4 : Persistent Memory, LightRAG Knowledge Graph & Document Versions ---


async def api_get_memory(request: Request) -> JSONResponse:
    category = request.query_params.get("category") or None
    project = request.query_params.get("project") or None
    items = await asyncio.to_thread(list_memories, _get_settings(), category=category, project=project)
    return JSONResponse({"count": len(items), "memories": items})


async def api_add_memory(request: Request) -> JSONResponse:
    body = await request.json()
    try:
        res = await asyncio.to_thread(
            remember_fact,
            _get_settings(),
            str(body.get("content", "") or ""),
            category=str(body.get("category", "general") or "general"),
            project=str(body.get("project", "") or ""),
            tags=body.get("tags") if isinstance(body.get("tags"), list) else None,
            source="web_ui",
        )
        return JSONResponse(res)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def api_delete_memory(request: Request) -> JSONResponse:
    mem_id = request.path_params.get("memory_id", "")
    try:
        res = await asyncio.to_thread(forget_memory, _get_settings(), mem_id)
        return JSONResponse(res)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)


async def api_graph(request: Request) -> JSONResponse:
    entity = (request.query_params.get("entity") or "").strip()
    limit = int(request.query_params.get("limit", "20"))
    settings = _get_settings()
    try:
        if entity:
            data = await asyncio.to_thread(query_knowledge_graph, settings, entity, limit=limit)
        else:
            data = await asyncio.to_thread(get_graph_overview, settings, top_n=min(limit, 20))
        return JSONResponse(data)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_graph_rebuild(request: Request) -> JSONResponse:
    try:
        res = await asyncio.to_thread(rebuild_knowledge_graph, _get_settings())
        return JSONResponse(res)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def api_versions(request: Request) -> JSONResponse:
    query = (request.query_params.get("query") or "").strip()
    project = (request.query_params.get("project") or "").strip() or None
    try:
        res = await asyncio.to_thread(find_document_versions, _get_settings(), query=query, project=project)
        return JSONResponse(res)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


# --- OpenAI-compatible API (/v1/models, /v1/chat/completions) & Webhook Trigger ---


async def api_openai_models(request: Request) -> JSONResponse:
    now_ts = int(time.time())
    return JSONResponse(
        {
            "object": "list",
            "data": [
                {"id": "personal-rag", "object": "model", "created": now_ts, "owned_by": "local-doc-rag"},
                {"id": "personal-rag-search", "object": "model", "created": now_ts, "owned_by": "local-doc-rag"},
            ],
        }
    )


async def api_openai_chat_completions(request: Request) -> Any:
    """OpenAI-compatible /v1/chat/completions endpoint for Open WebUI, Cherry Studio, Cursor, n8n."""
    body = await request.json()
    messages = body.get("messages") or []
    req_model = str(body.get("model") or "personal-rag")
    stream_mode = bool(body.get("stream", False))

    user_query = ""
    history: list[dict[str, str]] = []
    for msg in messages:
        role = str(msg.get("role", ""))
        content = msg.get("content", "")
        if isinstance(content, list):
            content = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        content = str(content or "").strip()
        if role in {"user", "assistant"} and content:
            history.append({"role": role, "content": content})
    if history and history[-1]["role"] == "user":
        user_query = history[-1]["content"]
        history = history[:-1]

    if not user_query:
        return JSONResponse({"error": {"message": "No user message provided."}}, status_code=400)

    settings = _get_settings()
    sources, plan = await asyncio.to_thread(_smart_retrieve, user_query, None, 6, None)
    completion_id = f"chatcmpl-rag-{int(time.time())}"
    created = int(time.time())

    if req_model == "personal-rag-search":
        lines = [f"### Résultats Personal-RAG ({len(sources)})"]
        for idx, s in enumerate(sources, start=1):
            lines.append(
                f"- **[{idx}] {s.get('file_name')}** ({s.get('unit_label')}, score {s.get('score', 0):.3f})\n"
                f"  {str(s.get('excerpt', ''))[:320]}"
            )
        answer_text = "\n".join(lines)
        if not stream_mode:
            return JSONResponse(
                {
                    "id": completion_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": req_model,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": answer_text}, "finish_reason": "stop"}],
                }
            )

    mem_ctx = await asyncio.to_thread(format_memory_context, settings, user_query)
    system_prompt, user_prompt, combined_prompt = _build_rag_prompts(
        user_query, sources, history, plan=plan, memory_context=mem_ctx
    )
    cfg = load_llm_config()
    eff_provider = cfg.get("active_provider") or "agy"

    if stream_mode:
        async def _openai_sse() -> AsyncIterator[bytes]:
            if req_model == "personal-rag-search":
                chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": req_model,
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": answer_text}, "finish_reason": None}],
                }
                yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
            else:
                async for evt_name, evt_data in stream_llm_answer(
                    provider_id=eff_provider,
                    model=None,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    combined_prompt=combined_prompt,
                ):
                    if evt_name == "delta" and evt_data.get("text"):
                        chunk = {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": req_model,
                            "choices": [{"index": 0, "delta": {"content": evt_data["text"]}, "finish_reason": None}],
                        }
                        yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
            end_chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": req_model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(end_chunk)}\n\ndata: [DONE]\n\n".encode("utf-8")

        return StreamingResponse(_openai_sse(), media_type="text/event-stream")

    chunks_acc: list[str] = []
    async for evt_name, evt_data in stream_llm_answer(
        provider_id=eff_provider,
        model=None,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        combined_prompt=combined_prompt,
    ):
        if evt_name == "delta" and evt_data.get("text"):
            chunks_acc.append(str(evt_data["text"]))
        elif evt_name == "error":
            return JSONResponse({"error": {"message": str(evt_data.get("message", "LLM error"))}}, status_code=500)

    return JSONResponse(
        {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": req_model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "".join(chunks_acc)},
                    "finish_reason": "stop",
                }
            ],
        }
    )


async def api_webhook_trigger(request: Request) -> JSONResponse:
    """Webhook local pour Power Automate / n8n / raccourcis Windows."""
    settings = _get_settings()
    if settings.webhook_secret:
        provided = (request.headers.get("x-webhook-secret") or request.query_params.get("secret") or "").strip()
        if provided != settings.webhook_secret:
            return JSONResponse({"error": "Invalid webhook secret."}, status_code=401)

    body = await request.json()
    action = str(body.get("action", "") or "").strip().lower()
    try:
        if action == "sync":
            res = await asyncio.to_thread(_auto_sync_cb)
            return JSONResponse({"action": action, "result": res})
        if action == "outlook_sync":
            res = await asyncio.to_thread(_auto_outlook_cb)
            return JSONResponse({"action": action, "result": res})
        if action == "briefing":
            res = await asyncio.to_thread(
                build_daily_briefing,
                settings,
                days_back=int(body.get("days_back", 2)),
                days_ahead=int(body.get("days_ahead", 7)),
            )
            return JSONResponse({"action": action, "result": res})
        if action == "search":
            q = str(body.get("query", "") or "").strip()
            results, _ = await asyncio.to_thread(_smart_retrieve, q, body.get("doc_types"), int(body.get("top_k", 6)), body.get("project"))
            return JSONResponse({"action": action, "count": len(results), "results": results})
        if action == "graph_rebuild":
            res = await asyncio.to_thread(rebuild_knowledge_graph, settings)
            return JSONResponse({"action": action, "result": res})
        return JSONResponse(
            {"error": "Action inconnue. Attendu : sync | outlook_sync | briefing | search | graph_rebuild"},
            status_code=400,
        )
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


_mcp_http_app = mcp_server_instance.streamable_http_app(
    streamable_http_path="/",
    stateless_http=True,
    host="127.0.0.1",
)


@asynccontextmanager
async def _lifespan(app: Starlette) -> AsyncIterator[None]:
    t = threading.Thread(target=_warm_embedders, daemon=True, name="rag-embedder-warmup")
    t.start()
    _automation.start_from_config()
    async with mcp_server_instance.session_manager.run():
        yield
    _automation.stop()
    with _store_lock:
        if _store is not None:
            _store.close_cached_client()


app = Starlette(
    routes=[
        Route("/", index_page, methods=["GET"]),
        Route("/favicon.ico", favicon_ico, methods=["GET"]),
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/stats", api_stats, methods=["GET"]),
        Route("/api/audit", api_audit, methods=["GET"]),
        Route("/api/providers", api_get_providers, methods=["GET"]),
        Route("/api/providers", api_update_providers, methods=["POST"]),
        Route("/api/rag-settings", api_update_rag_settings, methods=["POST"]),
        Route("/api/sources", api_get_sources, methods=["GET"]),
        Route("/api/sources/folder", api_add_folder, methods=["POST"]),
        Route("/api/sources/folder-action", api_folder_action, methods=["POST"]),
        Route("/api/sources/pick-folder", api_pick_folder, methods=["POST"]),
        Route("/api/sources/upload", api_upload_files, methods=["POST"]),
        Route("/api/sources/delete-file", api_delete_manual_file, methods=["POST"]),
        Route("/api/index-stream", api_index_stream, methods=["POST"]),
        Route("/api/chats", api_get_chats, methods=["GET"]),
        Route("/api/chats", api_save_chats, methods=["POST"]),
        Route("/api/chats/{chat_id}", api_delete_chat, methods=["DELETE"]),
        Route("/api/search", api_search, methods=["POST"]),
        Route("/api/chat", api_chat, methods=["POST"]),
        Route("/api/outline", api_outline, methods=["POST"]),
        Route("/api/open-file", api_open_file, methods=["POST"]),
        Route("/api/sync", api_sync, methods=["POST"]),
        Route("/api/sync-outlook", api_sync_outlook, methods=["POST"]),
        # Pillar 2 : Outlook Calendar/Drafts, Zotero, OpenAI API, Webhooks
        Route("/api/outlook/meetings", api_outlook_meetings, methods=["GET"]),
        Route("/api/outlook/draft", api_outlook_draft, methods=["POST"]),
        Route("/api/zotero/stats", api_zotero_stats, methods=["GET"]),
        Route("/api/zotero/search", api_zotero_search, methods=["POST"]),
        Route("/v1/models", api_openai_models, methods=["GET"]),
        Route("/v1/chat/completions", api_openai_chat_completions, methods=["POST"]),
        Route("/api/webhook/trigger", api_webhook_trigger, methods=["POST"]),
        # Pillar 3 : Briefings, Skills & Background Automations
        Route("/api/briefing", api_briefing, methods=["GET"]),
        Route("/api/skills", api_skills, methods=["GET"]),
        Route("/api/automation", api_get_automation, methods=["GET"]),
        Route("/api/automation", api_update_automation, methods=["POST"]),
        # Pillar 4 : Memory, Knowledge Graph & Document Versions
        Route("/api/memory", api_get_memory, methods=["GET"]),
        Route("/api/memory", api_add_memory, methods=["POST"]),
        Route("/api/memory/{memory_id}", api_delete_memory, methods=["DELETE"]),
        Route("/api/graph", api_graph, methods=["GET"]),
        Route("/api/graph/rebuild", api_graph_rebuild, methods=["POST"]),
        Route("/api/versions", api_versions, methods=["GET"]),
        # MCP Streamable HTTP endpoint (connectable from Open WebUI, Cherry Studio, Cursor, n8n…)
        Mount("/mcp", app=_mcp_http_app),
        Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ],
    lifespan=_lifespan,
)


def _is_already_running(host: str, port: int) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://{host}:{port}/api/health", timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _ensure_stdio_streams() -> tuple[Path, bool]:
    """Under pythonw.exe (no console), sys.stdout/sys.stderr are None and crash uvicorn."""
    log_path = PROJECT_ROOT / "data" / "web_app.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    redirected = False
    if sys.stdout is None or sys.stderr is None:
        log_file = open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_file
        if sys.stderr is None:
            sys.stderr = log_file
        redirected = True
    return log_path, redirected


def main() -> None:
    log_path, redirected = _ensure_stdio_streams()
    handlers: list[logging.Handler] = [logging.FileHandler(log_path, encoding="utf-8")]
    # Avoid duplicate log lines when pythonw redirected sys.stderr to the exact same log file
    if not redirected:
        handlers.append(logging.StreamHandler(sys.stderr))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )

    parser = argparse.ArgumentParser(
        description="Interface web locale multi-fournisseurs pour le RAG local Qdrant CPU."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Adresse d'ecoute (defaut: 127.0.0.1)")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("RAG_WEB_PORT", "8765")),
        help="Port local (defaut: 8765)",
    )
    parser.add_argument(
        "--open",
        dest="open_browser",
        action="store_true",
        help="Ouvre automatiquement l'interface dans le navigateur par defaut.",
    )
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"

    if _is_already_running(args.host, args.port):
        logger.info("Le serveur RAG Local tourne deja sur %s.", url)
        if args.open_browser:
            webbrowser.open(url)
        return

    if args.open_browser:
        def _open_when_ready() -> None:
            for _ in range(40):
                if _is_already_running(args.host, args.port):
                    webbrowser.open(url)
                    return
                time.sleep(0.25)
            webbrowser.open(url)

        threading.Thread(target=_open_when_ready, daemon=True).start()

    logger.info("Demarrage de l'interface web RAG Local IFPC sur %s", url)
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_config=None,
        access_log=True,
    )


if __name__ == "__main__":
    main()
