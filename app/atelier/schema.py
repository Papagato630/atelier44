"""Création du schéma, des vues d'analyse et du rôle en lecture seule de l'assistant."""
import logging

from sqlalchemy import text

from .config import settings
from .db import Base, engine, session_scope
from . import models  # noqa: F401  (enregistre les tables)

log = logging.getLogger(__name__)

VUES = """
CREATE OR REPLACE VIEW v_stock AS
SELECT e.id AS emplacement_id, e.nom AS emplacement, e.point_vente_id,
       p.id AS produit_id, p.famille, p.nom AS produit, SUM(m.q)::int AS quantite
FROM (
    SELECT destination_id AS emp, produit_id, quantite AS q FROM mouvement_stock WHERE destination_id IS NOT NULL
    UNION ALL
    SELECT source_id, produit_id, -quantite FROM mouvement_stock WHERE source_id IS NOT NULL
) m
JOIN emplacement e ON e.id = m.emp
JOIN produit p ON p.id = m.produit_id
GROUP BY e.id, e.nom, e.point_vente_id, p.id, p.famille, p.nom
HAVING SUM(m.q) <> 0;

CREATE OR REPLACE VIEW v_vente_detail AS
SELECT v.id AS vente_id, v.date,
       EXTRACT(YEAR FROM v.date)::int AS annee, EXTRACT(MONTH FROM v.date)::int AS mois,
       pv.id AS point_vente_id, pv.nom AS point_vente, pv.type AS type_point_vente, pv.ville,
       v.client, v.origine, v.paiement, v.encaisse,
       l.id AS ligne_id, l.produit_id,
       COALESCE(p.famille, CASE WHEN l.est_prestation THEN 'PRESTATION' ELSE 'DIVERS' END) AS famille,
       COALESCE(p.nom, l.libelle) AS produit,
       l.est_prestation, l.quantite, l.prix_unitaire, l.montant
FROM vente v
JOIN point_vente pv ON pv.id = v.point_vente_id
JOIN vente_ligne l ON l.vente_id = v.id
LEFT JOIN produit p ON p.id = l.produit_id;

CREATE OR REPLACE VIEW v_ca_mensuel AS
WITH detail AS (
    SELECT annee, mois,
           COALESCE(SUM(montant) FILTER (WHERE NOT est_prestation), 0) AS ca_ventes,
           COALESCE(SUM(montant) FILTER (WHERE est_prestation), 0) AS ca_prestations,
           COALESCE(SUM(quantite) FILTER (WHERE NOT est_prestation), 0)::int AS nb_pieces,
           COUNT(DISTINCT vente_id)::int AS nb_ventes
    FROM v_vente_detail GROUP BY annee, mois
)
SELECT annee, mois, ca_ventes, ca_prestations, ca_ventes + ca_prestations AS ca_total,
       nb_pieces, nb_ventes, 'detail'::text AS source
FROM detail
UNION ALL
SELECT h.annee, h.mois, h.ca_ventes, h.ca_prestations, h.ca_ventes + h.ca_prestations,
       h.nb_pieces, NULL::int, 'historique'::text
FROM historique_mensuel h
WHERE h.annee NOT IN (SELECT DISTINCT annee FROM detail);

CREATE OR REPLACE VIEW v_depot_suivi AS
SELECT pv.id AS point_vente_id, pv.nom AS point_vente, pv.ville,
       COALESCE(s.pieces, 0) AS pieces_en_depot,
       COALESCE(s.valeur_net, 0) AS valeur_net_en_depot,
       dv.derniere_vente,
       COALESCE(v90.ca, 0) AS ca_90_jours,
       COALESCE(v90.pieces, 0) AS pieces_vendues_90_jours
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
    SELECT point_vente_id, SUM(montant) AS ca, SUM(quantite) FILTER (WHERE NOT est_prestation) AS pieces
    FROM v_vente_detail WHERE date >= CURRENT_DATE - 90 GROUP BY point_vente_id
) v90 ON v90.point_vente_id = pv.id
WHERE pv.stock_propre;
"""

TABLES_LISIBLES = [
    "produit", "point_vente", "emplacement", "tarif", "vente", "vente_ligne", "mouvement_stock",
    "depense", "historique_mensuel", "historique_annuel",
    "v_stock", "v_vente_detail", "v_ca_mensuel", "v_depot_suivi",
]


def init_schema() -> None:
    Base.metadata.create_all(engine)
    with engine.begin() as cx:
        cx.execute(text(VUES))
        _role_lecture(cx)
    with session_scope() as db:
        if not db.query(models.Emplacement).filter(models.Emplacement.point_vente_id.is_(None)).first():
            db.add(models.Emplacement(nom="Atelier"))


def _role_lecture(cx) -> None:
    """Rôle PostgreSQL dédié à l'assistant : SELECT uniquement, sur les tables métier."""
    pwd = settings.assistant_db_password
    user = settings.assistant_db_user
    if not pwd:
        log.warning("ASSISTANT_DB_PASSWORD absent : rôle de lecture non créé, l'assistant sera désactivé.")
        return
    exists = cx.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :u"), {"u": user}).scalar()
    q_user = '"' + user.replace('"', '""') + '"'
    q_pwd = "'" + pwd.replace("'", "''") + "'"
    if exists:
        cx.execute(text(f"ALTER ROLE {q_user} WITH LOGIN PASSWORD {q_pwd} NOSUPERUSER NOCREATEDB NOCREATEROLE"))
    else:
        cx.execute(text(f"CREATE ROLE {q_user} WITH LOGIN PASSWORD {q_pwd} NOSUPERUSER NOCREATEDB NOCREATEROLE"))
    db_name = cx.execute(text("SELECT current_database()")).scalar()
    cx.execute(text(f'GRANT CONNECT ON DATABASE "{db_name}" TO {q_user}'))
    cx.execute(text(f"GRANT USAGE ON SCHEMA public TO {q_user}"))
    cx.execute(text(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {q_user}"))
    for t in TABLES_LISIBLES:
        cx.execute(text(f"GRANT SELECT ON {t} TO {q_user}"))
    cx.execute(text(f"ALTER ROLE {q_user} SET statement_timeout = '10s'"))
    cx.execute(text(f"ALTER ROLE {q_user} SET default_transaction_read_only = on"))
