# Architecture technique

## Vue d'ensemble

```
 Navigateur (PC, téléphone)                       Serveur OVH (Docker Compose)
 ───────────────────────────        ┌──────────────────────────────────────────────────────────┐
                                    │  caddy     HTTPS Let's Encrypt + filtrage IP (403)         │
   https://gestion.domaine.fr ────▶ │    │                                                      │
                                    │    ▼                                                      │
                                    │  app       FastAPI (Python) : pages HTML + API JSON        │
                                    │    │  ├─ services.py   règles métier (ventes ⇄ stock)      │
                                    │    │  ├─ stats.py      statistiques                        │
                                    │    │  └─ assistant.py  boucle d'outils Claude ─────────────┼──▶ API Claude
                                    │    ▼            (compte SQL lecture seule)                 │    (Anthropic)
                                    │  MariaDB du serveur (base atelier44, socket local)         │
                                    └──────────────────────────────────────────────────────────┘
```

| Brique | Choix | Pourquoi |
|---|---|---|
| Base de données | **MariaDB** du serveur (10.6 ou plus), connexion par socket local ; variante : MariaDB 11.4 en conteneur | Choix de production. Fiable, gratuite et déjà répandue chez OVH. Ses vues SQL calculent le stock et le CA sans dupliquer de données. Connexion en Python par PyMySQL |
| Application | **Python 3.12, FastAPI, SQLAlchemy, Jinja2** | Pages rendues côté serveur avec un peu de JavaScript, sans chaîne de compilation. Facile à maintenir et à faire évoluer |
| Graphiques | **Chart.js** (copié localement) | Léger, aucun appel à un site externe |
| Proxy | **Caddy** | HTTPS automatique et filtrage IP en quelques lignes |
| IA | **Claude Opus 5.5** via le SDK `anthropic` | Questions libres en langage naturel, réponses en texte, tableau ou graphique |
| Déploiement | **Docker Compose** | Une commande pour installer et une pour mettre à jour ; sauvegardes par `mariadb-dump` |

## Modèle de données

```
produit ──┐                       point_vente ──── tarif (prix net / public par lieu)
          │                            │
          │                            ├── emplacement (stock en dépôt)      atelier = emplacement sans point_vente
          │                            │
          ├── vente_ligne ──── vente ──┘
          │        │
          └── mouvement_stock (source → destination, quantité > 0)
                   └─ vente_ligne_id : créé automatiquement par la vente, supprimé avec elle

depense (→ point_vente facultatif : frais de salon, loyer de dépôt)
historique_mensuel / historique_annuel : années antérieures sans détail (2023-2025)
assistant_conversation : historique des échanges avec Claude
```

Vues d'analyse, utilisées par les écrans et par Claude :
- `v_stock` : stock par lieu et par produit, égal à la somme des entrées moins la somme des sorties ;
- `v_vente_detail` : une ligne par article vendu, avec le point de vente, la gamme et le mois ;
- `v_ca_mensuel` : CA mensuel de toutes les années. Les années saisies sont calculées depuis le détail, les années antérieures viennent de l'historique ;
- `v_depot_suivi` : pour chaque dépôt, les pièces et la valeur nette en dépôt, la dernière vente et les ventes sur 90 jours.

### Principe « une seule saisie »
1. **Le stock n'est jamais saisi directement.** Il découle des mouvements : production, dépôt, retour, vente, inventaire, perte.
2. **Une vente génère ses sorties de stock.** Elles viennent du dépôt si le point de vente a son propre stock, de l'atelier sinon.
3. **Le passage en dépôt** combine vente, réassort et reprise dans un seul formulaire. La saisie du « restant compté » calcule le nombre de pièces vendues.
4. **Les prix sont proposés automatiquement** :
   - dépôt-vente, revendeur et commande pro : le prix net du tarif du lieu ;
   - salon et vente directe : le prix public ;
   - Wix : le prix public + 4 € (champ « majoration »).
5. **Modifier ou supprimer une vente** supprime en cascade ses mouvements de stock, ce qui garantit la cohérence.

## Assistant Claude

- Il dispose de trois outils :
  - `executer_sql` : explorer les données ;
  - `afficher_tableau` : afficher un tableau ;
  - `afficher_graphique` : afficher un graphique en barres, barres empilées, barres horizontales, lignes ou camembert.
- Les outils d'affichage reçoivent **une requête SQL et non des valeurs**. Le serveur l'exécute et transmet le résultat au navigateur. Les chiffres affichés ne peuvent donc pas être recopiés de travers par le modèle.
- Sécurité, en plusieurs couches :
  1. un compte MariaDB `assistant_lecture` avec `SELECT` uniquement sur les tables métier : pas d'accès aux conversations, pas de droit `FILE` (donc ni `LOAD_FILE` ni `INTO OUTFILE`) ;
  2. chaque session de ce compte est en `TRANSACTION READ ONLY` ;
  3. une durée maximale de 10 s par requête (`MAX_STATEMENT_TIME` sur le compte et sur la session) et au plus 300 lignes renvoyées. Le pilote n'accepte qu'une instruction par appel ;
  4. un filtre applicatif qui n'accepte que `SELECT` ou `WITH`.
- Paramètres d'appel :
  - réflexion adaptative et niveau d'effort réglable (`CLAUDE_EFFORT`) ;
  - mise en cache du prompt (le schéma décrit dans le prompt système est réutilisé d'une question à l'autre) ;
  - modèle de repli côté serveur (`fallbacks: "default"`) au cas où une demande serait refusée par le modèle principal.
- Les conversations sont stockées au format de l'API, ce qui permet de poser des questions de suivi (« et pour 2025 ? »).

## Reprise du fichier Excel (`atelier/import_excel.py`)

| Feuille | Reprise |
|---|---|
| 2026 SUIVI CA | catalogue (71 colonnes produit, soit 74 produits avec ceux des dépôts), 118 ventes avec leurs lignes et les prestations |
| STOCK ACTIVITE | 19 dépôts (+ LDV créé à part), leurs tarifs net/PV et leur stock actuel (solde de décembre) |
| 2026 RECAP | dépenses fournisseurs, URSSAF, emplacements de salon, loyer LDV ; récapitulatif annuel 2023-2025 |
| EVOLUTION | CA prestations/ventes et nombre de pièces par mois pour 2024 et 2025 |
| TARIF PRO, TARIF WIX, COLLECTION, Feuil1, STOCK ATELIER, SYNTHESE, MODELE SALON | non reprises : leur contenu fait doublon ou n'est plus nécessaire (les tarifs sont dans les fiches points de vente, la majoration Wix est un paramètre) |

Le fichier ne donnait que le montant par produit, pas le nombre de pièces. Ce nombre est déduit de la formule de la cellule (`=3*7` signifie 3 pièces à 7 €), sinon du prix, puis recalé sur la colonne « nbre PDT ». Les montants sont exacts. Sur l'année, l'écart en nombre de pièces est de 3 sur 529 (1 ou 2 pièces sur six modèles).

Points de vente déduits des noms de clients : « LDV … » devient Lo Depaus Venda, les particuliers deviennent « Vente directe » (le nom est gardé dans le champ client), les ventes de la colonne WIX deviennent « Site Wix ». Une date située hors du mois de son bloc est ramenée au 1er du mois du bloc, et la date d'origine est conservée en note. Ainsi, les totaux mensuels restent identiques à ceux du fichier.

## Limites connues et évolutions possibles

- **Le stock de l'atelier part de zéro** : un inventaire est nécessaire au démarrage. Il faut faire de même pour LDV et Mathias (coiffeur), dont le stock n'était pas suivi.
- **Les types de points de vente ont été déduits** : tous les dépôts de « STOCK ACTIVITE » sont classés en dépôt-vente. Vérifiez par exemple SPAR, Super U et La Chinerie (ce sont peut-être des revendeurs en achat ferme) et corrigez dans les fiches.
- **Pas d'import automatique des commandes Wix.** Une synchronisation par l'API Wix serait possible dans un second temps.
- **Pas de gestion des matières premières ni du coût de revient détaillé.** Le champ « coût de revient » des produits permet déjà de calculer une marge si vous le renseignez.
