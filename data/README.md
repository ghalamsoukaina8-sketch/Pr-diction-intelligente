# Données immobilières et géographiques

## Appartements à vendre

`data/raw/Appartements.csv` contient 33 321 lignes d’annonces avant nettoyage.
Le dépôt source indique une collecte sur Avito Maroc avec Selenium. Le champ `Prix` est
le prix demandé en dirhams marocains, et la date de collecte n’est pas établie pour chaque annonce.

- [CSV à la révision e90f1db](https://github.com/WailBouhadda/Apartment-Price-Prediction---Data-Mining/blob/e90f1db17279ec86bfc12c416ecd625d502025ff/Appartements.csv)
- [Méthode de collecte](https://github.com/WailBouhadda/Apartment-Price-Prediction---Data-Mining#data-collection)
- SHA-256 `6dc090c198b3a03de1d82a89590af2203913141bc57c9831c51c8c224b0bbde2`
- Blob Git `f793c901f21b4224476df3c39e7db03bc0e06f1c`

Les prédicteurs sont la surface habitable, les chambres, les salles de bain, la ville,
le secteur et l’âge. Les titres et descriptions sont écartés du pipeline. Les prix
manquants ou hors seuil, les surfaces hors seuil, les lignes sans ville et les doublons
sont exclus. Les seuils initiaux sont des choix de travail dans `configs/train.json`.
L’état général ne peut pas être déduit de façon fiable du seul âge.

La licence de réutilisation du CSV reste à établir. Le dépôt de l’équipe contient le
script de téléchargement et l’empreinte vérifiable. Pour une diffusion du CSV ou des
données dérivées, vérifier les droits auprès de la source.

## Limites régionales facultatives

`python scripts/download_data.py --with-boundaries` télécharge aussi
`data/reference/morocco-adm1.geojson`. La couche simplifiée compte 12 entités et
représente 2017 selon la fiche geoBoundaries. Elle sert de fond de carte pour une
extension de l’interface. Le CSV contient des noms de lieux. Une table de
correspondance vérifiée sera nécessaire pour une jointure par région.

- [Métadonnées MAR ADM1](https://www.geoboundaries.org/api/current/gbOpen/MAR/ADM1/)
- Source créditée par geoBoundaries · OpenStreetMap, Wambacher
- [Licence ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/)
- SHA-256 `d42678e1cb44e773058c47cf9d840707f42ed57aff59ffbab5ff8d39c50088c7`
