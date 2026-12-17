"""End-to-end smoke test: create sample PPTX, DOCX, PDF, EML -> index -> hybrid search -> inspect -> MCP check."""

from __future__ import annotations

import inspect
import json
import tempfile
from email.message import EmailMessage
from pathlib import Path

import pymupdf
from docx import Document as DocxDocument
from pptx import Presentation
from pptx.util import Inches

from local_doc_rag.config import Settings
from local_doc_rag.mcp_server import mcp
from local_doc_rag.outlook_sync import _prune_deleted_for_mailbox
from local_doc_rag.parsers import inspect_source
from local_doc_rag.store import LocalDocStore


def _create_sample_corpus(root: Path) -> tuple[Path, Path]:
    docs_dir = root / "docs"
    mails_dir = root / "mails"
    docs_dir.mkdir(parents=True)
    mails_dir.mkdir(parents=True)

    # 1. Sample PPTX
    prs = Presentation()
    slide1 = prs.slides.add_slide(prs.slide_layouts[1])
    slide1.shapes.title.text = "Feuille de route Migration ERP 2026"
    slide1.placeholders[1].text = (
        "Phase 1 : Cadrage et reprise des donnees (Q1)\n"
        "Phase 2 : Pilote usine Lyon et formation equipes (Q2)\n"
        "Phase 3 : Deploiement national et hypercare (Q3)"
    )

    slide2 = prs.slides.add_slide(prs.slide_layouts[5])
    slide2.shapes.title.text = "Budget et Risques Projet Alpha"
    table_shape = slide2.shapes.add_table(3, 3, Inches(1), Inches(2), Inches(8), Inches(2))
    table = table_shape.table
    headers = ["Poste", "Budget kEUR", "Statut"]
    rows = [["Licences", "120", "Valide"], ["Integration", "85", "En cours"]]
    for c, h in enumerate(headers):
        table.cell(0, c).text = h
    for r_idx, row in enumerate(rows, start=1):
        for c, val in enumerate(row):
            table.cell(r_idx, c).text = val
    prs.save(str(docs_dir / "Comite_Pilotage_Alpha.pptx"))

    # 2. Sample DOCX
    doc = DocxDocument()
    doc.add_heading("1. Contexte et Objectifs", level=1)
    doc.add_paragraph(
        "Le present document definit l'architecture cible pour la modernisation du portail client "
        "et l'harmonisation des procedures de facturation."
    )
    doc.add_heading("2. Gouvernance et Jalons", level=1)
    doc.add_paragraph("Un comite de suivi hebdomadaire reunit le sponsor metier et l'equipe IT.")
    t = doc.add_table(rows=2, cols=2)
    t.cell(0, 0).text = "Jalon"
    t.cell(0, 1).text = "Echeance"
    t.cell(1, 0).text = "Validation architecture"
    t.cell(1, 1).text = "15 mars"
    doc.save(str(docs_dir / "Note_Cadrage_Portail.docx"))

    # 3. Sample PDF
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text(
        (72, 72),
        "Annexe Technique Securite\nLes donnees clients restent hebergees en Union Europeenne.",
    )
    pdf.save(str(docs_dir / "Annexe_Securite.pdf"))
    pdf.close()

    # 4. Sample EML
    msg = EmailMessage()
    msg["Subject"] = "Decision budget Alpha et decalage jalon Lyon"
    msg["From"] = "direction@entreprise.fr"
    msg["To"] = "projet@entreprise.fr"
    msg["Date"] = "Mon, 10 Nov 2026 09:30:00 +0100"
    msg.set_content(
        "Bonjour,\n\nNous validons l'enveloppe integration a 95 kEUR au lieu de 85 kEUR. "
        "Le pilote de Lyon est decale de deux semaines.\n\nCordialement."
    )
    (mails_dir / "decision_alpha.eml").write_bytes(msg.as_bytes())

    return docs_dir, mails_dir


def run_smoke_test() -> None:
    with tempfile.TemporaryDirectory(prefix="local_doc_rag_test_") as tmp:
        tmp_path = Path(tmp)
        docs_dir, mails_dir = _create_sample_corpus(tmp_path)
        settings = Settings(
            docs_dirs=[docs_dir],
            mails_dirs=[mails_dir],
            qdrant_path=tmp_path / "qdrant_db",
        )
        store = LocalDocStore(settings)

        # 1. Initial sync
        sync1 = store.sync(force=False)
        print("SYNC 1:", json.dumps(sync1, ensure_ascii=False))
        assert sync1["files_added"] == 4, sync1
        assert sync1["errors"] == [], sync1
        assert sync1["total_indexed_units"] >= 5, sync1

        # 2. Incremental sync (nothing changed)
        sync2 = store.sync(force=False)
        print("SYNC 2:", json.dumps(sync2, ensure_ascii=False))
        assert sync2["files_added"] == 0 and sync2["files_skipped"] == 4, sync2

        # 3. Hybrid search filtered to PPTX
        hits_pptx = store.search("budget risques licences integration", doc_types=["pptx"], top_k=3)
        print("PPTX HITS:", json.dumps(hits_pptx, ensure_ascii=False))
        assert hits_pptx and hits_pptx[0]["doc_type"] == "pptx"
        assert hits_pptx[0]["unit_index"] == 2

        # 4. Hybrid search filtered to Mail
        hits_mail = store.search("enveloppe 95 kEUR pilote Lyon", doc_types=["mail"], top_k=3)
        print("MAIL HITS:", json.dumps(hits_mail, ensure_ascii=False))
        assert hits_mail and hits_mail[0]["doc_type"] == "mail"

        # 5. Live inspect_source on matched PPTX slide & DOCX section
        slide_info = inspect_source(hits_pptx[0]["file_path"], unit_index=2)
        assert slide_info["doc_type"] == "pptx"
        assert len(slide_info["tables"]) == 1

        hits_docx = store.search("gouvernance jalons comite suivi", doc_types=["docx"], top_k=2)
        assert hits_docx and hits_docx[0]["doc_type"] == "docx"
        docx_info = inspect_source(hits_docx[0]["file_path"], unit_index=hits_docx[0]["unit_index"])
        assert docx_info["doc_type"] == "docx"
        assert len(docx_info["tables"]) == 1

        # 6. Verify deleted-mail pruning (including empty-scan safety guard)
        outlook_root = tmp_path / "outlook_prune_test"
        mb_inbox = outlook_root / "user_example.com" / "Boite_de_reception"
        mb_sub = outlook_root / "user_example.com" / "Dossier_vide"
        mb_inbox.mkdir(parents=True)
        mb_sub.mkdir(parents=True)
        kept_file = mb_inbox / "2026-12-01_aaa_keep.json"
        deleted_file = mb_sub / "2026-12-02_bbb_trashed.json"
        kept_file.write_text('{"subject":"keep"}', encoding="utf-8")
        deleted_file.write_text('{"subject":"trashed"}', encoding="utf-8")
        tracked = {
            "id_keep": str(kept_file.resolve()),
            "id_trashed": str(deleted_file.resolve()),
        }
        pruned = _prune_deleted_for_mailbox(
            base_out=outlook_root,
            mb_slug="user_example.com",
            exported_ids=tracked,
            seen_entry_ids={"id_keep"},
            remove_untracked_orphans=True,
        )
        assert pruned == 1, pruned
        assert kept_file.exists() and not deleted_file.exists()
        assert not mb_sub.exists()  # empty subfolder cleaned up
        assert list(tracked.keys()) == ["id_keep"]

        # 7. Verify MCP server registered tools
        tools_res = mcp.list_tools()
        if inspect.isawaitable(tools_res):
            import asyncio
            tools = asyncio.run(tools_res)
        else:
            tools = tools_res
        tool_names = sorted(t.name for t in tools)
        print("MCP TOOLS:", tool_names)
        assert tool_names == [
            "audit_corpus",
            "build_pptx",
            "extract_text_outline",
            "inspect_source",
            "list_corpus_stats",
            "list_templates",
            "search_corpus",
            "sync_index",
            "sync_outlook_mails",
            "validate_pptx",
        ], tool_names

        print("ALL SMOKE TESTS PASSED!")


if __name__ == "__main__":
    run_smoke_test()
