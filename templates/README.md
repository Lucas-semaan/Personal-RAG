# Modèles PowerPoint maîtres (`templates/`)

Déposez ici vos fichiers modèles `.pptx` (par exemple `MAICAL_COPIL.pptx`, `CLIMHANS_COPIL.pptx`, `IFPC_GENERIQUE.pptx`).

## Structure recommandée d'un modèle `.pptx`
- **Masque de diapositives** : charte graphique complète (bandeau haut, pied de page, polices, couleurs du thème).
- **Slide 1** : diapositive de couverture (titre, sous-titre, logos du projet).
- **Slide 2 (optionnelle)** : diapositive de clôture (« Merci de votre attention » + logos financeurs/partenaires).
- **Aucune slide de contenu intermédiaire** (un modèle propre évite tout conflit de numérotation XML `slideN.xml`).

## Fichier companion `.meta.json` (optionnel)
Un fichier `<nom_modele>.meta.json` placé à côté du `.pptx` permet de personnaliser la palette, les polices, la zone utile (`safe_area_cm`) et les auteurs par défaut. S'il est absent, `local-doc-rag` lit automatiquement les dimensions, les layouts et la palette du thème directement depuis le `.pptx`.
