# Personal-RAG

**Hub RAG & IA Agentique 100 % local sur CPU (0 €/mois, sans Docker)** basé sur **Qdrant** (serveur natif Rust ou mode embarqué) et **FastEmbed (ONNX)**.

Utilisable à la fois via son **interface web locale multi-fournisseurs** (`http://127.0.0.1:8765`) et comme **backend connecté** depuis n'importe quel client agentique externe (**Antigravity, Open WebUI, Cherry Studio, Claude Desktop, Cursor, n8n, Power Automate**) grâce à son **serveur MCP (`stdio` + Streamable HTTP `/mcp`)**, son **API compatible OpenAI (`/v1`)** et son **webhook local**.

---

## Fonctionnalités principales

### 1. Moteur RAG hybride 100 % local & Multimodal CPU
- **Recherche hybride sur CPU** : embeddings multilingues FR/EN (`paraphrase-multilingual-MiniLM-L12-v2` ONNX) + BM25 sparse + fusion **RRF** + reranking léger (`lexical` ou `cross_encoder`) + filtres natifs Qdrant (`doc_type`, `project`, plage de dates `YYYYMMDD`, direction de mail, pièces jointes).
- **Parsing orienté structure** : `.pptx` (par slide/layout/tableaux/notes), `.docx` (par section/styles Word), `.pdf` (par page), `.xlsx`/`.xls`/`.csv` (y compris classeurs avec `Chartsheet` et CSV instrumentaux), et mails (`.json`, `.eml`, `.msg`, `.txt`, `.md`).
- **OCR local CPU ONNX (`RapidOCR`)** : indexe automatiquement les pages PDF scannées sans texte natif (100 % hors-ligne, configurable via `ENABLE_PDF_OCR` et `PDF_OCR_MAX_PAGES`).

### 2. Connecteurs bidirectionnels (Lecture + Actions *Human-in-the-Loop*)
- **Outlook Classique (Windows COM/MAPI)** :
  - Export lecture seule multi-boîtes hors corbeille/spam/dossiers techniques vers `Mails/outlook/`.
  - **Extraction automatique du texte des pièces jointes** (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.csv`, `.txt`, `.md`) directement dans l'index RAG.
  - **Purge automatique des mails supprimés** : tout mail envoyé à la corbeille/spam, supprimé ou déplacé est automatiquement retiré de `Mails/outlook/` et désindexé de Qdrant (avec garde-fou anti-fausse purge).
  - **Calendrier Outlook (lecture seule)** : consultation des réunions à venir pour préparer automatiquement les COPIL/points projets.
  - **Brouillons Outlook (*Human-in-the-Loop*)** : crée un brouillon (nouveau ou réponse) dans Outlook Classique — **jamais d'envoi automatique**, uniquement `.Save()`.
- **Connecteur Zotero local (lecture seule, zéro verrou)** : interroge directement `zotero.sqlite` (titres, auteurs, années, revues, DOI, résumés, collections, tags et ouverture des PDF locaux).
- **Miroir sens unique SharePoint / OneDrive (`sync_rag.ps1`)** : synchronise `Sources.txt` vers `Bibliotheque/` sans photos/vidéos, avec exclusions `sauf "..."`.
- **Ouverture externe universelle** :
  - **MCP Streamable HTTP** : `http://127.0.0.1:8765/mcp` (ou standalone `local-doc-rag-mcp --transport streamable-http`)
  - **MCP `stdio`** : `python -m local_doc_rag.mcp_server`
  - **API OpenAI-compatible** : `http://127.0.0.1:8765/v1` (modèles `personal-rag` et `personal-rag-search`, streaming SSE inclus)
  - **Webhook local** : `POST http://127.0.0.1:8765/api/webhook/trigger` (actions `sync`, `outlook_sync`, `briefing`, `search`, `graph_rebuild`, protégeable par `WEBHOOK_SECRET`).

### 3. Proactivité, Automations Silencieuses & Skills (`/commands`)
- **Moteur de synchro 100 % Python silencieux (`sync_engine.py`, 0 popup CMD/PowerShell)** : remplace l'exécution PowerShell pour le miroir SharePoint (`robocopy` masqué), l'export Outlook, l'indexation Qdrant et la reconstruction du graphe (`pythonw.exe -m local_doc_rag.sync_engine --mode full`). Migration 1-clic de la tâche planifiée Windows depuis *Paramètres → Automations*.
- **Veille temps réel (`watchdog`) & synchro périodique en arrière-plan** : pilule d'avancement discrète dans la barre latérale sans jamais bloquer le chat.
- **Briefings quotidiens proactifs** : agrège mails reçus, détection heuristique d'actions/échéances, réunions Outlook à venir et actions en mémoire (`data/briefings/YYYY-MM-DD.json`).
- **Skills / Slash Workflows avec auto-complétion (`/`)** : `/brief`, `/prep`, `/brouillon` (bouton 1-clic Outlook), `/zotero`, `/graphe`, `/versions`, `/memoire`, `/visuel` (graphiques & schémas), `/slides` (génération `.pptx` 1-clic).

### 4. Expérience Produit Fini : Sélecteur Gemini 1-clic, Sorties Graphiques & Canvas
- **Sélecteur de modèles Gemini / IA en 1 clic dans le chat** : basculez instantanément entre **Antigravity CLI** (Gemini 4 Carbon / Neon / Neon High), **Google Gemini API directe** (streaming natif + Thinking + Vision), **Gemini CLI**, **Claude CLI / API**, **OpenAI / Mistral / OpenRouter** et **Ollama local**.
- **Sorties graphiques 100 % hors-ligne façon Gemini** (`static/vendor/`) :
  - **Graphiques interactifs Chart.js** (` ```chart `) avec export PNG et copie CSV/Excel.
  - **Diagrammes vectoriels Mermaid** (` ```mermaid ` : flowcharts, Gantt, frises, mindmaps) avec export SVG.
  - **Formules mathématiques KaTeX** (`$...$` / `$$...$$`).
  - **Canvas latéral split-screen** pour agrandir graphiques, schémas et Artifacts HTML/SVG sandboxés.
- **Graphe de connaissances interactif (LightRAG SQLite)** : visualisation force-directed cliquable des Projets ↔ Personnes ↔ Organisations ↔ Documents + alertes automatiques lorsqu'une version plus récente d'une source existe.
- **Mode Fenêtre Desktop native** : `Lancer_RAG_Local.vbs` lance l'app en fenêtre autonome (`Edge/Chrome --app`) + icône System Tray Windows optionnelle (`pystray`).

---

## Structure du projet

```text
Personal-RAG/
├── src/local_doc_rag/
│   ├── config.py              # Configuration .env, Qdrant, OCR, Zotero, Automations
│   ├── store.py               # Moteur Qdrant hybride (dense + BM25 + RRF + filtres)
│   ├── parsers.py             # Extraction PPTX, DOCX, PDF (+ RapidOCR), Excel/CSV, Mails
│   ├── outlook_sync.py        # Synchro Outlook + extraction PJ + purge mails supprimés
│   ├── outlook_connectors.py  # Calendrier Outlook (RO) & Brouillons Outlook (HITL)
│   ├── zotero_connector.py    # Connecteur Zotero SQLite lecture seule (zéro verrou)
│   ├── briefings.py           # Générateur de briefings quotidiens proactifs
│   ├── automation.py          # File watcher watchdog + polling Outlook en arrière-plan
│   ├── skills_engine.py       # Moteur de slash workflows (/brief, /prep, /zotero…)
│   ├── memory.py              # Mémoire agentique persistante
│   ├── knowledge_graph.py     # Graphe LightRAG SQLite & détecteur de versions
│   ├── pptx_builder.py        # Génération .pptx sur modèles maîtres + validation Python
│   ├── providers.py           # Connecteurs LLM multi-fournisseurs (API & CLIs locaux)
│   ├── mcp_server.py          # Serveur MCP (20 outils, stdio & Streamable HTTP)
│   ├── web_app.py             # App web Starlette + Hub Connecté + /v1 + /mcp + Webhook
│   └── static/                # Interface Tailwind CSS + app.js + hub.js
├── tests/test_smoke.py        # Tests de bout en bout (RAG, OCR/Excel/CSV, Zotero, Graphe, MCP, API)
├── .agents/skills/            # Skill agent MCP
├── templates/README.md        # Guide pour enregistrer vos modèles .pptx maîtres
├── sync_rag.ps1               # Miroir SharePoint/OneDrive + Outlook + Qdrant
├── Lancer_RAG_Local.vbs       # Lanceur silencieux de l'app web
├── .env.example / Sources.example.txt / mcp_config.snippet.json
└── pyproject.toml
```

---

## Démarrage rapide (Windows / PowerShell)

```powershell
git clone https://github.com/Lucas-semaan/Personal-RAG.git
cd Personal-RAG
uv sync
Copy-Item .env.example .env
Copy-Item Sources.example.txt Sources.txt
```

### Lancer la synchronisation & l'interface web
```powershell
# Miroir SharePoint + Outlook (PJ + purge corbeille) + Qdrant
.\sync_rag.ps1

# Lancer l'interface web + Hub Connecté + API /v1 + MCP /mcp sur http://127.0.0.1:8765
.\.venv\Scripts\python.exe -m local_doc_rag.web_app --open

# Ou lancer le serveur MCP standalone en Streamable HTTP sur le port 8766
.\.venv\Scripts\python.exe -m local_doc_rag.mcp_server --transport streamable-http --port 8766
```

---

## Outils MCP disponibles (20 outils)

| Catégorie | Outils |
| :--- | :--- |
| **RAG & Documents** | `search_corpus`, `extract_text_outline`, `inspect_source`, `list_corpus_stats`, `audit_corpus`, `sync_index` |
| **Outlook** | `sync_outlook_mails`, `list_outlook_meetings`, `create_outlook_draft` *(HITL, jamais d'envoi auto)* |
| **Zotero** | `search_zotero`, `get_zotero_stats` |
| **Proactivité** | `get_daily_briefing` |
| **Mémoire & Graphe** | `remember_fact`, `recall_memory`, `forget_memory`, `query_knowledge_graph`, `find_document_versions` |
| **Génération PPTX** | `list_templates`, `build_pptx`, `validate_pptx` |

---

## Tests & Confidentialité

```powershell
.\.venv\Scripts\python.exe tests\test_smoke.py
```

- **Aucune donnée personnelle n'est versionnée** : `.gitignore` exclut `Bibliotheque/`, `Mails/`, `Imports_Manuels/`, `data/` (index Qdrant, mémoire, graphe, briefings, clés API), `outputs/`, `.env`, `Sources.txt`, `Charte.txt`, les logs et les modèles Office internes (`templates/*.pptx`).
- Les connecteurs Outlook, Zotero et SharePoint opèrent en **lecture seule** ; la création de brouillons appelle uniquement `.Save()` (jamais `.Send()`).
