"""Configuration loader for local-doc-rag-mcp."""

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

    @property
    def manifest_path(self) -> Path:
        return self.qdrant_path.parent / "manifest.json"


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
    )
