"""Local CPU Qdrant hybrid vector store (FastEmbed dense + BM25 sparse)."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.request
import uuid
import warnings
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

# Avoid hf-xet hangs on Windows/corporate proxies, noisy warnings, and localhost proxy interception
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
_existing_no_proxy = os.environ.get("NO_PROXY", "")
if "127.0.0.1" not in _existing_no_proxy:
    os.environ["NO_PROXY"] = (f"{_existing_no_proxy},127.0.0.1,localhost").lstrip(",")
    os.environ["no_proxy"] = os.environ["NO_PROXY"]

from fastembed import SparseTextEmbedding, TextEmbedding
from qdrant_client import QdrantClient, models

from .config import PROJECT_ROOT, Settings
from .parsers import (
    DOC_EXTENSIONS,
    EXCEL_EXTENSIONS,
    MAIL_EXTENSIONS,
    TEXT_MAIL_EXTENSIONS,
    DocUnit,
    parse_file,
    win_long_path,
)

logger = logging.getLogger(__name__)

DENSE_VECTOR_NAME = "dense"
SPARSE_VECTOR_NAME = "sparse"

_PROJECT_CLEAN_PREFIX_RE = re.compile(r"^\d+[_\s-]+")
_PROJECT_CLEAN_YEARS_RE = re.compile(r"\s*\(\d{4}\s*[-–]\s*\d{4}\)\s*$")
_FILENAME_DATE_YMD_RE = re.compile(r"(?<!\d)(20\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")
_FILENAME_YEAR_RE = re.compile(r"(?<!\d)(20[0-3]\d)(?!\d)")
_STEM_VERSION_RE = re.compile(
    r"[\s_-]+(v\d+(\.\d+)?|vf|final|finale|def|definitif|copie|copy|bis|ter|relu|diffusion|version[\s_-]*finale|\(\d+\)|\d{6,8})$",
    re.IGNORECASE,
)


def _strip_accents_lower(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower().strip()


def _clean_project_label(raw: str) -> str:
    s = _PROJECT_CLEAN_PREFIX_RE.sub("", raw or "").strip()
    s = _PROJECT_CLEAN_YEARS_RE.sub("", s).strip()
    return s or (raw or "").strip()


def _normalize_doc_stem(file_name: str) -> str:
    stem = _strip_accents_lower(Path(file_name).stem)
    prev = None
    while prev != stem:
        prev = stem
        stem = _STEM_VERSION_RE.sub("", stem).strip()
    return re.sub(r"[^a-z0-9]+", "", stem)


def _extract_folder_and_project(
    file_path: Path,
    settings: Settings,
    mail_folder: str = "",
    mailbox: str = "",
) -> tuple[str, str, list[str]]:
    """Derive clean relative folder path, primary project label, and searchable tags."""
    abs_p = file_path.resolve()
    rel_parts: list[str] = []
    source_kind = "docs"

    for root in settings.docs_dirs:
        try:
            rel = abs_p.relative_to(root.resolve())
            rel_parts = list(rel.parent.parts)
            source_kind = "docs"
            break
        except Exception:
            continue

    if not rel_parts:
        for root in settings.mails_dirs:
            try:
                rel = abs_p.relative_to(root.resolve())
                rel_parts = list(rel.parent.parts)
                source_kind = "mails"
                break
            except Exception:
                continue

    tags: list[str] = []
    project = ""

    if source_kind == "mails":
        # Strip leading "outlook" / mailbox folder to expose logical Outlook folders
        clean_parts = [p for p in rel_parts if p.lower() != "outlook"]
        if clean_parts and ("@" in clean_parts[0] or "_ifpc" in clean_parts[0].lower() or "_inrae" in clean_parts[0].lower()):
            clean_parts = clean_parts[1:]
        if mail_folder:
            clean_parts = [seg.strip() for seg in mail_folder.split("/") if seg.strip()]
        folder_rel = "/".join(([mailbox] if mailbox else []) + clean_parts)
        for seg in clean_parts:
            seg_clean = _clean_project_label(seg)
            if seg_clean and seg_clean not in tags:
                tags.append(seg_clean)
        # Prefer subfolder under "Projets/..." as project name if present
        lower_parts = [_strip_accents_lower(s) for s in clean_parts]
        if "projets" in lower_parts:
            idx = lower_parts.index("projets")
            if idx + 1 < len(clean_parts):
                project = _clean_project_label(clean_parts[idx + 1])
    else:
        folder_rel = "/".join(rel_parts)
        if rel_parts:
            project = _clean_project_label(rel_parts[0])
            for seg in rel_parts:
                seg_clean = _clean_project_label(seg)
                if seg_clean and seg_clean not in tags:
                    tags.append(seg_clean)

    return folder_rel, project, tags[:8]


def _parse_ymd_str(raw: str) -> tuple[str, int, int] | None:
    s = (raw or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if 1990 <= y <= 2035 and 1 <= mo <= 12 and 1 <= d <= 31:
        return f"{y:04d}-{mo:02d}-{d:02d}", y * 10000 + mo * 100 + d, y
    return None


def _resolve_doc_date(
    file_path: Path,
    doc_type: str,
    unit_meta: dict[str, Any],
    mtime_ts: float,
) -> tuple[str, int, int, str]:
    """Resolve best available date (mail date > native doc prop > filename date > disk mtime)."""
    if doc_type == "mail":
        parsed = _parse_ymd_str(str(unit_meta.get("date") or ""))
        if parsed:
            return (*parsed, "mail")

    # Native Office / PDF metadata dates
    for key in ("modified_date", "created_date"):
        parsed = _parse_ymd_str(str(unit_meta.get(key) or ""))
        if parsed:
            return (*parsed, "doc_prop")

    # Explicit YYYY-MM-DD / YYYYMMDD in filename
    m_fn = _FILENAME_DATE_YMD_RE.search(file_path.name)
    if m_fn:
        y, mo, d = int(m_fn.group(1)), int(m_fn.group(2)), int(m_fn.group(3))
        if 1995 <= y <= 2035:
            return f"{y:04d}-{mo:02d}-{d:02d}", y * 10000 + mo * 100 + d, y, "filename"

    # Disk mtime fallback
    dt_m = datetime.fromtimestamp(mtime_ts, tz=timezone.utc)
    # If filename contains an explicit older year (e.g. 2021_rapport.pdf copied in 2026), keep mtime unless year differs markedly
    return (
        dt_m.strftime("%Y-%m-%d"),
        dt_m.year * 10000 + dt_m.month * 100 + dt_m.day,
        dt_m.year,
        "mtime",
    )


class LocalDocStore:
    """Embedded Qdrant store running 100% locally on CPU with hybrid RRF search."""

    def __init__(self, settings: Settings, keep_open_seconds: float = 0.0) -> None:
        self.settings = settings
        self._dense_embedder: TextEmbedding | None = None
        self._sparse_embedder: SparseTextEmbedding | None = None
        self._cross_encoder: Any = None
        self._dense_dim: int | None = None
        self._keep_open_seconds = max(0.0, float(keep_open_seconds))
        self._cached_client: QdrantClient | None = None
        self._client_lock = threading.RLock()
        self._idle_timer: threading.Timer | None = None
        self._manifest_cache_mtime: float = -1.0
        self._manifest_index: list[tuple[str, str, str, str, set[str], str]] = []

    def _get_cross_encoder(self) -> Any:
        if self._cross_encoder is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            logger.info("Chargement du reranker CPU ONNX : %s", self.settings.rerank_model)
            self._cross_encoder = TextCrossEncoder(model_name=self.settings.rerank_model)
        return self._cross_encoder

    def _get_dense_embedder(self) -> TextEmbedding:
        if self._dense_embedder is None:
            logger.info("Chargement du modele dense CPU : %s", self.settings.dense_model)
            self._dense_embedder = TextEmbedding(model_name=self.settings.dense_model)
        return self._dense_embedder

    def _get_sparse_embedder(self) -> SparseTextEmbedding:
        if self._sparse_embedder is None:
            logger.info("Chargement du modele sparse BM25 : %s", self.settings.sparse_model)
            self._sparse_embedder = SparseTextEmbedding(model_name=self.settings.sparse_model)
        return self._sparse_embedder

    def _format_dense_text(self, text: str, is_query: bool) -> str:
        if "e5" in self.settings.dense_model.lower():
            prefix = "query: " if is_query else "passage: "
            return prefix + text
        return text

    def _embed_dense(self, texts: list[str], is_query: bool = False) -> list[list[float]]:
        embedder = self._get_dense_embedder()
        formatted = [self._format_dense_text(t, is_query=is_query) for t in texts]
        vectors = [vec.tolist() for vec in embedder.embed(formatted, batch_size=32)]
        if vectors and self._dense_dim is None:
            self._dense_dim = len(vectors[0])
        return vectors

    def _embed_sparse(self, texts: list[str]) -> list[models.SparseVector]:
        embedder = self._get_sparse_embedder()
        out: list[models.SparseVector] = []
        for sv in embedder.embed(texts, batch_size=32):
            out.append(
                models.SparseVector(
                    indices=[int(i) for i in sv.indices.tolist()],
                    values=[float(v) for v in sv.values.tolist()],
                )
            )
        return out

    def close_cached_client(self) -> None:
        """Immediately release any cached embedded Qdrant client & lock."""
        with self._client_lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
            if self._cached_client is not None:
                try:
                    self._cached_client.close()
                except Exception:
                    pass
                self._cached_client = None

    def _schedule_idle_close(self) -> None:
        if self._keep_open_seconds <= 0:
            return
        if self._idle_timer is not None:
            self._idle_timer.cancel()
        self._idle_timer = threading.Timer(self._keep_open_seconds, self.close_cached_client)
        self._idle_timer.daemon = True
        self._idle_timer.start()

    def _is_qdrant_server_ready(self, url: str) -> bool:
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"{url.rstrip('/')}/readyz", timeout=0.6) as resp:
                return resp.status == 200
        except Exception:
            return False

    def _ensure_qdrant_server(self, url: str) -> bool:
        """Auto-start local native qdrant.exe (no Docker, no console) if configured on localhost."""
        if self._is_qdrant_server_ready(url):
            return True
        if "127.0.0.1" not in url and "localhost" not in url:
            return False
        qdir = PROJECT_ROOT / "bin" / "qdrant"
        qexe = qdir / "qdrant.exe"
        qcfg = qdir / "config.yaml"
        if not qexe.exists():
            return False
        cmd = [str(qexe)]
        if qcfg.exists():
            cmd.extend(["--config-path", str(qcfg)])
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
        try:
            subprocess.Popen(
                cmd,
                cwd=str(qdir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            for _ in range(25):
                if self._is_qdrant_server_ready(url):
                    logger.info("Serveur Qdrant natif demarre sur %s.", url)
                    return True
                time.sleep(0.2)
        except Exception as exc:
            logger.warning("Impossible de demarrer qdrant.exe : %s", exc)
        return False

    def _open_qdrant_with_retry(self) -> QdrantClient:
        url = (self.settings.qdrant_url or "").strip()
        if url and self._ensure_qdrant_server(url):
            return QdrantClient(url=url, timeout=60.0)

        self.settings.qdrant_path.mkdir(parents=True, exist_ok=True)
        last_exc: Exception | None = None
        for attempt in range(5):
            try:
                with warnings.catch_warnings():
                    warnings.filterwarnings(
                        "ignore",
                        message=".*Local mode is not recommended.*",
                        category=UserWarning,
                    )
                    return QdrantClient(path=str(self.settings.qdrant_path))
            except RuntimeError as exc:
                last_exc = exc
                if "already accessed" in str(exc).lower() and attempt < 4:
                    time.sleep(0.35 * (attempt + 1))
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    @contextmanager
    def _client(self, *, release_after: bool = False) -> Iterator[QdrantClient]:
        """Use native Qdrant server (lock-free, mmap) or short-lived warm embedded client."""
        url = (self.settings.qdrant_url or "").strip()
        if url:
            with self._client_lock:
                if self._cached_client is None:
                    self._cached_client = self._open_qdrant_with_retry()
                yield self._cached_client
                return

        with self._client_lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None

            if self._keep_open_seconds > 0 and not release_after:
                if self._cached_client is None:
                    self._cached_client = self._open_qdrant_with_retry()
                try:
                    yield self._cached_client
                finally:
                    self._schedule_idle_close()
                return

            if self._cached_client is not None:
                try:
                    self._cached_client.close()
                except Exception:
                    pass
                self._cached_client = None

            client = self._open_qdrant_with_retry()
            try:
                yield client
            finally:
                client.close()

    def _ensure_collection(self, client: QdrantClient, dense_dim: int) -> None:
        if client.collection_exists(self.settings.collection_name):
            return
        is_server = bool((self.settings.qdrant_url or "").strip())
        client.create_collection(
            collection_name=self.settings.collection_name,
            vectors_config={
                DENSE_VECTOR_NAME: models.VectorParams(
                    size=dense_dim,
                    distance=models.Distance.COSINE,
                    on_disk=is_server,
                )
            },
            sparse_vectors_config={
                SPARSE_VECTOR_NAME: models.SparseVectorParams(
                    index=models.SparseIndexParams(on_disk=is_server) if is_server else None,
                    modifier=models.Modifier.IDF,
                )
            },
            on_disk_payload=is_server,
        )
        if is_server:
            for fname, fschema in (
                ("doc_type", models.PayloadSchemaType.KEYWORD),
                ("project", models.PayloadSchemaType.KEYWORD),
                ("mail_direction", models.PayloadSchemaType.KEYWORD),
                ("date_ymd", models.PayloadSchemaType.INTEGER),
                ("has_attachments", models.PayloadSchemaType.BOOL),
            ):
                try:
                    client.create_payload_index(
                        collection_name=self.settings.collection_name,
                        field_name=fname,
                        field_schema=fschema,
                    )
                except Exception:
                    pass

    def _load_manifest(self) -> dict[str, Any]:
        if self.settings.manifest_path.exists():
            try:
                return json.loads(self.settings.manifest_path.read_text(encoding="utf-8"))
            except Exception:
                logger.warning("Manifest corrompu, reinitialisation.")
        return {"files": {}, "last_sync": None}

    def _save_manifest(self, manifest: dict[str, Any]) -> None:
        self.settings.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings.manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _discover_files(self) -> list[tuple[Path, bool]]:
        """Discover all indexable files as (path, force_mail)."""
        found: dict[str, tuple[Path, bool]] = {}

        def _should_skip(p: Path) -> bool:
            name = p.name
            if name.startswith("~$") or name.startswith("."):
                return True
            return False

        for base_dir in self.settings.docs_dirs:
            if not base_dir.exists():
                logger.warning("DOCS_DIRS introuvable : %s", base_dir)
                continue
            for root, _, files in os.walk(win_long_path(base_dir)):
                clean_root = root[4:] if root.startswith("\\\\?\\") else root
                root_path = Path(clean_root)
                in_mail_folder = any(
                    part.lower() in {"mail", "mails", "email", "emails", "outlook"}
                    for part in root_path.parts
                )
                for fname in files:
                    p = root_path / fname
                    if _should_skip(p):
                        continue
                    ext = p.suffix.lower()
                    abs_p = os.path.abspath(str(p))
                    if ext in DOC_EXTENSIONS:
                        found[abs_p] = (p, False)
                    elif ext in MAIL_EXTENSIONS or (in_mail_folder and ext in TEXT_MAIL_EXTENSIONS):
                        found[abs_p] = (p, True)

        for mail_dir in self.settings.mails_dirs:
            if not mail_dir.exists():
                logger.warning("MAILS_DIRS introuvable : %s", mail_dir)
                continue
            for root, _, files in os.walk(win_long_path(mail_dir)):
                clean_root = root[4:] if root.startswith("\\\\?\\") else root
                root_path = Path(clean_root)
                for fname in files:
                    p = root_path / fname
                    if _should_skip(p):
                        continue
                    if p.suffix.lower() in TEXT_MAIL_EXTENSIONS:
                        found[os.path.abspath(str(p))] = (p, True)

        return list(found.values())

    def sync(
        self,
        force: bool = False,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Incrementally index new/modified files and remove deleted ones."""
        started = time.perf_counter()
        manifest = {"files": {}, "last_sync": None} if force else self._load_manifest()
        files_map: dict[str, Any] = manifest.setdefault("files", {})

        discovered = self._discover_files()
        current_paths = {os.path.abspath(str(p)) for p, _ in discovered}

        added = 0
        updated = 0
        skipped = 0
        deleted = 0
        errors: list[dict[str, str]] = []

        def _emit(stage: str, **extra: Any) -> None:
            if progress_callback is None:
                return
            try:
                progress_callback(
                    {
                        "stage": stage,
                        "total": len(discovered),
                        "added": added,
                        "updated": updated,
                        "skipped": skipped,
                        "deleted": deleted,
                        "errors": len(errors),
                        **extra,
                    }
                )
            except Exception:
                pass

        _emit("scan", current=0, message=f"{len(discovered)} fichier(s) détecté(s)…")

        try:
            with self._client(release_after=True) as client:
                if force and client.collection_exists(self.settings.collection_name):
                    client.delete_collection(self.settings.collection_name)

                # 1. Remove deleted files
                removed_paths = [p for p in list(files_map.keys()) if p not in current_paths]
                if removed_paths and client.collection_exists(self.settings.collection_name):
                    ids_to_delete: list[str] = []
                    for rp in removed_paths:
                        ids_to_delete.extend(files_map[rp].get("point_ids", []))
                        del files_map[rp]
                        deleted += 1
                    if ids_to_delete:
                        client.delete(
                            collection_name=self.settings.collection_name,
                            points_selector=models.PointIdsList(points=ids_to_delete),
                        )

                # 2. Process new / modified files (with periodic checkpoints)
                total_discovered = len(discovered)
                dirty_since_save = 0
                for idx_file, (file_path, force_mail) in enumerate(discovered, start=1):
                    abs_key = os.path.abspath(str(file_path))
                    try:
                        stat = os.stat(win_long_path(file_path))
                    except OSError as exc:
                        logger.warning("Impossible de lire les metadonnees de %s : %s", abs_key, exc)
                        errors.append({"file": abs_key, "error": str(exc)})
                        continue
                    sig = {"mtime_ns": stat.st_mtime_ns, "size": stat.st_size}
                    prev = files_map.get(abs_key)

                    if (
                        not force
                        and prev is not None
                        and prev.get("mtime_ns") == sig["mtime_ns"]
                        and prev.get("size") == sig["size"]
                    ):
                        skipped += 1
                        if idx_file % 50 == 0 or idx_file == total_discovered:
                            _emit("indexing", current=idx_file, file_name=file_path.name)
                        continue

                    _emit("indexing", current=idx_file, file_name=file_path.name, message=f"Indexation : {file_path.name}")

                    try:
                        units = parse_file(file_path, force_mail=force_mail)
                    except Exception as exc:
                        logger.exception("Erreur parsing %s", file_path)
                        errors.append({"file": abs_key, "error": str(exc)})
                        continue

                    # Delete old points if updating
                    if prev and prev.get("point_ids") and client.collection_exists(self.settings.collection_name):
                        client.delete(
                            collection_name=self.settings.collection_name,
                            points_selector=models.PointIdsList(points=prev["point_ids"]),
                        )

                    point_ids: list[str] = []
                    first_meta = units[0].metadata if units else {}
                    ext_l = file_path.suffix.lower()
                    doc_type = (
                        units[0].doc_type
                        if units
                        else ("mail" if force_mail else ("excel" if ext_l in EXCEL_EXTENSIONS else ext_l.lstrip(".")))
                    )
                    folder_rel, project, project_tags = _extract_folder_and_project(
                        file_path,
                        self.settings,
                        mail_folder=str(first_meta.get("folder") or ""),
                        mailbox=str(first_meta.get("mailbox") or ""),
                    )
                    date_iso, date_ymd, year, date_source = _resolve_doc_date(
                        file_path, doc_type, first_meta, stat.st_mtime
                    )
                    author_or_sender = str(
                        first_meta.get("sender")
                        or first_meta.get("author")
                        or first_meta.get("last_modified_by")
                        or ""
                    ).strip()
                    mailbox = str(first_meta.get("mailbox") or "").strip()
                    mail_direction = str(first_meta.get("mail_direction") or "").strip()
                    attachments = list(first_meta.get("attachments") or []) if isinstance(first_meta.get("attachments"), list) else []
                    has_attachments = bool(attachments)
                    is_scanned = bool(first_meta.get("is_scanned", False)) or (doc_type == "pdf" and not units)
                    doc_stem_norm = _normalize_doc_stem(file_path.name)
                    mtime_iso = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()

                    if units:
                        ctx_header_parts = [f"[{doc_type.upper()}]"]
                        if project:
                            ctx_header_parts.append(f"[Projet: {project}]")
                        if folder_rel:
                            ctx_header_parts.append(f"[Dossier: {folder_rel}]")
                        if date_iso:
                            ctx_header_parts.append(f"[Date: {date_iso}]")
                        if author_or_sender:
                            ctx_header_parts.append(f"[Auteur: {author_or_sender[:80]}]")
                        if attachments:
                            ctx_header_parts.append(f"[PJ: {', '.join(attachments[:6])}]")
                        ctx_header = " ".join(ctx_header_parts)

                        clean_fname = re.sub(r"[_\-]+", " ", file_path.name)
                        texts = [f"{ctx_header}\n{clean_fname} | {u.unit_label}\n{u.text}" for u in units]
                        dense_vecs = self._embed_dense(texts, is_query=False)
                        sparse_vecs = self._embed_sparse(texts)
                        self._ensure_collection(client, dense_dim=len(dense_vecs[0]))

                        points: list[models.PointStruct] = []
                        for unit, d_vec, s_vec in zip(units, dense_vecs, sparse_vecs, strict=True):
                            pid = str(uuid.uuid5(uuid.NAMESPACE_URL, unit.unit_id))
                            point_ids.append(pid)
                            enriched_meta = {
                                **unit.metadata,
                                "project": project,
                                "folder_rel": folder_rel,
                                "date_iso": date_iso,
                                "date_source": date_source,
                                "author_or_sender": author_or_sender,
                            }
                            points.append(
                                models.PointStruct(
                                    id=pid,
                                    vector={
                                        DENSE_VECTOR_NAME: d_vec,
                                        SPARSE_VECTOR_NAME: s_vec,
                                    },
                                    payload={
                                        "unit_id": unit.unit_id,
                                        "file_path": unit.file_path,
                                        "file_name": unit.file_name,
                                        "doc_type": unit.doc_type,
                                        "unit_index": unit.unit_index,
                                        "unit_label": unit.unit_label,
                                        "text": unit.text,
                                        "metadata": enriched_meta,
                                        "mtime_iso": mtime_iso,
                                        "date_iso": date_iso,
                                        "date_ymd": date_ymd,
                                        "year": year,
                                        "date_source": date_source,
                                        "folder_rel": folder_rel,
                                        "project": project,
                                        "project_tags": project_tags,
                                        "author_or_sender": author_or_sender,
                                        "mailbox": mailbox,
                                        "mail_direction": mail_direction,
                                        "has_attachments": has_attachments,
                                        "attachments": attachments,
                                        "is_scanned": is_scanned,
                                        "doc_stem_norm": doc_stem_norm,
                                    },
                                )
                            )
                        client.upsert(
                            collection_name=self.settings.collection_name,
                            points=points,
                        )

                    files_map[abs_key] = {
                        **sig,
                        "doc_type": doc_type,
                        "file_name": file_path.name,
                        "unit_count": len(units),
                        "point_ids": point_ids,
                        "project": project,
                        "folder_rel": folder_rel,
                        "date_iso": date_iso,
                        "date_source": date_source,
                        "is_scanned": is_scanned,
                        "has_attachments": has_attachments,
                        "doc_stem_norm": doc_stem_norm,
                    }
                    if prev is None:
                        added += 1
                    else:
                        updated += 1

                    dirty_since_save += 1
                    if dirty_since_save >= 25:
                        manifest["last_sync"] = datetime.now(tz=timezone.utc).isoformat()
                        self._save_manifest(manifest)
                        dirty_since_save = 0
                        _emit("checkpoint", current=idx_file, file_name=file_path.name)
                        logger.info(
                            "Progression indexation : %d/%d fichiers (ajoutes=%d, maj=%d, ignores=%d, erreurs=%d)",
                            idx_file,
                            total_discovered,
                            added,
                            updated,
                            skipped,
                            len(errors),
                        )
        finally:
            pass

        manifest["last_sync"] = datetime.now(tz=timezone.utc).isoformat()
        self._save_manifest(manifest)

        elapsed = round(time.perf_counter() - started, 2)
        total_units = sum(v.get("unit_count", 0) for v in files_map.values())
        return {
            "status": "ok",
            "elapsed_seconds": elapsed,
            "files_added": added,
            "files_updated": updated,
            "files_deleted": deleted,
            "files_skipped": skipped,
            "total_indexed_files": len(files_map),
            "total_indexed_units": total_units,
            "errors": errors,
        }

    @staticmethod
    def _fr_root(tok: str) -> str:
        """Lightweight French morphological root so 'fermentaires'/'fermentation' and plurals match."""
        t = tok
        if len(t) >= 8:
            for suf in ("ations", "ation", "ements", "ement", "aires", "aire", "iques", "ique", "eurs", "euse", "ants", "ante"):
                if t.endswith(suf) and len(t) - len(suf) >= 5:
                    return t[: -len(suf)]
        if len(t) >= 5 and t.endswith(("es", "s", "x")):
            return t[:-1]
        return t

    def _get_manifest_title_index(self) -> list[tuple[str, str, str, str, set[str], str]]:
        """Cached in-memory index of (file_path, doc_type, project, date_iso, root_tokens, clean_title)."""
        mpath = self.settings.manifest_path
        if not mpath.exists():
            return []
        try:
            mtime = mpath.stat().st_mtime
        except OSError:
            return []
        if mtime == self._manifest_cache_mtime and self._manifest_index:
            return self._manifest_index

        manifest = self._load_manifest()
        idx: list[tuple[str, str, str, str, set[str], str]] = []
        for fpath, info in (manifest.get("files") or {}).items():
            uc = int(info.get("unit_count", 0))
            dt = str(info.get("doc_type") or "")
            if uc == 0 or (dt == "pdf" and info.get("is_scanned")):
                continue
            proj = str(info.get("project") or "")
            fname = str(info.get("file_name") or "")
            folder = str(info.get("folder_rel") or "")
            date_iso = str(info.get("date_iso") or "")
            clean = re.sub(r"[_\-/.,()]+", " ", _strip_accents_lower(f"{fname} {folder} {proj}"))
            words = set(re.findall(r"[a-z0-9]{2,}", clean))
            roots = words | {self._fr_root(w) for w in words}
            idx.append((fpath, dt, proj, date_iso, roots, clean))
        self._manifest_cache_mtime = mtime
        self._manifest_index = idx
        return idx

    def _find_title_matched_paths(
        self,
        query: str,
        doc_types: list[str] | None,
        project: str | None,
        limit_files: int = 6,
    ) -> list[str]:
        """Find files whose filename/folder strongly match French query stems (fixes underscored names like Modop_MAICAL_FA)."""
        q_norm = _strip_accents_lower(query)
        stop = {
            "les", "des", "une", "pour", "dans", "avec", "sur", "par", "que", "qui", "est", "sont",
            "aux", "du", "de", "la", "le", "et", "ou", "en", "un", "ont", "ete", "quel", "quels",
            "quelle", "quelles", "quoi", "comment", "quand", "fait", "faire", "etre", "avoir", "suite",
        }
        raw_tokens = [t for t in re.findall(r"[a-z0-9]{2,}", q_norm) if t not in stop]
        if len(raw_tokens) < 2:
            return []
        q_roots = list(dict.fromkeys(self._fr_root(t) for t in raw_tokens))
        allowed_types = {d.strip().lower() for d in doc_types if d.strip()} if doc_types else None
        clean_proj = _strip_accents_lower(project) if project and project.strip() else None

        scored: list[tuple[float, str]] = []
        for fpath, dt, proj, date_iso, roots, _clean in self._get_manifest_title_index():
            if allowed_types and dt not in allowed_types:
                continue
            if clean_proj and _strip_accents_lower(proj) != clean_proj:
                continue
            hits = sum(1 for r in q_roots if r in roots)
            if hits >= 2:
                # Prefer more matching roots, then newer files
                yr_bonus = 0.0
                if len(date_iso) >= 4 and date_iso[:4].isdigit():
                    yr_bonus = max(0.0, (int(date_iso[:4]) - 2018) * 0.03)
                scored.append((hits + yr_bonus, fpath))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [fp for _, fp in scored[:limit_files]]

    def _rerank_candidates(self, query: str, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Lightweight CPU reranker: fast French lexical/metadata boost (0 MB RAM, <3 ms) or optional ONNX cross-encoder."""
        mode = (self.settings.rerank_mode or "lexical").strip().lower()
        if mode == "none" or len(candidates) <= 1:
            return candidates

        if mode == "cross_encoder":
            try:
                ce = self._get_cross_encoder()
                docs = [
                    f"{c.get('file_name', '')} {c.get('unit_label', '')} {(c.get('excerpt') or '')[:550]}"
                    for c in candidates
                ]
                ce_scores = list(ce.rerank(query, docs))
                if len(ce_scores) == len(candidates):
                    min_s, max_s = min(ce_scores), max(ce_scores)
                    span = (max_s - min_s) or 1.0
                    max_rrf = max((c.get("score", 0.0) for c in candidates), default=1.0) or 1.0
                    for c, raw_ce in zip(candidates, ce_scores):
                        ce_norm = (float(raw_ce) - min_s) / span
                        rrf_norm = float(c.get("score", 0.0)) / max_rrf
                        c["score"] = round(0.65 * ce_norm + 0.35 * rrf_norm, 4)
                    candidates.sort(key=lambda x: x["score"], reverse=True)
                    return candidates
            except Exception as exc:
                logger.warning("Reranker cross-encoder ignore (%s), fallback lexical.", exc)

        # Ultra-lightweight French lexical + morphological root + acronym + title + project + recency reranker (< 4 ms, 0 MB RAM)
        q_norm = _strip_accents_lower(query)
        stop = {
            "les", "des", "une", "pour", "dans", "avec", "sur", "par", "que", "qui", "est", "sont",
            "aux", "du", "de", "la", "le", "et", "ou", "en", "un", "ont", "ete", "quel", "quels",
            "quelle", "quelles", "quoi", "comment", "quand", "fait", "faire", "etre", "avoir",
        }
        raw_tokens = [t for t in re.findall(r"[a-z0-9]{2,}", q_norm) if t not in stop]
        if not raw_tokens:
            return candidates

        q_roots = list(dict.fromkeys(self._fr_root(t) for t in raw_tokens))
        q_token_set = set(raw_tokens) | set(q_roots)

        # Detect if the query explicitly names one of the candidate projects (e.g. "MAICAL", "JUBILO")
        mentioned_projects: set[str] = set()
        for c in candidates:
            proj = _strip_accents_lower(str(c.get("project") or ""))
            if proj and len(proj) >= 3:
                proj_words = [w for w in re.findall(r"[a-z0-9]{3,}", proj)]
                if proj in q_norm or (proj_words and all(w in q_token_set for w in proj_words)):
                    mentioned_projects.add(proj)

        max_rrf = max((c.get("score", 0.0) for c in candidates), default=1.0) or 1.0
        now_year = datetime.now().year

        for c in candidates:
            rrf_norm = float(c.get("score", 0.0)) / max_rrf
            title_raw = f"{c.get('file_name', '')} {c.get('project', '')} {c.get('folder_rel', '')} {c.get('unit_label', '')} {(c.get('metadata') or {}).get('subject', '')}"
            title_clean = re.sub(r"[_\-/.,()]+", " ", _strip_accents_lower(title_raw))
            title_words = set(re.findall(r"[a-z0-9]{2,}", title_clean))
            title_roots = title_words | {self._fr_root(w) for w in title_words}

            body_clean = re.sub(r"[_\-/.,()]+", " ", _strip_accents_lower((c.get("excerpt") or "")[:1400]))
            body_words = set(re.findall(r"[a-z0-9]{2,}", body_clean))
            body_roots = body_words | {self._fr_root(w) for w in body_words}

            title_hits = sum(1 for st in q_roots if st in title_roots or (len(st) >= 5 and st in title_clean)) / len(q_roots)
            body_hits = sum(1 for st in q_roots if st in body_roots or (len(st) >= 5 and st in body_clean)) / len(q_roots)

            proj_bonus = 0.0
            if mentioned_projects:
                c_proj = _strip_accents_lower(str(c.get("project") or ""))
                if c_proj in mentioned_projects:
                    proj_bonus = 0.14
                elif c_proj:
                    proj_bonus = -0.10

            recency_bonus = 0.0
            d_iso = str(c.get("date_iso") or "")
            if len(d_iso) >= 4 and d_iso[:4].isdigit():
                yr = int(d_iso[:4])
                mo = int(d_iso[5:7]) if (len(d_iso) >= 7 and d_iso[5:7].isdigit()) else 6
                if 2000 <= yr <= now_year + 1:
                    age_years = max(0.0, (now_year + datetime.now().month / 12.0) - (yr + mo / 12.0))
                    recency_bonus = max(0.0, 1.0 - age_years / 8.0)

            blended = 0.44 * rrf_norm + 0.28 * title_hits + 0.17 * body_hits + 0.11 * recency_bonus + proj_bonus
            c["score"] = round(max(0.0, blended), 4)

        candidates.sort(key=lambda x: x["score"], reverse=True)
        return candidates

    def search(
        self,
        query: str,
        doc_types: list[str] | None = None,
        top_k: int = 5,
        date_from_ymd: int | None = None,
        date_to_ymd: int | None = None,
        project: str | None = None,
        mail_direction: str | None = None,
        has_attachments: bool | None = None,
        dedup_docs: bool = True,
    ) -> list[dict[str, Any]]:
        """Hybrid dense + BM25 search with native metadata filtering and deduplication."""
        query = query.strip()
        if not query:
            return []

        top_k = max(1, min(top_k, 25))
        with self._client() as client:
            if not client.collection_exists(self.settings.collection_name):
                return []

            dense_vec = self._embed_dense([query], is_query=True)[0]
            sparse_vec = self._embed_sparse([query])[0]

            must_conditions: list[models.Condition] = []
            if doc_types:
                cleaned = [d.strip().lower() for d in doc_types if d.strip()]
                if cleaned:
                    must_conditions.append(
                        models.FieldCondition(
                            key="doc_type",
                            match=models.MatchAny(any=cleaned),
                        )
                    )
            if date_from_ymd is not None or date_to_ymd is not None:
                must_conditions.append(
                    models.FieldCondition(
                        key="date_ymd",
                        range=models.Range(
                            gte=date_from_ymd,
                            lte=date_to_ymd,
                        ),
                    )
                )
            if project and project.strip():
                must_conditions.append(
                    models.FieldCondition(
                        key="project",
                        match=models.MatchValue(value=project.strip()),
                    )
                )
            if mail_direction and mail_direction in {"received", "sent", "draft"}:
                must_conditions.append(
                    models.FieldCondition(
                        key="mail_direction",
                        match=models.MatchValue(value=mail_direction),
                    )
                )
            if has_attachments is True:
                must_conditions.append(
                    models.FieldCondition(
                        key="has_attachments",
                        match=models.MatchValue(value=True),
                    )
                )

            query_filter = models.Filter(
                must=must_conditions or None,
                must_not=[
                    models.FieldCondition(
                        key="is_scanned",
                        match=models.MatchValue(value=True),
                    )
                ],
            )

            raw_limit = max(top_k * 6, 60) if dedup_docs else max(top_k * 2, 24)
            prefetch_limit = max(120, raw_limit * 2)
            response = client.query_points(
                collection_name=self.settings.collection_name,
                prefetch=[
                    models.Prefetch(
                        query=dense_vec,
                        using=DENSE_VECTOR_NAME,
                        filter=query_filter,
                        limit=prefetch_limit,
                    ),
                    models.Prefetch(
                        query=sparse_vec,
                        using=SPARSE_VECTOR_NAME,
                        filter=query_filter,
                        limit=prefetch_limit,
                    ),
                ],
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                limit=raw_limit,
                with_payload=True,
            )

            all_points = list(response.points)
            # Fast (< 4 ms) filename/folder French-stem boost for underscored filenames (e.g. Modop_MAICAL_FA)
            title_paths = self._find_title_matched_paths(query, doc_types, project, limit_files=6)
            if title_paths:
                seen_ids = {p.id for p in all_points}
                title_must = [
                    *must_conditions,
                    models.FieldCondition(key="file_path", match=models.MatchAny(any=title_paths)),
                ]
                title_filter = models.Filter(
                    must=title_must,
                    must_not=query_filter.must_not,
                )
                try:
                    t_groups = client.query_points_groups(
                        collection_name=self.settings.collection_name,
                        query=dense_vec,
                        using=DENSE_VECTOR_NAME,
                        query_filter=title_filter,
                        group_by="file_path",
                        group_size=2,
                        limit=len(title_paths),
                        with_payload=True,
                    )
                    # Give title-matched points a fair RRF baseline so reranker evaluates every matched file
                    ref_rrf = (
                        all_points[min(len(all_points) - 1, max(0, top_k))].score if all_points else 0.35
                    )
                    title_points: list[Any] = []
                    for grp in t_groups.groups:
                        for tp in grp.hits:
                            if tp.id not in seen_ids:
                                tp.score = float(ref_rrf)
                                title_points.append(tp)
                                seen_ids.add(tp.id)
                    # Insert right after the top-k RRF hits so dedup loop never truncates them before reranking
                    insert_at = min(len(all_points), max(top_k * 2, 12))
                    all_points[insert_at:insert_at] = title_points
                except Exception:
                    pass

        results: list[dict[str, Any]] = []
        per_file_count: dict[str, int] = {}
        seen_stem_other_file: dict[str, str] = {}

        for point in all_points:
            payload = point.payload or {}
            if payload.get("is_scanned"):
                continue
            fpath = str(payload.get("file_path") or "")
            # Recompute normalized stem dynamically so updated dedup rules apply immediately
            stem = _normalize_doc_stem(str(payload.get("file_name") or "")) or str(payload.get("doc_stem_norm") or "")
            dt = str(payload.get("doc_type") or "")

            if dedup_docs:
                # Cap at 2 chunks from the exact same file so top-K stays diverse
                if per_file_count.get(fpath, 0) >= 2:
                    continue
                # Avoid returning near-duplicate copies of the same document (.docx + .pdf or twin copies)
                if dt in {"pdf", "docx", "pptx", "excel"} and len(stem) >= 6:
                    prev_path = seen_stem_other_file.get(stem)
                    if prev_path and prev_path != fpath:
                        continue
                    seen_stem_other_file[stem] = fpath
                per_file_count[fpath] = per_file_count.get(fpath, 0) + 1

            text = str(payload.get("text", ""))
            meta = dict(payload.get("metadata") or {})
            date_iso = payload.get("date_iso") or meta.get("date_iso") or meta.get("date") or payload.get("mtime_iso")
            results.append(
                {
                    "score": round(float(point.score), 4),
                    "doc_type": dt,
                    "file_name": payload.get("file_name"),
                    "file_path": fpath,
                    "unit_index": payload.get("unit_index"),
                    "unit_label": payload.get("unit_label"),
                    "mtime_iso": payload.get("mtime_iso"),
                    "date_iso": date_iso,
                    "project": payload.get("project") or "",
                    "folder_rel": payload.get("folder_rel") or "",
                    "author_or_sender": payload.get("author_or_sender") or "",
                    "has_attachments": bool(payload.get("has_attachments", False)),
                    "attachments": payload.get("attachments") or [],
                    "is_scanned": bool(payload.get("is_scanned", False)),
                    "metadata": meta,
                    "excerpt": text[:1600],
                }
            )
            if len(results) >= max(top_k * 4, 30):
                break

        reranked = self._rerank_candidates(query, results)
        if not dedup_docs:
            return reranked[:top_k]

        # Diverse-first selection: prioritize 1 best chunk per distinct file so top-6 covers 6 different documents,
        # then append strong secondary chunks from top files if slots remain.
        primary: list[dict[str, Any]] = []
        secondary: list[dict[str, Any]] = []
        seen_files: set[str] = set()
        for item in reranked:
            fp = str(item.get("file_path") or "")
            if fp not in seen_files:
                seen_files.add(fp)
                primary.append(item)
            else:
                secondary.append(item)
        return (primary + secondary)[:top_k]

    def audit(self) -> dict[str, Any]:
        """Fast quality audit of the indexed corpus from manifest.json (< 15 ms)."""
        manifest = self._load_manifest()
        files_map: dict[str, Any] = manifest.get("files", {})
        by_type: Counter[str] = Counter()
        units_by_type: Counter[str] = Counter()
        projects: Counter[str] = Counter()
        date_sources: Counter[str] = Counter()
        scanned_pdfs: list[dict[str, str]] = []
        stem_groups: dict[str, list[dict[str, str]]] = defaultdict(list)
        mails_with_att = 0

        hidden_scanned = 0
        for path_str, info in files_map.items():
            dt = str(info.get("doc_type", "unknown"))
            uc = int(info.get("unit_count", 0))
            if dt == "pdf" and (info.get("is_scanned") or uc == 0):
                hidden_scanned += 1
                continue
            by_type[dt] += 1
            units_by_type[dt] += uc
            proj = str(info.get("project") or "").strip()
            if proj:
                projects[proj] += 1
            ds = str(info.get("date_source") or "legacy")
            date_sources[ds] += 1
            if dt == "mail" and info.get("has_attachments"):
                mails_with_att += 1
            if dt in {"pdf", "docx", "pptx", "excel"}:
                stem = str(info.get("doc_stem_norm") or _normalize_doc_stem(str(info.get("file_name") or "")))
                if len(stem) >= 6:
                    stem_groups[stem].append(
                        {
                            "doc_type": dt,
                            "file_name": str(info.get("file_name") or ""),
                            "project": proj,
                        }
                    )

        dup_groups = [v for v in stem_groups.values() if len(v) > 1]
        dup_groups.sort(key=len, reverse=True)
        extra_dups = sum(len(g) - 1 for g in dup_groups)

        return {
            "total_files": sum(by_type.values()),
            "total_units": sum(units_by_type.values()),
            "files_by_type": dict(by_type),
            "units_by_type": dict(units_by_type),
            "projects": [{"name": name, "count": cnt} for name, cnt in projects.most_common()],
            "date_sources": dict(date_sources),
            "mails_with_attachments": mails_with_att,
            "hidden_scanned_pdfs_count": hidden_scanned,
            "scanned_pdfs_count": 0,
            "scanned_pdfs_sample": [],
            "duplicate_groups_count": len(dup_groups),
            "extra_duplicate_files": extra_dups,
            "duplicate_sample": dup_groups[:15],
            "last_sync": manifest.get("last_sync"),
        }

    def stats(self) -> dict[str, Any]:
        manifest = self._load_manifest()
        files_map: dict[str, Any] = manifest.get("files", {})
        by_type: dict[str, int] = {}
        units_by_type: dict[str, int] = {}
        templates: list[dict[str, Any]] = []

        for path_str, info in files_map.items():
            dt = str(info.get("doc_type", "unknown"))
            uc = int(info.get("unit_count", 0))
            if dt == "pdf" and (info.get("is_scanned") or uc == 0):
                continue
            by_type[dt] = by_type.get(dt, 0) + 1
            units_by_type[dt] = units_by_type.get(dt, 0) + uc
            if dt in {"pptx", "docx"}:
                templates.append(
                    {
                        "doc_type": dt,
                        "file_name": info.get("file_name"),
                        "file_path": path_str,
                        "unit_count": uc,
                    }
                )

        return {
            "docs_dirs": [str(d) for d in self.settings.docs_dirs],
            "mails_dirs": [str(d) for d in self.settings.mails_dirs],
            "qdrant_path": str(self.settings.qdrant_path),
            "dense_model": self.settings.dense_model,
            "sparse_model": self.settings.sparse_model,
            "last_sync": manifest.get("last_sync"),
            "files_by_type": by_type,
            "units_by_type": units_by_type,
            "total_files": sum(by_type.values()),
            "total_units": sum(units_by_type.values()),
            "editable_templates_sample": templates[:30],
        }
