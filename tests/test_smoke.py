"""End-to-end smoke test covering RAG, parsers (Excel/CSV/OCR), Outlook pruning, Zotero, Memory, LightRAG Graph, Skills, Web APIs, and MCP."""

from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
import tempfile
from email.message import EmailMessage
from pathlib import Path

import openpyxl
import pymupdf
from docx import Document as DocxDocument
from pptx import Presentation
from pptx.util import Inches
from starlette.testclient import TestClient

from local_doc_rag.briefings import build_daily_briefing
from local_doc_rag.config import Settings
from local_doc_rag.docx_builder import build_docx
from local_doc_rag.intent_router import analyze_query_intent
from local_doc_rag.knowledge_graph import (
    build_outdated_versions_map,
    find_document_versions,
    get_graph_overview,
    get_graph_visual_data,
    query_knowledge_graph,
    rebuild_knowledge_graph,
)
from local_doc_rag.sync_engine import read_sync_status, run_sync_pipeline
from local_doc_rag.mcp_server import mcp
from local_doc_rag.memory import forget_memory, format_memory_context, recall_memories, remember_fact
from local_doc_rag.outlook_sync import _prune_deleted_for_mailbox
from local_doc_rag.parsers import inspect_source, parse_file
from local_doc_rag.skills_engine import list_all_skills, resolve_slash_command
from local_doc_rag.store import LocalDocStore
from local_doc_rag.zotero_connector import get_zotero_stats, search_zotero


def _create_sample_corpus(root: Path) -> tuple[Path, Path]:
    docs_dir = root / "docs"
    mails_dir = root / "mails"
    (docs_dir / "ProjetAlpha").mkdir(parents=True)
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
    prs.save(str(docs_dir / "ProjetAlpha" / "Comite_Pilotage_Alpha_v1.pptx"))
    prs.save(str(docs_dir / "ProjetAlpha" / "Comite_Pilotage_Alpha_v2.pptx"))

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
    doc.save(str(docs_dir / "ProjetAlpha" / "Note_Cadrage_Portail.docx"))

    # 3. Sample PDF
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text(
        (72, 72),
        "Annexe Technique Securite\nLes donnees clients restent hebergees en Union Europeenne.",
    )
    pdf.save(str(docs_dir / "ProjetAlpha" / "Annexe_Securite.pdf"))
    pdf.close()

    # 4. Sample XLSX with a Chartsheet (regression test for AttributeError) & CSV with lone CR
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Mesures"
    ws.append(["Echantillon", "pH", "Densite"])
    ws.append(["Lot_A", 3.45, 1052])
    wb.create_chartsheet(title="Graphique")
    wb.save(str(docs_dir / "ProjetAlpha" / "Mesures_Labo.xlsx"))
    wb.close()

    (docs_dir / "ProjetAlpha" / "Instrument_CR.csv").write_bytes(
        b"Echantillon;AT;pH\rLot_1;4.2;3.41\rLot_2;4.5;3.38\r"
    )

    # 5. Sample EML + Outlook-style JSON mail with action signal
    msg = EmailMessage()
    msg["Subject"] = "Decision budget Alpha et decalage jalon Lyon"
    msg["From"] = "Alice Martin <alice.martin@entreprise.fr>"
    msg["To"] = "projet@entreprise.fr"
    msg["Date"] = "Mon, 10 Nov 2026 09:30:00 +0100"
    msg.set_content(
        "Bonjour,\n\nNous validons l'enveloppe integration a 95 kEUR au lieu de 85 kEUR. "
        "Le pilote de Lyon est decale de deux semaines.\n\nCordialement."
    )
    (mails_dir / "decision_alpha.eml").write_bytes(msg.as_bytes())

    from datetime import datetime

    today = datetime.now().strftime("%Y-%m-%d")
    outlook_inbox = mails_dir / "outlook" / "user_example.fr" / "Boite_de_reception"
    outlook_inbox.mkdir(parents=True)
    (outlook_inbox / f"{today}_abc123_Relance_devis.json").write_text(
        json.dumps(
            {
                "entry_id": "test_entry_1",
                "mailbox": "user@example.fr",
                "folder": "Boite de reception",
                "subject": "Relance devis instrumentation",
                "from": "Paul Fournisseur <paul@labo-fournisseur.fr>",
                "to": "user@example.fr",
                "cc": "",
                "receivedDateTime": f"{today} 08:15:00",
                "attachments": ["Devis_2026.pdf"],
                "body": "Bonjour, merci de valider le devis avant le 20/12.",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    return docs_dir, mails_dir


def _create_mock_zotero_db(root: Path) -> Path:
    zdir = root / "zotero_mock"
    zdir.mkdir(parents=True)
    db = zdir / "zotero.sqlite"
    con = sqlite3.connect(str(db))
    con.executescript(
        """
        CREATE TABLE itemTypes (itemTypeID INT PRIMARY KEY, typeName TEXT);
        CREATE TABLE items (itemID INT PRIMARY KEY, itemTypeID INT, key TEXT, dateModified TEXT);
        CREATE TABLE deletedItems (itemID INT PRIMARY KEY);
        CREATE TABLE fields (fieldID INT PRIMARY KEY, fieldName TEXT);
        CREATE TABLE itemDataValues (valueID INT PRIMARY KEY, value TEXT);
        CREATE TABLE itemData (itemID INT, fieldID INT, valueID INT);
        CREATE TABLE creators (creatorID INT PRIMARY KEY, lastName TEXT, firstName TEXT);
        CREATE TABLE itemCreators (itemID INT, creatorID INT, orderIndex INT);
        CREATE TABLE tags (tagID INT PRIMARY KEY, name TEXT);
        CREATE TABLE itemTags (itemID INT, tagID INT);
        CREATE TABLE collections (collectionID INT PRIMARY KEY, collectionName TEXT);
        CREATE TABLE collectionItems (collectionID INT, itemID INT);
        CREATE TABLE itemAttachments (itemID INT, parentItemID INT, contentType TEXT, path TEXT);

        INSERT INTO itemTypes VALUES (1, 'journalArticle'), (2, 'attachment');
        INSERT INTO items VALUES (10, 1, 'ABCD1234', '2026-10-01 10:00:00');
        INSERT INTO fields VALUES (1, 'title'), (2, 'date'), (3, 'DOI'), (4, 'abstractNote'), (5, 'publicationTitle');
        INSERT INTO itemDataValues VALUES
            (1, 'Hanseniaspora uvarum fermentation kinetics in apple cider'),
            (2, '2025'),
            (3, '10.1000/cider.2025'),
            (4, 'Study of non-Saccharomyces yeast aromas in cider.'),
            (5, 'Food Microbiology');
        INSERT INTO itemData VALUES (10,1,1),(10,2,2),(10,3,3),(10,4,4),(10,5,5);
        INSERT INTO creators VALUES (1, 'Dupont', 'Marie');
        INSERT INTO itemCreators VALUES (10, 1, 0);
        INSERT INTO tags VALUES (1, 'cider');
        INSERT INTO itemTags VALUES (10, 1);
        INSERT INTO collections VALUES (1, 'Fermentation');
        INSERT INTO collectionItems VALUES (1, 10);
        """
    )
    con.commit()
    con.close()
    return zdir


def run_smoke_test() -> None:
    with tempfile.TemporaryDirectory(prefix="local_doc_rag_test_") as tmp:
        tmp_path = Path(tmp)
        docs_dir, mails_dir = _create_sample_corpus(tmp_path)
        zdir = _create_mock_zotero_db(tmp_path)

        settings = Settings(
            docs_dirs=[docs_dir],
            mails_dirs=[mails_dir],
            qdrant_path=tmp_path / "data" / "qdrant_db",
            zotero_dir=zdir,
        )
        store = LocalDocStore(settings)

        # 1. Initial sync (includes Chartsheet XLSX & lone-CR CSV regression tests)
        sync1 = store.sync(force=False)
        print("SYNC 1:", json.dumps(sync1, ensure_ascii=False))
        assert sync1["files_added"] == 8, sync1
        assert sync1["errors"] == [], sync1
        assert sync1["total_indexed_units"] >= 10, sync1

        # 2. Incremental sync (nothing changed)
        sync2 = store.sync(force=False)
        assert sync2["files_added"] == 0 and sync2["files_skipped"] == 8, sync2

        # 3. Hybrid search filtered to PPTX & Mail
        hits_pptx = store.search("budget risques licences integration", doc_types=["pptx"], top_k=3)
        assert hits_pptx and hits_pptx[0]["doc_type"] == "pptx"
        assert hits_pptx[0]["unit_index"] == 2

        hits_mail = store.search("enveloppe 95 kEUR pilote Lyon", doc_types=["mail"], top_k=3)
        assert hits_mail and hits_mail[0]["doc_type"] == "mail"

        # 4. Live inspect_source
        slide_info = inspect_source(hits_pptx[0]["file_path"], unit_index=2)
        assert slide_info["doc_type"] == "pptx" and len(slide_info["tables"]) == 1

        # 5. Outlook deleted-mail pruning
        outlook_root = tmp_path / "outlook_prune_test"
        mb_inbox = outlook_root / "user_example.com" / "Boite_de_reception"
        mb_sub = outlook_root / "user_example.com" / "Dossier_vide"
        mb_inbox.mkdir(parents=True)
        mb_sub.mkdir(parents=True)
        kept_file = mb_inbox / "2026-12-01_aaa_keep.json"
        deleted_file = mb_sub / "2026-12-02_bbb_trashed.json"
        kept_file.write_text('{"subject":"keep"}', encoding="utf-8")
        deleted_file.write_text('{"subject":"trashed"}', encoding="utf-8")
        tracked = {"id_keep": str(kept_file.resolve()), "id_trashed": str(deleted_file.resolve())}
        pruned = _prune_deleted_for_mailbox(
            base_out=outlook_root,
            mb_slug="user_example.com",
            exported_ids=tracked,
            seen_entry_ids={"id_keep"},
            remove_untracked_orphans=True,
        )
        assert pruned == 1 and kept_file.exists() and not deleted_file.exists() and not mb_sub.exists()

        # 6. Zotero read-only connector
        z_stats = get_zotero_stats(settings=settings)
        assert z_stats["available"] is True and z_stats["total_references"] == 1, z_stats
        z_hits = search_zotero("Hanseniaspora cider", settings=settings, limit=5)
        assert z_hits["count"] == 1 and "Hanseniaspora" in z_hits["results"][0]["title"], z_hits

        # 7. Persistent Agent Memory
        mem_add = remember_fact(
            settings,
            "Toujours privilégier la version 2026 des protocoles.",
            category="preference",
            project="ProjetAlpha",
        )
        mem_id = mem_add["memory"]["id"]
        recalled = recall_memories(settings, query="protocoles", project="ProjetAlpha")
        assert any(m["id"] == mem_id for m in recalled), recalled
        assert "MÉMOIRE PERSISTANTE" in format_memory_context(settings, "protocoles", project="ProjetAlpha")
        forget_memory(settings, mem_id)

        # 8. LightRAG SQLite Knowledge Graph & Document Versions
        g_build = rebuild_knowledge_graph(settings)
        assert g_build["total_nodes"] > 0 and g_build["total_edges"] > 0, g_build
        g_ov = get_graph_overview(settings)
        assert g_ov["total_nodes"] == g_build["total_nodes"]
        g_q = query_knowledge_graph(settings, "ProjetAlpha")
        assert g_q["matches"] and g_q["neighbors"], g_q
        ver = find_document_versions(settings, project="ProjetAlpha")
        assert ver["groups_found"] >= 1, ver
        vmap = build_outdated_versions_map(settings)
        assert len(vmap) >= 1, vmap
        g_vis = get_graph_visual_data(settings, entity="ProjetAlpha")
        assert g_vis["nodes"] and g_vis["edges"], g_vis

        # 8b. Silent Python Sync Engine (quick mode)
        sync_res = run_sync_pipeline(settings=settings, mode="quick", store=store)
        assert sync_res["status"] == "ok" and sync_res["index_sync"] is not None, sync_res
        st_json = read_sync_status(settings)
        assert st_json["running"] is False and st_json["last_success"] is not None, st_json

        # 9. Proactive Briefing & Slash Skills Engine (including /visuel & /slides)
        brief = build_daily_briefing(settings, days_back=2, days_ahead=7, save=True)
        assert brief["action_mails_count"] >= 1 and "Relance devis" in brief["markdown"], brief
        skills = list_all_skills(settings)
        assert any(s["command"] == "/brief" for s in skills)
        assert any(s["command"] == "/visuel" for s in skills)
        assert any(s["command"] == "/slides" for s in skills)
        sl_ver = resolve_slash_command(settings, "/versions", project="ProjetAlpha")
        assert sl_ver is not None and "Versions multiples" in (sl_ver.get("direct_markdown") or "")
        sl_vis = resolve_slash_command(settings, "/visuel pH lots", project="ProjetAlpha")
        assert sl_vis is not None and (sl_vis.get("meta") or {}).get("force_visual") is True
        sl_sld = resolve_slash_command(settings, "/slides point Alpha", project="ProjetAlpha")
        assert sl_sld is not None and sl_sld.get("enable_slides_action") is True
        sl_doc = resolve_slash_command(settings, "/docx compte-rendu Alpha", project="ProjetAlpha")
        assert sl_doc is not None and sl_doc.get("enable_docx_action") is True

        # 9b. Charte-faithful Word .docx generator
        docx_res = build_docx(
            tmp_path / "outputs",
            title="Compte-rendu Projet Alpha",
            subtitle="COPIL Q1 2026",
            project="ProjetAlpha",
            summary="Validation du budget 95 kEUR et decalage pilote Lyon.",
            sections=[
                {"type": "heading", "level": 1, "text": "1. Indicateurs clés"},
                {"type": "kpis", "items": [{"label": "Budget", "value": "95 k€", "detail": "Validé"}]},
                {"type": "paragraph", "text": "Le pilote **Lyon** démarre en Q2."},
                {"type": "bullets", "items": ["**Action 1** : valider le planning", "Action 2 : former l'équipe"]},
                {"type": "table", "headers": ["Poste", "Statut"], "rows": [["Intégration", "En cours"]]},
                {"type": "callout", "title": "Vigilance", "text": "Suivre le délai fournisseur.", "tone": "accent"},
            ],
            output_filename="CR_Alpha.docx",
        )
        assert docx_res["valid"] is True and Path(docx_res["output_path"]).exists(), docx_res

        # 9c. Natural-language Intent Router (zero button clicks required)
        it_pptx = analyze_query_intent(
            "Fais-moi un PowerPoint sur mes derniers mails MAICAL",
            known_projects=["MAICAL", "JUBILO", "ProjetAlpha"],
        )
        assert it_pptx.use_rag and it_pptx.rag_mode == "forced" and it_pptx.detected_project == "MAICAL" and it_pptx.want_pptx, it_pptx

        it_docx = analyze_query_intent("Rédige un compte-rendu Word sur nos documents de protocole")
        assert it_docx.use_rag and it_docx.rag_mode == "forced" and it_docx.want_docx, it_docx

        it_chart = analyze_query_intent("Fais un graphique des mesures Excel")
        assert it_chart.use_rag and it_chart.doc_types == ["excel"] and it_chart.want_visual, it_chart

        it_mail = analyze_query_intent("Résume mes derniers mails reçus cette semaine")
        assert it_mail.use_rag and it_mail.doc_types == ["mail"], it_mail

        it_draft = analyze_query_intent("Rédige un mail de relance pour le devis LABEO")
        assert it_draft.use_rag and it_draft.want_draft, it_draft

        it_cal = analyze_query_intent("Quelles sont mes réunions cette semaine ?")
        assert it_cal.use_rag and it_cal.want_calendar, it_cal

        it_zot = analyze_query_intent("Que dit la littérature scientifique Zotero sur Hanseniaspora ?")
        assert it_zot.want_zotero, it_zot

        it_gen = analyze_query_intent("Explique-moi le principe de la photosynthèse avec un schéma")
        assert it_gen.rag_mode == "skip" and it_gen.want_visual, it_gen

        # 10. Verify all 21 MCP server tools
        tools_res = mcp.list_tools()
        tools = asyncio.run(tools_res) if inspect.isawaitable(tools_res) else tools_res
        tool_names = sorted(t.name for t in tools)
        print("MCP TOOLS:", tool_names)
        assert tool_names == [
            "audit_corpus",
            "build_docx",
            "build_pptx",
            "create_outlook_draft",
            "extract_text_outline",
            "find_document_versions",
            "forget_memory",
            "get_daily_briefing",
            "get_zotero_stats",
            "inspect_source",
            "list_corpus_stats",
            "list_outlook_meetings",
            "list_templates",
            "query_knowledge_graph",
            "recall_memory",
            "remember_fact",
            "search_corpus",
            "search_zotero",
            "sync_index",
            "sync_outlook_mails",
            "validate_pptx",
        ], tool_names

        # 11. Verify Web App HTTP endpoints (OpenAI-compatible /v1/models, /api/skills, /api/automation)
        from local_doc_rag import web_app

        with TestClient(web_app.app) as client:
            r_models = client.get("/v1/models")
            assert r_models.status_code == 200 and any(m["id"] == "personal-rag" for m in r_models.json()["data"])
            r_skills = client.get("/api/skills")
            assert r_skills.status_code == 200 and len(r_skills.json()["skills"]) >= 10
            r_auto = client.get("/api/automation")
            assert r_auto.status_code == 200 and "watcher_enabled" in r_auto.json()
            r_manifest = client.get("/manifest.json")
            assert r_manifest.status_code == 200 and r_manifest.json()["short_name"] == "Personal-RAG"
            r_prov = client.get("/api/providers")
            assert r_prov.status_code == 200 and any(p["id"] == "gemini_api" for p in r_prov.json()["providers"])
            r_sync_st = client.get("/api/sync/status")
            assert r_sync_st.status_code == 200 and "running" in r_sync_st.json()
            r_gvis = client.get("/api/graph/visual")
            assert r_gvis.status_code == 200 and "nodes" in r_gvis.json()
            r_att = client.post(
                "/api/chat/attach",
                files={"files": ("note_test.txt", b"Resultats fermentation pH 3.45", "text/plain")},
            )
            assert r_att.status_code == 200 and r_att.json()["attachments"][0]["kind"] == "document"

        print("ALL SMOKE TESTS PASSED!")


if __name__ == "__main__":
    run_smoke_test()
