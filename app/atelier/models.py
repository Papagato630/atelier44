"""Modèle de données.

Principe : chaque information n'est saisie qu'une fois.
- Une vente crée automatiquement les sorties de stock correspondantes.
- Le stock n'est jamais saisi directement : il est la somme des mouvements
  (production, dépôt, retour, vente, inventaire, perte).
- Les prix sont proposés automatiquement selon le point de vente (table `tarif`).
"""
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, Numeric,
    SmallInteger, String, Text, UniqueConstraint, func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

TYPES_PDV = {
    "depot": "Dépôt-vente",
    "revendeur": "Revendeur (achat ferme)",
    "evenement": "Salon / marché",
    "direct": "Vente directe",
    "en_ligne": "Vente en ligne",
    "pro": "Commande pro",
}

TYPES_MOUVEMENT = {
    "production": "Production (entrée atelier)",
    "depot": "Dépôt chez un point de vente",
    "retour": "Retour à l'atelier",
    "vente": "Vente",
    "inventaire": "Ajustement d'inventaire",
    "perte": "Perte / casse / don",
}

CATEGORIES_DEPENSE = [
    "Fournitures / matières",
    "URSSAF",
    "Emplacement salon / marché",
    "Loyer dépôt-vente",
    "Site internet",
    "Frais d'envoi",
    "Autre",
]

MODES_PAIEMENT = {
    "": "—",
    "especes": "Espèces",
    "cb": "Carte bancaire",
    "cheque": "Chèque",
    "virement": "Virement",
    "en_ligne": "Paiement en ligne",
}

Money = Numeric(10, 2)


class Produit(Base):
    __tablename__ = "produit"
    id: Mapped[int] = mapped_column(primary_key=True)
    famille: Mapped[str] = mapped_column(String(60))
    nom: Mapped[str] = mapped_column(String(120))
    prix_public: Mapped[Decimal | None] = mapped_column(Money)
    cout_revient: Mapped[Decimal | None] = mapped_column(Money)
    seuil_alerte: Mapped[int] = mapped_column(Integer, default=0)
    actif: Mapped[bool] = mapped_column(Boolean, default=True)
    ordre: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (UniqueConstraint("famille", "nom"),)

    @property
    def libelle(self) -> str:
        return f"{self.famille} – {self.nom}" if self.nom and self.nom != self.famille else self.famille


class PointVente(Base):
    __tablename__ = "point_vente"
    id: Mapped[int] = mapped_column(primary_key=True)
    nom: Mapped[str] = mapped_column(String(120), unique=True)
    type: Mapped[str] = mapped_column(String(20), default="depot")
    ville: Mapped[str | None] = mapped_column(String(80))
    contact: Mapped[str | None] = mapped_column(String(200))
    stock_propre: Mapped[bool] = mapped_column(Boolean, default=False)
    majoration: Mapped[Decimal] = mapped_column(Money, default=0)
    actif: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (CheckConstraint(
        "type in ('depot','revendeur','evenement','direct','en_ligne','pro')", name="ck_pdv_type"),)

    tarifs: Mapped[list["Tarif"]] = relationship(back_populates="point_vente", cascade="all, delete-orphan")
    emplacement: Mapped["Emplacement | None"] = relationship(back_populates="point_vente", uselist=False)

    @property
    def type_libelle(self) -> str:
        return TYPES_PDV.get(self.type, self.type)


class Emplacement(Base):
    """Lieu où du stock se trouve : l'atelier (point_vente_id NULL) ou un dépôt."""
    __tablename__ = "emplacement"
    id: Mapped[int] = mapped_column(primary_key=True)
    nom: Mapped[str] = mapped_column(String(120))
    point_vente_id: Mapped[int | None] = mapped_column(
        ForeignKey("point_vente.id", ondelete="CASCADE"), unique=True)
    point_vente: Mapped[PointVente | None] = relationship(back_populates="emplacement")


class Tarif(Base):
    """Prix d'un produit chez un point de vente (prix net qui revient à l'atelier, prix public affiché)."""
    __tablename__ = "tarif"
    point_vente_id: Mapped[int] = mapped_column(ForeignKey("point_vente.id", ondelete="CASCADE"), primary_key=True)
    produit_id: Mapped[int] = mapped_column(ForeignKey("produit.id", ondelete="CASCADE"), primary_key=True)
    prix_net: Mapped[Decimal | None] = mapped_column(Money)
    prix_public: Mapped[Decimal | None] = mapped_column(Money)
    point_vente: Mapped[PointVente] = relationship(back_populates="tarifs")
    produit: Mapped[Produit] = relationship()


class Vente(Base):
    __tablename__ = "vente"
    id: Mapped[int] = mapped_column(primary_key=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    point_vente_id: Mapped[int] = mapped_column(ForeignKey("point_vente.id"), index=True)
    client: Mapped[str | None] = mapped_column(String(160))
    paiement: Mapped[str | None] = mapped_column(String(20))
    encaisse: Mapped[bool] = mapped_column(Boolean, default=True)
    origine: Mapped[str] = mapped_column(String(20), default="saisie")  # saisie | releve | import
    note: Mapped[str | None] = mapped_column(Text)
    cree_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    point_vente: Mapped[PointVente] = relationship()
    lignes: Mapped[list["VenteLigne"]] = relationship(
        back_populates="vente", cascade="all, delete-orphan", order_by="VenteLigne.id")

    @property
    def total(self) -> Decimal:
        return sum((l.montant for l in self.lignes), Decimal("0"))

    @property
    def nb_pieces(self) -> int:
        return sum(l.quantite for l in self.lignes if not l.est_prestation)


class VenteLigne(Base):
    __tablename__ = "vente_ligne"
    id: Mapped[int] = mapped_column(primary_key=True)
    vente_id: Mapped[int] = mapped_column(ForeignKey("vente.id", ondelete="CASCADE"), index=True)
    produit_id: Mapped[int | None] = mapped_column(ForeignKey("produit.id"), index=True)
    libelle: Mapped[str | None] = mapped_column(String(200))
    quantite: Mapped[int] = mapped_column(Integer, default=1)
    prix_unitaire: Mapped[Decimal] = mapped_column(Money)
    montant: Mapped[Decimal] = mapped_column(Money)
    est_prestation: Mapped[bool] = mapped_column(Boolean, default=False)

    vente: Mapped[Vente] = relationship(back_populates="lignes")
    produit: Mapped[Produit | None] = relationship()


class MouvementStock(Base):
    """Déplacement de `quantite` pièces d'un produit, de `source` vers `destination`.
    source NULL = la pièce entre dans le système (production, inventaire +).
    destination NULL = la pièce sort du système (vente, perte, inventaire -)."""
    __tablename__ = "mouvement_stock"
    id: Mapped[int] = mapped_column(primary_key=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    type: Mapped[str] = mapped_column(String(20))
    produit_id: Mapped[int] = mapped_column(ForeignKey("produit.id"), index=True)
    quantite: Mapped[int] = mapped_column(Integer)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("emplacement.id", ondelete="CASCADE"))
    destination_id: Mapped[int | None] = mapped_column(ForeignKey("emplacement.id", ondelete="CASCADE"))
    vente_ligne_id: Mapped[int | None] = mapped_column(ForeignKey("vente_ligne.id", ondelete="CASCADE"))
    note: Mapped[str | None] = mapped_column(Text)
    cree_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (CheckConstraint("quantite > 0", name="ck_mvt_qte_pos"),
                      CheckConstraint("source_id is not null or destination_id is not null", name="ck_mvt_lieu"))

    produit: Mapped[Produit] = relationship()
    source: Mapped[Emplacement | None] = relationship(foreign_keys=[source_id])
    destination: Mapped[Emplacement | None] = relationship(foreign_keys=[destination_id])


class Depense(Base):
    __tablename__ = "depense"
    id: Mapped[int] = mapped_column(primary_key=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    categorie: Mapped[str] = mapped_column(String(60))
    fournisseur: Mapped[str | None] = mapped_column(String(120))
    montant: Mapped[Decimal] = mapped_column(Money)
    point_vente_id: Mapped[int | None] = mapped_column(ForeignKey("point_vente.id", ondelete="SET NULL"))
    note: Mapped[str | None] = mapped_column(Text)
    point_vente: Mapped[PointVente | None] = relationship()


class HistoriqueMensuel(Base):
    """Totaux mensuels des années antérieures à la saisie détaillée (repris du fichier Excel)."""
    __tablename__ = "historique_mensuel"
    annee: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    mois: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    ca_prestations: Mapped[Decimal] = mapped_column(Money, default=0)
    ca_ventes: Mapped[Decimal] = mapped_column(Money, default=0)
    nb_pieces: Mapped[int] = mapped_column(Integer, default=0)


class HistoriqueAnnuel(Base):
    __tablename__ = "historique_annuel"
    annee: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    ca: Mapped[Decimal] = mapped_column(Money)
    urssaf: Mapped[Decimal | None] = mapped_column(Money)
    charges: Mapped[Decimal | None] = mapped_column(Money)
    nb_pieces: Mapped[int | None] = mapped_column(Integer)
    nb_prestations: Mapped[int | None] = mapped_column(Integer)


class Conversation(Base):
    """Historique des échanges avec l'assistant Claude."""
    __tablename__ = "assistant_conversation"
    id: Mapped[int] = mapped_column(primary_key=True)
    titre: Mapped[str] = mapped_column(String(200))
    messages_api: Mapped[list] = mapped_column(JSON, default=list)   # format API Anthropic
    affichage: Mapped[list] = mapped_column(JSON, default=list)      # ce qui est montré à l'écran
    cree_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    maj_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
