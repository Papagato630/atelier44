"""Requêtes statistiques (tableau de bord et page Statistiques)."""
from datetime import date
from decimal import Decimal

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

MOIS = ["Janv.", "Févr.", "Mars", "Avr.", "Mai", "Juin", "Juil.", "Août", "Sept.", "Oct.", "Nov.", "Déc."]


def _rows(db: Session, sql: str, **params) -> list[dict]:
    return [dict(r._mapping) for r in db.execute(text(sql), params)]


def _f(x) -> float:
    return float(x or 0)


def annees_disponibles(db: Session) -> list[int]:
    return [r["annee"] for r in _rows(db, "SELECT DISTINCT annee FROM v_ca_mensuel ORDER BY annee")]


def ca_mensuel(db: Session, annees: list[int]) -> dict[int, list[float]]:
    res = {a: [0.0] * 12 for a in annees}
    if not annees:
        return res
    q = text("SELECT annee, mois, ca_total FROM v_ca_mensuel WHERE annee IN :a").bindparams(
        bindparam("a", expanding=True))
    for r in (dict(x._mapping) for x in db.execute(q, {"a": annees})):
        res[r["annee"]][r["mois"] - 1] = _f(r["ca_total"])
    return res


def kpis(db: Session, jour: date) -> dict:
    a, m = jour.year, jour.month
    r = _rows(db, """
        SELECT
          COALESCE(SUM(CASE WHEN annee = :a AND mois = :m THEN ca_total END), 0) AS ca_mois,
          COALESCE(SUM(CASE WHEN annee = :a1 AND mois = :m THEN ca_total END), 0) AS ca_mois_n1,
          COALESCE(SUM(CASE WHEN annee = :a AND mois <= :m THEN ca_total END), 0) AS ca_annee,
          COALESCE(SUM(CASE WHEN annee = :a1 AND mois <= :m THEN ca_total END), 0) AS ca_annee_n1,
          COALESCE(SUM(CASE WHEN annee = :a1 THEN ca_total END), 0) AS ca_n1_total,
          COALESCE(SUM(CASE WHEN annee = :a THEN nb_pieces END), 0) AS pieces_annee,
          COALESCE(SUM(CASE WHEN annee = :a1 AND mois <= :m THEN nb_pieces END), 0) AS pieces_annee_n1
        FROM v_ca_mensuel""", a=a, a1=a - 1, m=m)[0]
    v = _rows(db, """SELECT COUNT(DISTINCT vente_id) AS n, COALESCE(SUM(montant),0) AS ca
                     FROM v_vente_detail WHERE annee = :a""", a=a)[0]
    dep = _rows(db, "SELECT COALESCE(SUM(montant),0) AS t FROM depense WHERE EXTRACT(YEAR FROM date) = :a", a=a)[0]
    out = {k: _f(v_) for k, v_ in r.items()}
    out["panier_moyen"] = _f(v["ca"]) / v["n"] if v["n"] else 0
    out["nb_ventes"] = v["n"]
    out["depenses_annee"] = _f(dep["t"])
    out["resultat_annee"] = out["ca_annee"] - out["depenses_annee"]

    def evol(x, y):
        return None if not y else (x - y) / y * 100
    out["evol_mois"] = evol(out["ca_mois"], out["ca_mois_n1"])
    out["evol_annee"] = evol(out["ca_annee"], out["ca_annee_n1"])
    return out


def ca_par(db: Session, axe: str, annee: int, limite: int = 15) -> list[dict]:
    colonnes = {
        "type": "type_point_vente", "pdv": "point_vente", "famille": "famille",
    }
    col = colonnes[axe]
    return _rows(db, f"""
        SELECT {col} AS libelle, SUM(montant) AS ca,
               SUM(CASE WHEN NOT est_prestation THEN quantite END) AS pieces
        FROM v_vente_detail WHERE annee = :a
        GROUP BY {col} ORDER BY ca DESC LIMIT :l""", a=annee, l=limite)


def top_produits(db: Session, annee: int, limite: int = 15) -> list[dict]:
    return _rows(db, """
        SELECT famille, produit, SUM(quantite) AS pieces, SUM(montant) AS ca
        FROM v_vente_detail WHERE annee = :a AND NOT est_prestation
        GROUP BY famille, produit ORDER BY pieces DESC, ca DESC LIMIT :l""", a=annee, l=limite)


def produits_dormants(db: Session, jours: int = 120) -> list[dict]:
    """Produits en stock (atelier ou dépôt) qui ne se sont pas vendus depuis N jours."""
    return _rows(db, """
        SELECT s.famille, s.produit, SUM(s.quantite) AS en_stock, MAX(v.date) AS derniere_vente
        FROM v_stock s
        LEFT JOIN v_vente_detail v ON v.produit_id = s.produit_id
        WHERE s.quantite > 0
        GROUP BY s.famille, s.produit
        HAVING MAX(v.date) IS NULL OR MAX(v.date) < CURRENT_DATE - INTERVAL :j DAY
        ORDER BY en_stock DESC LIMIT 20""", j=jours)


def alertes_stock_atelier(db: Session) -> list[dict]:
    return _rows(db, """
        SELECT p.id, p.famille, p.nom AS produit, p.seuil_alerte,
               COALESCE(s.quantite, 0) AS quantite
        FROM produit p
        LEFT JOIN v_stock s ON s.produit_id = p.id AND s.point_vente_id IS NULL
        WHERE p.actif AND p.seuil_alerte > 0 AND COALESCE(s.quantite, 0) <= p.seuil_alerte
        ORDER BY COALESCE(s.quantite, 0) - p.seuil_alerte, p.famille, p.nom""")


def depots_a_visiter(db: Session, jours: int = 45) -> list[dict]:
    return _rows(db, """
        SELECT * FROM v_depot_suivi
        WHERE pieces_en_depot > 0 AND (derniere_vente IS NULL OR derniere_vente < CURRENT_DATE - INTERVAL :j DAY)
        ORDER BY derniere_vente IS NOT NULL, derniere_vente""", j=jours)


def depots(db: Session) -> list[dict]:
    return _rows(db, "SELECT * FROM v_depot_suivi ORDER BY point_vente")


def evenements(db: Session, annee: int) -> list[dict]:
    """Rentabilité des salons / marchés : CA - frais rattachés."""
    return _rows(db, """
        SELECT pv.nom, MIN(v.date) AS date,
               COALESCE(SUM(v.montant), 0) AS ca,
               COALESCE(SUM(CASE WHEN NOT v.est_prestation THEN v.quantite END), 0) AS pieces,
               COALESCE((SELECT SUM(d.montant) FROM depense d
                         WHERE d.point_vente_id = pv.id AND EXTRACT(YEAR FROM d.date) = :a), 0) AS frais
        FROM point_vente pv
        JOIN v_vente_detail v ON v.point_vente_id = pv.id AND v.annee = :a
        WHERE pv.type = 'evenement'
        GROUP BY pv.id, pv.nom ORDER BY date""", a=annee)


def depenses_par_categorie(db: Session, annee: int) -> list[dict]:
    return _rows(db, """SELECT categorie AS libelle, SUM(montant) AS total FROM depense
                        WHERE EXTRACT(YEAR FROM date) = :a GROUP BY categorie ORDER BY total DESC""", a=annee)


def historique_annuel(db: Session) -> list[dict]:
    """CA, charges et pièces par année (années détaillées + historique Excel)."""
    return _rows(db, """
        WITH ca AS (SELECT annee, SUM(ca_total) AS ca, SUM(nb_pieces) AS pieces FROM v_ca_mensuel GROUP BY annee),
             dep AS (SELECT YEAR(date) AS annee, SUM(montant) AS charges,
                            SUM(CASE WHEN categorie = 'URSSAF' THEN montant END) AS urssaf
                     FROM depense GROUP BY YEAR(date)),
             an AS (SELECT annee FROM ca UNION SELECT annee FROM historique_annuel)
        SELECT an.annee,
               COALESCE(ca.ca, h.ca) AS ca,
               COALESCE(dep.charges, h.charges) AS charges,
               COALESCE(dep.urssaf, h.urssaf) AS urssaf,
               COALESCE(ca.pieces, h.nb_pieces) AS pieces
        FROM an
        LEFT JOIN ca ON ca.annee = an.annee
        LEFT JOIN historique_annuel h ON h.annee = an.annee
        LEFT JOIN dep ON dep.annee = an.annee
        ORDER BY an.annee""")


def to_json(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        out.append({k: (float(v) if isinstance(v, Decimal) else (v.isoformat() if isinstance(v, date) else v))
                    for k, v in r.items()})
    return out
