# Pr-diction-intelligente
Intelligent Real Estate Price Prediction using Machine Learning

Projet 05 · EMSI Tanger · Estimation du prix d’annonce d’un appartement au Maroc.

## Démarrage avec Docker Desktop

Prérequis : Docker Desktop (avec Docker Compose v2), Git et Python 3.13 pour télécharger
les données. Depuis la racine du dépôt :

```powershell
git switch feature/auth-admin-statistiques
python scripts/download_data.py
Copy-Item .env.example .env
# Éditer .env : renseigner AUTH_SECRET et, pour recevoir les vrais e-mails,
# SMTP_HOST / SMTP_PORT / SMTP_SECURITY / SMTP_USER / SMTP_PASSWORD / SMTP_FROM.
docker compose --profile training build
docker compose up -d --wait mlflow
docker compose --profile training run --rm train
docker compose up -d api ui frontend
```

- [Interface sécurisée (nouvelle)](http://localhost:8502) : inscription, connexion, estimation et espace administrateur.
- [Ancienne interface Streamlit](http://localhost:8501) : `estate/ui.py`, conservée sans authentification.
- [Swagger](http://localhost:8000/docs) pour tester l’API.
- [MLflow](http://localhost:5000) pour comparer les essais et récupérer le pipeline.

Sans SMTP configuré, laisser `AUTH_DEV_MODE=false` en production ou passer
`AUTH_DEV_MODE=true` pour le développement local : le code de vérification est alors
journalisé côté API (`docker compose logs api`) et jamais affiché dans l’interface.
Le compte administrateur par défaut est créé automatiquement avec `ADMIN_EMAIL` /
`ADMIN_PASSWORD` (`admin@estate.com` / `Admin1234!` par défaut).

Docker conserve le modèle, les runs et l’historique SQLite dans le volume `runtime`.
Après un réentraînement, exécuter `docker compose restart api` pour charger le nouveau modèle.
Après une modification de `frontend/app.py`, exécuter
`docker compose up -d --build frontend` pour reconstruire l’image.
`docker compose down` arrête la pile et conserve le volume.

## Démarrage sous Windows sans Docker

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/download_data.py
.\.venv\Scripts\python.exe -m pytest -q
New-Item -ItemType Directory -Force runtime | Out-Null
.\.venv\Scripts\mlflow.exe server --backend-store-uri sqlite:///runtime/mlflow.db --artifacts-destination ./runtime/mlartifacts
```

Laisser MLflow ouvert. Dans trois terminaux, tous à la racine du projet, exécuter dans l’ordre.

```powershell
.\.venv\Scripts\python.exe -m estate.train
```

```powershell
.\.venv\Scripts\python.exe -m uvicorn estate.api:app
```

```powershell
.\.venv\Scripts\python.exe -m streamlit run frontend/app.py
```

L’ancienne interface `estate/ui.py` reste disponible avec
`.\.venv\Scripts\python.exe -m streamlit run estate/ui.py`.

Redémarrer Uvicorn après un réentraînement. Les variables `MLFLOW_TRACKING_URI`, `MODEL_PATH`,
`HISTORY_DB`, `API_URL` et `AUTH_SECRET` permettent de modifier les emplacements et secrets
par défaut. Pour la nouvelle interface, configurer aussi `AUTH_DEV_MODE` et les variables
`SMTP_*` si la vérification d’e-mail réelle est souhaitée.

## Comptes, authentification et audit

L’interface `frontend/app.py` ajoute un espace client sécurisé :

- inscription avec vérification de l’adresse e-mail par code à 6 chiffres ;
- connexion par JWT d’accès (cookie `httpOnly`, 15 min par défaut) et jeton de rafraîchissement
  (cookie `httpOnly`, 7 jours) avec rotation et détection de réutilisation ;
- historique des estimations par utilisateur, conservé dans SQLite (`runtime/app.db`) ;
- espace administrateur : utilisateurs, historique global, statistiques et journal d’audit
  (`audit_logs`) avec export CSV ;
- journalisation des actions sensibles (connexions réussies/échouées, inscriptions, prédictions,
  suppressions, actions d’administration) sans jamais stocker mots de passe ni jetons.

Comptes de démonstration :

- administrateur : `admin@estate.com` / `Admin1234!` (créé au démarrage par
  `compose.yaml` s’il n’existe pas) ;
- utilisateur de démonstration : `demo@example.com` / `Demo1234!` (présent dans la base
  de démonstration initiale ; pour le recréer :
  `docker compose run --rm api python scripts/create_user.py --email demo@example.com --password Demo1234! --name "Demo User"`).

### Vérification d’adresse par e-mail réel (SMTP)

Dès que `SMTP_HOST` est renseigné, les codes à 6 chiffres sont envoyés par SMTP réel
et ne sont **jamais** renvoyés dans la réponse JSON ni affichés dans l’interface.
Le mode développement (`AUTH_DEV_MODE=true`, désactivé par défaut ; code uniquement
journalisé côté API, jamais affiché dans l’interface) ne s’applique que si `SMTP_HOST`
est vide. En production, garder `AUTH_DEV_MODE=false` pour refuser l’inscription
(HTTP 503) tant que SMTP n’est pas configuré.

La session est conservée au rafraîchissement de la page : le jeton de rafraîchissement
est stocké dans un cookie du navigateur (`estate_refresh`), renouvelé automatiquement
via `POST /auth/refresh`, et la page active (`page=Administration`, onglet admin) est
conservée dans l’URL.

Configurer dans `.env` (ou variables d’environnement) :

```dotenv
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_SECURITY=starttls
SMTP_USER=moncompte@gmail.com
SMTP_PASSWORD=mot_de_passe_application
SMTP_FROM=moncompte@gmail.com
SMTP_FROM_NAME=Estimation immobilière
```

- `SMTP_SECURITY=starttls` (port 587), `ssl` (port 465) ou `none` (relais local) ;
  si la variable est vide, le port 465 utilise `ssl` et les autres `starttls`.
- `SMTP_FROM` peut être une adresse seule ou `Nom <adresse>` ; `SMTP_FROM_NAME`
  prioritaire pour le nom affiché.
- `SMTP_TIMEOUT` (15 s par défaut) et `SMTP_CA_FILE` (bundle CA privé) sont optionnels.
- En cas d’échec SMTP, l’inscription est annulée et l’API répond 502 avec un message
  générique ; aucun code de secours n’est renvoyé. L’échec est tracé dans `audit_logs`
  sans mot de passe ni code.
- Le code est valable `AUTH_CODE_TTL_MINUTES` minutes (15 par défaut), à usage unique,
  5 tentatives maximum, avec un délai de 60 s entre deux renvois.

Les autres variables `AUTH_SECRET`, `AUTH_ACCESS_MINUTES`, `AUTH_REFRESH_DAYS`,
`COOKIE_SECURE` et `APP_DB` configurent la sécurité et le stockage (voir `.env.example`).

### Statistiques complètes et classement des modèles

L’onglet administrateur **Statistiques & modèles** (`GET /admin/statistics`) affiche :

- vue d’ensemble (utilisateurs, estimations, activité 7/30 jours, audits) ;
- moyenne, médiane, minimum, maximum, écart-type, surface moyenne, prix moyen au m²
  et marge moyenne des estimations enregistrées ;
- classement de tous les modèles évalués (MAE/RMSE/R² validation et test, rang,
  modèle sélectionné, qualité « Bon / Acceptable / Moyen / Faible » selon le R² test) ;
- couverture de la fourchette cible vs observée et statut de calibration ;
- fiabilité du modèle par ville sur le jeu de test (ratio vs MAE globale, « Bon »,
  « Correct » ou « À surveiller ») ;
- moyennes/estimations par ville et par version du modèle, volume des 30 derniers jours.

Endpoints principaux : `POST /auth/register`, `POST /auth/verify-email`,
`POST /auth/resend-code`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`,
`GET /auth/me`, `GET/DELETE /history`, `GET /admin/users`, `PATCH /admin/users/{id}`,
`POST /admin/users/{id}/revoke`, `GET/DELETE /admin/estimates`, `GET /admin/statistics`,
`GET /admin/stats`, `GET /admin/audit`, `GET /admin/audit/export.csv`.

## API

- `GET /health` vérifie qu’un modèle est chargé et renvoie sa version.
- `POST /prices/predict` renvoie le prix en MAD, la plage indicative, les variations par variable, la version et les alertes.
- `GET /models/metrics` expose MAE, RMSE, R², l’erreur par ville et la couverture observée.

```powershell
$body = @{city='Casablanca'; district='Maarif'; surface=80; bedrooms=2; bathrooms=1; age='6-10 ans'} | ConvertTo-Json
Invoke-RestMethod http://localhost:8000/prices/predict -Method Post -ContentType application/json -Body $body
```

## Entraînement et suivi

Le chapitre 5 du cours guide le découpage, la comparaison des modèles et le suivi des
expériences. Le pipeline compare une régression linéaire, une forêt aléatoire et un
gradient boosting. Les annonces partageant les mêmes variables sont regroupées lors du
découpage. Le pipeline ajuste l’imputation et l’encodage sur l’entraînement, sélectionne
le modèle par MAE sur la validation et utilise un sous-ensemble distinct pour calibrer une
plage à couverture nominale de 90 %. Le jeu de test sert au bilan final.
MLflow journalise la configuration, l’empreinte du CSV, les métriques et le pipeline retenu.
Les erreurs par ville sont publiées à partir de 20 observations de test par ville.

Les facteurs affichés comparent la prédiction à celle obtenue en remplaçant une variable
par sa médiane ou modalité la plus fréquente à l’entraînement. Ils décrivent une sensibilité
locale du modèle. Les écarts entre villes et la couverture réelle se lisent dans les métriques.
L’âge du bien est disponible dans le CSV. L’état intérieur structuré reste à documenter et à collecter.

## Travail d’équipe

- **Données et ML** · valider le nettoyage, les seuils configurés et les erreurs par ville.
- **API et persistance** · stabiliser les contrats, compléter l’authentification et les rôles, définir les règles d’accès à l’historique.
- **Interface** · améliorer la saisie, l’explication des résultats et l’historique par utilisateur.
- **Intégration** · maintenir le packaging, les tests, la documentation et préparer la démo.

Cette base fournit une démo locale sans comptes ni rôles. L’historique de session est accessible
dans Streamlit et l’API conserve un journal local des estimations dans SQLite.
Les sources et les conditions d’utilisation figurent dans [Données](data/README.md).
