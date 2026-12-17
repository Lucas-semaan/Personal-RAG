# Personal-RAG

**RAG documentaire & emails 100 % local sur CPU (0 €/mois, sans Docker)** basé sur **Qdrant** (serveur natif Rust ou mode embarqué) et **FastEmbed (ONNX)**, utilisable à la fois via une **interface web locale multi-fournisseurs** et via un **serveur MCP `stdio`** pour assistants IA.

Conçu pour indexer localement vos documents professionnels (`.pptx`, `.docx`, `.pdf`, `.xlsx`, `.xls`, `.csv`) et vos mails **Outlook Classique**, effectuer des recherches hybrides précises en français/anglais, et générer des présentations `.pptx` propres à partir de modèles maîtres.

---

## Fonctionnalités principales

- **Recherche hybride 100 % locale sur CPU**
  - Vecteurs denses multilingues FR/EN (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` via FastEmbed ONNX).
  - Vecteurs sparse mots-clés & acronymes (`Qdrant/bm25`).
  - Fusion **RRF** (*Reciprocal Rank Fusion*), reranking léger CPU (`lexical` ou `cross_encoder`) et filtres natifs Qdrant (`doc_type`, `project`, plage de dates `YYYYMMDD`, direction de mail, pièces jointes).
- **Parsing orienté structure & mise en page**
  - **`.pptx`** : 1 unité = 1 slide (layout, zones de texte, tableaux, notes présentateur).
  - **`.docx`** : 1 unité = 1 section (styles Word, paragraphes et tableaux dans l'ordre).
  - **`.pdf`** : 1 unité = 1 page (avec détection des PDF scannés sans texte).
  - **`.xlsx` / `.xls` / `.csv`** : extraction structurée par feuille.
  - **Mails** (`.json`, `.eml`, `.msg`, `.txt`, `.md`) : métadonnées complètes, détection direction (`received` / `sent` / `draft`) et liste des pièces jointes.
- **Synchronisation Outlook Classique (Windows, lecture seule)**
  - Exporte toutes les boîtes configurées dans Outlook (hors corbeille, spam et dossiers techniques) vers `Mails/outlook/`.
  - **Purge automatique des mails supprimés** : tout mail déplacé vers la corbeille/spam, supprimé ou déplacé vers un autre dossier est automatiquement retiré de l'export local (`Mails/outlook/`) et désindexé de Qdrant au `sync_index` suivant, avec garde-fou en cas de dossier illisible ou de profil hors-ligne.
- **Miroir sens unique SharePoint / OneDrive (`sync_rag.ps1`)**
  - Alimente `Bibliotheque/` en lecture seule depuis les chemins listés dans `Sources.txt` (supporte les exclusions `sauf "sous-dossier"`), sans copier les photos/vidéos et sans jamais modifier les sources.
- **Interface web locale multi-fournisseurs (`http://127.0.0.1:8765`)**
  - Chat RAG avec sources cliquables, recherche directe, historique local des conversations, gestion des dossiers sources et dépôts manuels (`Imports_Manuels/`), suivi d'indexation temps réel (SSE).
  - Compatible avec **Ollama** (100 % local), **OpenAI / Mistral / OpenRouter / LM Studio**, **Anthropic (Claude)** et les CLIs locaux.
- **Serveur MCP `stdio` + Générateur `.pptx` sur modèles maîtres**
  - 10 outils MCP exposés pour la recherche, l'extraction texte structurée, la synchro Outlook/Qdrant et la génération `.pptx` avec validation géométrique/OpenXML 100 % Python (`Pillow` TrueType, sans PowerPoint COM ni export PNG).

---

## Architecture du dépôt

Tout vit dans un seul dossier projet. Les données personnelles, corpus, mails, index Qdrant et configurations locales sont **strictement exclus de Git** via `.gitignore`.

```text
Personal-RAG/
├── src/local_doc_rag/
│   ├── config.py             # Chargement .env & paramètres Qdrant / modèles
│   ├── store.py              # Moteur Qdrant hybride (dense + BM25 + RRF + filtres)
│   ├── parsers.py            # Extraction structurée PPTX, DOCX, PDF, Excel, Mails
│   ├── indexer.py            # CLI d'indexation incrémentale & recherche rapide
│   ├── outlook_sync.py       # Synchro Outlook COM/MAPI + purge des mails supprimés
│   ├── pptx_builder.py       # Génération .pptx sur modèles maîtres + validation Python
│   ├── sources_manager.py    # Gestion Sources.txt, DOCS_DIRS & Imports_Manuels
│   ├── temporal.py           # Détection de requêtes temporelles & filtrage chronologique
│   ├── providers.py          # Connecteurs LLM multi-fournisseurs (API & CLI locaux)
│   ├── mcp_server.py         # Serveur MCP stdio (10 outils)
│   ├── web_app.py            # Application web locale (Starlette + SSE)
│   └── static/               # Interface Tailwind CSS / JS
├── tests/
│   └── test_smoke.py         # Tests de bout en bout (indexation, recherche, purge, MCP)
├── .agents/skills/           # Skill agent pour l'usage du serveur MCP
├── templates/README.md       # Documentation pour enregistrer vos modèles .pptx
├── sync_rag.ps1              # Miroir SharePoint/OneDrive + Outlook + Qdrant
├── Synchroniser_RAG.bat      # Lanceur rapide de synchronisation
├── Lancer_RAG_Local.vbs      # Lanceur silencieux de l'interface web (sans console)
├── Lancer_RAG_Local.bat      # Lanceur console de l'interface web
├── .env.example              # Modèle de configuration locale
├── Sources.example.txt       # Exemple de liste de sources pour sync_rag.ps1
├── mcp_config.snippet.json   # Extrait de configuration MCP
└── pyproject.toml            # Dépendances Python (uv)
```

Dossiers locaux créés à l'usage et **ignorés par Git** : `Bibliotheque/`, `Mails/`, `Imports_Manuels/`, `data/`, `bin/`, `outputs/`, `.venv/`, `node_modules/`, `.env`, `Sources.txt`, `templates/*.pptx`.

---

## Prérequis

- **Python 3.11 – 3.13** et **[uv](https://docs.astral.sh/uv/)**
- **Windows** requis uniquement pour la synchronisation **Outlook Classique** (`pywin32`) et les scripts `.ps1`/`.vbs`/`.bat` (le reste du moteur RAG, l'interface web et le serveur MCP fonctionnent sur tout OS).
- *(Optionnel)* Binaire natif **Qdrant** dans `bin/qdrant/qdrant.exe` + `bin/qdrant/config.yaml` pour le mode serveur local sans verrou (`QDRANT_URL=http://127.0.0.1:6333`). Sinon, Qdrant fonctionne automatiquement en mode embarqué sur disque (`data/qdrant_db`).

---

## Démarrage rapide (Windows / PowerShell)

### 1. Cloner le dépôt et installer l'environnement
```powershell
git clone https://github.com/Lucas-semaan/Personal-RAG.git
cd Personal-RAG
uv sync
```

### 2. Configurer vos dossiers locaux
Copiez les fichiers d'exemple puis renseignez vos chemins locaux :
```powershell
Copy-Item .env.example .env
Copy-Item Sources.example.txt Sources.txt
```

Exemple de `.env` minimal :
```env
DOCS_DIRS=./Bibliotheque
MAILS_DIRS=./Mails
QDRANT_PATH=./data/qdrant_db
RERANK_MODE=lexical
DENSE_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
SPARSE_MODEL=Qdrant/bm25
```

### 3. Synchroniser et indexer
```powershell
# Pipeline complète : miroir Sources.txt -> Bibliotheque/ + Outlook + index Qdrant
.\sync_rag.ps1

# Ou uniquement l'indexation incrémentale Qdrant
.\.venv\Scripts\python.exe -m local_doc_rag.indexer

# Ou uniquement la synchro Outlook (avec purge des mails supprimés) + réindexation Qdrant
.\.venv\Scripts\python.exe -m local_doc_rag.outlook_sync --reindex
```
*(Au premier lancement, FastEmbed télécharge une seule fois les poids ONNX du modèle d'embedding en cache local.)*

Options utiles pour `outlook_sync` :
- `--since YYYY-MM-DD` : limiter l'export des nouveaux mails à partir d'une date donnée.
- `--no-prune` : désactiver la suppression locale des mails envoyés à la corbeille/supprimés dans Outlook.
- `--force` : ré-exporter tous les mails actifs.
- `--reindex` : mettre à jour l'index Qdrant immédiatement après l'export.

### 4. Lancer l'interface web locale
Double-cliquez sur `Lancer_RAG_Local.vbs` (mode silencieux) ou `Lancer_RAG_Local.bat`, ou exécutez :
```powershell
.\.venv\Scripts\python.exe -m local_doc_rag.web_app --open
```
L'interface s'ouvre sur `http://127.0.0.1:8765`.

### 5. Connecter le serveur MCP
Ajoutez le bloc de `mcp_config.snippet.json` dans votre fichier `mcp_config.json` en remplaçant les chemins par ceux de votre dossier local :

```json
{
  "mcpServers": {
    "local-doc-rag": {
      "command": "C:\\chemin\\vers\\Personal-RAG\\.venv\\Scripts\\python.exe",
      "args": ["-m", "local_doc_rag.mcp_server"],
      "env": {
        "DOCS_DIRS": "C:\\chemin\\vers\\Personal-RAG\\Bibliotheque",
        "MAILS_DIRS": "C:\\chemin\\vers\\Personal-RAG\\Mails",
        "QDRANT_PATH": "C:\\chemin\\vers\\Personal-RAG\\data\\qdrant_db"
      }
    }
  }
}
```

---

## Outils MCP disponibles

| Outil | Description |
| :--- | :--- |
| `search_corpus` | Recherche hybride (dense + BM25 + RRF) avec filtres `doc_types`, `project`, dates `YYYYMMDD`, `mail_direction`, `has_attachments`. |
| `extract_text_outline` | Extrait le texte structuré en Markdown (titres, puces, tableaux, notes) d'un document ou mail. |
| `inspect_source` | Inspecte la mise en page exacte d'une slide `.pptx`, section `.docx` ou page `.pdf`. |
| `list_corpus_stats` | Statistiques du corpus indexé (fichiers, unités, projets, modèles). |
| `audit_corpus` | Audit qualité du corpus (PDF scannés sans texte, doublons, dates, pièces jointes). |
| `sync_index` | Indexation incrémentale Qdrant (ajouts, modifications, suppressions). |
| `sync_outlook_mails` | Export lecture seule d'Outlook Classique, purge des mails supprimés/corbeille et réindexation Qdrant. |
| `list_templates` | Liste les modèles `.pptx` maîtres enregistrés dans `templates/`. |
| `build_pptx` | Génère une présentation `.pptx` propre sur un modèle maître avec validation automatique. |
| `validate_pptx` | Contrôle l'intégrité ZIP et les débordements texte/zone utile d'un `.pptx` en Python pur. |

---

## Tests

Exécutez le test de bout en bout (corpus temporaire PPTX/DOCX/PDF/EML, indexation, recherche hybride, inspection, purge des mails supprimés et vérification des outils MCP) :

```powershell
.\.venv\Scripts\python.exe tests\test_smoke.py
```

---

## Confidentialité

- **Aucune donnée documentaire n'est versionnée** : `.gitignore` bloque `Bibliotheque/`, `Mails/`, `Imports_Manuels/`, `data/`, `outputs/`, `.env`, `Sources.txt`, `Charte.txt`, les logs et les modèles Office internes (`templates/*.pptx`).
- Les clés API LLM configurées dans l'interface web sont stockées uniquement en local dans `data/llm_config.json` (ignoré par Git).
- La synchronisation Outlook et le miroir SharePoint fonctionnent strictement en **lecture seule** vis-à-vis de vos sources.
