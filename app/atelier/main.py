"""Application web de gestion Atelier 44."""
import ipaddress
import json
import logging
from datetime import date
from decimal import Decimal
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, selectinload

from . import assistant, services, stats
from .config import settings
from .db import get_db
from .models import (
    CATEGORIES_DEPENSE, MODES_PAIEMENT, TYPES_MOUVEMENT, TYPES_PDV, Conversation, Depense,
    Emplacement, MouvementStock, PointVente, Produit, Tarif, Vente, VenteLigne,
)
from .schema import init_schema

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("atelier")
BASE = Path(__file__).parent

app = FastAPI(title="Atelier 44 – gestion", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


# ------------------------------------------------------------------ filtres Jinja
def euros(v, decimales=2):
    if v is None or v == "":
        return "–"
    s = f"{float(v):,.{decimales}f}".replace(",", " ").replace(".", ",")
    return f"{s} €"


def date_fr(d):
    return d.strftime("%d/%m/%Y") if d else ""


templates.env.filters["euros"] = euros
templates.env.filters["date_fr"] = date_fr
templates.env.globals.update(nom_atelier=settings.nom_atelier, TYPES_PDV=TYPES_PDV,
                             MODES_PAIEMENT=MODES_PAIEMENT, TYPES_MOUVEMENT=TYPES_MOUVEMENT,
                             MOIS=stats.MOIS)


def page(request: Request, nom: str, **ctx):
    return templates.TemplateResponse(request, nom, ctx)


# ------------------------------------------------------------------ sécurité : filtrage IP
def _reseaux(valeurs):
    return [ipaddress.ip_network(v, strict=False) for v in valeurs]


_IP_AUTORISEES = _reseaux(settings.allowed_ips)
_PROXYS = _reseaux(settings.trusted_proxies)


def ip_client(request: Request) -> str:
    ip = request.client.host if request.client else ""
    try:
        if any(ipaddress.ip_address(ip) in n for n in _PROXYS):
            xff = request.headers.get("x-forwarded-for", "")
            if xff:
                ip = xff.split(",")[0].strip()
    except ValueError:
        pass
    return ip


@app.middleware("http")
async def filtre_ip(request: Request, call_next):
    if _IP_AUTORISEES and request.url.path != "/sante":
        ip = ip_client(request)
        try:
            ok = any(ipaddress.ip_address(ip) in n for n in _IP_AUTORISEES)
        except ValueError:
            ok = False
        if not ok:
            log.warning("Accès refusé pour %s", ip)
            return PlainTextResponse("Accès refusé", status_code=403)
    return await call_next(request)


@app.on_event("startup")
def demarrage():
    init_schema()


@app.get("/sante")
def sante(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"ok": True}


# ------------------------------------------------------------------ outils
def _pdvs(db, actifs=True):
    q = select(PointVente).order_by(PointVente.nom)
    if actifs:
        q = q.where(PointVente.actif)
    return list(db.scalars(q))


def _produits(db, actifs=True):
    q = select(Produit).order_by(Produit.ordre, Produit.famille, Produit.nom)
    if actifs:
        q = q.where(Produit.actif)
    return list(db.scalars(q))


def _date(v, defaut=None):
    if not v:
        return defaut or date.today()
    return date.fromisoformat(str(v)[:10])


def _dec(v):
    if v in (None, ""):
        return None
    return Decimal(str(v).replace(",", ".").replace("€", "").strip())


def _int(v):
    try:
        return int(str(v).strip() or 0)
    except ValueError:
        return 0


# ------------------------------------------------------------------ tableau de bord
@app.get("/", response_class=HTMLResponse)
def accueil(request: Request, db: Session = Depends(get_db)):
    j = date.today()
    annees = [a for a in (j.year - 2, j.year - 1, j.year)]
    return page(request, "accueil.html",
                k=stats.kpis(db, j), jour=j,
                ca_mensuel=stats.ca_mensuel(db, annees),
                top=stats.top_produits(db, j.year, 8),
                par_pdv=stats.ca_par(db, "pdv", j.year, 8),
                alertes=stats.alertes_stock_atelier(db),
                a_visiter=stats.depots_a_visiter(db),
                dernieres=list(db.scalars(select(Vente).options(selectinload(Vente.lignes),
                                                                selectinload(Vente.point_vente))
                                          .order_by(Vente.date.desc(), Vente.id.desc()).limit(8))))


# ------------------------------------------------------------------ ventes
@app.get("/ventes", response_class=HTMLResponse)
def ventes_liste(request: Request, annee: int | None = None, mois: int | None = None,
                 pdv: int | None = None, db: Session = Depends(get_db)):
    j = date.today()
    annee = annee or j.year
    q = (select(Vente).options(selectinload(Vente.lignes).selectinload(VenteLigne.produit),
                               selectinload(Vente.point_vente))
         .where(func.extract("year", Vente.date) == annee))
    if mois:
        q = q.where(func.extract("month", Vente.date) == mois)
    if pdv:
        q = q.where(Vente.point_vente_id == pdv)
    ventes = list(db.scalars(q.order_by(Vente.date.desc(), Vente.id.desc())))
    total = sum((v.total for v in ventes), Decimal(0))
    pieces = sum(v.nb_pieces for v in ventes)
    return page(request, "ventes.html", ventes=ventes, annee=annee, mois=mois, pdv=pdv,
                pdvs=_pdvs(db, False), total=total, pieces=pieces,
                annees=sorted({j.year, *[int(a) for a in db.scalars(
                    select(func.extract("year", Vente.date)).distinct())]}, reverse=True))


@app.get("/ventes/nouvelle", response_class=HTMLResponse)
def vente_nouvelle(request: Request, pdv: int | None = None, db: Session = Depends(get_db)):
    clients = [c for c in db.scalars(select(Vente.client).where(Vente.client.is_not(None))
                                     .group_by(Vente.client).order_by(func.max(Vente.date).desc()).limit(300))]
    return page(request, "vente_form.html", vente=None, pdvs=_pdvs(db), pdv_id=pdv, clients=clients,
                lignes_json="[]")


@app.get("/ventes/{vid}/modifier", response_class=HTMLResponse)
def vente_modifier(vid: int, request: Request, db: Session = Depends(get_db)):
    v = db.get(Vente, vid) or _404()
    lignes = [{"produit_id": l.produit_id, "libelle": l.libelle or (l.produit.libelle if l.produit else ""),
               "quantite": l.quantite, "prix_unitaire": float(l.prix_unitaire),
               "est_prestation": l.est_prestation} for l in v.lignes]
    clients = [c for c in db.scalars(select(Vente.client).where(Vente.client.is_not(None)).distinct())]
    return page(request, "vente_form.html", vente=v, pdvs=_pdvs(db, False), pdv_id=v.point_vente_id,
                clients=clients, lignes_json=json.dumps(lignes))


def _404():
    raise HTTPException(404, "Introuvable")


@app.get("/api/pdv/{pid}/catalogue")
def api_catalogue(pid: int, db: Session = Depends(get_db)):
    """Produits avec le prix proposé et le stock disponible là où la vente puisera."""
    pdv = db.get(PointVente, pid) or _404()
    prix = services.prix_proposes(db, pdv)
    src = services.emplacement_source_vente(db, pdv)
    db.commit()
    st = services.stock_emplacement(db, src.id)
    return {
        "point_vente": {"id": pdv.id, "nom": pdv.nom, "type": pdv.type, "stock_propre": pdv.stock_propre},
        "source_stock": src.nom,
        "produits": [{"id": p.id, "famille": p.famille, "nom": p.nom, "libelle": p.libelle,
                      "prix": float(prix[p.id]) if prix.get(p.id) is not None else None,
                      "stock": st.get(p.id, 0)} for p in _produits(db)],
    }


def _donnees_vente(payload: dict) -> dict:
    return {
        "date": _date(payload.get("date")),
        "point_vente_id": int(payload["point_vente_id"]),
        "client": payload.get("client"),
        "paiement": payload.get("paiement"),
        "encaisse": bool(payload.get("encaisse", True)),
        "note": payload.get("note"),
        "lignes": [{
            "produit_id": l.get("produit_id"), "libelle": l.get("libelle"),
            "quantite": _int(l.get("quantite")), "prix_unitaire": _dec(l.get("prix_unitaire")) or 0,
            "est_prestation": bool(l.get("est_prestation")),
        } for l in payload.get("lignes", [])],
    }


@app.post("/api/ventes")
async def api_vente_creer(request: Request, db: Session = Depends(get_db)):
    payload = await request.json()
    try:
        v = services.enregistrer_vente(db, _donnees_vente(payload))
        db.commit()
    except (services.ErreurMetier, KeyError, ValueError) as e:
        db.rollback()
        return JSONResponse({"erreur": str(e)}, 400)
    return {"id": v.id, "total": float(v.total)}


@app.put("/api/ventes/{vid}")
async def api_vente_maj(vid: int, request: Request, db: Session = Depends(get_db)):
    v = db.get(Vente, vid) or _404()
    payload = await request.json()
    try:
        services.enregistrer_vente(db, _donnees_vente(payload), vente=v)
        db.commit()
    except (services.ErreurMetier, KeyError, ValueError) as e:
        db.rollback()
        return JSONResponse({"erreur": str(e)}, 400)
    return {"id": v.id, "total": float(v.total)}


@app.post("/ventes/{vid}/supprimer")
def vente_supprimer(vid: int, db: Session = Depends(get_db)):
    v = db.get(Vente, vid) or _404()
    services.supprimer_vente(db, v)
    db.commit()
    return RedirectResponse("/ventes", 303)


# ------------------------------------------------------------------ dépôts : passage (relevé + réassort)
@app.get("/depots", response_class=HTMLResponse)
def depots(request: Request, db: Session = Depends(get_db)):
    return page(request, "depots.html", depots=stats.depots(db))


@app.get("/depots/{pid}/passage", response_class=HTMLResponse)
def depot_passage(pid: int, request: Request, db: Session = Depends(get_db)):
    pdv = db.get(PointVente, pid) or _404()
    if not pdv.stock_propre:
        return RedirectResponse(f"/ventes/nouvelle?pdv={pid}", 303)
    dep, at = services.emplacement_pdv(db, pdv), services.atelier(db)
    db.commit()
    st_dep = services.stock_emplacement(db, dep.id)
    st_at = services.stock_emplacement(db, at.id)
    prix = services.prix_proposes(db, pdv)
    tarifes = {t.produit_id for t in pdv.tarifs}
    produits = _produits(db)
    lignes = [p for p in produits if st_dep.get(p.id) or p.id in tarifes]
    autres = [p for p in produits if p not in lignes]
    return page(request, "depot_passage.html", pdv=pdv, lignes=lignes, autres=autres,
                st_dep=st_dep, st_at=st_at, prix=prix, jour=date.today())


@app.post("/api/depots/{pid}/passage")
async def api_depot_passage(pid: int, request: Request, db: Session = Depends(get_db)):
    pdv = db.get(PointVente, pid) or _404()
    p = await request.json()
    items = [{"produit_id": it["produit_id"], "vendus": _int(it.get("vendus")),
              "reassort": _int(it.get("reassort")), "retour": _int(it.get("retour")),
              "prix_unitaire": _dec(it.get("prix_unitaire"))} for it in p.get("items", [])]
    try:
        r = services.releve_depot(db, pdv, _date(p.get("date")), items, paiement=p.get("paiement"),
                                  encaisse=bool(p.get("encaisse")), note=p.get("note"))
        db.commit()
    except services.ErreurMetier as e:
        db.rollback()
        return JSONResponse({"erreur": str(e)}, 400)
    v = r["vente"]
    return {"vente_id": v.id if v else None, "total": float(v.total) if v else 0,
            "reassort": r["reassort"], "retour": r["retour"]}


# ------------------------------------------------------------------ stock
def _emplacements(db):
    ems = list(db.scalars(select(Emplacement).outerjoin(PointVente)
                          .where((Emplacement.point_vente_id.is_(None)) | PointVente.actif)))
    ems.sort(key=lambda e: (e.point_vente_id is not None, e.nom.lower()))
    return ems


@app.get("/stock", response_class=HTMLResponse)
def stock_page(request: Request, tout: bool = False, db: Session = Depends(get_db)):
    st = services.stock(db)
    ems = [e for e in _emplacements(db) if e.point_vente_id is None or any(k[0] == e.id for k in st)]
    produits = _produits(db, actifs=False)
    if not tout:
        produits = [p for p in produits if any(st.get((e.id, p.id)) for e in ems) or (p.actif and p.seuil_alerte)]
    return page(request, "stock.html", st=st, ems=ems, produits=produits, tout=tout)


@app.get("/stock/saisie", response_class=HTMLResponse)
def stock_saisie(request: Request, mode: str = "production", emplacement: int | None = None,
                 vers: int | None = None, db: Session = Depends(get_db)):
    if mode not in ("production", "inventaire", "transfert", "perte"):
        _404()
    ems = _emplacements(db)
    at = services.atelier(db)
    db.commit()
    emplacement = emplacement or at.id
    st = services.stock_emplacement(db, emplacement)
    return page(request, "stock_saisie.html", mode=mode, ems=ems, emplacement=emplacement, vers=vers,
                produits=_produits(db), st=st, jour=date.today(), atelier_id=at.id)


@app.post("/stock/saisie")
async def stock_saisie_post(request: Request, db: Session = Depends(get_db)):
    f = await request.form()
    mode = f.get("mode")
    jour = _date(f.get("date"))
    note = f.get("note") or None
    q = {int(k[2:]): _int(v) for k, v in f.items() if k.startswith("q_") and str(v).strip() != ""}
    em = db.get(Emplacement, int(f.get("emplacement") or 0))
    if mode == "production":
        services.production(db, jour, {k: v for k, v in q.items() if v})
    elif mode == "inventaire":
        services.inventaire(db, em, jour, q, note)
    elif mode == "transfert":
        dest = db.get(Emplacement, int(f.get("vers") or 0))
        if not em or not dest or em.id == dest.id:
            raise HTTPException(400, "Choisissez deux emplacements différents")
        type_ = "retour" if dest.point_vente_id is None else "depot"
        services.transfert(db, jour, em, dest, {k: v for k, v in q.items() if v}, type_, note)
    elif mode == "perte":
        for pid, n in q.items():
            services.mouvement(db, jour=jour, type="perte", produit_id=pid, quantite=n,
                               source=em, destination=None, note=note)
    db.commit()
    return RedirectResponse("/stock/mouvements", 303)


@app.get("/stock/mouvements", response_class=HTMLResponse)
def mouvements(request: Request, produit: int | None = None, db: Session = Depends(get_db)):
    q = (select(MouvementStock).options(selectinload(MouvementStock.produit),
                                        selectinload(MouvementStock.source),
                                        selectinload(MouvementStock.destination))
         .order_by(MouvementStock.date.desc(), MouvementStock.id.desc()).limit(400))
    if produit:
        q = q.where(MouvementStock.produit_id == produit)
    return page(request, "mouvements.html", mvts=list(db.scalars(q)), produit=produit,
                produits=_produits(db, False))


@app.post("/stock/mouvements/{mid}/supprimer")
def mouvement_supprimer(mid: int, db: Session = Depends(get_db)):
    m = db.get(MouvementStock, mid) or _404()
    if m.vente_ligne_id:
        raise HTTPException(400, "Ce mouvement provient d'une vente : supprimez ou modifiez la vente.")
    db.delete(m)
    db.commit()
    return RedirectResponse("/stock/mouvements", 303)


# ------------------------------------------------------------------ points de vente
@app.get("/points-de-vente", response_class=HTMLResponse)
def pdv_liste(request: Request, db: Session = Depends(get_db)):
    ca = {r[0]: r[1] for r in db.execute(text(
        "SELECT point_vente_id, SUM(montant) FROM v_vente_detail WHERE annee = :a GROUP BY 1"),
        {"a": date.today().year})}
    st = {r[0]: r[1] for r in db.execute(text(
        "SELECT point_vente_id, SUM(quantite) FROM v_stock WHERE point_vente_id IS NOT NULL GROUP BY 1"))}
    return page(request, "pdv_liste.html", pdvs=_pdvs(db, False), ca=ca, st=st)


@app.get("/points-de-vente/{pid}", response_class=HTMLResponse)
@app.get("/points-de-vente/nouveau", response_class=HTMLResponse)
def pdv_form(request: Request, pid: int | None = None, db: Session = Depends(get_db)):
    pdv = db.get(PointVente, pid) if pid else None
    tarifs = {t.produit_id: t for t in pdv.tarifs} if pdv else {}
    return page(request, "pdv_form.html", pdv=pdv, tarifs=tarifs, produits=_produits(db))


@app.post("/points-de-vente/enregistrer")
async def pdv_enregistrer(request: Request, db: Session = Depends(get_db)):
    f = await request.form()
    pid = _int(f.get("id"))
    pdv = db.get(PointVente, pid) if pid else PointVente()
    pdv.nom = f["nom"].strip()
    pdv.type = f.get("type", "depot")
    pdv.ville = f.get("ville") or None
    pdv.contact = f.get("contact") or None
    pdv.stock_propre = f.get("stock_propre") == "on"
    pdv.majoration = _dec(f.get("majoration")) or 0
    pdv.actif = f.get("actif") == "on"
    pdv.notes = f.get("notes") or None
    if not pid:
        db.add(pdv)
    db.flush()
    if pdv.stock_propre:
        services.emplacement_pdv(db, pdv)
    # tarifs : champs net_<produit> / pub_<produit>
    existants = {t.produit_id: t for t in pdv.tarifs}
    for p in _produits(db, False):
        net, pub = _dec(f.get(f"net_{p.id}")), _dec(f.get(f"pub_{p.id}"))
        if f"net_{p.id}" not in f and f"pub_{p.id}" not in f:
            continue
        t = existants.get(p.id)
        if net is None and pub is None:
            if t:
                db.delete(t)
            continue
        if not t:
            t = Tarif(point_vente_id=pdv.id, produit_id=p.id)
            db.add(t)
        t.prix_net, t.prix_public = net, pub
    db.commit()
    return RedirectResponse(f"/points-de-vente/{pdv.id}?ok=1", 303)


# ------------------------------------------------------------------ produits
@app.get("/produits", response_class=HTMLResponse)
def produits(request: Request, db: Session = Depends(get_db)):
    st = {r[0]: r[1] for r in db.execute(text("SELECT produit_id, SUM(quantite) FROM v_stock GROUP BY 1"))}
    vendus = {r[0]: r[1] for r in db.execute(text(
        "SELECT produit_id, SUM(quantite) FROM v_vente_detail WHERE annee = :a GROUP BY 1"),
        {"a": date.today().year})}
    return page(request, "produits.html", produits=_produits(db, False), st=st, vendus=vendus)


@app.get("/produits/{pid}", response_class=HTMLResponse)
@app.get("/produits/nouveau", response_class=HTMLResponse)
def produit_form(request: Request, pid: int | None = None, db: Session = Depends(get_db)):
    p = db.get(Produit, pid) if pid else None
    familles = list(db.scalars(select(Produit.famille).distinct().order_by(Produit.famille)))
    return page(request, "produit_form.html", p=p, familles=familles)


@app.post("/produits/enregistrer")
async def produit_enregistrer(request: Request, db: Session = Depends(get_db)):
    f = await request.form()
    pid = _int(f.get("id"))
    p = db.get(Produit, pid) if pid else Produit()
    p.famille = f["famille"].strip().upper()
    p.nom = f["nom"].strip()
    p.prix_public = _dec(f.get("prix_public"))
    p.cout_revient = _dec(f.get("cout_revient"))
    p.seuil_alerte = _int(f.get("seuil_alerte"))
    p.actif = f.get("actif") == "on"
    p.ordre = _int(f.get("ordre"))
    if not pid:
        db.add(p)
    db.commit()
    return RedirectResponse("/produits", 303)


# ------------------------------------------------------------------ dépenses
@app.get("/depenses", response_class=HTMLResponse)
def depenses(request: Request, annee: int | None = None, db: Session = Depends(get_db)):
    annee = annee or date.today().year
    deps = list(db.scalars(select(Depense).options(selectinload(Depense.point_vente))
                           .where(func.extract("year", Depense.date) == annee)
                           .order_by(Depense.date.desc(), Depense.id.desc())))
    fournisseurs = list(db.scalars(select(Depense.fournisseur).where(Depense.fournisseur.is_not(None))
                                   .distinct().order_by(Depense.fournisseur)))
    return page(request, "depenses.html", deps=deps, annee=annee, categories=CATEGORIES_DEPENSE,
                pdvs=_pdvs(db, False), fournisseurs=fournisseurs, jour=date.today(),
                total=sum((d.montant for d in deps), Decimal(0)),
                par_cat=stats.depenses_par_categorie(db, annee))


@app.post("/depenses")
async def depense_ajout(request: Request, db: Session = Depends(get_db)):
    f = await request.form()
    db.add(Depense(date=_date(f.get("date")), categorie=f.get("categorie") or "Autre",
                   fournisseur=f.get("fournisseur") or None, montant=_dec(f.get("montant")) or 0,
                   point_vente_id=_int(f.get("point_vente_id")) or None, note=f.get("note") or None))
    db.commit()
    return RedirectResponse("/depenses", 303)


@app.post("/depenses/{did}/supprimer")
def depense_supprimer(did: int, db: Session = Depends(get_db)):
    d = db.get(Depense, did) or _404()
    db.delete(d)
    db.commit()
    return RedirectResponse("/depenses", 303)


# ------------------------------------------------------------------ statistiques
@app.get("/statistiques", response_class=HTMLResponse)
def statistiques(request: Request, annee: int | None = None, db: Session = Depends(get_db)):
    annees = stats.annees_disponibles(db) or [date.today().year]
    annee = annee or date.today().year
    return page(request, "stats.html", annee=annee, annees=annees,
                ca_mensuel=stats.ca_mensuel(db, annees),
                par_type=stats.to_json(stats.ca_par(db, "type", annee)),
                par_pdv=stats.to_json(stats.ca_par(db, "pdv", annee, 20)),
                par_famille=stats.to_json(stats.ca_par(db, "famille", annee, 20)),
                top=stats.top_produits(db, annee, 20),
                evenements=stats.evenements(db, annee),
                depots=stats.depots(db),
                dormants=stats.produits_dormants(db),
                historique=stats.to_json(stats.historique_annuel(db)))


# ------------------------------------------------------------------ assistant Claude
@app.get("/assistant", response_class=HTMLResponse)
def assistant_page(request: Request, c: int | None = None, db: Session = Depends(get_db)):
    convs = list(db.scalars(select(Conversation).order_by(Conversation.maj_le.desc()).limit(30)))
    conv = db.get(Conversation, c) if c else None
    actif = bool(settings.anthropic_api_key and settings.assistant_db_password)
    return page(request, "assistant.html", convs=convs, conv=conv, actif=actif)


@app.post("/api/assistant")
async def api_assistant(request: Request, db: Session = Depends(get_db)):
    p = await request.json()
    question = (p.get("question") or "").strip()
    if not question:
        return JSONResponse({"erreur": "Question vide"}, 400)
    conv = db.get(Conversation, _int(p.get("conversation_id"))) if p.get("conversation_id") else None
    if conv is None:
        conv = Conversation(titre=question[:200], messages_api=[], affichage=[])
        db.add(conv)
        db.flush()
    from starlette.concurrency import run_in_threadpool
    try:
        msgs, elements = await run_in_threadpool(assistant.repondre, conv.messages_api or [], question)
    except assistant.AssistantIndisponible as e:
        return JSONResponse({"erreur": str(e)}, 503)
    conv.messages_api = msgs
    conv.affichage = (conv.affichage or []) + [{"question": question, "elements": elements}]
    db.commit()
    return {"conversation_id": conv.id, "elements": elements}


@app.post("/assistant/{cid}/supprimer")
def assistant_supprimer(cid: int, db: Session = Depends(get_db)):
    c = db.get(Conversation, cid) or _404()
    db.delete(c)
    db.commit()
    return RedirectResponse("/assistant", 303)
