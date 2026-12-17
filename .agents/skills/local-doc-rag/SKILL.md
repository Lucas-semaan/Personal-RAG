---
name: local-doc-rag
description: >-
  À utiliser SYSTÉMATIQUEMENT pour toute demande portant sur les mails
  professionnels (Outlook : résumé de mails récents, suivi, recherche
  d'échanges, pièces jointes) ou les documents professionnels locaux (.pptx,
  .docx, .pdf) via le mini-RAG local Qdrant CPU (serveur MCP local-doc-rag et
  exports outlook_sync), ainsi que pour générer des présentations .pptx au
  propre à partir des modèles maîtres (templates/, sans export PNG ni PowerPoint
  COM) ou des .docx fidèles aux styles sources. Ne jamais recréer de script
  Outlook COM ad-hoc.
---

# Local Doc RAG — Mails Outlook, Extraction texte pur & Generation .pptx sur modeles maitres

Ce skill decrit la pipeline unifiee du serveur MCP `local-doc-rag`.

## Regle d'or : reutiliser la pipeline existante & separer FOND et FORME

1. **Zero script ad-hoc pour Outlook ou les documents locaux**
   - Ne jamais reecrire un script PowerShell/Python COM pour interroger Outlook ou parser des documents : tout passe par `local-doc-rag` (MCP + exports `outlook_sync` dans `Mails/outlook/`).
2. **Lecture seule des sources = texte structure pur**
   - Ne jamais exporter des slides sources en PNG ni bricoler de vieilles slides.
   - Extraire uniquement le contenu structure (titres, puces, tableaux, notes presentateur) depuis les `.pptx`, `.docx`, `.pdf` et mails.
3. **Mise en forme `.pptx` = modele maitre enregistre (`templates/`)**
   - Toujours generer via l'outil MCP `build_pptx` en s'appuyant sur un modele propre enregistre dans `templates/` (voir `list_templates`).
   - La validation geometrique et OpenXML (`validate_pptx` : integrite ZIP, debordements texte Pillow TrueType, zone utile) est 100 % Python (< 0,5 s) : **ne jamais lancer PowerPoint COM ni exporter de slides en PNG**.

---

## Procedure — Mails professionnels (resume recent, suivi ou recherche)

1. **Verifier la fraicheur de la synchro Outlook** :
   - Lire le champ `last_sync` dans `data/outlook_sync_state.json` (ou appeler `list_corpus_stats`).
   - Si une mise a jour est necessaire, appeler `sync_outlook_mails(since_date="YYYY-MM-DD", reindex=True)` (les mails envoyes a la corbeille/spam ou supprimes sont automatiquement purges de l'export local et de l'index Qdrant).
2. **Selon le besoin** :
   - **Recherche par sujet / projet / personne** : appeler `search_corpus(query=..., doc_types=["mail"], top_k=10)` puis `extract_text_outline` / `inspect_source` (ou lire directement le `.json` retourne).
   - **Resume chronologique / liste exhaustive des mails recus depuis une date** :
     - Lister les fichiers `.json` correspondant a la plage de dates (`YYYY-MM-DD_...`) depuis `data/outlook_sync_state.json` ou `Mails/outlook/` (tous dossiers **hors** `Elements_envoyes` pour les mails recus).
     - Lire directement ces `.json` (champs `mailbox`, `folder`, `receivedDateTime`, `from`, `to`, `cc`, `subject`, `attachments`, `body`) et produire une synthese structuree par projet/theme avec les actions a suivre et echeances.

---

## Procedure — Documents & Generation .pptx / .docx

### 1. Verifier l'index, les mails Outlook et les modeles disponibles
- Si l'utilisateur vient d'ajouter des fichiers, appeler `sync_index` (ou `list_corpus_stats`).
- Pour recuperer les derniers mails d'Outlook Classique (toutes boites sauf corbeille, avec purge automatique des mails supprimes), appeler `sync_outlook_mails(reindex=True)`.
- Pour une presentation `.pptx`, appeler `list_templates()` pour identifier le modele maitre adapte et ses types de slides supportes.

### 2. Extraire le fond (texte structure pur)
1. Appeler `search_corpus` pour localiser les documents pertinents (`doc_types` filtres selon le besoin : `["docx", "pdf", "mail", "pptx"]`).
2. Appeler `extract_text_outline(file_path=...)` sur les documents cles pour lire rapidement tout leur texte structure en Markdown (titres, puces, tableaux, notes) sans coordonnees visuelles superflues.
   - *(Utiliser `inspect_source` uniquement pour un `.docx` dont on souhaite reprendre les styles Word exacts, ou pour cibler une page/slide precise.)*

### 3. Generer le `.pptx` au propre via `build_pptx`
- Rediger une specification JSON ordonnee de `slides` en choisissant les types adaptes au contenu (`cover`, `agenda`, `bullets`, `two_columns`, `table`, `kpi_two_columns`, `process`, `steps_cards`, `table_and_card`, `closing`).
- Appeler `build_pptx(template_name=..., slides=..., output_filename=...)`.
- Enregistrer par defaut dans `OUTPUTS_DIR` (jamais dans `Bibliotheque` ni dans un dossier SharePoint synchronise).

### 4. Controler le rapport de validation automatique
- Lire le bloc `validation` retourne par `build_pptx` (ou appeler `validate_pptx`) :
  - `zip_ok` doit etre `true` (zero doublon `slideN.xml`).
  - Corriger tout `warning` (`text_overflow`, `table_overflow`, `footer_overlap`) jusqu'a obtenir `warning_count == 0`.
