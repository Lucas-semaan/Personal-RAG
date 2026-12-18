"""Generateur declaratif de documents Word (.docx) fideles a la charte graphique (Charte.txt).

Charte par defaut (IFPC) :
- Vert fonce  : #628D17  | Vert clair : #EAF066
- Orange      : #EE8C00  | Dore       : #E7C275
- Gris        : #F6F8F9  | Texte      : #2A2A2A  | Liens : #67A5DB
- Polices     : Titres Abel, Textes Roboto
"""

from __future__ import annotations

import os
import re
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor

CHARTE_DEFAULTS: dict[str, str] = {
    "primary": "#628D17",
    "primary_bright": "#EAF066",
    "primary_light": "#F3F7E8",
    "accent": "#EE8C00",
    "accent_light": "#FEF4E6",
    "gold": "#E7C275",
    "gold_light": "#FBF5E6",
    "neutral_bg": "#F6F8F9",
    "text": "#2A2A2A",
    "muted": "#5C636A",
    "link": "#67A5DB",
    "border": "#D6DCE0",
    "title_font": "Abel",
    "body_font": "Roboto",
}


def _hex_clean(val: str) -> str:
    return val.strip().lstrip("#").upper()


def _rgb(hex_str: str) -> RGBColor:
    h = _hex_clean(hex_str)
    if len(h) != 6:
        return RGBColor(0x2A, 0x2A, 0x2A)
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _set_cell_shading(cell: Any, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{_hex_clean(fill_hex)}"/>')
    tc_pr.append(shd)


def _set_cell_margins(cell: Any, top: int = 90, bottom: int = 90, left: int = 130, right: int = 130) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _set_cell_borders(
    cell: Any,
    *,
    left: tuple[str, str] | None = None,
    top: tuple[str, str] | None = None,
    right: tuple[str, str] | None = None,
    bottom: tuple[str, str] | None = None,
) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_borders = OxmlElement("w:tcBorders")
    for side, spec in (("left", left), ("top", top), ("right", right), ("bottom", bottom)):
        el = OxmlElement(f"w:{side}")
        if spec is None:
            el.set(qn("w:val"), "none")
        else:
            sz, color = spec
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), sz)
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), _hex_clean(color))
        tc_borders.append(el)
    tc_pr.append(tc_borders)


def _add_formatted_runs(paragraph: Any, text: str, *, font_name: str, size_pt: float, color_hex: str) -> None:
    """Support inline **bold** segments cleanly inside paragraphs and bullets."""
    parts = re.split(r"(\*\*[^*]+\*\*)", str(text or ""))
    for part in parts:
        if not part:
            continue
        is_bold = part.startswith("**") and part.endswith("**") and len(part) > 4
        clean = part[2:-2] if is_bold else part
        run = paragraph.add_run(clean)
        run.bold = is_bold
        run.font.name = font_name
        run.font.size = Pt(size_pt)
        run.font.color.rgb = _rgb(color_hex)


def _add_page_number_field(run: Any) -> None:
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_sep)
    run._r.append(fld_end)


def _safe_filename(raw: str | None, fallback_title: str) -> str:
    base = (raw or "").strip()
    if not base:
        slug = re.sub(r"[^A-Za-z0-9À-ÿ _-]+", "", fallback_title or "Document").strip().replace(" ", "_")
        base = f"{slug[:48] or 'Document'}_{date.today().isoformat()}.docx"
    if not base.lower().endswith(".docx"):
        base += ".docx"
    return Path(base).name


def build_docx(
    outputs_dir: Path,
    *,
    title: str,
    sections: list[dict[str, Any]],
    subtitle: str = "",
    project: str = "",
    author: str = "",
    doc_date: str = "",
    summary: str = "",
    output_filename: str | None = None,
    output_path: str | None = None,
) -> dict[str, Any]:
    """Genere un document Word (.docx) structure conforme a la charte IFPC (Charte.txt)."""
    c = CHARTE_DEFAULTS
    title_font = c["title_font"]
    body_font = c["body_font"]
    eff_author = (author or os.getenv("DEFAULT_AUTHOR", "") or "Personal-RAG").strip()
    eff_date = (doc_date or date.today().strftime("%d/%m/%Y")).strip()

    if output_path:
        out_path = Path(output_path).expanduser().resolve()
    else:
        outputs_dir.mkdir(parents=True, exist_ok=True)
        out_path = (outputs_dir / _safe_filename(output_filename, title)).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    doc = Document()

    # Page margins (2 cm)
    for sec in doc.sections:
        sec.top_margin = Cm(2.0)
        sec.bottom_margin = Cm(2.0)
        sec.left_margin = Cm(2.0)
        sec.right_margin = Cm(2.0)
        sec.different_first_page_header_footer = True

        # Running header (pages 2+)
        hp = sec.header.paragraphs[0]
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hrun = hp.add_run(f"{project + ' · ' if project else ''}{title}")
        hrun.font.name = body_font
        hrun.font.size = Pt(8.5)
        hrun.font.color.rgb = _rgb(c["muted"])

        # Running footer (pages 2+)
        fp = sec.footer.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        fr1 = fp.add_run(f"{eff_author} · {eff_date}  |  Page ")
        fr1.font.name = body_font
        fr1.font.size = Pt(8.5)
        fr1.font.color.rgb = _rgb(c["muted"])
        fr_pg = fp.add_run()
        fr_pg.font.name = body_font
        fr_pg.font.size = Pt(8.5)
        fr_pg.font.color.rgb = _rgb(c["primary"])
        _add_page_number_field(fr_pg)

    # Base Normal style
    normal_style = doc.styles["Normal"]
    normal_style.font.name = body_font
    normal_style.font.size = Pt(10.5)
    normal_style.font.color.rgb = _rgb(c["text"])

    # --- Top Charte Title Banner ---
    banner_tbl = doc.add_table(rows=1, cols=1)
    banner_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    bcell = banner_tbl.cell(0, 0)
    _set_cell_shading(bcell, c["primary"])
    _set_cell_margins(bcell, top=180, bottom=180, left=220, right=220)
    _set_cell_borders(bcell, bottom=("18", c["primary_bright"]))

    if project:
        p_proj = bcell.paragraphs[0]
        p_proj.paragraph_format.space_after = Pt(2)
        rp = p_proj.add_run(project.upper())
        rp.font.name = body_font
        rp.font.size = Pt(8.5)
        rp.bold = True
        rp.font.color.rgb = _rgb(c["primary_bright"])
        p_title = bcell.add_paragraph()
    else:
        p_title = bcell.paragraphs[0]

    p_title.paragraph_format.space_after = Pt(4)
    rt = p_title.add_run(title or "Document de synthèse")
    rt.font.name = title_font
    rt.font.size = Pt(22)
    rt.bold = True
    rt.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

    meta_parts = [p for p in (subtitle, f"{eff_author} · {eff_date}") if p]
    if meta_parts:
        p_sub = bcell.add_paragraph()
        p_sub.paragraph_format.space_after = Pt(0)
        rs = p_sub.add_run("  —  ".join(meta_parts))
        rs.font.name = body_font
        rs.font.size = Pt(9.5)
        rs.font.color.rgb = _rgb("#F3F7E8")

    # Optional Executive Summary callout right under banner
    if summary:
        p_sp = doc.add_paragraph()
        p_sp.paragraph_format.space_before = Pt(4)
        p_sp.paragraph_format.space_after = Pt(2)
        _render_callout(doc, "Synthèse exécutive", summary, tone="primary")

    # --- Sections ---
    for item in sections:
        if not isinstance(item, dict):
            continue
        stype = str(item.get("type", "paragraph") or "paragraph").strip().lower()

        if stype == "heading":
            lvl = max(1, min(3, int(item.get("level", 1) or 1)))
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(14 if lvl == 1 else 10)
            p.paragraph_format.space_after = Pt(4)
            p.paragraph_format.keep_with_next = True
            run = p.add_run(str(item.get("text") or item.get("title") or ""))
            run.font.name = title_font if lvl <= 2 else body_font
            run.bold = True
            if lvl == 1:
                run.font.size = Pt(16)
                run.font.color.rgb = _rgb(c["primary"])
                # Bottom thin accent rule on H1
                ppr = p._p.get_or_add_pPr()
                pbdr = parse_xml(
                    f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="6" w:space="2" w:color="{_hex_clean(c["primary"])}"/></w:pBdr>'
                )
                ppr.append(pbdr)
            elif lvl == 2:
                run.font.size = Pt(13)
                run.font.color.rgb = _rgb(c["text"])
            else:
                run.font.size = Pt(11)
                run.font.color.rgb = _rgb(c["accent"])

        elif stype == "paragraph":
            txt = str(item.get("text") or "").strip()
            if txt:
                p = doc.add_paragraph()
                p.paragraph_format.space_after = Pt(6)
                p.paragraph_format.line_spacing = 1.18
                _add_formatted_runs(p, txt, font_name=body_font, size_pt=10.5, color_hex=c["text"])

        elif stype in {"bullets", "list"}:
            for b in item.get("items") or item.get("bullets") or []:
                p = doc.add_paragraph(style="List Bullet")
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing = 1.15
                _add_formatted_runs(p, str(b), font_name=body_font, size_pt=10.5, color_hex=c["text"])

        elif stype == "numbered":
            for b in item.get("items") or []:
                p = doc.add_paragraph(style="List Number")
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing = 1.15
                _add_formatted_runs(p, str(b), font_name=body_font, size_pt=10.5, color_hex=c["text"])

        elif stype == "table":
            headers = [str(h) for h in (item.get("headers") or [])]
            rows = item.get("rows") or []
            col_count = len(headers) if headers else (len(rows[0]) if rows else 0)
            if col_count > 0:
                total_rows = (1 if headers else 0) + len(rows)
                tbl = doc.add_table(rows=total_rows, cols=col_count)
                tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
                row_offset = 0
                if headers:
                    for ci, htxt in enumerate(headers):
                        cell = tbl.cell(0, ci)
                        _set_cell_shading(cell, c["primary"])
                        _set_cell_margins(cell, top=85, bottom=85, left=110, right=110)
                        _set_cell_borders(cell, bottom=("8", c["primary"]))
                        p = cell.paragraphs[0]
                        p.paragraph_format.space_after = Pt(0)
                        r = p.add_run(htxt)
                        r.bold = True
                        r.font.name = body_font
                        r.font.size = Pt(9.5)
                        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                    row_offset = 1
                for ri, row in enumerate(rows):
                    bg = c["neutral_bg"] if ri % 2 == 1 else "#FFFFFF"
                    for ci in range(col_count):
                        val = str(row[ci]) if ci < len(row) else ""
                        cell = tbl.cell(row_offset + ri, ci)
                        _set_cell_shading(cell, bg)
                        _set_cell_margins(cell, top=75, bottom=75, left=110, right=110)
                        _set_cell_borders(cell, bottom=("4", c["border"]))
                        p = cell.paragraphs[0]
                        p.paragraph_format.space_after = Pt(0)
                        _add_formatted_runs(p, val, font_name=body_font, size_pt=9.5, color_hex=c["text"])
                spacer = doc.add_paragraph()
                spacer.paragraph_format.space_after = Pt(4)

        elif stype == "callout":
            _render_callout(
                doc,
                str(item.get("title") or "Point clé"),
                str(item.get("text") or ""),
                tone=str(item.get("tone") or "accent"),
            )

        elif stype == "kpis":
            kpis = [k for k in (item.get("items") or []) if isinstance(k, dict)][:4]
            if kpis:
                tbl = doc.add_table(rows=1, cols=len(kpis))
                tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
                tones = [c["primary"], c["accent"], c["link"], c["gold"]]
                for idx, kpi in enumerate(kpis):
                    cell = tbl.cell(0, idx)
                    _set_cell_shading(cell, c["neutral_bg"])
                    _set_cell_margins(cell, top=110, bottom=110, left=120, right=120)
                    _set_cell_borders(cell, top=("16", tones[idx % len(tones)]), bottom=("4", c["border"]))
                    p1 = cell.paragraphs[0]
                    p1.paragraph_format.space_after = Pt(2)
                    r_val = p1.add_run(str(kpi.get("value", "")))
                    r_val.font.name = title_font
                    r_val.font.size = Pt(18)
                    r_val.bold = True
                    r_val.font.color.rgb = _rgb(tones[idx % len(tones)])
                    p2 = cell.add_paragraph()
                    p2.paragraph_format.space_after = Pt(0)
                    r_lbl = p2.add_run(str(kpi.get("label", "")))
                    r_lbl.font.name = body_font
                    r_lbl.font.size = Pt(8.5)
                    r_lbl.bold = True
                    r_lbl.font.color.rgb = _rgb(c["text"])
                    if kpi.get("detail"):
                        p3 = cell.add_paragraph()
                        p3.paragraph_format.space_after = Pt(0)
                        r_det = p3.add_run(str(kpi["detail"]))
                        r_det.font.name = body_font
                        r_det.font.size = Pt(8.0)
                        r_det.font.color.rgb = _rgb(c["muted"])
                sp = doc.add_paragraph()
                sp.paragraph_format.space_after = Pt(4)

        elif stype == "page_break":
            doc.add_page_break()

    try:
        doc.core_properties.author = eff_author
        doc.core_properties.last_modified_by = eff_author
        doc.core_properties.title = title
    except Exception:
        pass

    doc.save(str(out_path))

    zip_ok = False
    try:
        with zipfile.ZipFile(out_path, "r") as z:
            zip_ok = z.testzip() is None and "word/document.xml" in z.namelist()
    except Exception:
        zip_ok = False

    return {
        "output_path": str(out_path),
        "file_name": out_path.name,
        "section_count": len(sections),
        "paragraph_count": len(doc.paragraphs),
        "table_count": len(doc.tables),
        "valid": zip_ok,
    }


def _render_callout(doc: Document, title: str, text: str, *, tone: str = "primary") -> None:
    c = CHARTE_DEFAULTS
    tone_map = {
        "primary": (c["primary"], c["primary_light"]),
        "accent": (c["accent"], c["accent_light"]),
        "gold": (c["gold"], c["gold_light"]),
        "info": (c["link"], "#EEF6FC"),
    }
    border_col, bg_col = tone_map.get(tone.lower(), tone_map["primary"])
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = tbl.cell(0, 0)
    _set_cell_shading(cell, bg_col)
    _set_cell_margins(cell, top=100, bottom=100, left=160, right=140)
    _set_cell_borders(cell, left=("24", border_col))
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(3)
    rt = p.add_run(title)
    rt.font.name = c["body_font"]
    rt.font.size = Pt(10)
    rt.bold = True
    rt.font.color.rgb = _rgb(border_col)
    p2 = cell.add_paragraph()
    p2.paragraph_format.space_after = Pt(0)
    _add_formatted_runs(p2, text, font_name=c["body_font"], size_pt=9.8, color_hex=c["text"])
    sp = doc.add_paragraph()
    sp.paragraph_format.space_after = Pt(4)
