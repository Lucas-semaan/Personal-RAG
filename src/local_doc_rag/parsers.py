"""Structure-aware parsers and live inspectors for PPTX, DOCX, PDF, and emails."""

from __future__ import annotations

import csv
import email
import io
import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from email import policy
from html import unescape
from pathlib import Path
from typing import Any
import unicodedata

import pymupdf
from docx import Document as DocxDocument
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from pptx import Presentation

try:
    import extract_msg
except ImportError:  # pragma: no cover - optional at runtime
    extract_msg = None

try:
    import openpyxl
except ImportError:  # pragma: no cover - optional at runtime
    openpyxl = None

try:
    import xlrd
except ImportError:  # pragma: no cover - optional at runtime
    xlrd = None

logger = logging.getLogger(__name__)

EXCEL_EXTENSIONS = {".xlsx", ".xls", ".csv"}
DOC_EXTENSIONS = {".pptx", ".docx", ".pdf", ".xlsx", ".xls", ".csv"}
MAIL_EXTENSIONS = {".eml", ".msg"}
TEXT_MAIL_EXTENSIONS = {".eml", ".msg", ".json", ".txt", ".md"}

MAX_CHUNK_CHARS = 3500
CHUNK_OVERLAP_CHARS = 300
MAX_SHEET_ROWS = 1500
MAX_SHEET_COLS = 40


@dataclass(slots=True)
class DocUnit:
    """One searchable logical unit (slide, Word section, PDF page, or email)."""

    unit_id: str
    file_path: str
    file_name: str
    doc_type: str  # "pptx" | "docx" | "pdf" | "mail"
    unit_index: int  # 1-based slide/section/page index (1 for mail)
    unit_label: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


def win_long_path(path: Path | str) -> str:
    """Return Windows extended-length path (\\\\?\\...) when path approaches MAX_PATH."""
    s = os.path.abspath(str(path))
    if os.name == "nt" and len(s) >= 240 and not s.startswith("\\\\?\\"):
        if s.startswith("\\\\"):
            return "\\\\?\\UNC\\" + s[2:]
        return "\\\\?\\" + s
    return s


def _open_for_office(path: Path) -> str | io.BytesIO:
    """Return path string, or BytesIO via \\\\?\\ for Windows paths exceeding MAX_PATH."""
    lp = win_long_path(path)
    if lp.startswith("\\\\?\\"):
        with open(lp, "rb") as f:
            return io.BytesIO(f.read())
    return lp


def _open_pdf(path: Path) -> pymupdf.Document:
    lp = win_long_path(path)
    if lp.startswith("\\\\?\\"):
        with open(lp, "rb") as f:
            return pymupdf.open(stream=f.read(), filetype="pdf")
    return pymupdf.open(lp)


def _clean_whitespace(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _strip_html(html_text: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", html_text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|tr|h[1-6])>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return _clean_whitespace(unescape(text))


def _chunk_text(text: str, max_chars: int = MAX_CHUNK_CHARS, overlap: int = CHUNK_OVERLAP_CHARS) -> list[str]:
    text = _clean_whitespace(text)
    if len(text) <= max_chars:
        return [text] if text else []

    chunks: list[str] = []
    start = 0
    length = len(text)
    while start < length:
        end = min(length, start + max_chars)
        if end < length:
            split_at = text.rfind("\n", start + max_chars // 2, end)
            if split_at == -1:
                split_at = text.rfind(" ", start + max_chars // 2, end)
            if split_at > start:
                end = split_at
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= length:
            break
        start = max(end - overlap, start + 1)
    return chunks


def _emu_to_cm(emu: int | None) -> float | None:
    if emu is None:
        return None
    return round(emu / 360000.0, 2)


def _format_iso_date(dt_val: Any) -> str:
    """Safely convert a datetime/date/ISO string into YYYY-MM-DD (or empty string)."""
    if dt_val is None:
        return ""
    if isinstance(dt_val, datetime):
        if 1990 <= dt_val.year <= 2035:
            return dt_val.strftime("%Y-%m-%d")
        return ""
    s = str(dt_val).strip()
    m = re.match(r"^(?:D:)?(\d{4})[-/]?(\d{2})[-/]?(\d{2})", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1990 <= y <= 2035 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return ""


def _extract_office_core_props(core_props: Any) -> dict[str, Any]:
    """Extract standard Office core_properties from python-pptx or python-docx."""
    if core_props is None:
        return {}
    out: dict[str, Any] = {}
    for attr, key in (
        ("author", "author"),
        ("last_modified_by", "last_modified_by"),
        ("title", "doc_title"),
        ("subject", "doc_subject"),
        ("keywords", "doc_keywords"),
    ):
        try:
            val = _clean_whitespace(str(getattr(core_props, attr, "") or ""))
            if val:
                out[key] = val[:240]
        except Exception:
            pass
    try:
        created = _format_iso_date(getattr(core_props, "created", None))
        if created:
            out["created_date"] = created
    except Exception:
        pass
    try:
        modified = _format_iso_date(getattr(core_props, "modified", None))
        if modified:
            out["modified_date"] = modified
    except Exception:
        pass
    return out


_MAIL_QUOTE_SPLIT_RE = re.compile(
    r"(?im)"
    r"(?:^\s*-{3,}\s*(?:message d['’]origine|original message|message transf[eé]r[eé]|forwarded message)\s*-{3,}\s*$)"
    r"|(?:^\s*_{15,}\s*$)"
    r"|(?:^\s*(?:de|from)\s*:\s*.+\n\s*(?:envoy[eé]|sent|date)\s*:\s*.+)"
    r"|(?:^\s*le\s+(?:lun\.|mar\.|mer\.|jeu\.|ven\.|sam\.|dim\.|\d{1,2})\s+.{4,70}\s+a\s+[eé]crit\s*:\s*$)"
    r"|(?:^\s*on\s+(?:mon|tue|wed|thu|fri|sat|sun|\w{3,9}\s+\d{1,2}).{4,70}\s+wrote\s*:\s*$)"
)

_MAIL_DISCLAIMER_RE = re.compile(
    r"(?is)"
    r"(?:ce message (?:et toutes les pi[eè]ces jointes|est confidentiel)[\s\S]{0,900}$)"
    r"|(?:this (?:e-?mail|message) and any attachments[\s\S]{0,900}$)"
    r"|(?:avant d['’]imprimer.{0,120}(?:environnement|plan[eè]te)[\s\S]{0,300}$)"
    r"|(?:pensez [aà] l['’]environnement[\s\S]{0,300}$)"
)

_SAFELINK_RE = re.compile(r"https?://[a-z0-9.-]*safelinks\.protection\.outlook\.com/\S+", re.IGNORECASE)


def _clean_mail_body(raw_body: str) -> tuple[str, bool]:
    """Strip quoted thread repetition, Outlook safelinks, and legal disclaimers."""
    if not raw_body:
        return "", False
    text = raw_body.replace("\r\n", "\n").replace("\r", "\n")
    text = _SAFELINK_RE.sub("[lien]", text)

    # Preserve attachment footer if appended by outlook_sync
    att_footer = ""
    att_match = re.search(r"(\[Pi[eè]ces jointes\s*:[^\]]+\])\s*$", text)
    if att_match:
        att_footer = att_match.group(1)
        text = text[: att_match.start()].rstrip()

    had_quoted = False
    m_split = _MAIL_QUOTE_SPLIT_RE.search(text)
    if m_split:
        primary = text[: m_split.start()].strip()
        quoted = text[m_split.start() :].strip()
        had_quoted = True
        primary = _MAIL_DISCLAIMER_RE.sub("", primary).strip()
        # If the reply itself is very short ("OK pour moi"), keep a small slice of quoted context
        if len(primary) < 300 and quoted:
            quoted_clean = _clean_whitespace(quoted)[:550]
            text = f"{primary}\n\n[Fil cité] {quoted_clean}" if primary else f"[Fil cité] {quoted_clean}"
        else:
            text = primary
    else:
        text = _MAIL_DISCLAIMER_RE.sub("", text).strip()

    text = _clean_whitespace(text)
    if att_footer:
        text = f"{text}\n\n{att_footer}" if text else att_footer
    return text, had_quoted


def _detect_mail_direction(folder: str, path_str: str) -> str:
    nfkd = unicodedata.normalize("NFKD", f"{folder} {path_str}".lower())
    norm = "".join(c for c in nfkd if not unicodedata.combining(c))
    if any(k in norm for k in ("brouillons", "drafts")):
        return "draft"
    if any(k in norm for k in ("elements_envoyes", "elements envoyes", "sent_items", "sent items", "envoyes")):
        return "sent"
    return "received"


# ---------------------------------------------------------------------------
# PowerPoint (.pptx)
# ---------------------------------------------------------------------------


def _extract_pptx_slide_details(slide: Any, slide_number: int) -> dict[str, Any]:
    layout_name = getattr(slide.slide_layout, "name", "") or "Unknown"
    title_text = ""
    if slide.shapes.title and slide.shapes.title.has_text_frame:
        title_text = _clean_whitespace(slide.shapes.title.text_frame.text)

    shapes_info: list[dict[str, Any]] = []
    tables_info: list[dict[str, Any]] = []
    text_parts: list[str] = []
    has_chart = False
    has_picture = False
    has_smartart = False

    for idx, shape in enumerate(slide.shapes):
        shape_type_name = str(getattr(shape, "shape_type", ""))
        if getattr(shape, "has_chart", False):
            has_chart = True
        if "PICTURE" in shape_type_name:
            has_picture = True
        if getattr(shape, "graphic_frame", None) is not None or "graphicData" in getattr(shape._element, "xml", ""):
            if "diagram" in getattr(shape._element, "xml", "").lower():
                has_smartart = True

        if shape.has_table:
            rows_data: list[list[str]] = []
            for row in shape.table.rows:
                rows_data.append([_clean_whitespace(cell.text) for cell in row.cells])
            tables_info.append(
                {
                    "shape_index": idx,
                    "shape_name": shape.name,
                    "rows": len(rows_data),
                    "cols": len(rows_data[0]) if rows_data else 0,
                    "cells": rows_data,
                }
            )
            table_lines = [" | ".join(r) for r in rows_data if any(r)]
            if table_lines:
                text_parts.append("[Tableau]\n" + "\n".join(table_lines))

        if shape.has_text_frame:
            raw_text = _clean_whitespace(shape.text_frame.text)
            if not raw_text:
                continue
            font_sizes: set[float] = set()
            for para in shape.text_frame.paragraphs:
                if para.font and para.font.size:
                    font_sizes.add(round(para.font.size.pt, 1))
                for run in para.runs:
                    if run.font and run.font.size:
                        font_sizes.add(round(run.font.size.pt, 1))

            placeholder_idx = None
            if getattr(shape, "is_placeholder", False):
                try:
                    placeholder_idx = shape.placeholder_format.idx
                except Exception:
                    placeholder_idx = None

            shapes_info.append(
                {
                    "shape_index": idx,
                    "name": shape.name,
                    "is_placeholder": bool(getattr(shape, "is_placeholder", False)),
                    "placeholder_idx": placeholder_idx,
                    "char_count": len(raw_text),
                    "font_sizes_pt": sorted(font_sizes),
                    "left_cm": _emu_to_cm(getattr(shape, "left", None)),
                    "top_cm": _emu_to_cm(getattr(shape, "top", None)),
                    "width_cm": _emu_to_cm(getattr(shape, "width", None)),
                    "height_cm": _emu_to_cm(getattr(shape, "height", None)),
                    "text": raw_text,
                }
            )
            text_parts.append(raw_text)

    notes_text = ""
    try:
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes_text = _clean_whitespace(slide.notes_slide.notes_text_frame.text)
    except Exception:
        notes_text = ""

    if notes_text:
        text_parts.append(f"[Notes presentateur]\n{notes_text}")

    combined_text = _clean_whitespace("\n\n".join(text_parts))
    return {
        "slide_number": slide_number,
        "title": title_text,
        "layout_name": layout_name,
        "shapes": shapes_info,
        "tables": tables_info,
        "notes": notes_text,
        "has_chart": has_chart,
        "has_picture": has_picture,
        "has_smartart": has_smartart,
        "combined_text": combined_text,
    }


def parse_pptx(path: Path) -> list[DocUnit]:
    prs = Presentation(_open_for_office(path))
    core_meta = _extract_office_core_props(getattr(prs, "core_properties", None))
    units: list[DocUnit] = []
    abs_path = os.path.abspath(str(path))
    total_slides = len(prs.slides)

    for slide_num, slide in enumerate(prs.slides, start=1):
        details = _extract_pptx_slide_details(slide, slide_num)
        if not details["combined_text"]:
            continue

        title = details["title"] or f"Slide {slide_num}"
        label = f"Slide {slide_num}/{total_slides} — {title[:80]}"
        shapes_budget = [
            {
                "name": s["name"],
                "placeholder_idx": s["placeholder_idx"],
                "char_count": s["char_count"],
            }
            for s in details["shapes"]
        ]
        units.append(
            DocUnit(
                unit_id=f"{abs_path}::slide::{slide_num}",
                file_path=abs_path,
                file_name=path.name,
                doc_type="pptx",
                unit_index=slide_num,
                unit_label=label,
                text=details["combined_text"],
                metadata={
                    **core_meta,
                    "slide_number": slide_num,
                    "total_slides": total_slides,
                    "title": details["title"],
                    "layout_name": details["layout_name"],
                    "text_box_count": len(details["shapes"]),
                    "table_count": len(details["tables"]),
                    "has_chart": details["has_chart"],
                    "has_picture": details["has_picture"],
                    "has_smartart": details["has_smartart"],
                    "shapes_budget": shapes_budget,
                },
            )
        )
    return units


def inspect_pptx_slide(path: Path, slide_number: int | None = None) -> dict[str, Any]:
    prs = Presentation(_open_for_office(path))
    total = len(prs.slides)
    available_layouts = [layout.name for layout in prs.slide_layouts]

    if slide_number is None:
        outline = []
        for idx, slide in enumerate(prs.slides, start=1):
            title = ""
            if slide.shapes.title and slide.shapes.title.has_text_frame:
                title = _clean_whitespace(slide.shapes.title.text_frame.text)
            outline.append(
                {
                    "slide_number": idx,
                    "title": title,
                    "layout_name": getattr(slide.slide_layout, "name", ""),
                }
            )
        return {
            "file_path": str(path.resolve()),
            "doc_type": "pptx",
            "total_slides": total,
            "slide_width_cm": _emu_to_cm(prs.slide_width),
            "slide_height_cm": _emu_to_cm(prs.slide_height),
            "available_layouts": available_layouts,
            "slides_outline": outline,
        }

    if slide_number < 1 or slide_number > total:
        raise ValueError(f"slide_number doit etre entre 1 et {total} (recu: {slide_number})")

    details = _extract_pptx_slide_details(prs.slides[slide_number - 1], slide_number)
    return {
        "file_path": str(path.resolve()),
        "doc_type": "pptx",
        "total_slides": total,
        "slide_width_cm": _emu_to_cm(prs.slide_width),
        "slide_height_cm": _emu_to_cm(prs.slide_height),
        "available_layouts": available_layouts,
        **details,
    }


# ---------------------------------------------------------------------------
# Word (.docx)
# ---------------------------------------------------------------------------


def _iter_docx_blocks(doc: DocxDocument):
    """Yield Paragraph and Table objects in exact document body order."""
    body = doc.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, doc)
        elif isinstance(child, CT_Tbl):
            yield Table(child, doc)


def _is_section_heading(para: Paragraph) -> bool:
    style_name = (para.style.name if para.style else "") or ""
    lower = style_name.lower()
    if any(
        lower.startswith(prefix)
        for prefix in ("heading 1", "heading 2", "titre 1", "titre 2", "title", "titre")
    ):
        # Avoid matching "Titre 3" etc. unless exact "titre"
        if lower in ("title", "titre") or lower.startswith(("heading 1", "heading 2", "titre 1", "titre 2")):
            return True
    return False


def _extract_docx_sections(
    path: Path,
    doc: Any | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    if doc is None:
        doc = DocxDocument(_open_for_office(path))
    style_names = sorted({s.name for s in doc.styles if getattr(s, "name", None)})

    sections: list[dict[str, Any]] = []
    current: dict[str, Any] = {
        "section_index": 1,
        "heading": "Introduction / En-tete",
        "heading_style": "",
        "paragraphs": [],
        "tables": [],
        "styles_used": set(),
    }

    for block in _iter_docx_blocks(doc):
        if isinstance(block, Paragraph):
            text = _clean_whitespace(block.text)
            if not text:
                continue
            style_name = (block.style.name if block.style else "Normal") or "Normal"
            if _is_section_heading(block) and (current["paragraphs"] or current["tables"]):
                sections.append(current)
                current = {
                    "section_index": len(sections) + 1,
                    "heading": text,
                    "heading_style": style_name,
                    "paragraphs": [],
                    "tables": [],
                    "styles_used": {style_name},
                }
            elif _is_section_heading(block) and not current["paragraphs"] and not current["tables"]:
                current["heading"] = text
                current["heading_style"] = style_name
                current["styles_used"].add(style_name)
            else:
                current["paragraphs"].append(
                    {"style": style_name, "text": text, "char_count": len(text)}
                )
                current["styles_used"].add(style_name)
        elif isinstance(block, Table):
            rows_data = [
                [_clean_whitespace(cell.text) for cell in row.cells]
                for row in block.rows
            ]
            if any(any(cell for cell in r) for r in rows_data):
                table_style = (block.style.name if block.style else "") or ""
                current["tables"].append(
                    {
                        "style": table_style,
                        "rows": len(rows_data),
                        "cols": len(rows_data[0]) if rows_data else 0,
                        "cells": rows_data,
                    }
                )
                if table_style:
                    current["styles_used"].add(table_style)

    if current["paragraphs"] or current["tables"] or current["heading_style"]:
        sections.append(current)

    for sec in sections:
        sec["styles_used"] = sorted(sec["styles_used"])
    return sections, style_names


def parse_docx(path: Path) -> list[DocUnit]:
    doc = DocxDocument(_open_for_office(path))
    core_meta = _extract_office_core_props(getattr(doc, "core_properties", None))
    sections, _ = _extract_docx_sections(path, doc=doc)
    abs_path = os.path.abspath(str(path))
    units: list[DocUnit] = []

    for sec in sections:
        parts = [sec["heading"]] if sec["heading"] else []
        parts.extend(p["text"] for p in sec["paragraphs"])
        for tbl in sec["tables"]:
            table_lines = [" | ".join(r) for r in tbl["cells"] if any(r)]
            if table_lines:
                parts.append("[Tableau]\n" + "\n".join(table_lines))

        full_text = _clean_whitespace("\n\n".join(parts))
        if not full_text:
            continue

        chunks = _chunk_text(full_text)
        for chunk_idx, chunk in enumerate(chunks, start=1):
            suffix = f" (partie {chunk_idx}/{len(chunks)})" if len(chunks) > 1 else ""
            label = f"Section {sec['section_index']} — {sec['heading'][:80]}{suffix}"
            units.append(
                DocUnit(
                    unit_id=f"{abs_path}::section::{sec['section_index']}::{chunk_idx}",
                    file_path=abs_path,
                    file_name=path.name,
                    doc_type="docx",
                    unit_index=sec["section_index"],
                    unit_label=label,
                    text=chunk,
                    metadata={
                        **core_meta,
                        "section_index": sec["section_index"],
                        "heading": sec["heading"],
                        "heading_style": sec["heading_style"],
                        "styles_used": sec["styles_used"],
                        "paragraph_count": len(sec["paragraphs"]),
                        "table_count": len(sec["tables"]),
                        "char_count": len(full_text),
                    },
                )
            )
    return units


def inspect_docx_section(path: Path, section_index: int | None = None) -> dict[str, Any]:
    sections, style_names = _extract_docx_sections(path)
    if section_index is None:
        return {
            "file_path": str(path.resolve()),
            "doc_type": "docx",
            "total_sections": len(sections),
            "available_styles": style_names[:80],
            "sections_outline": [
                {
                    "section_index": s["section_index"],
                    "heading": s["heading"],
                    "heading_style": s["heading_style"],
                    "paragraph_count": len(s["paragraphs"]),
                    "table_count": len(s["tables"]),
                    "styles_used": s["styles_used"],
                }
                for s in sections
            ],
        }

    if section_index < 1 or section_index > len(sections):
        raise ValueError(
            f"section_index doit etre entre 1 et {len(sections)} (recu: {section_index})"
        )

    sec = sections[section_index - 1]
    return {
        "file_path": str(path.resolve()),
        "doc_type": "docx",
        "total_sections": len(sections),
        "available_styles": style_names[:80],
        **sec,
    }


# ---------------------------------------------------------------------------
# PDF (.pdf) + Optional local CPU ONNX OCR (RapidOCR)
# ---------------------------------------------------------------------------

_OCR_ENGINE: Any = None
_OCR_INIT_FAILED = False


def _get_ocr_engine() -> Any:
    """Lazy-load RapidOCR ONNX engine (100% local CPU) if installed."""
    global _OCR_ENGINE, _OCR_INIT_FAILED
    if _OCR_INIT_FAILED:
        return None
    if _OCR_ENGINE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR

            _OCR_ENGINE = RapidOCR()
        except Exception:
            _OCR_INIT_FAILED = True
            return None
    return _OCR_ENGINE


def _ocr_pdf_page(page: Any) -> str:
    """Run local RapidOCR on a PyMuPDF page rasterized at 150 DPI."""
    engine = _get_ocr_engine()
    if engine is None:
        return ""
    try:
        pix = page.get_pixmap(dpi=150, alpha=False)
        png_bytes = pix.tobytes("png")
        result, _ = engine(png_bytes)
        if not result:
            return ""
        lines: list[str] = []
        for entry in result:
            if not entry or len(entry) < 2:
                continue
            txt = str(entry[1] or "").strip()
            score = float(entry[2]) if len(entry) >= 3 and entry[2] is not None else 1.0
            if txt and score >= 0.45:
                lines.append(txt)
        return _clean_whitespace("\n".join(lines))
    except Exception:
        return ""


def parse_pdf(
    path: Path,
    *,
    enable_ocr: bool | None = None,
    ocr_max_pages: int | None = None,
) -> list[DocUnit]:
    abs_path = os.path.abspath(str(path))
    units: list[DocUnit] = []
    if enable_ocr is None:
        raw_ocr = os.getenv("ENABLE_PDF_OCR", "true").strip().lower()
        enable_ocr = raw_ocr in {"1", "true", "yes", "on", "oui"}
    if ocr_max_pages is None:
        try:
            ocr_max_pages = max(1, int(os.getenv("PDF_OCR_MAX_PAGES", "15")))
        except ValueError:
            ocr_max_pages = 15

    ocr_pages_done = 0
    with _open_pdf(path) as doc:
        total_pages = len(doc)
        raw_meta = doc.metadata or {}
        pdf_meta: dict[str, Any] = {}
        for src_key, dst_key in (
            ("author", "author"),
            ("title", "doc_title"),
            ("subject", "doc_subject"),
            ("keywords", "doc_keywords"),
        ):
            val = _clean_whitespace(str(raw_meta.get(src_key) or ""))
            if val:
                pdf_meta[dst_key] = val[:240]
        created = _format_iso_date(raw_meta.get("creationDate"))
        modified = _format_iso_date(raw_meta.get("modDate"))
        if created:
            pdf_meta["created_date"] = created
        if modified:
            pdf_meta["modified_date"] = modified

        for page_num in range(1, total_pages + 1):
            page = doc[page_num - 1]
            text = _clean_whitespace(page.get_text("text"))
            has_images = len(page.get_images()) > 0
            ocr_used = False
            if not text and has_images and enable_ocr and ocr_pages_done < ocr_max_pages:
                text = _ocr_pdf_page(page)
                if text:
                    ocr_used = True
                    ocr_pages_done += 1
            if not text:
                continue
            chunks = _chunk_text(text)
            for chunk_idx, chunk in enumerate(chunks, start=1):
                suffix = f" (partie {chunk_idx}/{len(chunks)})" if len(chunks) > 1 else ""
                ocr_tag = " [OCR]" if ocr_used else ""
                units.append(
                    DocUnit(
                        unit_id=f"{abs_path}::page::{page_num}::{chunk_idx}",
                        file_path=abs_path,
                        file_name=path.name,
                        doc_type="pdf",
                        unit_index=page_num,
                        unit_label=f"Page {page_num}/{total_pages}{suffix}{ocr_tag}",
                        text=chunk,
                        metadata={
                            **pdf_meta,
                            "page_number": page_num,
                            "total_pages": total_pages,
                            "has_images": has_images,
                            "is_scanned": False,
                            "ocr_used": ocr_used,
                            "char_count": len(text),
                        },
                    )
                )

    return units


def inspect_pdf_page(path: Path, page_number: int | None = None) -> dict[str, Any]:
    with _open_pdf(path) as doc:
        total = len(doc)
        if page_number is None:
            return {
                "file_path": str(path.resolve()),
                "doc_type": "pdf",
                "total_pages": total,
                "pages_preview": [
                    {
                        "page_number": i + 1,
                        "preview": _clean_whitespace(doc[i].get_text("text"))[:180],
                        "image_count": len(doc[i].get_images()),
                    }
                    for i in range(min(total, 30))
                ],
            }
        if page_number < 1 or page_number > total:
            raise ValueError(f"page_number doit etre entre 1 et {total} (recu: {page_number})")
        page = doc[page_number - 1]
        return {
            "file_path": str(path.resolve()),
            "doc_type": "pdf",
            "page_number": page_number,
            "total_pages": total,
            "image_count": len(page.get_images()),
            "text": _clean_whitespace(page.get_text("text")),
        }


# ---------------------------------------------------------------------------
# Emails (.eml, .msg, .json Power Automate, .txt, .md)
# ---------------------------------------------------------------------------


def _extract_mail_fields(path: Path) -> dict[str, Any]:
    ext = path.suffix.lower()
    subject = path.stem
    sender = ""
    recipients = ""
    cc = ""
    date = ""
    mailbox = ""
    folder = ""
    attachments: list[str] = []
    body = ""

    if ext == ".eml":
        with open(win_long_path(path), "rb") as f:
            raw_bytes = f.read()
        msg = email.message_from_bytes(raw_bytes, policy=policy.default)
        subject = str(msg.get("subject", "") or path.stem)
        sender = str(msg.get("from", "") or "")
        recipients = str(msg.get("to", "") or "")
        cc = str(msg.get("cc", "") or "")
        date = str(msg.get("date", "") or "")
        for part in msg.iter_attachments():
            fn = part.get_filename()
            if fn:
                attachments.append(str(fn))
        plain_part = msg.get_body(preferencelist=("plain", "html"))
        if plain_part is not None:
            content = plain_part.get_content()
            if plain_part.get_content_type() == "text/html":
                body = _strip_html(str(content))
            else:
                body = str(content)
        else:
            body = str(msg.get_payload(decode=True) or "")
    elif ext == ".msg":
        if extract_msg is None:
            raise RuntimeError("Le package extract-msg est requis pour lire les fichiers .msg")
        msg = extract_msg.Message(win_long_path(path))
        try:
            subject = str(msg.subject or path.stem)
            sender = str(msg.sender or "")
            recipients = str(msg.to or "")
            cc = str(getattr(msg, "cc", "") or "")
            date = str(msg.date or "")
            for att in getattr(msg, "attachments", []) or []:
                fn = getattr(att, "longFilename", None) or getattr(att, "shortFilename", None)
                if fn:
                    attachments.append(str(fn))
            if msg.body:
                body = str(msg.body)
            elif getattr(msg, "htmlBody", None):
                html_raw = msg.htmlBody.decode("utf-8", errors="ignore") if isinstance(msg.htmlBody, bytes) else str(msg.htmlBody)
                body = _strip_html(html_raw)
        finally:
            msg.close()
    elif ext == ".json":
        with open(win_long_path(path), "r", encoding="utf-8", errors="ignore") as f:
            data = json.loads(f.read())
        if isinstance(data, dict):
            subject = str(data.get("subject") or data.get("Subject") or path.stem)
            sender = str(data.get("from") or data.get("From") or data.get("sender") or "")
            recipients = str(data.get("to") or data.get("To") or "")
            cc = str(data.get("cc") or data.get("CC") or "")
            date = str(data.get("receivedDateTime") or data.get("date") or data.get("Date") or "")
            mailbox = str(data.get("mailbox") or "")
            folder = str(data.get("folder") or "")
            raw_atts = data.get("attachments") or []
            if isinstance(raw_atts, list):
                attachments = [str(a).strip() for a in raw_atts if str(a).strip()]
            raw_body = data.get("body") or data.get("Body") or data.get("bodyPreview") or ""
            if isinstance(raw_body, dict):
                raw_body = raw_body.get("content", "")
            raw_body_str = str(raw_body)
            body = _strip_html(raw_body_str) if "<html" in raw_body_str.lower() or "<p" in raw_body_str.lower() else raw_body_str
        else:
            body = _clean_whitespace(json.dumps(data, ensure_ascii=False))
    else:
        with open(win_long_path(path), "r", encoding="utf-8", errors="ignore") as f:
            body = f.read()

    cleaned_body, had_quoted = _clean_mail_body(body)
    direction = _detect_mail_direction(folder, str(path))

    return {
        "subject": _clean_whitespace(subject),
        "sender": _clean_whitespace(sender),
        "recipients": _clean_whitespace(recipients),
        "cc": _clean_whitespace(cc),
        "date": _clean_whitespace(date),
        "mailbox": _clean_whitespace(mailbox),
        "folder": _clean_whitespace(folder),
        "attachments": attachments[:25],
        "has_attachments": bool(attachments),
        "mail_direction": direction,
        "had_quoted_thread": had_quoted,
        "body": cleaned_body,
    }


def parse_mail(path: Path) -> list[DocUnit]:
    fields = _extract_mail_fields(path)
    header_lines = [
        f"Sujet : {fields['subject']}",
        f"De : {fields['sender']}" if fields["sender"] else "",
        f"A : {fields['recipients']}" if fields["recipients"] else "",
        f"Cc : {fields['cc']}" if fields["cc"] else "",
        f"Date : {fields['date']}" if fields["date"] else "",
        f"Boite / Dossier : {fields['mailbox']} / {fields['folder']}" if (fields["mailbox"] or fields["folder"]) else "",
        f"Pieces jointes : {', '.join(fields['attachments'])}" if fields["attachments"] else "",
    ]
    header = "\n".join(line for line in header_lines if line)
    full_text = _clean_whitespace(f"{header}\n\n{fields['body']}")
    if not full_text:
        return []

    abs_path = os.path.abspath(str(path))
    chunks = _chunk_text(full_text)
    units: list[DocUnit] = []
    for chunk_idx, chunk in enumerate(chunks, start=1):
        suffix = f" (partie {chunk_idx}/{len(chunks)})" if len(chunks) > 1 else ""
        units.append(
            DocUnit(
                unit_id=f"{abs_path}::mail::{chunk_idx}",
                file_path=abs_path,
                file_name=path.name,
                doc_type="mail",
                unit_index=1,
                unit_label=f"Mail — {fields['subject'][:80]}{suffix}",
                text=chunk,
                metadata={
                    "subject": fields["subject"],
                    "sender": fields["sender"],
                    "recipients": fields["recipients"],
                    "cc": fields["cc"],
                    "date": fields["date"],
                    "mailbox": fields["mailbox"],
                    "folder": fields["folder"],
                    "attachments": fields["attachments"],
                    "has_attachments": fields["has_attachments"],
                    "mail_direction": fields["mail_direction"],
                    "had_quoted_thread": fields["had_quoted_thread"],
                },
            )
        )
    return units


# ---------------------------------------------------------------------------
# Spreadsheets (.xlsx, .xls, .csv)
# ---------------------------------------------------------------------------


def _format_cell_value(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M") if (val.hour or val.minute) else val.strftime("%Y-%m-%d")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return f"{val:.4g}" if abs(val) < 1e6 else f"{val:.2f}"
    s = _clean_whitespace(str(val)).replace("|", "/").replace("\n", " ")
    return s[:220]


def _normalize_sheet_rows(raw_rows: list[list[str]]) -> list[list[str]]:
    """Trim empty rows and trailing empty columns, capping wide/huge sheets."""
    cleaned: list[list[str]] = []
    max_col = 0
    for row in raw_rows:
        vals = [c.strip() for c in row[:MAX_SHEET_COLS]]
        while vals and not vals[-1]:
            vals.pop()
        if any(vals):
            max_col = max(max_col, len(vals))
            cleaned.append(vals)
            if len(cleaned) >= MAX_SHEET_ROWS:
                break
    if not cleaned or max_col == 0:
        return []
    return [r + [""] * (max_col - len(r)) for r in cleaned]


def _extract_spreadsheet_sheets(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ext = path.suffix.lower()
    sheets: list[dict[str, Any]] = []
    core_meta: dict[str, Any] = {"ext": ext}

    if ext == ".xlsx":
        if openpyxl is None:
            raise RuntimeError("openpyxl est requis pour lire les fichiers .xlsx")
        raw_xlsx = Path(win_long_path(path)).read_bytes()
        try:
            wb = openpyxl.load_workbook(io.BytesIO(raw_xlsx), read_only=True, data_only=True)
        except Exception:
            # Contournement openpyxl 3.1.5 sur les classeurs contenant des Chartsheets sans relations
            from openpyxl.reader.excel import ExcelReader

            reader = ExcelReader(io.BytesIO(raw_xlsx), read_only=True, data_only=True)
            reader.read_chartsheet = lambda *args, **kwargs: None  # type: ignore[method-assign]
            reader.read()
            wb = reader.wb
        try:
            core_meta.update(_extract_office_core_props(getattr(wb, "properties", None)))
            for s_idx, sheet_name in enumerate(wb.sheetnames, start=1):
                ws = wb[sheet_name]
                if not hasattr(ws, "iter_rows"):
                    # Skip Excel Chartsheet tabs cleanly
                    continue
                raw_rows: list[list[str]] = []
                total_seen = 0
                for row in ws.iter_rows(values_only=True):
                    total_seen += 1
                    raw_rows.append([_format_cell_value(v) for v in row[:MAX_SHEET_COLS]])
                    if len(raw_rows) >= MAX_SHEET_ROWS + 200:
                        break
                rows = _normalize_sheet_rows(raw_rows)
                if not rows:
                    continue
                sheets.append(
                    {
                        "sheet_index": s_idx,
                        "sheet_name": sheet_name,
                        "rows": rows,
                        "row_count": len(rows),
                        "col_count": len(rows[0]),
                        "truncated_rows": total_seen > len(rows) and len(rows) >= MAX_SHEET_ROWS,
                    }
                )
        finally:
            wb.close()
    elif ext == ".xls":
        if xlrd is None:
            raise RuntimeError("xlrd est requis pour lire les fichiers .xls")
        wb = xlrd.open_workbook(win_long_path(path))
        datemode = wb.datemode
        for s_idx, sheet_name in enumerate(wb.sheet_names(), start=1):
            sh = wb.sheet_by_name(sheet_name)
            raw_rows = []
            ncols = min(sh.ncols, MAX_SHEET_COLS)
            nrows = min(sh.nrows, MAX_SHEET_ROWS + 200)
            for r in range(nrows):
                row_vals: list[str] = []
                for c in range(ncols):
                    cell = sh.cell(r, c)
                    val = cell.value
                    if cell.ctype == xlrd.XL_CELL_DATE and val:
                        try:
                            val = xlrd.xldate_as_datetime(val, datemode)
                        except Exception:
                            pass
                    row_vals.append(_format_cell_value(val))
                raw_rows.append(row_vals)
            rows = _normalize_sheet_rows(raw_rows)
            if not rows:
                continue
            sheets.append(
                {
                    "sheet_index": s_idx,
                    "sheet_name": sheet_name,
                    "rows": rows,
                    "row_count": len(rows),
                    "col_count": len(rows[0]),
                    "truncated_rows": sh.nrows > len(rows) and len(rows) >= MAX_SHEET_ROWS,
                }
            )
    elif ext == ".csv":
        raw_bytes = Path(win_long_path(path)).read_bytes()
        text = None
        for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = raw_bytes.decode("utf-8", errors="replace")
        sample = text[:4096]
        delimiter = ";"
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
            delimiter = dialect.delimiter
        except Exception:
            if sample.count(",") > sample.count(";"):
                delimiter = ","
            elif sample.count("\t") > sample.count(";"):
                delimiter = "\t"
        # Normalize lone CR / CRLF and pass newline='' to avoid _csv.Error on unquoted fields
        norm_text = text.replace("\r\n", "\n").replace("\r", "\n")
        raw_rows = []
        total_seen = 0
        try:
            reader = csv.reader(io.StringIO(norm_text, newline=""), delimiter=delimiter)
            for row in reader:
                total_seen += 1
                raw_rows.append([_format_cell_value(v) for v in row[:MAX_SHEET_COLS]])
                if len(raw_rows) >= MAX_SHEET_ROWS + 200:
                    break
        except csv.Error:
            raw_rows = []
            total_seen = 0
            for line in norm_text.splitlines():
                total_seen += 1
                raw_rows.append([_format_cell_value(v) for v in line.split(delimiter)[:MAX_SHEET_COLS]])
                if len(raw_rows) >= MAX_SHEET_ROWS + 200:
                    break
        rows = _normalize_sheet_rows(raw_rows)
        if rows:
            sheets.append(
                {
                    "sheet_index": 1,
                    "sheet_name": path.stem,
                    "rows": rows,
                    "row_count": len(rows),
                    "col_count": len(rows[0]),
                    "truncated_rows": total_seen > len(rows) and len(rows) >= MAX_SHEET_ROWS,
                }
            )

    return sheets, core_meta


def _chunk_sheet_markdown(sheet_name: str, rows: list[list[str]], max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """Chunk a spreadsheet into Markdown tables while repeating the header row on every chunk."""
    if not rows:
        return []
    header = rows[0]
    hdr_md = (
        f"Feuille : {sheet_name}\n"
        f"| {' | '.join(header)} |\n"
        f"| {' | '.join('---' for _ in header)} |"
    )
    if len(rows) == 1:
        return [hdr_md]

    chunks: list[str] = []
    current_lines: list[str] = [hdr_md]
    current_len = len(hdr_md)

    for row in rows[1:]:
        line = "| " + " | ".join(row) + " |"
        if len(current_lines) > 1 and current_len + len(line) + 1 > max_chars:
            chunks.append("\n".join(current_lines))
            current_lines = [hdr_md, line]
            current_len = len(hdr_md) + len(line) + 1
        else:
            current_lines.append(line)
            current_len += len(line) + 1

    if len(current_lines) > 1 or not chunks:
        chunks.append("\n".join(current_lines))
    return chunks


def parse_spreadsheet(path: Path) -> list[DocUnit]:
    abs_path = os.path.abspath(str(path))
    sheets, core_meta = _extract_spreadsheet_sheets(path)
    ext = path.suffix.lower()
    units: list[DocUnit] = []
    for sh in sheets:
        chunks = _chunk_sheet_markdown(sh["sheet_name"], sh["rows"])
        for chunk_idx, chunk in enumerate(chunks, start=1):
            suffix = f" (partie {chunk_idx}/{len(chunks)})" if len(chunks) > 1 else ""
            if ext == ".csv":
                label = f"Tableau CSV ({sh['row_count']} lignes, {sh['col_count']} col.){suffix}"
            else:
                label = f"Feuille « {sh['sheet_name'][:60]} » ({sh['row_count']} lig. × {sh['col_count']} col.){suffix}"
            units.append(
                DocUnit(
                    unit_id=f"{abs_path}::sheet::{sh['sheet_index']}::{chunk_idx}",
                    file_path=abs_path,
                    file_name=path.name,
                    doc_type="excel",
                    unit_index=sh["sheet_index"],
                    unit_label=label,
                    text=chunk,
                    metadata={
                        **core_meta,
                        "sheet_index": sh["sheet_index"],
                        "sheet_name": sh["sheet_name"],
                        "row_count": sh["row_count"],
                        "col_count": sh["col_count"],
                        "truncated_rows": sh["truncated_rows"],
                        "headers": sh["rows"][0][:20],
                    },
                )
            )
    return units


def inspect_spreadsheet(path: Path, sheet_index: int | None = None) -> dict[str, Any]:
    sheets, core_meta = _extract_spreadsheet_sheets(path)
    if sheet_index is None:
        return {
            "file_path": str(path.resolve()),
            "doc_type": "excel",
            "total_sheets": len(sheets),
            **core_meta,
            "sheets_outline": [
                {
                    "sheet_index": s["sheet_index"],
                    "sheet_name": s["sheet_name"],
                    "row_count": s["row_count"],
                    "col_count": s["col_count"],
                    "headers": s["rows"][0][:20],
                }
                for s in sheets
            ],
        }
    if sheet_index < 1 or sheet_index > len(sheets):
        raise ValueError(f"sheet_index doit etre entre 1 et {len(sheets)} (recu: {sheet_index})")
    sh = sheets[sheet_index - 1]
    return {
        "file_path": str(path.resolve()),
        "doc_type": "excel",
        "total_sheets": len(sheets),
        "sheet_index": sh["sheet_index"],
        "sheet_name": sh["sheet_name"],
        "row_count": sh["row_count"],
        "col_count": sh["col_count"],
        "rows_preview": sh["rows"][:60],
    }


# ---------------------------------------------------------------------------
# Dispatchers
# ---------------------------------------------------------------------------


def parse_file(path: Path, force_mail: bool = False) -> list[DocUnit]:
    """Parse any supported file into structured DocUnits."""
    ext = path.suffix.lower()
    if force_mail or ext in MAIL_EXTENSIONS:
        return parse_mail(path)
    if ext == ".pptx":
        return parse_pptx(path)
    if ext == ".docx":
        return parse_docx(path)
    if ext == ".pdf":
        return parse_pdf(path)
    if ext in EXCEL_EXTENSIONS:
        return parse_spreadsheet(path)
    if ext in {".json", ".txt", ".md"}:
        return parse_mail(path)
    return []


def inspect_source(file_path: str, unit_index: int | None = None) -> dict[str, Any]:
    """Live-inspect the original source file to retrieve exact layout/style metadata."""
    path = Path(file_path).expanduser()
    if not os.path.exists(win_long_path(path)):
        raise FileNotFoundError(f"Fichier introuvable : {file_path}")

    ext = path.suffix.lower()
    if ext == ".pptx":
        return inspect_pptx_slide(path, unit_index)
    if ext == ".docx":
        return inspect_docx_section(path, unit_index)
    if ext == ".pdf":
        return inspect_pdf_page(path, unit_index)
    if ext in EXCEL_EXTENSIONS:
        return inspect_spreadsheet(path, unit_index)
    if ext in TEXT_MAIL_EXTENSIONS:
        fields = _extract_mail_fields(path)
        return {
            "file_path": str(path.resolve()),
            "doc_type": "mail",
            **fields,
        }
    raise ValueError(f"Format non pris en charge pour inspection : {ext}")


def extract_structured_text(file_path: str, max_chars: int = 35000) -> dict[str, Any]:
    """Extrait uniquement le texte structure (titres, puces, tableaux, notes) d'un document source.

    Concu pour la lecture seule rapide (sans coordonnees visuelles ni rendu image)
    avant redaction ou synthese vers une nouvelle presentation.
    """
    path = Path(file_path).expanduser()
    if not os.path.exists(win_long_path(path)):
        raise FileNotFoundError(f"Fichier introuvable : {file_path}")

    ext = path.suffix.lower()
    md_blocks: list[str] = [f"# {path.name}"]

    if ext == ".pptx":
        prs = Presentation(_open_for_office(path))
        slides_data: list[dict[str, Any]] = []
        for slide_num, slide in enumerate(prs.slides, start=1):
            title = ""
            if slide.shapes.title and slide.shapes.title.has_text_frame:
                title = _clean_whitespace(slide.shapes.title.text_frame.text)
            lines: list[str] = []
            tables: list[list[list[str]]] = []
            for shape in slide.shapes:
                if shape == slide.shapes.title:
                    continue
                if shape.has_table:
                    rows = [
                        [_clean_whitespace(c.text) for c in row.cells]
                        for row in shape.table.rows
                    ]
                    if any(any(r) for r in rows):
                        tables.append(rows)
                elif shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        txt = _clean_whitespace(para.text)
                        if not txt:
                            continue
                        # Ignorer les simples numeros de slide isoles
                        if getattr(shape, "is_placeholder", False):
                            try:
                                if shape.placeholder_format.idx in (11, 12) and txt.isdigit():
                                    continue
                            except Exception:
                                pass
                        indent = "  " * max(0, int(para.level or 0))
                        lines.append(f"{indent}- {txt}")

            notes = ""
            try:
                if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                    notes = _clean_whitespace(slide.notes_slide.notes_text_frame.text)
            except Exception:
                notes = ""

            slides_data.append(
                {
                    "slide_number": slide_num,
                    "title": title,
                    "lines": lines,
                    "tables": tables,
                    "notes": notes,
                }
            )
            block = [f"## Slide {slide_num} — {title or '(sans titre)'}"]
            if lines:
                block.append("\n".join(lines))
            for tbl in tables:
                if tbl:
                    block.append("| " + " | ".join(tbl[0]) + " |")
                    block.append("| " + " | ".join("---" for _ in tbl[0]) + " |")
                    for r in tbl[1:]:
                        block.append("| " + " | ".join(r) + " |")
            if notes:
                block.append(f"> Notes : {notes}")
            md_blocks.append("\n".join(block))

        markdown = "\n\n".join(md_blocks)
        truncated = len(markdown) > max_chars
        return {
            "file_path": str(path.resolve()),
            "doc_type": "pptx",
            "total_units": len(slides_data),
            "truncated": truncated,
            "markdown": markdown[:max_chars],
        }

    if ext == ".docx":
        sections, _ = _extract_docx_sections(path)
        for sec in sections:
            block = [f"## {sec['section_index']}. {sec['heading']}"]
            for p in sec["paragraphs"]:
                st = (p["style"] or "").lower()
                if "list" in st:
                    block.append(f"- {p['text']}")
                elif "heading 3" in st or "titre 3" in st:
                    block.append(f"### {p['text']}")
                else:
                    block.append(p["text"])
            for tbl in sec["tables"]:
                cells = tbl["cells"]
                if cells:
                    block.append("| " + " | ".join(cells[0]) + " |")
                    block.append("| " + " | ".join("---" for _ in cells[0]) + " |")
                    for r in cells[1:]:
                        block.append("| " + " | ".join(r) + " |")
            md_blocks.append("\n\n".join(block))
        markdown = "\n\n".join(md_blocks)
        return {
            "file_path": str(path.resolve()),
            "doc_type": "docx",
            "total_units": len(sections),
            "truncated": len(markdown) > max_chars,
            "markdown": markdown[:max_chars],
        }

    if ext == ".pdf":
        with _open_pdf(path) as doc:
            total = len(doc)
            for idx in range(total):
                txt = _clean_whitespace(doc[idx].get_text("text"))
                if txt:
                    md_blocks.append(f"## Page {idx + 1}/{total}\n\n{txt}")
        markdown = "\n\n".join(md_blocks)
        return {
            "file_path": str(path.resolve()),
            "doc_type": "pdf",
            "total_units": total,
            "truncated": len(markdown) > max_chars,
            "markdown": markdown[:max_chars],
        }

    if ext in EXCEL_EXTENSIONS:
        sheets, _ = _extract_spreadsheet_sheets(path)
        for sh in sheets:
            rows = sh["rows"][:120]
            block = [f"## Feuille : {sh['sheet_name']} ({sh['row_count']} lignes × {sh['col_count']} colonnes)"]
            if rows:
                block.append("| " + " | ".join(rows[0]) + " |")
                block.append("| " + " | ".join("---" for _ in rows[0]) + " |")
                for r in rows[1:]:
                    block.append("| " + " | ".join(r) + " |")
            if sh["row_count"] > 120:
                block.append(f"\n_… ({sh['row_count'] - 120} lignes supplémentaires non affichées dans l'aperçu)_")
            md_blocks.append("\n".join(block))
        markdown = "\n\n".join(md_blocks)
        return {
            "file_path": str(path.resolve()),
            "doc_type": "excel",
            "total_units": len(sheets),
            "truncated": len(markdown) > max_chars,
            "markdown": markdown[:max_chars],
        }

    if ext in TEXT_MAIL_EXTENSIONS:
        fields = _extract_mail_fields(path)
        header = [
            f"**Sujet** : {fields['subject']}",
            f"**De** : {fields['sender']}" if fields["sender"] else "",
            f"**A** : {fields['recipients']}" if fields["recipients"] else "",
            f"**Date** : {fields['date']}" if fields["date"] else "",
        ]
        markdown = "\n".join(h for h in header if h) + "\n\n" + fields["body"]
        return {
            "file_path": str(path.resolve()),
            "doc_type": "mail",
            "total_units": 1,
            "truncated": len(markdown) > max_chars,
            "markdown": markdown[:max_chars],
        }

    raise ValueError(f"Format non pris en charge pour extraction texte : {ext}")
