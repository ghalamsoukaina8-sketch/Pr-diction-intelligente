# Pr-diction-intelligente
Intelligent Real Estate Price Prediction using Machine Learning

Projet 05 · EMSI Tanger · Estimation du prix d’annonce d’un appartement au Maroc.

## Version Windows · release/v1.0.0

Double-cliquez sur **Release.cmd** pour démarrer Docker Desktop et les services locaux. Le lanceur utilise la base PostgreSQL du projet, applique les migrations et ouvre [Streamlit](http://127.0.0.1:8510). Les identifiants initiaux sont locaux dans `runtime/access.txt`. Conservez `runtime/release.env` pour les prochains démarrages. Ces fichiers contiennent des secrets.

- [Swagger](http://127.0.0.1:18090/docs) expose le contrat HTTP. Les estimations nécessitent une session.
- [MLflow](http://127.0.0.1:5005) contient les runs de **emsi-real-estate**, dans `runtime/mlflow.db`. Les anciens artefacts locaux dans `mlruns` dépendent du chemin du projet.
- [Santé](http://127.0.0.1:18090/ready) vérifie le modèle et la base. [Métriques Prometheus](http://127.0.0.1:18090/metrics/) expose la durée par route et statut.
- [Grafana](http://127.0.0.1:3015/d/estate) affiche la disponibilité, le trafic, la latence p95 et les erreurs serveur. Les accès figurent dans `runtime/access.txt`. [Prometheus](http://127.0.0.1:9095/targets) collecte les métriques toutes les dix secondes via Docker Desktop. Le graphique de latence nécessite des estimations récentes.
- **Administration → Utilisateurs** permet de confirmer l’identité des nouveaux inscrits. Sans SMTP, vérifiez leur identité directement avant de valider. Pour activer la vérification par e-mail et la récupération du mot de passe, renseignez les variables SMTP dans `.env`, puis redémarrez les processus. Les jetons restent dans la session Streamlit. Un rechargement complet peut demander une nouvelle connexion.

### Installation sur un nouveau PC

Installez Python 3.13 avec le lanceur Windows, Git et Docker Desktop avec le moteur Linux. Double-cliquez sur **Release.cmd**. Le script prépare l’environnement Python, lance les services, puis vérifie la disponibilité de l’API et la collecte Prometheus avant d’ouvrir le navigateur. Si aucun modèle n’est présent, le premier lancement télécharge les annonces, entraîne les modèles et applique les critères de promotion. Prévoyez un accès Internet et plusieurs minutes pour ce premier lancement.

Dans **Prometheus → Query**, saisissez `up{job="estate"}` puis cliquez sur **Execute**. La valeur 1 indique que la dernière collecte a réussi. Pour consulter le nombre de requêtes par route depuis le lancement du processus API, utilisez `sum by (route) (estate_request_seconds_count)`. Le tableau Grafana présente les graphiques préconfigurés.

### Validation et exploitation

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m scripts.verify_release
.\.venv\Scripts\python.exe -m scripts.model_report
```

La seconde commande crée une sauvegarde PostgreSQL sous `runtime`, la restaure dans une base temporaire, vérifie 40 estimations avec quatre requêtes simultanées et supprime la copie. Elle nécessite les identifiants administrateur valides dans l’environnement local. Protégez les sauvegardes comme la base principale. Les anciennes données SQLite restent dans leurs fichiers d’origine, séparées de la base d’exploitation.

La troisième commande recalcule la MAE sur le fichier vérifié, ajoute les graphiques et les importances au dossier `diagnostics` du run MLflow et compare les surfaces observées aux déciles d’entraînement. À partir de 100 estimations du modèle actif, une distance de variation totale supérieure à 0,20 signale une distribution à examiner. Ce seuil est exploratoire. Le suivi de l’erreur en exploitation exige des prix réels observés ultérieurement.

### Modèles et traçabilité

Le pipeline compare régression linéaire, forêt aléatoire, gradient boosting, CatBoost, XGBoost et LightGBM. Optuna ajuste CatBoost avec trois plis groupés. La sélection repose sur la MAE de validation. Un échantillon distinct calibre les intervalles par tranche de prix prédit. Le test mesure l’erreur et la couverture. La répétition de ce benchmark sur les mêmes annonces limite la portée du résultat sur de futures données.

Chaque estimation contient le run MLflow. L’audit associe l’identifiant de requête, la révision d’entraînement et le SHA-256 des données. Le modèle CatBoost explique la prédiction par des valeurs SHAP en unités logarithmiques. Les données décrivent des prix demandés. Consultez [les sources et limites](data/README.md).

`python -m estate.train` crée le candidat et l’alias `challenger`. Examinez les résultats dans MLflow avant d’exécuter `python -m scripts.promote`. La promotion vérifie la MAE face à la médiane locale par m², la couverture, la version et le run. Pour rétablir un modèle déjà archivé, passez son fichier `runtime/versions/<run_id>.joblib` à la même commande. Chargez uniquement des artefacts de confiance.

### Automatisation

GitHub Actions vérifie les tests, la couverture, les migrations PostgreSQL et la construction Docker. Le workflow d’entraînement est manuel et utilise un stockage MLflow temporaire sur le runner. La publication GHCR est réservée aux tags v* après réussite des contrôles. La configuration locale utilise Compose pour PostgreSQL et Python pour les services. Le fichier compose.yaml décrit une pile isolée distincte avec son propre stockage. Les travaux Ames Housing restent dans alternative_ml_experiment et concernent le marché américain.

## Traçabilité des données et contrôle des prix

Le script scripts/download_data.py fixe la révision GitHub et le SHA-256 du CSV.
Chaque entraînement conserve le numéro de chaque enregistrement source (à partir
de 1, hors en-tête). Après dédoublonnage, ce numéro désigne la première occurrence.
Le découpage par groupes précède le contrôle de prix. Seul le lot d'apprentissage
écarte les prix hors de 1 000 à 50 000 MAD/m² inclus et le prix suspect 9 999 999 MAD.
Ces seuils sont des hypothèses à valider. Aucun prix source n'est réécrit.

Le répertoire datasets/<version> à côté du modèle contient training.csv, selection.csv,
calibration.csv, test.csv, quarantine.csv et manifest.json. La version dépend du
contenu des lots, du fichier brut et des règles. Une modification locale d'un lot
est détectée lors de sa régénération. Conserver ces dossiers hors Git et les
sauvegarder séparément. MLflow conserve les empreintes et les métadonnées, pas
une sauvegarde complète des fichiers. Pour retrouver un lot, consulter le tag
dataset_version et l'artefact dataset/manifest.json. Le modèle gagnant conserve
aussi train.json. Pour reproduire la comparaison à paramètres constants, utiliser
la configuration train.json du gagnant v1 avec les seuils de configs/train.json
et conserver tuning_results. Sans ces essais historiques, Optuna relance la recherche.

Pour rapprocher les erreurs du modèle initial et les enregistrements de test,
exécuter depuis la racine avec l'environnement Python du projet activé.

    python -m scripts.audit_prices runtime/datasets/<version> runtime/review-listings.csv runtime/audit44.csv

Le run v2 contient dataset/audit44.csv et dataset/comparison.json. Les prix sont
des prix demandés. Les 44 erreurs ont guidé le diagnostic et restent dans le test.
Valider sur de nouvelles annonces indépendantes avant une promotion.
