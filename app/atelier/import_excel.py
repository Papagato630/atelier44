"""Reprise des données du fichier Excel « VENTE ET STOCK 2026 ».

Usage :  python -m atelier.import_excel chemin/VENTE_ET_STOCK_2026.xlsx [--reset] [--date-stock AAAA-MM-JJ]

Ce qui est repris :
- catalogue produits (colonnes de « 2026 SUIVI CA ») et prix publics ;
- points de vente (dépôts de « STOCK ACTIVITE », salons, clients pro, vente directe, Wix) et leurs tarifs (NET / PV) ;
- toutes les ventes 2026, ligne par ligne (montants exacts ; quantités par produit déduites des formules
  ou du prix quand elles ne sont pas explicites) ;
- le stock actuel de chaque dépôt (solde de décembre de « STOCK ACTIVITE »), comme inventaire initial ;
- les dépenses 2026 (fournisseurs, URSSAF, emplacements de salon, loyer du dépôt LDV) ;
- l'historique mensuel 2024-2025 (« EVOLUTION ») et le récapitulatif annuel 2023-2025.
Le stock de l'atelier n'est pas repris (pas de donnée fiable) : faites un inventaire après l'import.
"""
import argparse
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

import openpyxl
from openpyxl.utils import column_index_from_string as col
from sqlalchemy import text

from . import services
from .db import session_scope
from .models import (
    Depense, HistoriqueAnnuel, HistoriqueMensuel, PointVente, Produit, Tarif,
)
from .schema import init_schema

# ------------------------------------------------------------------ catalogue
# colonne de « 2026 SUIVI CA » -> (famille, modèle, prix public)
CATALOGUE = {
    "N": ("ESSENTIEL", "N°1", 15), "O": ("ESSENTIEL", "N°2 – tote bag", 15),
    "P": ("ESSENTIEL", "N°3 – cabas", 15), "Q": ("ESSENTIEL", "N°4 – XXL", 18),
    "R": ("BESACE", "Besace", 25),
    "S": ("TOTE BAG", "Mini", 15), "T": ("TOTE BAG", "Midi", 20), "U": ("TOTE BAG", "Maxi", 25),
    "V": ("CABAS RENFORCÉ", "Mini", 24), "W": ("CABAS RENFORCÉ", "Midi", 29), "X": ("CABAS RENFORCÉ", "Maxi", 34),
    "Y": ("ORIGAMI", "Midi", 25), "Z": ("ORIGAMI", "Maxi", 30),
    "AA": ("PLOUF", "Aumônière", 12), "AB": ("PLOUF", "Carré zippé", 5), "AC": ("PLOUF", "Pochon", 12),
    "AD": ("PLOUF", "Pochette savon à rabat", 7), "AE": ("PLOUF", "Pochette savon", 7),
    "AF": ("PLOUF", "Pochette brosse à dents", 7), "AG": ("PLOUF", "Petite trousse", 12),
    "AH": ("PLOUF", "Grande trousse", 14), "AI": ("PLOUF", "Trousse zippée", 16),
    "AJ": ("SAKATOU", "Lunch bag pochon", 18), "AK": ("SAKATOU", "Lunch bag cabas", 18),
    "AL": ("SAKATOU", "Nappe", 15), "AM": ("SAKATOU", "Trousse HE 6 flacons", 14),
    "AN": ("SAKATOU", "Trousse HE 12 flacons", 16), "AO": ("SAKATOU", "Sac à vin", 10),
    "AP": ("SAKATOU", "Sac à vin ×3", 14), "AQ": ("SAKATOU", "Sac à vin", 10),
    "AR": ("SAKATOU", "Sac à bière ×3", 8), "AS": ("SAKATOU", "Sac à BIB", 12),
    "AT": ("SAKATOU", "Pochette à livre", 18), "AU": ("SAKATOU", "Pochette tablette", 40),
    "AV": ("SAKATOU", "Aumônière", 10),
    "AW": ("SAC À PAIN", "Baguette", 14), "AX": ("SAC À PAIN", "Big baguette", 16),
    "AY": ("SAC À PAIN", "Petit pain", 12), "AZ": ("SAC À PAIN", "Pain", 14), "BA": ("SAC À PAIN", "Miche", 16),
    "BB": ("SPÉCIAL", "Création personnalisée", None),
    "BC": ("JPES", "Pochon", 15), "BD": ("JPES", "Pochon grand", 5), "BE": ("JPES", "Pochon petit", 5),
    "BF": ("BASIC", "N°1", 35), "BG": ("BASIC", "N°2", 45), "BH": ("BASIC", "N°3", 50), "BI": ("BASIC", "N°4", 50),
    "BJ": ("ACCESSOIRES", "JPES", 3), "BK": ("ACCESSOIRES", "Botte", 8), "BL": ("ACCESSOIRES", "Berlingot", 3),
    "BM": ("ACCESSOIRES", "Chouchou", 4), "BN": ("ACCESSOIRES", "Petit cadeau", 5),
    "BO": ("ACCESSOIRES", "Petit cadeau", 5),
    "BP": ("BANANE", "Baby", 30), "BQ": ("BANANE", "Mini", 45), "BR": ("BANANE", "Midi", 50), "BS": ("BANANE", "Maxi", 55),
    "BT": ("BASIC R/V", "N°1", 40), "BU": ("BASIC R/V", "N°2", 50), "BV": ("BASIC R/V", "N°3", 60),
    "BW": ("BASIC R/V", "N°4", 60),
    "BX": ("SAC PREMIUM", "Midi", 60), "BY": ("SAC PREMIUM", "Maxi", 65),
    "BZ": ("VOYAGE", "Timo", 100), "CA": ("TROUSSE", "Inès", 30),
    "CB": ("POCHETTE", "Midi", 40), "CC": ("POCHETTE", "Mini", 40),
    "CD": ("VÊTEMENT", "Haut", 40),
    "CF": ("SNOOD", "Adulte", 20), "CG": ("SNOOD", "Enfant", 12),
}
PRODUITS_SUPPLEMENTAIRES = [
    ("SAKATOU", "Sac à vin Noël", 10), ("SAKATOU", "Sac à bière Noël", 12),
    ("SAKATOU", "Pochette à BD", 18), ("SAKATOU", "Sac traiteur", 15), ("TOTE BAG", "Personnalisé", None),
]
# libellé dans « STOCK ACTIVITE » -> (famille, modèle)
PRODUITS_DEPOT = {
    "sac a vin": ("SAKATOU", "Sac à vin"), "sac a vin*3": ("SAKATOU", "Sac à vin ×3"),
    "sac a bib": ("SAKATOU", "Sac à BIB"), "sac a vin noel": ("SAKATOU", "Sac à vin Noël"),
    "sac a biere*3": ("SAKATOU", "Sac à bière ×3"), "sac a biere noel": ("SAKATOU", "Sac à bière Noël"),
    "baguette": ("SAC À PAIN", "Baguette"), "big baguette": ("SAC À PAIN", "Big baguette"),
    "miche": ("SAC À PAIN", "Miche"), "petit modele": ("SAC À PAIN", "Petit pain"),
    "grand modele": ("SAC À PAIN", "Pain"), "6 he": ("SAKATOU", "Trousse HE 6 flacons"),
    "12 he": ("SAKATOU", "Trousse HE 12 flacons"), "nappe": ("SAKATOU", "Nappe"),
    "pochette a livre": ("SAKATOU", "Pochette à livre"), "poch. a livre": ("SAKATOU", "Pochette à livre"),
    "poch. a livre bd": ("SAKATOU", "Pochette à BD"), "tb personnalise": ("TOTE BAG", "Personnalisé"),
    "grnde trousse": ("PLOUF", "Grande trousse"), "petite trousse": ("PLOUF", "Petite trousse"),
    "savon rabat": ("PLOUF", "Pochette savon à rabat"), "savon": ("PLOUF", "Pochette savon"),
    "brosse a dentes": ("PLOUF", "Pochette brosse à dents"), "cabas xxl": ("ESSENTIEL", "N°4 – XXL"),
    "cabas basic 3": ("ESSENTIEL", "N°3 – cabas"), "sac traiteur": ("SAKATOU", "Sac traiteur"),
    "tote bag": ("TOTE BAG", "Mini"), "cabas": ("CABAS RENFORCÉ", "Mini"),
}

# ------------------------------------------------------------------ points de vente
# nom dans « STOCK ACTIVITE » -> (nom affiché, ville)
DEPOTS = {
    "ART DE VIE": ("Art de Vivre", None), "BOUTIQUE ALEXINE": ("Boutique Alexine", None),
    "CONQUE SOULIERE": ("Conque Soulière", None), "JODIE": ("Jodie", None),
    "LA BARDANE": ("La Bardane", None), "DIDI": ("Didi", None), "OLIVERSION": ("Oliversion", None),
    "LA PIPILETTE": ("La Pipilette", None), "LA TABLE DE MARGOT": ("La Table de Margot", None),
    "LA VAUGINOISE": ("La Vauginoise", None), "LE BOCAL": ("Le Bocal Cucuronnais", "Cucuron"),
    "LE PANIER EN LUBERON": ("Le Panier en Luberon", None), "LUB PAYSAN": ("Le Luberon Paysan", None),
    "NATUREL LUBERON": ("Au Naturel Luberon", None), "RUMEUR DES CRETES": ("La Rumeur des Crêtes", None),
    "SESAME": ("Sésame", None), "SPAR CADENET": ("SPAR Cadenet", "Cadenet"),
    "SUPER U PUYVERT": ("Super U Puyvert", "Puyvert"), "VIGNARES": ("Vignares", None),
}
AUTRES_PDV = [
    # (nom, type, ville, stock_propre, majoration)
    ("Lo Depaus Venda (LDV)", "depot", "Cucuron", True, 0),
    ("Mathias (coiffeur)", "depot", None, False, 0),
    ("JEM", "evenement", "Cucuron", False, 0),
    ("Salon WE Girls", "evenement", "Cucuron", False, 0),
    ("Salon Bien-être", "evenement", "Puyvert", False, 0),
    ("Salon Girls Business", "evenement", "La Tour-d'Aigues", False, 0),
    ("La Chinerie", "revendeur", None, False, 0),
    ("Logiq Système", "pro", None, False, 0),
    ("Vente directe", "direct", None, False, 0),
    ("Site Wix", "en_ligne", None, False, 4),
]
# mot-clé dans le libellé client de « 2026 SUIVI CA » -> point de vente
CLIENTS = [
    ("bardane", "La Bardane"), ("ldv", "Lo Depaus Venda (LDV)"), ("depaus", "Lo Depaus Venda (LDV)"),
    ("bocal", "Le Bocal Cucuronnais"), ("panier en luberon", "Le Panier en Luberon"),
    ("super u", "Super U Puyvert"), ("luberon paysan", "Le Luberon Paysan"), ("pipilette", "La Pipilette"),
    ("rumeur", "La Rumeur des Crêtes"), ("spar", "SPAR Cadenet"), ("sesame", "Sésame"),
    ("naturel luberon", "Au Naturel Luberon"), ("oliversion", "Oliversion"), ("vauginoise", "La Vauginoise"),
    ("art de viv", "Art de Vivre"), ("jodie", "Jodie"), ("jem", "JEM"), ("salon bien", "Salon Bien-être"),
    ("girls business", "Salon Girls Business"), ("we girls", "Salon WE Girls"), ("chinerie", "La Chinerie"),
    ("logiq", "Logiq Système"), ("mathias", "Mathias (coiffeur)"),
]
MOIS_EXCEL = {"JANVIER": 1, "FEVRIER": 2, "MARS": 3, "AVRIL": 4, "MAI": 5, "JUIN": 6, "JUILLET": 7,
              "AOUT": 8, "SEPT": 9, "OCTO": 10, "NOVEM": 11, "DECEM": 12, "OCT": 10, "NOV": 11, "DEC": 12}


def norm(s) -> str:
    s = unicodedata.normalize("NFD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


def mois_de(libelle) -> int | None:
    m = re.match(r"[A-Za-z]+", norm(libelle).upper().replace(" ", ""))
    return MOIS_EXCEL.get(m.group(0)) if m else None


def qte_depuis_formule(f, prix_ref=None) -> int | None:
    """Nombre de pièces d'après la formule de la cellule.

    « =3*7 » -> 3 ; « =15+10 » -> 2 ; « =12*8+4 » -> 13 ; « =13-2.6 » -> 1.
    Pour un produit a*b, la quantité est le facteur entier dont l'autre facteur est le plus
    proche du prix de référence (« =19*3 » pour un article à 3 € -> 19 pièces).
    """
    if not isinstance(f, str) or not f.startswith("="):
        return None
    total = 0
    for terme in f[1:].split("+"):
        terme = terme.split("-")[0].strip()
        if not terme:
            continue
        if "*" in terme:
            a, b = (float(x) for x in terme.split("*")[:2])
            candidats = [(q, p) for q, p in ((a, b), (b, a)) if q.is_integer() and q > 0]
            if not candidats:
                total += 1
            elif prix_ref:
                total += int(min(candidats, key=lambda c: abs(c[1] - float(prix_ref)))[0])
            else:
                total += int(candidats[0][0])
        else:
            total += 1
    return total or None


class Import:
    def __init__(self, db, wb_val, wb_form, date_stock: date):
        self.db, self.wv, self.wf, self.date_stock = db, wb_val, wb_form, date_stock
        self.produits: dict[tuple[str, str], Produit] = {}
        self.pdv: dict[str, PointVente] = {}
        self.rapport: list[str] = []

    # -------------------------------------------------------------- référentiels
    def produit(self, famille, nom, prix=None) -> Produit:
        cle = (famille, nom)
        if cle not in self.produits:
            p = Produit(famille=famille, nom=nom, prix_public=Decimal(str(prix)) if prix is not None else None,
                        ordre=len(self.produits) * 10)
            self.db.add(p)
            self.db.flush()
            self.produits[cle] = p
        return self.produits[cle]

    def charger_catalogue(self):
        for fam, nom, prix in CATALOGUE.values():
            self.produit(fam, nom, prix)
        for fam, nom, prix in PRODUITS_SUPPLEMENTAIRES:
            self.produit(fam, nom, prix)
        # produits jamais vendus en 2026 et sans stock -> laissés actifs (à désactiver au besoin)

    def point_vente(self, nom, type_="depot", ville=None, stock_propre=True, majoration=0) -> PointVente:
        if nom not in self.pdv:
            p = PointVente(nom=nom, type=type_, ville=ville, stock_propre=stock_propre,
                           majoration=Decimal(str(majoration)), actif=True)
            self.db.add(p)
            self.db.flush()
            if stock_propre:
                services.emplacement_pdv(self.db, p)
            self.pdv[nom] = p
        return self.pdv[nom]

    def charger_depots(self):
        ws = self.wv["STOCK ACTIVITE"]
        courant = None
        stocks = defaultdict(int)
        for r in range(3, 125):
            a, b = ws.cell(r, 1).value, ws.cell(r, 2).value
            if a and b is None and ws.cell(r, 5).value is None:
                nom, ville = DEPOTS.get(a.strip(), (a.strip().title(), None))
                courant = self.point_vente(nom, "depot", ville, True)
                continue
            if not a or courant is None:
                continue
            cle = PRODUITS_DEPOT.get(norm(a).rstrip(" ."), None) or PRODUITS_DEPOT.get(norm(a))
            if cle is None:
                self.rapport.append(f"Produit de dépôt non reconnu : {courant.nom} / {a}")
                continue
            p = self.produit(*cle)
            net, pv = ws.cell(r, 2).value, ws.cell(r, 3).value
            t = self.db.get(Tarif, (courant.id, p.id))
            if t is None:
                t = Tarif(point_vente_id=courant.id, produit_id=p.id)
                self.db.add(t)
            if isinstance(net, (int, float)):
                t.prix_net = Decimal(str(net))
            if isinstance(pv, (int, float)):
                t.prix_public = Decimal(str(pv))
            solde = ws.cell(r, col("AO")).value
            if isinstance(solde, (int, float)) and solde > 0:
                stocks[(courant.id, p.id)] += int(solde)
        self.db.flush()
        # stock initial des dépôts = inventaire à la date d'import
        n = 0
        for (pid_pdv, pid), q in stocks.items():
            em = services.emplacement_pdv(self.db, self.db.get(PointVente, pid_pdv))
            services.mouvement(self.db, jour=self.date_stock, type="inventaire", produit_id=pid, quantite=q,
                               source=None, destination=em, note="Stock repris du fichier Excel")
            n += q
        self.rapport.append(f"Stock initial des dépôts : {n} pièces réparties sur {len(stocks)} lignes.")

    def charger_autres_pdv(self):
        for nom, type_, ville, sp, maj in AUTRES_PDV:
            self.point_vente(nom, type_, ville, sp, maj)

    # -------------------------------------------------------------- ventes 2026
    def pdv_du_client(self, libelle: str, wix: bool) -> PointVente:
        n = norm(libelle)
        if wix:
            return self.pdv["Site Wix"]
        for cle, nom in CLIENTS:
            if cle in n:
                return self.pdv[nom]
        return self.pdv["Vente directe"]

    def charger_ventes(self):
        wv, wf = self.wv["2026 SUIVI CA"], self.wf["2026 SUIVI CA"]
        colonnes = [(c, col(c)) for c in CATALOGUE]
        prix_ref = {c: (CATALOGUE[c][2]) for c in CATALOGUE}
        # bornes des blocs mensuels (ligne « JANVIER », « FEVRIER »… en colonne C)
        fins = {}
        for r in range(9, 150):
            m = mois_de(wv.cell(r, 3).value) if wv.cell(r, 3).value else None
            if m:
                fins[r] = m
        debut, totaux, nb, ecarts_qte = 9, defaultdict(Decimal), 0, 0
        for fin, mois in sorted(fins.items()):
            derniere_date = date(2026, mois, 1)
            for r in range(debut, fin):
                client = wv.cell(r, col("H")).value
                if not client or str(client).strip().upper() == "URSSAF":
                    continue
                client = str(client).strip()
                d = wv.cell(r, col("I")).value
                note = None
                if isinstance(d, datetime):
                    d = d.date()
                    if d.year != 2026 or d.month != mois:
                        note = f"Date d'origine dans le fichier : {d.strftime('%d/%m/%Y')}"
                        d = date(2026, mois, 1)
                else:
                    d = derniere_date
                derniere_date = d
                wix = bool(wv.cell(r, col("M")).value)
                pdv = self.pdv_du_client(client, wix)
                presta = wv.cell(r, col("J")).value
                if isinstance(presta, str) and presta.strip():
                    note = ((note + " · ") if note else "") + presta.strip()
                prix_pdv = services.prix_proposes(self.db, pdv)

                lignes = []
                for c, ci in colonnes:
                    v = wv.cell(r, ci).value
                    if not isinstance(v, (int, float)) or v == 0:
                        continue
                    fam, nom, _ = CATALOGUE[c]
                    p = self.produits[(fam, nom)]
                    ref = prix_pdv.get(p.id) or prix_ref.get(c)
                    q = qte_depuis_formule(wf.cell(r, ci).value, ref)
                    estime = q is None
                    if q is None:
                        q = max(1, round(float(v) / float(ref))) if ref else 1
                    lignes.append({"produit_id": p.id, "quantite": q, "montant": round(float(v), 2), "estime": estime})
                # cohérence avec le nombre de pièces de la ligne (colonnes L / M)
                nb_pieces = sum(int(x) for x in (wv.cell(r, col("L")).value, wv.cell(r, col("M")).value)
                                if isinstance(x, (int, float)))
                if lignes and nb_pieces:
                    if len(lignes) == 1:
                        lignes[0]["quantite"] = nb_pieces
                    else:
                        ecart = nb_pieces - sum(l["quantite"] for l in lignes)
                        estimes = [l for l in lignes if l["estime"]]
                        if ecart and len(estimes) == 1 and estimes[0]["quantite"] + ecart >= 1:
                            estimes[0]["quantite"] += ecart
                        elif ecart:
                            ecarts_qte += 1
                if isinstance(presta, (int, float)) and presta:
                    lignes.append({"produit_id": None, "libelle": "Prestation", "quantite": 1,
                                   "montant": float(presta), "est_prestation": True})
                if not lignes:
                    continue
                for l in lignes:
                    l["prix_unitaire"] = round(l["montant"] / l["quantite"], 2)
                v = services.enregistrer_vente(self.db, {
                    "date": d, "point_vente_id": pdv.id, "origine": "import", "encaisse": True,
                    "client": client if pdv.type in ("direct", "en_ligne") else None,
                    "note": "; ".join(x for x in (note, client if pdv.type not in ("direct", "en_ligne")
                                                  and norm(client) not in norm(pdv.nom) else None) if x) or None, "lignes": lignes, "mouvements_stock": False,
                })
                totaux[mois] += v.total
                nb += 1
            debut = fin + 1
        self.rapport.append(f"Ventes 2026 importées : {nb} ventes, {sum(totaux.values()):.2f} € au total.")
        if ecarts_qte:
            self.rapport.append(f"{ecarts_qte} ventes dont le nombre de pièces par produit reste approximatif.")
        # contrôle avec les totaux mensuels du fichier
        for fin, mois in sorted(fins.items()):
            attendu = Decimal(str(round((wv.cell(fin, col("F")).value or 0), 2)))
            if abs(attendu - totaux[mois]) > Decimal("0.05"):
                self.rapport.append(f"  ⚠ mois {mois} : importé {totaux[mois]:.2f} € / fichier {attendu:.2f} €")

    # -------------------------------------------------------------- dépenses
    def charger_depenses(self):
        ws = self.wv["2026 RECAP "] if "2026 RECAP " in self.wv.sheetnames else self.wv["2026 RECAP"]
        n = 0
        fournisseur = None
        for r in range(8, ws.max_row + 1):
            a, b, c = ws.cell(r, 1).value, ws.cell(r, 2).value, ws.cell(r, 3).value
            if isinstance(a, str) and a.strip() and a.strip().upper() not in ("TOTAL", "FOURNISSEURS"):
                fournisseur = a.strip()
            if fournisseur and isinstance(b, datetime) and isinstance(c, (int, float)) and c:
                cat = "Site internet" if fournisseur.upper() == "WIX" else (
                    "Frais d'envoi" if "RELAY" in fournisseur.upper() else "Fournitures / matières")
                self.db.add(Depense(date=b.date(), categorie=cat, fournisseur=fournisseur.title(),
                                    montant=Decimal(str(round(c, 2)))))
                n += 1
        # URSSAF : colonne F (le jour du mois correspond au mois de paiement), montant en G
        for r in range(9, 21):
            f, g = ws.cell(r, 6).value, ws.cell(r, 7).value
            if isinstance(f, datetime) and isinstance(g, (int, float)) and g:
                mois = f.day if f.month == 1 else f.month
                self.db.add(Depense(date=date(2026, mois, 1), categorie="URSSAF", fournisseur="URSSAF",
                                    montant=Decimal(str(g)), note="Cotisation mensuelle (reprise Excel)"))
                n += 1
        # Salons 2026 (L4:O6) et loyer LDV (L11:O22)
        salons = {"girl": "Salon WE Girls", "bien etre": "Salon Bien-être", "gb": "Salon Girls Business"}
        for r in range(3, 30):
            d, lieu, nom, cout = (ws.cell(r, col(x)).value for x in ("L", "M", "N", "O"))
            if not isinstance(d, datetime) or not isinstance(cout, (int, float)) or not cout:
                continue
            if norm(nom) == "ldv":
                self.db.add(Depense(date=d.date(), categorie="Loyer dépôt-vente", fournisseur="Lo Depaus Venda",
                                    montant=Decimal(str(cout)), point_vente_id=self.pdv["Lo Depaus Venda (LDV)"].id))
            else:
                pv = self.pdv.get(salons.get(norm(nom), ""))
                self.db.add(Depense(date=d.date(), categorie="Emplacement salon / marché", fournisseur=pv.nom if pv else nom,
                                    montant=Decimal(str(cout)), point_vente_id=pv.id if pv else None))
            n += 1
        self.rapport.append(f"Dépenses 2026 importées : {n}.")

    # -------------------------------------------------------------- historique
    def charger_historique(self):
        ws = self.wv["EVOLUTION"]
        for annee, c0 in ((2024, "C"), (2025, "I")):
            base = col(c0)
            for m in range(1, 13):
                r = 2 + m
                prest, vente, pdt = (ws.cell(r, base + k).value or 0 for k in (0, 1, 3))
                self.db.add(HistoriqueMensuel(annee=annee, mois=m, ca_prestations=Decimal(str(round(prest, 2))),
                                              ca_ventes=Decimal(str(round(vente, 2))), nb_pieces=int(pdt or 0)))
        ws = self.wv["2026 RECAP "] if "2026 RECAP " in self.wv.sheetnames else self.wv["2026 RECAP"]
        for r in (33, 38, 42):
            annee = ws.cell(r - 1, col("L")).value
            if not isinstance(annee, int):
                continue
            g = lambda c: ws.cell(r, col(c)).value
            self.db.add(HistoriqueAnnuel(annee=annee, ca=Decimal(str(round(g("O"), 2))),
                                         urssaf=Decimal(str(g("M"))), charges=Decimal(str(round(g("N"), 2))),
                                         nb_pieces=int(g("Q") or 0), nb_prestations=int(g("R") or 0)))
        self.rapport.append("Historique 2024-2025 (mensuel) et 2023-2025 (annuel) importé.")


def vider(db):
    # MariaDB : une table à la fois, contrôle des clés étrangères suspendu le temps du vidage
    db.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
    for t in ("mouvement_stock", "vente_ligne", "vente", "tarif", "depense", "emplacement", "point_vente",
              "produit", "historique_mensuel", "historique_annuel"):
        db.execute(text(f"TRUNCATE TABLE {t}"))
    db.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    db.flush()
    services.atelier(db)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fichier")
    ap.add_argument("--reset", action="store_true", help="efface les données existantes avant l'import")
    ap.add_argument("--date-stock", default=date.today().isoformat(),
                    help="date de l'inventaire initial des dépôts (défaut : aujourd'hui)")
    a = ap.parse_args(argv)
    init_schema()
    wb_val = openpyxl.load_workbook(a.fichier, data_only=True)
    wb_form = openpyxl.load_workbook(a.fichier, data_only=False)
    with session_scope() as db:
        deja = db.execute(text("SELECT (SELECT COUNT(*) FROM vente) + (SELECT COUNT(*) FROM produit)")).scalar()
        if deja and not a.reset:
            print("La base contient déjà des données. Relancez avec --reset pour tout effacer et réimporter.")
            return 1
        vider(db)
        imp = Import(db, wb_val, wb_form, date.fromisoformat(a.date_stock))
        imp.charger_catalogue()
        imp.charger_depots()
        imp.charger_autres_pdv()
        imp.charger_ventes()
        imp.charger_depenses()
        imp.charger_historique()
        print("Import terminé :")
        for l in imp.rapport:
            print(" -", l)
    return 0


if __name__ == "__main__":
    sys.exit(main())
