"""Moteur declaratif de generation et validation PowerPoint (.pptx) base sur modeles maitres.

Architecture :
- Lecture seule des sources = texte structure pur (via parsers.extract_structured_text).
- Mise en forme = generation declarative a partir d'un modele maitre enregistre dans templates/.
- Validation 100 % Python (< 0,5 s, sans PowerPoint COM ni export PNG) :
  * integrite ZIP / OpenXML (zero doublon slideN.xml),
  * estimation de debordement texte via Pillow TrueType (polices Windows reelles),
  * verification de zone utile (hors bandeau haut / pied de page) et collisions AABB.
"""

from __future__ import annotations

import json
import math
import os
import re
import warnings
import xml.etree.ElementTree as ET
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import ImageFont
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.opc.packuri import PackURI
from pptx.oxml import parse_xml
from pptx.oxml.ns import qn
from pptx.util import Cm, Pt

DEFAULT_PALETTE: dict[str, str] = {
    "primary": "#628D17",        # Vert fonce IFPC (Charte.txt)
    "primary_dark": "#4B6E10",   # Declinaison sombre vert IFPC
    "primary_light": "#F3F7E8",  # Teinte tres claire vert IFPC
    "primary_bright": "#EAF066", # Vert clair IFPC (Charte.txt)
    "primary_border": "#B8D189",
    "accent": "#EE8C00",         # Orange IFPC (Charte.txt)
    "accent_light": "#FEF4E6",
    "gold": "#E7C275",           # Dore IFPC (Charte.txt)
    "gold_light": "#FBF5E6",
    "secondary": "#67A5DB",      # Bleu liens hypertextes IFPC (Charte.txt)
    "secondary_dark": "#3E7FB8", # Declinaison lisible pour en-tetes / titres
    "secondary_light": "#EEF6FC",
    "text": "#2A2A2A",           # Couleur des textes IFPC (Charte.txt)
    "muted": "#5C636A",
    "neutral_bg": "#F6F8F9",     # Gris IFPC (Charte.txt)
    "border": "#D6DCE0",
    "danger": "#C0392B",
    "white": "#FFFFFF",
}

DEFAULT_FONTS: dict[str, str] = {
    "title": "Abel",
    "body": "Roboto",
}

EMU_PER_CM = 360000.0
PT_PER_CM = 28.3465


def _hex_to_rgb(hex_color: str) -> RGBColor:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        return RGBColor(0x2B, 0x2B, 0x2B)
    return RGBColor(int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _resolve_color(token: str | None, palette: dict[str, str], default_key: str = "primary") -> RGBColor:
    if not token:
        return _hex_to_rgb(palette.get(default_key, DEFAULT_PALETTE[default_key]))
    t = token.strip()
    if t.startswith("#") and len(t) == 7:
        return _hex_to_rgb(t)
    return _hex_to_rgb(palette.get(t, palette.get(default_key, "#2B2B2B")))


def _resolve_light_bg(token: str | None, palette: dict[str, str]) -> RGBColor:
    mapping = {
        "primary": "primary_light",
        "primary_dark": "primary_light",
        "accent": "accent_light",
        "gold": "gold_light",
        "secondary": "secondary_light",
        "secondary_dark": "secondary_light",
        "danger": "accent_light",
    }
    key = mapping.get((token or "primary").strip(), "neutral_bg")
    return _hex_to_rgb(palette.get(key, DEFAULT_PALETTE.get(key, "#F6F8F9")))


def _extract_theme_palette(pptx_path: Path) -> dict[str, str]:
    """Lit les couleurs principales depuis ppt/theme/theme1.xml si disponibles."""
    palette = dict(DEFAULT_PALETTE)
    try:
        with zipfile.ZipFile(pptx_path, "r") as z:
            theme_files = sorted(f for f in z.namelist() if "ppt/theme/theme" in f and f.endswith(".xml"))
            if not theme_files:
                return palette
            root = ET.fromstring(z.read(theme_files[0]))
            ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
            clr = root.find(".//a:clrScheme", ns)
            if clr is None:
                return palette
            extracted: dict[str, str] = {}
            for child in clr:
                tag = child.tag.split("}")[-1]
                srgb = child.find("a:srgbClr", ns)
                if srgb is not None and "val" in srgb.attrib:
                    extracted[tag] = "#" + srgb.attrib["val"].upper()
            if "accent6" in extracted:
                palette["accent"] = extracted["accent6"]
            elif "accent2" in extracted:
                palette["accent"] = extracted["accent2"]
    except Exception:
        pass
    return palette


def _load_template_meta(pptx_path: Path) -> dict[str, Any]:
    """Charge le fichier companion .meta.json ou deduit automatiquement la config du modele."""
    prs = Presentation(str(pptx_path))
    w_cm = round(prs.slide_width / EMU_PER_CM, 2)
    h_cm = round(prs.slide_height / EMU_PER_CM, 2)
    layouts = [l.name for l in prs.slide_layouts]

    meta_path = pptx_path.with_suffix(".meta.json")
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        content_layout = "Page de contenu" if "Page de contenu" in layouts else (
            "Titre et contenu" if "Titre et contenu" in layouts else (
                "Title and Content" if "Title and Content" in layouts else layouts[min(1, len(layouts) - 1)]
            )
        )
        meta = {
            "name": pptx_path.stem,
            "description": f"Modele PPTX ({w_cm} x {h_cm} cm, {len(prs.slides)} slide(s) gabarits).",
            "format": "16:9" if w_cm > 30 else "4:3",
            "slide_width_cm": w_cm,
            "slide_height_cm": h_cm,
            "cover_slide_index": 0 if len(prs.slides) >= 1 else None,
            "closing_slide_index": 1 if len(prs.slides) >= 2 else None,
            "content_layout_name": content_layout,
            "safe_area_cm": {
                "left": 1.1,
                "top": 3.05,
                "right": round(w_cm - 1.1, 2),
                "bottom": round(h_cm - 2.15, 2),
            },
            "fonts": dict(DEFAULT_FONTS),
            "palette": _extract_theme_palette(pptx_path),
            "default_authors": [],
        }

    # Garantir toutes les cles par defaut
    full_palette = dict(DEFAULT_PALETTE)
    full_palette.update(meta.get("palette", {}))
    meta["palette"] = full_palette
    full_fonts = dict(DEFAULT_FONTS)
    full_fonts.update(meta.get("fonts", {}))
    meta["fonts"] = full_fonts
    meta["available_layouts"] = layouts
    meta["template_slides_count"] = len(prs.slides)
    meta["file_path"] = str(pptx_path.resolve())
    return meta


def list_templates(templates_dir: Path) -> dict[str, Any]:
    """Liste tous les modeles maitres .pptx enregistres dans templates_dir."""
    templates_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for p in sorted(templates_dir.glob("*.pptx")):
        if p.name.startswith("~$"):
            continue
        meta = _load_template_meta(p)
        items.append(
            {
                "name": meta["name"],
                "file_name": p.name,
                "file_path": meta["file_path"],
                "description": meta.get("description", ""),
                "format": meta.get("format", ""),
                "slide_size_cm": [meta["slide_width_cm"], meta["slide_height_cm"]],
                "safe_area_cm": meta["safe_area_cm"],
                "has_cover": meta.get("cover_slide_index") is not None,
                "has_closing": meta.get("closing_slide_index") is not None,
                "content_layout_name": meta.get("content_layout_name"),
                "fonts": meta["fonts"],
                "palette": meta["palette"],
                "available_layouts": meta["available_layouts"],
            }
        )
    return {
        "templates_dir": str(templates_dir.resolve()),
        "count": len(items),
        "templates": items,
        "supported_slide_types": [
            "cover",
            "agenda",
            "bullets",
            "two_columns",
            "table",
            "kpi_two_columns",
            "process",
            "steps_cards",
            "table_and_card",
            "closing",
        ],
    }


def _find_template_path(templates_dir: Path, template_name: str) -> Path:
    cleaned = template_name.strip()
    if cleaned.lower().endswith(".pptx"):
        cleaned = cleaned[:-5]
    direct = templates_dir / f"{cleaned}.pptx"
    if direct.exists():
        return direct
    for p in templates_dir.glob("*.pptx"):
        if p.stem.lower() == cleaned.lower():
            return p
    available = [p.stem for p in sorted(templates_dir.glob("*.pptx")) if not p.name.startswith("~$")]
    raise FileNotFoundError(
        f"Modele '{template_name}' introuvable dans {templates_dir}. Disponibles : {available}"
    )


# ---------------------------------------------------------------------------
# Helpers dessin python-pptx
# ---------------------------------------------------------------------------


def _find_layout(prs: Presentation, name: str | None) -> Any:
    if name:
        for l in prs.slide_layouts:
            if l.name.lower() == name.lower():
                return l
    for fallback in ("Page de contenu", "Titre et contenu", "Title and Content"):
        for l in prs.slide_layouts:
            if l.name.lower() == fallback.lower():
                return l
    return prs.slide_layouts[min(1, len(prs.slide_layouts) - 1)]


def _sanitize_template_slides(prs: Presentation, cover_idx: int | None, closing_idx: int | None) -> tuple[int | None, int | None]:
    """Si un modele contient des slides intermediaires non nettoyees, les supprime et renumerote
    proprement les partnames (slide1.xml, slide2.xml) pour exclure tout doublon ZIP."""
    keep = []
    if cover_idx is not None and 0 <= cover_idx < len(prs.slides):
        keep.append(("cover", cover_idx))
    if closing_idx is not None and 0 <= closing_idx < len(prs.slides) and closing_idx != cover_idx:
        keep.append(("closing", closing_idx))
    keep_indices = {idx for _, idx in keep}

    if len(prs.slides) != len(keep_indices):
        for idx in reversed(range(len(prs.slides))):
            if idx not in keep_indices:
                sldId = prs.slides._sldIdLst[idx]
                rId = sldId.rId
                slide_part = prs.part.related_part(rId)
                for rel_id in list(slide_part.rels.keys()):
                    if "notesSlide" in slide_part.rels[rel_id].reltype:
                        slide_part.drop_rel(rel_id)
                prs.part.drop_rel(rId)
                del prs.slides._sldIdLst[idx]

    # Renumeroter les slides restantes de 1..k pour eviter toute collision future avec add_slide()
    for i, slide in enumerate(prs.slides, start=1):
        expected = PackURI(f"/ppt/slides/slide{i}.xml")
        if slide.part.partname != expected:
            slide.part.partname = expected
            for rel in slide.part.rels.values():
                if "notesSlide" in rel.reltype:
                    rel.target_part.partname = PackURI(f"/ppt/notesSlides/notesSlide{i}.xml")

    new_cover = 0 if cover_idx is not None and len(prs.slides) >= 1 else None
    new_closing = (1 if new_cover == 0 else 0) if closing_idx is not None and len(prs.slides) >= (2 if new_cover == 0 else 1) else None
    return new_cover, new_closing


def _clear_non_chrome_placeholders(slide: Any) -> None:
    for sh in list(slide.shapes):
        if sh.is_placeholder:
            try:
                idx = sh.placeholder_format.idx
            except Exception:
                idx = -1
            if idx not in (0, 11, 12):
                sp = sh._element
                sp.getparent().remove(sp)


def _set_slide_title(slide: Any, title_text: str, slide_w_cm: float, font_title: str, font_size: float = 18.5) -> None:
    title_shape = None
    for sh in slide.shapes:
        if sh.is_placeholder:
            try:
                if sh.placeholder_format.idx == 0:
                    title_shape = sh
                    break
            except Exception:
                pass
    if title_shape is None:
        title_shape = slide.shapes.add_textbox(Cm(0.4), Cm(0.05), Cm(slide_w_cm - 0.8), Cm(2.25))
    else:
        title_shape.left = Cm(0.4)
        title_shape.top = Cm(0.05)
        title_shape.width = Cm(slide_w_cm - 0.8)
        title_shape.height = Cm(2.25)

    tf = title_shape.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = title_text
    r.font.name = font_title
    r.font.size = Pt(font_size)
    r.font.bold = False
    r.font.color.rgb = RGBColor(0x1E, 0x1E, 0x1E)


def _set_notes(slide: Any, text: str | None) -> None:
    if not text:
        return
    slide.notes_slide.notes_text_frame.text = str(text)


def _add_rect(slide: Any, left: float, top: float, width: float, height: float,
              fill_rgb: RGBColor | None = None, line_rgb: RGBColor | None = None,
              line_pt: float = 0.75) -> Any:
    sh = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Cm(left), Cm(top), Cm(width), Cm(height))
    if fill_rgb is not None:
        sh.fill.solid()
        sh.fill.fore_color.rgb = fill_rgb
    else:
        sh.fill.background()
    if line_rgb is not None:
        sh.line.color.rgb = line_rgb
        sh.line.width = Pt(line_pt)
    else:
        sh.line.fill.background()
    sh.shadow.inherit = False
    return sh


def _add_textbox(slide: Any, left: float, top: float, width: float, height: float,
                 paragraphs: list[dict[str, Any]], font_body: str, palette: dict[str, str],
                 vertical: MSO_ANCHOR = MSO_ANCHOR.TOP,
                 margin_lr: float = 0.14, margin_tb: float = 0.08) -> Any:
    tb = slide.shapes.add_textbox(Cm(left), Cm(top), Cm(width), Cm(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = vertical
    tf.margin_left = Cm(margin_lr)
    tf.margin_right = Cm(margin_lr)
    tf.margin_top = Cm(margin_tb)
    tf.margin_bottom = Cm(margin_tb)

    text_rgb = _hex_to_rgb(palette["text"])
    accent_rgb = _hex_to_rgb(palette["accent"])

    for idx, pspec in enumerate(paragraphs):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.alignment = pspec.get("align", PP_ALIGN.LEFT)
        p.space_after = Pt(pspec.get("space_after", 4))
        p.space_before = Pt(pspec.get("space_before", 0))
        if pspec.get("line_spacing"):
            p.line_spacing = pspec["line_spacing"]
        if pspec.get("indent_cm"):
            pPr = p._p.get_or_add_pPr()
            pPr.set("marL", str(int(pspec["indent_cm"] * EMU_PER_CM)))

        base_size = float(pspec.get("size", 10.6))
        base_bold = bool(pspec.get("bold", False))
        base_color = pspec.get("color", text_rgb)

        if pspec.get("bullet"):
            rb = p.add_run()
            rb.text = pspec["bullet"]
            rb.font.name = font_body
            rb.font.size = Pt(base_size)
            rb.font.bold = True
            rb.font.color.rgb = pspec.get("bullet_color", accent_rgb)

        content = pspec.get("text", "")
        if isinstance(content, str):
            r = p.add_run()
            r.text = content
            r.font.name = pspec.get("font", font_body)
            r.font.size = Pt(base_size)
            r.font.bold = base_bold
            r.font.color.rgb = base_color
        else:
            for seg in content:
                txt = seg[0]
                b = seg[1] if len(seg) > 1 and seg[1] is not None else base_bold
                c = seg[2] if len(seg) > 2 and seg[2] is not None else base_color
                sz = seg[3] if len(seg) > 3 and seg[3] is not None else base_size
                r = p.add_run()
                r.text = txt
                r.font.name = font_body
                r.font.size = Pt(sz)
                r.font.bold = b
                r.font.color.rgb = c
    return tb


def _items_to_paragraphs(items: list[Any], palette: dict[str, str],
                         lead_color: RGBColor, base_size: float = 10.5,
                         space_after: float = 6.5) -> list[dict[str, Any]]:
    """Convertit une liste d'items declaratifs (str ou {lead, text, subitems}) en paragraphes."""
    text_rgb = _hex_to_rgb(palette["text"])
    primary_rgb = _hex_to_rgb(palette["primary"])
    accent_rgb = _hex_to_rgb(palette["accent"])
    paragraphs: list[dict[str, Any]] = []

    for idx, item in enumerate(items):
        is_last = idx == len(items) - 1
        if isinstance(item, str):
            paragraphs.append(
                {
                    "text": item,
                    "size": base_size,
                    "color": text_rgb,
                    "bullet": "▸ ",
                    "bullet_color": accent_rgb,
                    "space_after": 0 if is_last else space_after,
                }
            )
        elif isinstance(item, dict):
            lead = item.get("lead", "")
            txt = item.get("text", "")
            subitems = item.get("subitems") or []
            item_lead_color = _resolve_color(item.get("lead_color"), palette) if item.get("lead_color") else lead_color
            segs: list[tuple[Any, ...]] = []
            if lead:
                sep = " " if (txt and not lead.endswith((" ", "\n"))) else ""
                segs.append((lead + sep, True, item_lead_color, base_size + 0.2))
            if txt:
                segs.append((txt, False, text_rgb, base_size))
            paragraphs.append(
                {
                    "text": segs if segs else "",
                    "size": base_size,
                    "bullet": item.get("bullet", "▸ "),
                    "bullet_color": accent_rgb,
                    "space_after": (3.0 if subitems else (0 if is_last else space_after)),
                }
            )
            for s_idx, sub in enumerate(subitems):
                sub_is_last = (s_idx == len(subitems) - 1)
                paragraphs.append(
                    {
                        "text": str(sub),
                        "size": max(9.5, base_size - 0.4),
                        "color": text_rgb,
                        "bullet": "• ",
                        "bullet_color": primary_rgb,
                        "indent_cm": 0.42,
                        "space_after": (0 if is_last else space_after) if sub_is_last else 2.5,
                    }
                )
    return paragraphs


def _add_card(slide: Any, left: float, top: float, width: float, height: float,
              header: str, items: list[Any], font_body: str, palette: dict[str, str],
              color_token: str = "primary", header_h: float = 0.88,
              font_size: float = 10.5, space_after: float = 6.5) -> None:
    hdr_rgb = _resolve_color(color_token, palette, "primary")
    border_rgb = _hex_to_rgb(palette["border"])
    white_rgb = _hex_to_rgb(palette["white"])

    _add_rect(slide, left, top, width, height, fill_rgb=white_rgb, line_rgb=border_rgb, line_pt=0.85)
    hdr = _add_rect(slide, left, top, width, header_h, fill_rgb=hdr_rgb, line_rgb=None)
    tf = hdr.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = Cm(0.28)
    tf.margin_right = Cm(0.2)
    tf.margin_top = Cm(0.04)
    tf.margin_bottom = Cm(0.04)
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.LEFT
    r = p.add_run()
    r.text = header
    r.font.name = font_body
    r.font.size = Pt(11.2 if header_h >= 0.85 else 10.6)
    r.font.bold = True
    r.font.color.rgb = white_rgb

    lead_rgb = _hex_to_rgb(palette["primary_dark"]) if color_token in ("primary", "primary_dark") else hdr_rgb
    paras = _items_to_paragraphs(items, palette, lead_color=lead_rgb, base_size=font_size, space_after=space_after)
    _add_textbox(
        slide,
        left + 0.14,
        top + header_h + 0.1,
        width - 0.28,
        max(0.5, height - header_h - 0.18),
        paras,
        font_body=font_body,
        palette=palette,
        margin_lr=0.12,
        margin_tb=0.06,
    )


def _add_kpi_box(slide: Any, left: float, top: float, width: float, height: float,
                 value: str, label: str, font_body: str, palette: dict[str, str],
                 color_token: str = "primary") -> None:
    accent_rgb = _resolve_color(color_token, palette, "primary")
    bg_rgb = _resolve_light_bg(color_token, palette)
    border_rgb = _hex_to_rgb(palette["border"])
    text_rgb = _hex_to_rgb(palette["text"])

    _add_rect(slide, left, top, width, height, fill_rgb=bg_rgb, line_rgb=border_rgb, line_pt=0.75)
    _add_rect(slide, left, top, width, 0.16, fill_rgb=accent_rgb, line_rgb=None)
    _add_textbox(
        slide,
        left + 0.08,
        top + 0.2,
        width - 0.16,
        height - 0.26,
        [
            {"text": value, "size": 16.5, "bold": True, "color": accent_rgb, "align": PP_ALIGN.CENTER, "space_after": 2},
            {"text": label, "size": 9.6, "bold": False, "color": text_rgb, "align": PP_ALIGN.CENTER, "space_after": 0},
        ],
        font_body=font_body,
        palette=palette,
        vertical=MSO_ANCHOR.MIDDLE,
        margin_lr=0.05,
        margin_tb=0.02,
    )


def _add_callout(slide: Any, left: float, top: float, width: float, height: float,
                 label: str, text: str, font_body: str, palette: dict[str, str],
                 color_token: str = "primary", font_size: float = 10.4) -> None:
    accent_rgb = _resolve_color(color_token, palette, "primary")
    bg_rgb = _resolve_light_bg(color_token, palette)
    border_rgb = _hex_to_rgb(palette["border"])
    text_rgb = _hex_to_rgb(palette["text"])

    _add_rect(slide, left, top, width, height, fill_rgb=bg_rgb, line_rgb=border_rgb, line_pt=0.6)
    _add_rect(slide, left, top, 0.22, height, fill_rgb=accent_rgb, line_rgb=None)

    lines = [ln.strip() for ln in str(text).split("\n") if ln.strip()]
    paras: list[dict[str, Any]] = []
    if len(lines) <= 1:
        paras.append(
            {
                "text": [(label + " ", True, accent_rgb, font_size + 0.2), (lines[0] if lines else "", False, text_rgb, font_size)],
                "space_after": 0,
            }
        )
    else:
        paras.append({"text": label, "size": font_size + 0.2, "bold": True, "color": accent_rgb, "space_after": 3})
        for i, ln in enumerate(lines):
            paras.append(
                {
                    "text": ln,
                    "size": font_size - 0.1,
                    "color": text_rgb,
                    "space_after": 0 if i == len(lines) - 1 else 2.5,
                }
            )

    _add_textbox(
        slide,
        left + 0.34,
        top + 0.06,
        width - 0.44,
        height - 0.12,
        paras,
        font_body=font_body,
        palette=palette,
        vertical=MSO_ANCHOR.MIDDLE,
        margin_lr=0.06,
        margin_tb=0.03,
    )


def _set_cell_border(cell: Any, color_hex: str = "D5D9D2", sz: str = "6350") -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    for edge in ("lnL", "lnR", "lnT", "lnB"):
        for existing in tcPr.findall(qn(f"a:{edge}")):
            tcPr.remove(existing)
        ln = parse_xml(
            f'<a:{edge} xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" w="{sz}" cap="flat" cmpd="sng" algn="ctr">'
            f'<a:solidFill><a:srgbClr val="{color_hex}"/></a:solidFill>'
            f"</a:{edge}>"
        )
        tcPr.append(ln)


def _parse_align(name: str | None) -> PP_ALIGN:
    m = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}
    return m.get((name or "left").lower(), PP_ALIGN.LEFT)


def _add_styled_table(slide: Any, left: float, top: float, width: float, height: float,
                      headers: list[str], rows: list[list[Any]], font_body: str, palette: dict[str, str],
                      col_widths_pct: list[float] | None = None,
                      col_aligns: list[str] | None = None,
                      header_color: str = "primary",
                      font_size: float = 9.9) -> Any:
    n_rows = len(rows) + 1
    n_cols = len(headers)
    tbl_shape = slide.shapes.add_table(n_rows, n_cols, Cm(left), Cm(top), Cm(width), Cm(height))
    tbl = tbl_shape.table
    tbl.first_row = True
    tbl.horz_banding = False

    if col_widths_pct and len(col_widths_pct) == n_cols:
        total_pct = sum(col_widths_pct) or 100.0
        col_widths_cm = [width * (p / total_pct) for p in col_widths_pct]
    else:
        col_widths_cm = [width / n_cols] * n_cols

    for ci, w_cm in enumerate(col_widths_cm):
        tbl.columns[ci].width = Cm(w_cm)

    hdr_rgb = _resolve_color(header_color, palette, "primary")
    white_rgb = _hex_to_rgb(palette["white"])
    text_rgb = _hex_to_rgb(palette["text"])
    alt_rgb = RGBColor(0xF6, 0xF8, 0xF3)

    for ci, h_text in enumerate(headers):
        cell = tbl.cell(0, ci)
        cell.fill.solid()
        cell.fill.fore_color.rgb = hdr_rgb
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        cell.margin_left = Cm(0.16)
        cell.margin_right = Cm(0.14)
        cell.margin_top = Cm(0.06)
        cell.margin_bottom = Cm(0.06)
        _set_cell_border(cell, "FFFFFF")
        p = cell.text_frame.paragraphs[0]
        p.alignment = _parse_align(col_aligns[ci]) if (col_aligns and ci < len(col_aligns)) else PP_ALIGN.LEFT
        r = p.add_run()
        r.text = str(h_text)
        r.font.name = font_body
        r.font.size = Pt(font_size + 0.3)
        r.font.bold = True
        r.font.color.rgb = white_rgb

    for ri, row in enumerate(rows):
        row_bg = white_rgb if ri % 2 == 0 else alt_rgb
        for ci in range(n_cols):
            val = row[ci] if ci < len(row) else ""
            cell = tbl.cell(ri + 1, ci)
            cell.fill.solid()
            cell.fill.fore_color.rgb = row_bg
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Cm(0.16)
            cell.margin_right = Cm(0.14)
            cell.margin_top = Cm(0.05)
            cell.margin_bottom = Cm(0.05)
            _set_cell_border(cell, "D5D9D2")
            p = cell.text_frame.paragraphs[0]
            p.alignment = _parse_align(col_aligns[ci]) if (col_aligns and ci < len(col_aligns)) else PP_ALIGN.LEFT

            if isinstance(val, dict):
                txt = str(val.get("text", ""))
                is_bold = bool(val.get("bold", ci == 0))
                col_rgb = _resolve_color(val.get("color"), palette, "text") if val.get("color") else text_rgb
            else:
                txt = str(val)
                is_bold = (ci == 0)
                col_rgb = text_rgb

            r = p.add_run()
            r.text = txt
            r.font.name = font_body
            r.font.size = Pt(font_size)
            r.font.bold = is_bold
            r.font.color.rgb = col_rgb
    return tbl_shape


# ---------------------------------------------------------------------------
# Rendu des types de slides declaratifs
# ---------------------------------------------------------------------------


def _render_cover(slide: Any, spec: dict[str, Any], meta: dict[str, Any]) -> None:
    font_title = meta["fonts"]["title"]
    palette = meta["palette"]
    title_ph = None
    for sh in slide.shapes:
        if sh.is_placeholder:
            try:
                if sh.placeholder_format.idx == 0:
                    title_ph = sh
                    break
            except Exception:
                pass
    if title_ph is not None and title_ph.has_text_frame:
        tf = title_ph.text_frame
        tf.clear()
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER

        top_line = spec.get("header") or spec.get("event") or ""
        main_title = spec.get("title") or ""
        subtitle = spec.get("subtitle") or ""
        tagline = spec.get("tagline") or ""

        if top_line:
            r = p.add_run()
            r.text = top_line + "\n\n"
            r.font.name = font_title
            r.font.size = Pt(26)
            r.font.color.rgb = RGBColor(0x6E, 0x6E, 0x6E)
        if main_title:
            r = p.add_run()
            r.text = main_title + ("\n" if (subtitle or tagline) else "")
            r.font.name = font_title
            r.font.size = Pt(30)
            r.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
        if subtitle:
            r = p.add_run()
            r.text = subtitle + ("\n" if tagline else "")
            r.font.name = font_title
            r.font.size = Pt(19.5)
            r.font.color.rgb = RGBColor(0x70, 0x70, 0x70)
        if tagline:
            r = p.add_run()
            r.text = tagline
            r.font.name = font_title
            r.font.size = Pt(15.5)
            r.font.color.rgb = _hex_to_rgb(palette["primary"])

    authors = spec.get("authors")
    if authors:
        for sh in slide.shapes:
            if not sh.is_placeholder and sh.has_text_frame:
                tf = sh.text_frame
                tf.clear()
                for i, author in enumerate(authors):
                    p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
                    r = p.add_run()
                    r.text = str(author)
                    r.font.name = font_title
                    r.font.size = Pt(14)
                    r.font.bold = True
                    r.font.color.rgb = RGBColor(0x6E, 0x6E, 0x6E)
                break
    _set_notes(slide, spec.get("notes"))


def _render_content_slide(slide: Any, spec: dict[str, Any], meta: dict[str, Any]) -> None:
    stype = spec.get("type", "bullets")
    palette = meta["palette"]
    font_title = meta["fonts"]["title"]
    font_body = meta["fonts"]["body"]
    w_cm = float(meta["slide_width_cm"])
    sa = meta["safe_area_cm"]
    L, T, R, B = float(sa["left"]), float(sa["top"]), float(sa["right"]), float(sa["bottom"])
    W = R - L
    H = B - T

    _clear_non_chrome_placeholders(slide)
    _set_slide_title(slide, spec.get("title", ""), w_cm, font_title, font_size=float(spec.get("title_size", 18.0)))

    if stype == "agenda":
        items = spec.get("items") or []
        n = max(1, len(items))
        gap = 0.35
        row_h = min(2.0, (H - gap * (n - 1)) / n)
        y = T + 0.1
        for i, it in enumerate(items, start=1):
            num = str(it.get("num") or f"{i:02d}")
            col = _hex_to_rgb(palette["primary"] if i % 2 == 1 else palette["accent"])
            badge = _add_rect(slide, L, y, 1.35, row_h, fill_rgb=col)
            btf = badge.text_frame
            btf.vertical_anchor = MSO_ANCHOR.MIDDLE
            bp = btf.paragraphs[0]
            bp.alignment = PP_ALIGN.CENTER
            br = bp.add_run()
            br.text = num
            br.font.name = font_body
            br.font.size = Pt(15)
            br.font.bold = True
            br.font.color.rgb = _hex_to_rgb(palette["white"])

            _add_rect(slide, L + 1.35, y, W - 1.35, row_h,
                      fill_rgb=_hex_to_rgb(palette["neutral_bg"]),
                      line_rgb=_hex_to_rgb(palette["border"]), line_pt=0.6)
            paras = [
                {"text": it.get("title", ""), "size": 11.8, "bold": True, "color": _hex_to_rgb(palette["primary_dark"]), "space_after": 2},
            ]
            if it.get("description"):
                paras.append({"text": it["description"], "size": 10.2, "color": _hex_to_rgb(palette["muted"]), "space_after": 0})
            _add_textbox(slide, L + 1.55, y + 0.06, W - 1.75, row_h - 0.12, paras, font_body, palette, vertical=MSO_ANCHOR.MIDDLE)
            y += row_h + gap

    elif stype == "bullets":
        callout = spec.get("callout")
        callout_h = 2.2 if callout else 0.0
        body_h = H - (callout_h + 0.4 if callout else 0.0)
        _add_card(
            slide, L, T + 0.1, W, body_h - 0.1,
            header=spec.get("section_header") or "POINTS CLÉS",
            items=spec.get("items") or [],
            font_body=font_body,
            palette=palette,
            color_token=spec.get("color", "primary"),
            font_size=float(spec.get("font_size", 11.2)),
            space_after=8.0,
        )
        if callout:
            _add_callout(
                slide, L, B - callout_h, W, callout_h,
                callout.get("label", "À retenir :"),
                callout.get("text", ""),
                font_body, palette, color_token=callout.get("color", "accent"),
            )

    elif stype == "two_columns":
        callout = spec.get("callout")
        callout_h = float(callout.get("height_cm", 2.25)) if callout else 0.0
        body_h = H - (callout_h + 0.4 if callout else 0.0)
        ratio = float(spec.get("left_ratio", 0.5))
        gap = 0.45
        left_w = (W - gap) * ratio
        right_w = (W - gap) * (1.0 - ratio)

        for col_spec, x_pos, col_w, def_col in [
            (spec.get("left") or {}, L, left_w, "primary"),
            (spec.get("right") or {}, L + left_w + gap, right_w, "accent"),
        ]:
            if "table" in col_spec:
                tbl = col_spec["table"]
                hdr_h = 0.65
                _add_textbox(slide, x_pos, T + 0.05, col_w, hdr_h, [
                    {"text": col_spec.get("header", ""), "size": 10.6, "bold": True, "color": _hex_to_rgb(palette["primary_dark"]), "space_after": 0}
                ], font_body, palette, margin_lr=0.05, margin_tb=0.04)
                _add_styled_table(
                    slide, x_pos, T + hdr_h + 0.08, col_w, body_h - hdr_h - 0.12,
                    headers=tbl.get("headers") or [],
                    rows=tbl.get("rows") or [],
                    font_body=font_body,
                    palette=palette,
                    col_widths_pct=tbl.get("col_widths_pct"),
                    col_aligns=tbl.get("col_aligns"),
                    header_color=col_spec.get("color", "primary_dark"),
                    font_size=float(tbl.get("font_size", 9.6)),
                )
            else:
                _add_card(
                    slide, x_pos, T + 0.1, col_w, body_h - 0.1,
                    header=col_spec.get("header", ""),
                    items=col_spec.get("items") or [],
                    font_body=font_body,
                    palette=palette,
                    color_token=col_spec.get("color", def_col),
                    font_size=float(col_spec.get("font_size", 10.4)),
                    space_after=float(col_spec.get("space_after", 6.5)),
                )
        if callout:
            _add_callout(
                slide, L, B - callout_h, W, callout_h,
                callout.get("label", "Synthèse :"),
                callout.get("text", ""),
                font_body, palette,
                color_token=callout.get("color", "accent"),
                font_size=float(callout.get("font_size", 10.2)),
            )

    elif stype == "table":
        cur_y = T + 0.05
        kpis = spec.get("kpis") or []
        if kpis:
            kpi_h = 2.25
            gap = 0.42
            kw = (W - gap * (len(kpis) - 1)) / len(kpis)
            for i, k in enumerate(kpis):
                _add_kpi_box(
                    slide, L + i * (kw + gap), cur_y, kw, kpi_h,
                    k.get("value", ""), k.get("label", ""),
                    font_body, palette, color_token=k.get("color", "primary"),
                )
            cur_y += kpi_h + 0.35

        top_cards = spec.get("top_cards") or []
        if top_cards:
            card_h = float(spec.get("top_cards_height_cm", 4.15))
            gap = 0.45
            cw = (W - gap * (len(top_cards) - 1)) / len(top_cards)
            for i, c in enumerate(top_cards):
                _add_card(
                    slide, L + i * (cw + gap), cur_y, cw, card_h,
                    header=c.get("header", ""),
                    items=c.get("items") or [],
                    font_body=font_body, palette=palette,
                    color_token=c.get("color", "primary" if i == 0 else "accent"),
                    header_h=0.8, font_size=10.2, space_after=5.0,
                )
            cur_y += card_h + 0.3

        if spec.get("table_title"):
            _add_textbox(slide, L, cur_y, W, 0.58, [
                {"text": spec["table_title"], "size": 10.3, "bold": True, "color": _hex_to_rgb(palette["primary_dark"]), "space_after": 0}
            ], font_body, palette, margin_lr=0.05, margin_tb=0.02)
            cur_y += 0.62

        callout = spec.get("callout")
        callout_h = float(callout.get("height_cm", 2.9)) if callout else 0.0
        tbl_h = max(2.2, B - cur_y - (callout_h + 0.35 if callout else 0.05))
        _add_styled_table(
            slide, L, cur_y, W, tbl_h,
            headers=spec.get("headers") or [],
            rows=spec.get("rows") or [],
            font_body=font_body, palette=palette,
            col_widths_pct=spec.get("col_widths_pct"),
            col_aligns=spec.get("col_aligns"),
            header_color=spec.get("header_color", "primary"),
            font_size=float(spec.get("font_size", 9.9)),
        )
        if callout:
            _add_callout(
                slide, L, B - callout_h, W, callout_h,
                callout.get("label", "Enseignements clés :"),
                callout.get("text", ""),
                font_body, palette,
                color_token=callout.get("color", "primary"),
                font_size=float(callout.get("font_size", 10.1)),
            )

    elif stype == "kpi_two_columns":
        kpis = spec.get("kpis") or []
        kpi_h = 2.3
        gap = 0.4
        if kpis:
            kw = (W - gap * (len(kpis) - 1)) / len(kpis)
            for i, k in enumerate(kpis):
                _add_kpi_box(
                    slide, L + i * (kw + gap), T + 0.05, kw, kpi_h,
                    k.get("value", ""), k.get("label", ""),
                    font_body, palette, color_token=k.get("color", "primary"),
                )
        top_cards = T + 0.05 + kpi_h + 0.38
        cards_h = B - top_cards
        col_gap = 0.45
        cw = (W - col_gap) / 2.0
        left_c = spec.get("left") or {}
        right_c = spec.get("right") or {}
        _add_card(slide, L, top_cards, cw, cards_h, left_c.get("header", ""), left_c.get("items") or [],
                  font_body, palette, color_token=left_c.get("color", "primary"),
                  font_size=float(left_c.get("font_size", 10.2)), space_after=5.5)
        _add_card(slide, L + cw + col_gap, top_cards, cw, cards_h, right_c.get("header", ""), right_c.get("items") or [],
                  font_body, palette, color_token=right_c.get("color", "accent"),
                  font_size=float(right_c.get("font_size", 10.2)), space_after=5.5)

    elif stype == "process":
        steps = spec.get("steps") or []
        n = max(1, len(steps))
        gap = 0.34
        step_w = (W - gap * (n - 1)) / n
        hdr_h = 1.15
        body_h = 2.3
        x = L
        for i, st in enumerate(steps):
            hdr_rgb = _hex_to_rgb(palette["primary"] if i % 2 == 0 else palette["primary_dark"])
            _add_rect(slide, x, T + 0.08, step_w, hdr_h, fill_rgb=hdr_rgb)
            _add_textbox(slide, x + 0.06, T + 0.1, step_w - 0.12, hdr_h - 0.04, [
                {"text": st.get("title", ""), "size": 10.2, "bold": True, "color": _hex_to_rgb(palette["white"]), "align": PP_ALIGN.CENTER, "space_after": 0}
            ], font_body, palette, vertical=MSO_ANCHOR.MIDDLE, margin_lr=0.04, margin_tb=0.02)

            _add_rect(slide, x, T + 0.08 + hdr_h, step_w, body_h,
                      fill_rgb=_hex_to_rgb(palette["primary_light"]),
                      line_rgb=_hex_to_rgb(palette["primary_border"]), line_pt=0.7)
            _add_textbox(slide, x + 0.08, T + 0.14 + hdr_h, step_w - 0.16, body_h - 0.12, [
                {"text": st.get("body", ""), "size": 9.5, "color": _hex_to_rgb(palette["text"]), "align": PP_ALIGN.CENTER, "space_after": 0, "line_spacing": 1.18}
            ], font_body, palette, vertical=MSO_ANCHOR.MIDDLE, margin_lr=0.04, margin_tb=0.02)

            if i < n - 1:
                _add_textbox(slide, x + step_w, T + 0.25, gap, 0.8, [
                    {"text": "▶", "size": 10.5, "bold": True, "color": _hex_to_rgb(palette["accent"]), "align": PP_ALIGN.CENTER, "space_after": 0}
                ], font_body, palette, vertical=MSO_ANCHOR.MIDDLE, margin_lr=0, margin_tb=0)
            x += step_w + gap

        bot_top = T + 0.08 + hdr_h + body_h + 0.42
        bot_h = B - bot_top
        ratio = float(spec.get("left_ratio", 0.55))
        col_gap = 0.45
        left_w = (W - col_gap) * ratio
        right_w = (W - col_gap) * (1.0 - ratio)
        left_c = spec.get("left") or {}
        right_c = spec.get("right") or {}
        _add_card(slide, L, bot_top, left_w, bot_h, left_c.get("header", ""), left_c.get("items") or [],
                  font_body, palette, color_token=left_c.get("color", "primary"),
                  font_size=float(left_c.get("font_size", 10.3)), space_after=6.0)
        _add_card(slide, L + left_w + col_gap, bot_top, right_w, bot_h, right_c.get("header", ""), right_c.get("items") or [],
                  font_body, palette, color_token=right_c.get("color", "accent"),
                  font_size=float(right_c.get("font_size", 10.3)), space_after=6.0)

    elif stype == "steps_cards":
        cur_y = T + 0.02
        top_co = spec.get("top_callout")
        if top_co:
            co_h = float(top_co.get("height_cm", 1.35))
            _add_callout(slide, L, cur_y, W, co_h, top_co.get("label", "Objectif :"), top_co.get("text", ""),
                         font_body, palette, color_token=top_co.get("color", "primary"), font_size=10.2)
            cur_y += co_h + 0.32

        bottom_card = spec.get("bottom_card")
        bot_h = float(bottom_card.get("height_cm", 3.45)) if bottom_card else 0.0
        steps_h = B - cur_y - (bot_h + 0.35 if bottom_card else 0.0)

        steps = spec.get("steps") or []
        n = max(1, len(steps))
        gap = 0.42
        sw = (W - gap * (n - 1)) / n
        hdr_h = 0.72
        x = L
        for i, st in enumerate(steps):
            col_rgb = _resolve_color(st.get("color"), palette, "primary")
            _add_rect(slide, x, cur_y, 1.5, hdr_h, fill_rgb=col_rgb)
            _add_textbox(slide, x, cur_y, 1.5, hdr_h, [
                {"text": st.get("badge", f"E{i+1}"), "size": 10.2, "bold": True, "color": _hex_to_rgb(palette["white"]), "align": PP_ALIGN.CENTER, "space_after": 0}
            ], font_body, palette, vertical=MSO_ANCHOR.MIDDLE, margin_lr=0, margin_tb=0)

            _add_rect(slide, x + 1.5, cur_y, sw - 1.5, hdr_h,
                      fill_rgb=_hex_to_rgb(palette["neutral_bg"]), line_rgb=col_rgb, line_pt=0.8)
            _add_textbox(slide, x + 1.56, cur_y, sw - 1.62, hdr_h, [
                {"text": st.get("title", ""), "size": 9.1, "bold": True, "color": col_rgb, "space_after": 0}
            ], font_body, palette, vertical=MSO_ANCHOR.MIDDLE, margin_lr=0.04, margin_tb=0.02)

            _add_rect(slide, x, cur_y + hdr_h, sw, steps_h - hdr_h,
                      fill_rgb=_hex_to_rgb(palette["white"]),
                      line_rgb=_hex_to_rgb(palette["border"]), line_pt=0.8)
            st_paras = [
                {"text": line, "size": 9.5, "color": _hex_to_rgb(palette["text"]), "bullet": "• ", "bullet_color": col_rgb, "space_after": 4.0}
                for line in (st.get("items") or [])
            ]
            _add_textbox(slide, x + 0.1, cur_y + hdr_h + 0.1, sw - 0.2, steps_h - hdr_h - 0.18,
                         st_paras, font_body, palette, margin_lr=0.05, margin_tb=0.04)

            if i < n - 1:
                _add_textbox(slide, x + sw, cur_y + steps_h / 2.0 - 0.4, gap, 0.8, [
                    {"text": "➜", "size": 13, "bold": True, "color": _hex_to_rgb(palette["accent"]), "align": PP_ALIGN.CENTER, "space_after": 0}
                ], font_body, palette, vertical=MSO_ANCHOR.MIDDLE, margin_lr=0, margin_tb=0)
            x += sw + gap

        if bottom_card:
            _add_card(
                slide, L, B - bot_h, W, bot_h,
                header=bottom_card.get("header", ""),
                items=bottom_card.get("items") or [],
                font_body=font_body, palette=palette,
                color_token=bottom_card.get("color", "primary_dark"),
                header_h=0.78, font_size=10.2, space_after=4.5,
            )

    elif stype == "table_and_card":
        cur_y = T + 0.02
        top_co = spec.get("top_callout")
        if top_co:
            co_h = float(top_co.get("height_cm", 1.38))
            _add_callout(slide, L, cur_y, W, co_h, top_co.get("label", "Contexte :"), top_co.get("text", ""),
                         font_body, palette, color_token=top_co.get("color", "primary"), font_size=10.1)
            cur_y += co_h + 0.32

        bot_co = spec.get("bottom_callout")
        bot_h = float(bot_co.get("height_cm", 2.75)) if bot_co else 0.0
        mid_h = B - cur_y - (bot_h + 0.35 if bot_co else 0.0)

        ratio = float(spec.get("left_ratio", 0.56))
        gap = 0.45
        left_w = (W - gap) * ratio
        right_w = (W - gap) * (1.0 - ratio)

        tbl = spec.get("table") or {}
        tbl_title_h = 0.58 if tbl.get("title") else 0.0
        if tbl.get("title"):
            _add_textbox(slide, L, cur_y, left_w, tbl_title_h, [
                {"text": tbl["title"], "size": 9.8, "bold": True, "color": _hex_to_rgb(palette["primary_dark"]), "space_after": 0}
            ], font_body, palette, margin_lr=0.05, margin_tb=0.02)

        _add_styled_table(
            slide, L, cur_y + tbl_title_h, left_w, mid_h - tbl_title_h,
            headers=tbl.get("headers") or [],
            rows=tbl.get("rows") or [],
            font_body=font_body, palette=palette,
            col_widths_pct=tbl.get("col_widths_pct"),
            col_aligns=tbl.get("col_aligns"),
            header_color=tbl.get("header_color", "primary"),
            font_size=float(tbl.get("font_size", 9.8)),
        )

        card = spec.get("card") or {}
        _add_card(
            slide, L + left_w + gap, cur_y, right_w, mid_h,
            header=card.get("header", ""),
            items=card.get("items") or [],
            font_body=font_body, palette=palette,
            color_token=card.get("color", "accent"),
            header_h=0.82,
            font_size=float(card.get("font_size", 10.0)),
            space_after=5.0,
        )

        if bot_co:
            _add_callout(slide, L, B - bot_h, W, bot_h, bot_co.get("label", "Complément :"), bot_co.get("text", ""),
                         font_body, palette, color_token=bot_co.get("color", "accent"), font_size=10.0)

    _set_notes(slide, spec.get("notes"))


# ---------------------------------------------------------------------------
# Validateur geometrique & OpenXML 100 % Python (zero Office, zero PNG)
# ---------------------------------------------------------------------------


@lru_cache(maxsize=64)
def _load_pil_font(font_name: str, size_pt: float, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    px = max(8, int(round(size_pt * 1.3333)))
    font_dirs = [
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts",
    ]
    lower = (font_name or "").lower()
    candidates: list[str] = []
    if "roboto" in lower:
        candidates = ["Roboto-Bold.ttf", "RobotoBold.ttf", "Roboto-Medium.ttf", "Roboto-Regular.ttf", "Roboto.ttf"] if bold else ["Roboto-Regular.ttf", "Roboto.ttf"]
    elif "abel" in lower:
        candidates = ["Abel-Regular.ttf", "Abel.ttf"]
    elif "nirmala" in lower:
        candidates = ["NirmalaB.ttf", "Nirmala.ttf", "NirmalaS.ttf"] if bold else ["Nirmala.ttf", "NirmalaS.ttf"]
    elif "segoe" in lower:
        candidates = ["segoeuib.ttf", "segoeui.ttf"] if bold else ["segoeui.ttf"]
    elif "calibri" in lower:
        candidates = ["calibrib.ttf", "calibri.ttf"] if bold else ["calibri.ttf"]
    candidates.extend(["segoeui.ttf", "arialbd.ttf" if bold else "arial.ttf"])
    for fdir in font_dirs:
        if not fdir.exists():
            continue
        for fname in candidates:
            fp = fdir / fname
            if fp.exists():
                try:
                    return ImageFont.truetype(str(fp), px)
                except Exception:
                    continue
    return ImageFont.load_default()


def _estimate_wrapped_lines(text: str, max_width_px: float, font: Any) -> int:
    if not text:
        return 1
    total = 0
    for explicit_line in text.split("\n"):
        if not explicit_line.strip():
            total += 1
            continue
        words = explicit_line.split(" ")
        cur = ""
        lines = 1
        for w in words:
            cand = f"{cur} {w}".strip() if cur else w
            try:
                w_px = font.getlength(cand)
            except Exception:
                w_px = len(cand) * 7.5
            if w_px <= max_width_px or not cur:
                cur = cand
            else:
                lines += 1
                cur = w
        total += lines
    return max(1, total)


def _estimate_textframe_height_cm(tf: Any, width_cm: float, default_font: str = "Nirmala UI", default_size_pt: float = 11.0) -> float:
    margin_l = (tf.margin_left / EMU_PER_CM) if tf.margin_left else 0.14
    margin_r = (tf.margin_right / EMU_PER_CM) if tf.margin_right else 0.14
    margin_t = (tf.margin_top / EMU_PER_CM) if tf.margin_top else 0.08
    margin_b = (tf.margin_bottom / EMU_PER_CM) if tf.margin_bottom else 0.08

    avail_w_cm = max(0.5, width_cm - margin_l - margin_r)
    # 96 DPI -> 37.795 px/cm
    avail_w_px = avail_w_cm * 37.795

    total_pt = 0.0
    for p in tf.paragraphs:
        txt = p.text or ""
        # Taille max des runs du paragraphe
        sz = default_size_pt
        fname = default_font
        bold = False
        if p.runs:
            sizes = [r.font.size.pt for r in p.runs if r.font and r.font.size]
            if sizes:
                sz = max(sizes)
            for r in p.runs:
                if r.font and r.font.name:
                    fname = r.font.name
                    break
            bold = any(bool(r.font.bold) for r in p.runs if r.font)
        elif p.font and p.font.size:
            sz = p.font.size.pt

        # Indentation gauche
        indent_cm = 0.0
        try:
            marL = p._p.pPr.get("marL") if p._p.pPr is not None else None
            if marL:
                indent_cm = int(marL) / EMU_PER_CM
        except Exception:
            pass
        eff_w_px = max(30.0, avail_w_px - indent_cm * 37.795)

        pil_font = _load_pil_font(fname, sz, bold)
        n_lines = _estimate_wrapped_lines(txt, eff_w_px, pil_font)
        line_mult = float(p.line_spacing) if (isinstance(p.line_spacing, (int, float)) and p.line_spacing < 4) else 1.18
        total_pt += n_lines * (sz * line_mult)
        if p.space_before:
            total_pt += p.space_before.pt
        if p.space_after:
            total_pt += p.space_after.pt

    return (total_pt / PT_PER_CM) + margin_t + margin_b


def validate_pptx(file_path: str | Path, safe_area_cm: dict[str, float] | None = None) -> dict[str, Any]:
    """Valide un fichier .pptx en < 0,5 s (zero PowerPoint COM, zero PNG) :
    - Integrite archive ZIP (zero doublon slideN.xml),
    - Debordements texte estimes via Pillow TrueType,
    - Sorties de zone utile (bandeau haut / pied de page vert).
    """
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Fichier introuvable : {path}")

    issues: list[dict[str, Any]] = []

    # 1. Integrite ZIP
    zip_ok = True
    with zipfile.ZipFile(path, "r") as z:
        names = z.namelist()
        seen: set[str] = set()
        dups: list[str] = []
        for n in names:
            if n in seen:
                dups.append(n)
            seen.add(n)
        if dups:
            zip_ok = False
            issues.append(
                {
                    "severity": "error",
                    "slide": 0,
                    "kind": "zip_duplicate",
                    "message": f"Parts dupliquees dans l'archive PPTX : {dups}",
                }
            )

    # 2. Analyse geometrique & typographique slide par slide
    prs = Presentation(str(path))
    w_cm = prs.slide_width / EMU_PER_CM
    h_cm = prs.slide_height / EMU_PER_CM
    sa = safe_area_cm or {"left": 0.4, "top": 2.4, "right": w_cm - 0.4, "bottom": h_cm - 1.5}

    for s_idx, slide in enumerate(prs.slides, start=1):
        is_cover_or_closing = (s_idx == 1) or (s_idx == len(prs.slides) and len(prs.slides) > 2)
        for sh in slide.shapes:
            if sh.is_placeholder:
                continue
            left_c = sh.left / EMU_PER_CM
            top_c = sh.top / EMU_PER_CM
            width_c = sh.width / EMU_PER_CM
            height_c = sh.height / EMU_PER_CM

            # Hors limites de la slide ou empietement pied de page sur slides de contenu
            if not is_cover_or_closing:
                if left_c + width_c > w_cm - 0.25:
                    issues.append(
                        {
                            "severity": "warning",
                            "slide": s_idx,
                            "kind": "out_of_bounds_right",
                            "shape": sh.name,
                            "message": f"Deborde a droite ({left_c + width_c:.2f} cm > {w_cm:.2f} cm)",
                        }
                    )
                if top_c + height_c > sa["bottom"] + 0.35:
                    issues.append(
                        {
                            "severity": "warning",
                            "slide": s_idx,
                            "kind": "footer_overlap",
                            "shape": sh.name,
                            "message": f"Empiete sur la zone pied de page ({top_c + height_c:.2f} cm > {sa['bottom']:.2f} cm)",
                        }
                    )

            # Estimation debordement texte
            if sh.has_text_frame and (sh.text_frame.text or "").strip() and not is_cover_or_closing:
                est_h = _estimate_textframe_height_cm(sh.text_frame, width_c)
                if est_h > height_c + 0.35:
                    preview = re.sub(r"\s+", " ", sh.text_frame.text.strip())[:60]
                    issues.append(
                        {
                            "severity": "warning",
                            "slide": s_idx,
                            "kind": "text_overflow",
                            "shape": sh.name,
                            "estimated_cm": round(est_h, 2),
                            "available_cm": round(height_c, 2),
                            "message": f"Risque de debordement texte ({est_h:.2f} cm estimes > {height_c:.2f} cm dispo) : '{preview}...'",
                        }
                    )

            # Estimation hauteur tableau
            if sh.has_table:
                tbl = sh.table
                min_tbl_h = 0.0
                for ri, row in enumerate(tbl.rows):
                    row_max = 0.45
                    for ci, cell in enumerate(row.cells):
                        cw_cm = tbl.columns[ci].width / EMU_PER_CM
                        ch = _estimate_textframe_height_cm(cell.text_frame, cw_cm, default_size_pt=10.0)
                        row_max = max(row_max, ch)
                    min_tbl_h += row_max
                if min_tbl_h > height_c + 0.5:
                    issues.append(
                        {
                            "severity": "warning",
                            "slide": s_idx,
                            "kind": "table_overflow",
                            "shape": sh.name,
                            "estimated_cm": round(min_tbl_h, 2),
                            "available_cm": round(height_c, 2),
                            "message": f"Tableau potentiellement trop haut ({min_tbl_h:.2f} cm estimes > {height_c:.2f} cm prevus)",
                        }
                    )

    errors = [i for i in issues if i["severity"] == "error"]
    warns = [i for i in issues if i["severity"] == "warning"]
    return {
        "file_path": str(path),
        "valid": zip_ok and len(errors) == 0,
        "zip_ok": zip_ok,
        "slide_count": len(prs.slides),
        "error_count": len(errors),
        "warning_count": len(warns),
        "issues": issues,
    }


# ---------------------------------------------------------------------------
# Point d'entree principal : build_pptx
# ---------------------------------------------------------------------------


def build_pptx(
    templates_dir: Path,
    outputs_dir: Path,
    template_name: str,
    slides: list[dict[str, Any]],
    output_filename: str | None = None,
    output_path: str | None = None,
) -> dict[str, Any]:
    """Genere une presentation .pptx propre a partir d'un modele maitre enregistre et la valide."""
    tmpl_path = _find_template_path(templates_dir, template_name)
    meta = _load_template_meta(tmpl_path)

    if output_path:
        out_path = Path(output_path).expanduser().resolve()
    else:
        outputs_dir.mkdir(parents=True, exist_ok=True)
        fname = (output_filename or f"{meta['name']}_presentation.pptx").strip()
        if not fname.lower().endswith(".pptx"):
            fname += ".pptx"
        out_path = (outputs_dir / fname).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    prs = Presentation(str(tmpl_path))
    cover_idx, closing_idx = _sanitize_template_slides(
        prs,
        meta.get("cover_slide_index"),
        meta.get("closing_slide_index"),
    )
    content_layout = _find_layout(prs, meta.get("content_layout_name"))

    has_closing_in_spec = False
    for spec in slides:
        stype = (spec.get("type") or "bullets").strip().lower()
        if stype == "cover":
            if cover_idx is not None:
                _render_cover(prs.slides[cover_idx], spec, meta)
            else:
                s = prs.slides.add_slide(prs.slide_layouts[0])
                _render_cover(s, spec, meta)
        elif stype == "closing":
            has_closing_in_spec = True
            if closing_idx is not None:
                if spec.get("notes"):
                    _set_notes(prs.slides[closing_idx], spec["notes"])
                if spec.get("text"):
                    for sh in prs.slides[closing_idx].shapes:
                        if not sh.is_placeholder and sh.has_text_frame and sh.text_frame.text.strip():
                            p = sh.text_frame.paragraphs[0]
                            if p.runs:
                                p.runs[0].text = str(spec["text"])
                            else:
                                p.text = str(spec["text"])
                            break
        else:
            s = prs.slides.add_slide(content_layout)
            _render_content_slide(s, spec, meta)

    # Placer la slide de cloture du modele tout a la fin (ou la retirer si explicitement omise? Par defaut on la conserve en fin)
    if closing_idx is not None:
        sldIdLst = prs.slides._sldIdLst
        el = sldIdLst[closing_idx]
        sldIdLst.remove(el)
        if has_closing_in_spec or True:
            sldIdLst.append(el)

    # Garantir que les metadonnees auteur du fichier genere appartiennent a l'utilisateur courant
    default_author = os.getenv("DEFAULT_AUTHOR", "").strip()
    try:
        prs.core_properties.author = default_author
        prs.core_properties.last_modified_by = default_author
    except Exception:
        pass

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        prs.save(str(out_path))

    dup_warnings = [str(w.message) for w in caught if "Duplicate" in str(w.message)]
    validation = validate_pptx(out_path, safe_area_cm=meta.get("safe_area_cm"))
    if dup_warnings:
        validation["valid"] = False
        validation["zip_ok"] = False
        validation["issues"].append(
            {"severity": "error", "slide": 0, "kind": "save_warning", "message": "; ".join(dup_warnings)}
        )

    return {
        "output_path": str(out_path),
        "template_used": meta["name"],
        "template_path": str(tmpl_path),
        "slide_count": len(prs.slides),
        "validation": validation,
    }
