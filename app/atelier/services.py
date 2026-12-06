"""Règles métier : ventes, mouvements de stock, prix proposés.

Toute écriture passe par ici pour garantir qu'une saisie unique met à jour
ventes ET stock de façon cohérente.
"""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .models import (
    Emplacement, MouvementStock, PointVente, Produit, Tarif, Vente, VenteLigne,
)


class ErreurMetier(ValueError):
    pass


def d2(x) -> Decimal:
    return Decimal(str(x or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------- emplacements
def atelier(db: Session) -> Emplacement:
    e = db.scalar(select(Emplacement).where(Emplacement.point_vente_id.is_(None)))
    if e is None:
        e = Emplacement(nom="Atelier")
        db.add(e)
        db.flush()
    return e


def emplacement_pdv(db: Session, pdv: PointVente) -> Emplacement:
    """Emplacement de stock d'un point de vente (créé à la demande)."""
    e = db.scalar(select(Emplacement).where(Emplacement.point_vente_id == pdv.id))
    if e is None:
        e = Emplacement(nom=pdv.nom, point_vente_id=pdv.id)
        db.add(e)
        db.flush()
    elif e.nom != pdv.nom:
        e.nom = pdv.nom
    return e


def emplacement_source_vente(db: Session, pdv: PointVente) -> Emplacement:
    """D'où sortent les pièces vendues : le dépôt du point de vente s'il a son propre stock, sinon l'atelier."""
    return emplacement_pdv(db, pdv) if pdv.stock_propre else atelier(db)


def stock(db: Session, emplacement_id: int | None = None) -> dict[tuple[int, int], int]:
    """{(emplacement_id, produit_id): quantité}"""
    q = "SELECT emplacement_id, produit_id, quantite FROM v_stock"
    params = {}
    if emplacement_id is not None:
        q += " WHERE emplacement_id = :e"
        params["e"] = emplacement_id
    return {(r[0], r[1]): r[2] for r in db.execute(text(q), params)}


def stock_emplacement(db: Session, emplacement_id: int) -> dict[int, int]:
    return {p: q for (_, p), q in stock(db, emplacement_id).items()}


# ---------------------------------------------------------------- prix
def prix_proposes(db: Session, pdv: PointVente) -> dict[int, Decimal | None]:
    """Prix unitaire proposé à la saisie pour chaque produit, selon le point de vente.

    - dépôt-vente / revendeur / pro : le prix NET qui revient à l'atelier (tarif du point de vente),
      à défaut le prix public ;
    - vente directe / salon / en ligne : le prix public (tarif du point de vente s'il existe,
      sinon prix catalogue + majoration éventuelle, ex. +4 € sur Wix).
    """
    tarifs = {t.produit_id: t for t in db.scalars(select(Tarif).where(Tarif.point_vente_id == pdv.id))}
    net = pdv.type in ("depot", "revendeur", "pro")
    res: dict[int, Decimal | None] = {}
    for p in db.scalars(select(Produit)):
        t = tarifs.get(p.id)
        if t and net and t.prix_net is not None:
            res[p.id] = t.prix_net
        elif t and t.prix_public is not None:
            res[p.id] = t.prix_public
        elif p.prix_public is not None:
            res[p.id] = d2(p.prix_public + (pdv.majoration or 0))
        else:
            res[p.id] = None
    return res


# ---------------------------------------------------------------- mouvements
def mouvement(db: Session, *, jour: date, type: str, produit_id: int, quantite: int,
              source: Emplacement | None, destination: Emplacement | None,
              note: str | None = None, vente_ligne: VenteLigne | None = None) -> MouvementStock | None:
    quantite = int(quantite or 0)
    if quantite == 0:
        return None
    if quantite < 0:  # on inverse le sens plutôt que de stocker une quantité négative
        source, destination, quantite = destination, source, -quantite
    m = MouvementStock(date=jour, type=type, produit_id=produit_id, quantite=quantite,
                       source_id=source.id if source else None,
                       destination_id=destination.id if destination else None,
                       note=note)
    if vente_ligne is not None:
        m.vente_ligne_id = vente_ligne.id
    db.add(m)
    return m


def production(db: Session, jour: date, quantites: dict[int, int], note: str | None = None) -> int:
    at = atelier(db)
    n = 0
    for pid, q in quantites.items():
        if mouvement(db, jour=jour, type="production", produit_id=pid, quantite=q,
                     source=None, destination=at, note=note):
            n += 1
    return n


def transfert(db: Session, jour: date, source: Emplacement, destination: Emplacement,
              quantites: dict[int, int], type: str = "depot", note: str | None = None) -> int:
    n = 0
    for pid, q in quantites.items():
        if mouvement(db, jour=jour, type=type, produit_id=pid, quantite=q,
                     source=source, destination=destination, note=note):
            n += 1
    return n


def inventaire(db: Session, emplacement: Emplacement, jour: date, comptes: dict[int, int],
               note: str | None = None) -> int:
    """Aligne le stock théorique sur le comptage réel (crée des mouvements d'ajustement)."""
    actuel = stock_emplacement(db, emplacement.id)
    n = 0
    for pid, compte in comptes.items():
        ecart = int(compte) - actuel.get(pid, 0)
        if mouvement(db, jour=jour, type="inventaire", produit_id=pid, quantite=ecart,
                     source=None, destination=emplacement, note=note or "Inventaire"):
            n += 1
    return n


# ---------------------------------------------------------------- ventes
def enregistrer_vente(db: Session, data: dict, vente: Vente | None = None) -> Vente:
    """Crée (ou remplace) une vente et génère les sorties de stock.

    data = {date, point_vente_id, client, paiement, encaisse, note, origine,
            lignes: [{produit_id, libelle, quantite, prix_unitaire, est_prestation}]}
    """
    pdv = db.get(PointVente, int(data["point_vente_id"]))
    if pdv is None:
        raise ErreurMetier("Point de vente inconnu")
    lignes = [l for l in data.get("lignes", []) if int(l.get("quantite") or 0) != 0]
    if not lignes:
        raise ErreurMetier("La vente ne contient aucune ligne")

    if vente is None:
        vente = Vente(origine=data.get("origine", "saisie"))
        db.add(vente)
    else:
        vente.lignes.clear()  # les mouvements liés partent en cascade
        db.flush()
    vente.date = data["date"]
    vente.point_vente_id = pdv.id
    vente.client = (data.get("client") or "").strip() or None
    vente.paiement = data.get("paiement") or None
    vente.encaisse = bool(data.get("encaisse", True))
    vente.note = (data.get("note") or "").strip() or None
    db.flush()

    source = emplacement_source_vente(db, pdv)
    avec_stock = data.get("mouvements_stock", True)
    for l in lignes:
        prest = bool(l.get("est_prestation"))
        pid = None if prest else (int(l["produit_id"]) if l.get("produit_id") else None)
        if not prest and pid is None and not l.get("libelle"):
            raise ErreurMetier("Chaque ligne doit avoir un produit ou un libellé")
        qte = int(l.get("quantite") or 1)
        pu = d2(l.get("prix_unitaire"))
        montant = d2(l["montant"]) if l.get("montant") not in (None, "") else d2(pu * qte)
        ligne = VenteLigne(produit_id=pid, libelle=(l.get("libelle") or None), quantite=qte,
                           prix_unitaire=pu, montant=montant, est_prestation=prest)
        vente.lignes.append(ligne)
        db.flush()
        if avec_stock and pid is not None:
            mouvement(db, jour=vente.date, type="vente", produit_id=pid, quantite=qte,
                      source=source, destination=None, vente_ligne=ligne)
    db.flush()
    return vente


def releve_depot(db: Session, pdv: PointVente, jour: date, items: list[dict],
                 paiement: str | None = None, encaisse: bool = False, note: str | None = None) -> dict:
    """Passage chez un dépôt-vente, en une seule saisie :
    ventes constatées + réassort depuis l'atelier + reprises.

    items = [{produit_id, vendus, reassort, retour, prix_unitaire?}]
    """
    if not pdv.stock_propre:
        raise ErreurMetier("Ce point de vente n'a pas de stock en dépôt")
    prix = prix_proposes(db, pdv)
    dep, at = emplacement_pdv(db, pdv), atelier(db)
    lignes, n_reassort, n_retour = [], 0, 0
    for it in items:
        pid = int(it["produit_id"])
        vendus = int(it.get("vendus") or 0)
        if vendus:
            pu = it.get("prix_unitaire")
            pu = d2(pu) if pu not in (None, "") else (prix.get(pid) or Decimal("0"))
            lignes.append({"produit_id": pid, "quantite": vendus, "prix_unitaire": pu})
        n_reassort += int(it.get("reassort") or 0)
        mouvement(db, jour=jour, type="depot", produit_id=pid, quantite=int(it.get("reassort") or 0),
                  source=at, destination=dep, note=note)
        n_retour += int(it.get("retour") or 0)
        mouvement(db, jour=jour, type="retour", produit_id=pid, quantite=int(it.get("retour") or 0),
                  source=dep, destination=at, note=note)
    vente = None
    if lignes:
        vente = enregistrer_vente(db, {
            "date": jour, "point_vente_id": pdv.id, "paiement": paiement, "encaisse": encaisse,
            "note": note, "origine": "releve", "lignes": lignes,
        })
    db.flush()
    return {"vente": vente, "reassort": n_reassort, "retour": n_retour}


def supprimer_vente(db: Session, vente: Vente) -> None:
    db.delete(vente)  # lignes et mouvements de stock supprimés en cascade
    db.flush()
