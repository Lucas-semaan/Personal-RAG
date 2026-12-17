"""Configuration loader for local-doc-rag."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _parse_dir_list(raw: str | None) -> list[Path]:
    if not raw:
        return []
    dirs: list[Path] = []
    for part in raw.split(";"):
        cleaned = part.strip().strip('"').strip("'")
        if cleaned:
            dirs.append(Path(cleaned).expanduser())
    return dirs


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "oui"}


def _parse_int(raw: str | None, default: int, *, min_val: int = 0, max_val: int = 10000) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
        return max(min_val, min(max_val, val))
    except ValueError:
        return default


def _detect_default_zotero_dir() -> Path | None:
    env_z = os.getenv("ZOTERO_DATA_DIR", "").strip().strip('"').strip("'")
    if env_z:
        p = Path(env_z).expanduser()
        return p if p.exists() else None
    default_p = Path.home() / "Zotero"
    if (default_p / "zotero.sqlite").exists():
        return default_p
    return None


@dataclass(slots=True)
class Settings:
    docs_dirs: list[Path] = field(default_factory=list)
    mails_dirs: list[Path] = field(default_factory=list)
    qdrant_path: Path = PROJECT_ROOT / "data" / "qdrant_db"
    qdrant_url: str = ""
    templates_dir: Path = PROJECT_ROOT / "templates"
    outputs_dir: Path = Path.home() / "Desktop"
    collection_name: str = "local_docs"
    dense_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    sparse_model: str = "Qdrant/bm25"
    rerank_mode: str = "lexical"  # "lexical" | "cross_encoder" | "none"
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    # Pillars 2-4 extensions
    zotero_dir: Path | None = None
    enable_pdf_ocr: bool = True
    pdf_ocr_max_pages: int = 15
    outlook_extract_attachments: bool = True
    enable_watcher: bool = False
    outlook_poll_minutes: int = 0
    webhook_secret: str = ""

    @property
    def data_dir(self) -> Path:
        return self.qdrant_path.parent

    @property
    def manifest_path(self) -> Path:
        return self.qdrant_path.parent / "manifest.json"

    @property
    def memory_path(self) -> Path:
        return self.qdrant_path.parent / "agent_memory.json"

    @property
    def graph_db_path(self) -> Path:
        return self.qdrant_path.parent / "knowledge_graph.db"

    @property
    def briefings_dir(self) -> Path:
        return self.qdrant_path.parent / "briefings"


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from environment variables (with optional .env fallback)."""
    dotenv_path = env_file or (PROJECT_ROOT / ".env")
    if dotenv_path.exists():
        load_dotenv(dotenv_path=dotenv_path, override=False)

    qdrant_raw = os.getenv("QDRANT_PATH", "").strip()
    qdrant_path = (
        Path(qdrant_raw).expanduser()
        if qdrant_raw
        else (PROJECT_ROOT / "data" / "qdrant_db")
    )
    qdrant_url = os.getenv("QDRANT_URL", "").strip()
    templates_raw = os.getenv("TEMPLATES_DIR", "").strip()
    templates_dir = (
        Path(templates_raw).expanduser()
        if templates_raw
        else (PROJECT_ROOT / "templates")
    )
    outputs_raw = os.getenv("OUTPUTS_DIR", "").strip()
    outputs_dir = (
        Path(outputs_raw).expanduser()
        if outputs_raw
        else (Path.home() / "Desktop")
    )
    rerank_mode = os.getenv("RERANK_MODE", "lexical").strip().lower()
    if rerank_mode not in {"lexical", "cross_encoder", "none"}:
        rerank_mode = "lexical"

    return Settings(
        docs_dirs=_parse_dir_list(os.getenv("DOCS_DIRS")),
        mails_dirs=_parse_dir_list(os.getenv("MAILS_DIRS")),
        qdrant_path=qdrant_path,
        qdrant_url=qdrant_url,
        templates_dir=templates_dir,
        outputs_dir=outputs_dir,
        collection_name=os.getenv("QDRANT_COLLECTION", "local_docs").strip() or "local_docs",
        dense_model=os.getenv(
            "DENSE_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
        ).strip()
        or "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        sparse_model=os.getenv("SPARSE_MODEL", "Qdrant/bm25").strip() or "Qdrant/bm25",
        rerank_mode=rerank_mode,
        rerank_model=os.getenv("RERANK_MODEL", "Xenova/ms-marco-MiniLM-L-6-v2").strip()
        or "Xenova/ms-marco-MiniLM-L-6-v2",
        zotero_dir=_detect_default_zotero_dir(),
        enable_pdf_ocr=_parse_bool(os.getenv("ENABLE_PDF_OCR"), True),
        pdf_ocr_max_pages=_parse_int(os.getenv("PDF_OCR_MAX_PAGES"), 15, min_val=1, max_val=200),
        outlook_extract_attachments=_parse_bool(os.getenv("OUTLOOK_EXTRACT_ATTACHMENTS"), True),
        enable_watcher=_parse_bool(os.getenv("ENABLE_WATCHER"), False),
        outlook_poll_minutes=_parse_int(os.getenv("OUTLOOK_POLL_MINUTES"), 0, min_val=0, max_val=1440),
        webhook_secret=os.getenv("WEBHOOK_SECRET", "").strip(),
    )
