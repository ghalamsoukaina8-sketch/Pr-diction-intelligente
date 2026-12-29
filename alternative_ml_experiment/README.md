# Expérimentation alternative — Ames Housing

Deuxième expérimentation Machine Learning, indépendante de la pipeline Avito de Bilal (`feature/mlops-bootstrap`). Elle ne modifie aucun fichier de cette pipeline et n’est pas branchée sur l’API marocaine.

## Pourquoi ce dataset, et pas un jeu marocain

Aucun jeu d’annonces marocain **autre que le CSV Avito** n’a été retenu : le jeu Kaggle « Houses prices in morocco » a une licence **inconnue**, les séries data.gov.ma en ODbL comptent des logements sans prix ni caractéristiques, et les grilles ANCFCC sont des prix de référence sous copyright, pas des ventes individuelles.

Le jeu retenu est donc **international** :

| Élément | Valeur |
|---|---|
| Nom | Ames Housing |
| Source | [AmesHousing.txt](https://jse.amstat.org/v19n3/decock/AmesHousing.txt), Journal of Statistics Education |
| Auteur | Dean De Cock, ventes résidentielles enregistrées par l’assessor d’Ames (Iowa, États-Unis), 2006-2010 |
| Licence | Domaine public selon le dépôt pédagogique INRIA scikit-learn-mooc. À citer : De Cock, D. (2011). *Ames, Iowa: Alternative to the Boston Housing Data as an End of Semester Regression Project*. Journal of Statistics Education, 19(3). |
| Cible | `SalePrice`, prix de vente en **dollars américains** |
| Taille brute | 2 930 lignes, 82 colonnes |

Ces prix ne sont pas des dirhams et ce marché n’est pas celui d’Avito Maroc. Le modèle ne doit pas servir à estimer un appartement marocain.

## Caractéristiques utilisées

Le fichier brut contient 82 colonnes. L’expérience garde les variables proches de la question du projet (surface, pièces, localisation, type, état) et les plus liées au prix :

- Numériques : surface habitable (`Gr Liv Area`), terrain, qualité, état, années, sous-sol, bains, chambres, pièces, garage, cheminées, façade.
- Catégorielles : quartier (`Neighborhood`), type de bâtiment, style, qualité cuisine, qualité extérieure, climatisation, type de garage.

Les colonnes presque vides (piscine, ruelle, clôture) ne sont pas utilisées : leur « manque » veut surtout dire que l’équipement n’existe pas.

Corrélations les plus fortes avec le prix, sur le jeu brut : qualité globale (0,80), surface habitable (0,71), capacité du garage (0,65).

## Prétraitement

1. Aucun doublon exact (0 ligne retirée).
2. Absences structurelles du dictionnaire (pas de garage) codées `Absent` **avant** le split : ce n’est pas une statistique.
3. Cinq maisons de plus de 4 000 pi² retirées. De Cock signale ces ventes comme atypiques (ventes partielles) et montre qu’elles déforment une régression. Le seuil est celui de l’article, pas un quantile calculé sur nos données. Il reste **2 925** lignes.
4. Les vrais manques numériques (façade, surface de placage, etc.) sont imputés par la **médiane apprise sur l’entraînement seulement**.
5. Les catégories sont imputées par le mode puis encodées en one-hot (`handle_unknown="ignore"`), dans le même pipeline.
6. La régression linéaire standardise les variables numériques. Les arbres ne sont pas standardisés : l’échelle ne change pas leurs coupures.
7. Split `train_test_split`, 80 % / 20 %, `random_state=42` : **2 340** lignes d’entraînement, **585** de test.

Imputation, encodage et standardisation sont dans un `Pipeline` / `ColumnTransformer`. Ils ne voient pas le test.

## Modèles

| Modèle | Réglage retenu par validation croisée (5 plis, MAE) |
|---|---|
| Linear Regression | aucun hyperparamètre |
| Random Forest | 300 arbres, profondeur 16, feuille minimale 2 |
| Gradient Boosting | 250 arbres, learning rate 0,1, profondeur 3 |

La grille est petite et volontaire. Le choix des hyperparamètres et le choix du modèle utilisent la MAE de validation croisée sur l’entraînement. Le test n’est lu qu’une fois, pour le tableau ci-dessous.

## Résultats sur le test

| Modèle | MAE (USD) | RMSE (USD) | R² | MAE CV (USD) |
|---|---:|---:|---:|---:|
| Linear Regression | 15 755 | 23 904 | 0,920 | 17 289 |
| Random Forest | 15 041 | 23 538 | 0,922 | 16 970 |
| Gradient Boosting | 13 820 | 20 744 | 0,939 | 15 533 |

Les chiffres exacts sont dans `results/metrics.csv`.

**Modèle retenu : Gradient Boosting.** Il a la plus faible MAE en validation croisée et, sur le test, la plus faible MAE, la plus faible RMSE et le plus haut R². Le classement est le même des deux côtés : le gain n’est pas un hasard de découpage.

L’erreur absolue médiane sur le test est d’environ 8 900 USD. Elle monte à environ 23 800 USD sur le quartile des biens les plus chers : le modèle est moins fiable pour les maisons atypiques ou haut de gamme. L’importance des variables (impureté du boosting) place d’abord la qualité globale, puis la surface habitable, le sous-sol et le garage. Ce n’est pas un effet causal.

## Limites

- Marché américain 2006-2010, en dollars, pas le marché marocain.
- Split aléatoire, pas un split par année de vente.
- Sous-ensemble de variables, pas les 82 colonnes.
- Pas d’intervalle de prédiction calibré dans cette expérience.
- R² élevé sur Ames ne se transpose pas à Avito.

## Lancer l’expérience

Depuis `alternative_ml_experiment`, avec Python 3.12 :

```powershell
.\.venv\Scripts\python.exe -m pip install -r alternative_ml_experiment\requirements.txt
.\.venv\Scripts\python.exe alternative_ml_experiment\src\download_data.py
.\.venv\Scripts\python.exe alternative_ml_experiment\src\exploration.py
.\.venv\Scripts\python.exe alternative_ml_experiment\src\train.py
.\.venv\Scripts\python.exe alternative_ml_experiment\src\evaluate.py
```

Le CSV brut n’est pas retéléchargé s’il est déjà présent. Graphiques : `results/eda/`, `results/comparison.png`, `results/predictions.png`, `results/feature_importance.png`, `results/residuals.png`.
