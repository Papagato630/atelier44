"""Création du schéma, des vues d'analyse et du compte MariaDB en lecture seule de l'assistant."""
import logging

from sqlalchemy import text

from .config import settings
from .db import Base, engine, session_scope
from . import models  # noqa: F401  (enregistre les tables)

log = logging.getLogger(__name__)

# Une instruction par élément : MariaDB n'exécute pas plusieurs requêtes dans un même appel.
VUES = [
"""
CREATE OR REPLACE VIEW v_stock AS
SELECT e.id AS emplacement_id, e.nom AS emplacement, e.point_vente_id,
       p.id AS produit_id, p.famille, p.nom AS produit, CAST(SUM(m.q) AS SIGNED) AS quantite
FROM (
    SELECT destination_id AS emp, produit_id, quantite AS q FROM mouvement_stock WHERE destination_id IS NOT NULL
    UNION ALL
    SELECT source_id, produit_id, -quantite FROM mouvement_stock WHERE source_id IS NOT NULL
) m
JOIN emplacement e ON e.id = m.emp
JOIN produit p ON p.id = m.produit_id
GROUP BY e.id, e.nom, e.point_vente_id, p.id, p.famille, p.nom
HAVING SUM(m.q) <> 0
""",
"""
CREATE OR REPLACE VIEW v_vente_detail AS
SELECT v.id AS vente_id, v.date,
       YEAR(v.date) AS annee, MONTH(v.date) AS mois,
       pv.id AS point_vente_id, pv.nom AS point_vente, pv.type AS type_point_vente, pv.ville,
       v.client, v.origine, v.paiement, v.encaisse,
       l.id AS ligne_id, l.produit_id,
       COALESCE(p.famille, CASE WHEN l.est_prestation THEN 'PRESTATION' ELSE 'DIVERS' END) AS famille,
       COALESCE(p.nom, l.libelle) AS produit,
       l.est_prestation, l.quantite, l.prix_unitaire, l.montant
FROM vente v
JOIN point_vente pv ON pv.id = v.point_vente_id
JOIN vente_ligne l ON l.vente_id = v.id
LEFT JOIN produit p ON p.id = l.produit_id
""",
"""
CREATE OR REPLACE VIEW v_ca_mensuel AS
SELECT annee, mois,
       COALESCE(SUM(CASE WHEN NOT est_prestation THEN montant END), 0) AS ca_ventes,
       COALESCE(SUM(CASE WHEN est_prestation THEN montant END), 0) AS ca_prestations,
       COALESCE(SUM(montant), 0) AS ca_total,
       CAST(COALESCE(SUM(CASE WHEN NOT est_prestation THEN quantite END), 0) AS SIGNED) AS nb_pieces,
       COUNT(DISTINCT vente_id) AS nb_ventes,
       'detail' AS source
FROM v_vente_detail GROUP BY annee, mois
UNION ALL
SELECT h.annee, h.mois, h.ca_ventes, h.ca_prestations, h.ca_ventes + h.ca_prestations,
       h.nb_pieces, NULL, 'historique'
FROM historique_mensuel h
WHERE h.annee NOT IN (SELECT DISTINCT YEAR(date) FROM vente)
""",
"""
CREATE OR REPLACE VIEW v_depot_suivi AS
SELECT pv.id AS point_vente_id, pv.nom AS point_vente, pv.ville,
       CAST(COALESCE(s.pieces, 0) AS SIGNED) AS pieces_en_depot,
       COALESCE(s.valeur_net, 0) AS valeur_net_en_depot,
       dv.derniere_vente,
       COALESCE(v90.ca, 0) AS ca_90_jours,
       CAST(COALESCE(v90.pieces, 0) AS SIGNED) AS pieces_vendues_90_jours
FROM point_vente pv
LEFT JOIN (
    SELECT st.point_vente_id, SUM(st.quantite) AS pieces,
           SUM(st.quantite * COALESCE(t.prix_net, p.prix_public, 0)) AS valeur_net
    FROM v_stock st
    JOIN produit p ON p.id = st.produit_id
    LEFT JOIN tarif t ON t.point_vente_id = st.point_vente_id AND t.produit_id = st.produit_id
    WHERE st.point_vente_id IS NOT NULL GROUP BY st.point_vente_id
) s ON s.point_vente_id = pv.id
LEFT JOIN (SELECT point_vente_id, MAX(date) AS derniere_vente FROM vente GROUP BY point_vente_id) dv
       ON dv.point_vente_id = pv.id
LEFT JOIN (
    SELECT point_vente_id, SUM(montant) AS ca, SUM(CASE WHEN NOT est_prestation THEN quantite END) AS pieces
    FROM v_vente_detail WHERE date >= CURRENT_DATE - INTERVAL 90 DAY GROUP BY point_vente_id
) v90 ON v90.point_vente_id = pv.id
WHERE pv.stock_propre
""",
]

TABLES_LISIBLES = [
    "produit", "point_vente", "emplacement", "tarif", "vente", "vente_ligne", "mouvement_stock",
    "depense", "historique_mensuel", "historique_annuel",
    "v_stock", "v_vente_detail", "v_ca_mensuel", "v_depot_suivi",
]


def init_schema() -> None:
    Base.metadata.create_all(engine)
    with engine.begin() as cx:
        for vue in VUES:
            cx.execute(text(vue))
    _compte_lecture()
    with session_scope() as db:
        if not db.query(models.Emplacement).filter(models.Emplacement.point_vente_id.is_(None)).first():
            db.add(models.Emplacement(nom="Atelier"))


def _q(valeur: str) -> str:
    """Littéral SQL entre apostrophes (nom d'utilisateur, mot de passe)."""
    return "'" + valeur.replace("\\", "\\\\").replace("'", "''") + "'"


def hote_compte() -> str:
    """Hôte MariaDB du compte de l'assistant : 'localhost' pour une connexion par socket, '%' sinon."""
    from sqlalchemy.engine import make_url
    return "localhost" if "unix_socket" in make_url(settings.database_url).query else "%"


def sql_compte_lecture(db_name: str, user: str, pwd: str) -> list[str]:
    """Instructions qui créent le compte MariaDB de l'assistant : SELECT uniquement, sur les tables métier."""
    compte = f"{_q(user)}@{_q(hote_compte())}"
    ordres = [
        f"CREATE USER IF NOT EXISTS {compte} IDENTIFIED BY {_q(pwd)}",
        f"ALTER USER {compte} IDENTIFIED BY {_q(pwd)} WITH MAX_STATEMENT_TIME 10",
    ]
    ordres += [f"GRANT SELECT ON `{db_name}`.`{t}` TO {compte}" for t in TABLES_LISIBLES]
    return ordres


def _compte_lecture() -> None:
    pwd = settings.assistant_db_password
    if not pwd:
        log.warning("ASSISTANT_DB_PASSWORD absent : compte de lecture non créé, l'assistant sera désactivé.")
        return
    try:
        with engine.begin() as cx:
            db_name = cx.execute(text("SELECT DATABASE()")).scalar()
            for ordre in sql_compte_lecture(db_name, settings.assistant_db_user, pwd):
                cx.exec_driver_sql(ordre.replace("%", "%%"))
    except Exception as e:  # droits insuffisants : le compte doit alors être créé par l'administrateur
        log.warning("Compte de lecture de l'assistant non créé (%s). "
                    "Lancez « python -m atelier.schema --sql-compte-lecture » et exécutez le résultat "
                    "en tant qu'administrateur MariaDB.", e.__class__.__name__)


if __name__ == "__main__":
    import sys
    if "--sql-compte-lecture" in sys.argv:
        from sqlalchemy.engine import make_url
        nom = make_url(settings.database_url).database
        for ordre in sql_compte_lecture(nom, settings.assistant_db_user, settings.assistant_db_password or "MOT_DE_PASSE"):
            print(ordre + ";")
    else:
        init_schema()
        print("Schéma à jour.")
