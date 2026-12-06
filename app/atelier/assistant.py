"""Assistant Claude : répond aux questions de suivi en interrogeant la base en lecture seule.

Claude dispose de trois outils :
- executer_sql       : explorer les données (résultat renvoyé à Claude seulement) ;
- afficher_tableau   : montrer un tableau à l'écran (données issues d'une requête SQL) ;
- afficher_graphique : montrer un graphique à l'écran (idem).
Les chiffres affichés proviennent toujours directement de la base : Claude écrit la requête,
le serveur l'exécute, Claude ne recopie pas les valeurs à la main.
"""
import json
import logging
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url

from .config import settings

log = logging.getLogger(__name__)

MAX_LIGNES = 300
MAX_TOURS = 15

SYSTEM_PROMPT = """Tu es l'assistant de gestion d'un atelier de couture artisanal (sacs, pochettes, \
trousses, sacs à pain, sacs à vin, accessoires en tissu) qui vend en dépôts-ventes, chez des \
revendeurs, sur des salons et marchés, en direct et en ligne. La gérante te pose des questions de suivi \
sur son activité. Réponds en français, de façon claire et concise, en t'appuyant uniquement sur les \
données de la base MariaDB décrite ci-dessous.

# Base de données (MariaDB 10.6 ou plus, accès en lecture seule)

Tables :
- produit(id, famille, nom, prix_public, cout_revient, seuil_alerte, actif) : catalogue. \
`famille` = gamme (ex. ESSENTIEL, TOTE BAG, PLOUF, SAKATOU, BANANE…), `nom` = modèle/taille.
- point_vente(id, nom, type, ville, contact, stock_propre, majoration, actif) : où l'on vend. \
type ∈ depot (dépôt-vente : le stock est chez eux, l'atelier touche le prix net), revendeur (achat ferme), \
evenement (salon/marché), direct (particuliers), en_ligne (site Wix), pro (commandes d'entreprise).
- tarif(point_vente_id, produit_id, prix_net, prix_public) : prix propres à un point de vente.
- vente(id, date, point_vente_id, client, paiement, encaisse, origine, note) et \
vente_ligne(id, vente_id, produit_id, libelle, quantite, prix_unitaire, montant, est_prestation). \
`montant` = ce que l'atelier encaisse (prix net pour les dépôts). est_prestation = service (retouche…) sans produit.
- emplacement(id, nom, point_vente_id) : lieux de stock ; point_vente_id NULL = l'atelier.
- mouvement_stock(id, date, type, produit_id, quantite, source_id, destination_id, vente_ligne_id, note) : \
type ∈ production, depot, retour, vente, inventaire, perte ; quantite > 0 ; source/destination = emplacement \
(NULL = entrée ou sortie du système).
- depense(id, date, categorie, fournisseur, montant, point_vente_id, note) : charges (URSSAF, fournitures, \
emplacements de salon, loyer de dépôt…).
- historique_mensuel(annee, mois, ca_prestations, ca_ventes, nb_pieces) : totaux des années SANS détail \
des ventes (2024, 2025). historique_annuel(annee, ca, urssaf, charges, nb_pieces, nb_prestations) : 2023-2025.

Vues prêtes à l'emploi (à privilégier) :
- v_vente_detail(vente_id, date, annee, mois, point_vente_id, point_vente, type_point_vente, ville, client, \
origine, paiement, encaisse, ligne_id, produit_id, famille, produit, est_prestation, quantite, prix_unitaire, montant)
- v_ca_mensuel(annee, mois, ca_ventes, ca_prestations, ca_total, nb_pieces, nb_ventes, source) : CA mensuel \
toutes années confondues (détail pour les années saisies, historique sinon). À utiliser pour toute comparaison \
entre années.
- v_stock(emplacement_id, emplacement, point_vente_id, produit_id, famille, produit, quantite) : stock actuel \
par lieu (point_vente_id NULL = atelier).
- v_depot_suivi(point_vente_id, point_vente, ville, pieces_en_depot, valeur_net_en_depot, derniere_vente, \
ca_90_jours, pieces_vendues_90_jours)

Remarques sur les données :
- Les ventes 2026 ont été reprises d'un fichier Excel : pour ces lignes importées (vente.origine = 'import'), \
les quantités par produit sont parfois estimées ; les montants sont exacts.
- Pour 2024 et 2025, seuls les totaux mensuels existent (pas de détail par produit ni par point de vente).
- Les comparaisons de texte ignorent majuscules et accents (collation utf8mb4_unicode_ci) : `LIKE '%bardane%'` suffit.

# Syntaxe MariaDB
- Pas de `FILTER (WHERE …)` : écris `SUM(CASE WHEN … THEN montant END)`.
- Pas de `FULL JOIN`, pas de `ILIKE`, pas de `::type` (utilise `CAST(x AS SIGNED)` ou `CAST(x AS DECIMAL(10,2))`).
- Dates : `YEAR(date)`, `MONTH(date)`, `DATE_FORMAT(date, '%Y-%m')`, `CURRENT_DATE - INTERVAL 3 MONTH`.
- Alias de colonnes avec accents ou espaces entre accents graves : AS `Chiffre d'affaires` (les guillemets doubles désignent une chaîne en MariaDB).
- Les booléens valent 0 ou 1 (`WHERE est_prestation = 0`).

# Méthode
1. Explore avec `executer_sql` autant que nécessaire (requêtes SELECT uniquement).
2. Présente le résultat sous la forme la plus utile :
   - une phrase ou un court paragraphe pour une réponse simple (un chiffre, un oui/non) ;
   - `afficher_tableau` pour une liste ou une comparaison détaillée ;
   - `afficher_graphique` pour une évolution dans le temps (lignes ou barres), une répartition \
(camembert, 8 parts maximum) ou un classement (barres).
   Si la gérante demande explicitement un tableau ou un graphique, fournis-le.
3. Termine toujours par un court texte qui interprète le résultat (tendance, point notable). Montants en euros, \
format français (1 234,50 €). N'invente jamais un chiffre : tout chiffre cité doit venir d'une requête.
4. Si la question est ambiguë (période, périmètre), choisis l'interprétation la plus raisonnable et précise-la \
en une phrase.
"""

OUTILS = [
    {
        "name": "executer_sql",
        "description": "Exécute une requête SQL SELECT (MariaDB, lecture seule) et renvoie les lignes "
                       f"(au plus {MAX_LIGNES}). Sert à explorer les données ; rien n'est affiché à l'écran.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"sql": {"type": "string", "description": "Une seule requête SELECT ou WITH … SELECT."}},
            "required": ["sql"],
            "additionalProperties": False,
        },
    },
    {
        "name": "afficher_tableau",
        "description": "Affiche à l'écran un tableau dont le contenu est le résultat de la requête SQL fournie. "
                       "Donne des alias lisibles en français aux colonnes, entre accents graves (ex. AS `Chiffre d'affaires`).",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "titre": {"type": "string"},
                "sql": {"type": "string", "description": "Requête SELECT dont le résultat forme le tableau."},
            },
            "required": ["titre", "sql"],
            "additionalProperties": False,
        },
    },
    {
        "name": "afficher_graphique",
        "description": "Affiche à l'écran un graphique construit à partir d'une requête SQL : la PREMIÈRE colonne "
                       "donne les étiquettes (axe X ou parts), chaque colonne suivante (numérique) est une série "
                       "dont le nom est l'alias de la colonne. Pour comparer des années mois par mois, renvoie une "
                       "ligne par mois et une colonne par année.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "titre": {"type": "string"},
                "type": {"type": "string", "enum": ["barres", "barres_empilees", "barres_horizontales",
                                                    "lignes", "camembert"]},
                "sql": {"type": "string"},
                "unite": {"type": "string", "enum": ["euros", "pieces", "pourcentage", "autre"]},
            },
            "required": ["titre", "type", "sql", "unite"],
            "additionalProperties": False,
        },
    },
]


class AssistantIndisponible(RuntimeError):
    pass


_engine_lecture = None


def engine_lecture():
    """Connexion dédiée avec le compte MariaDB en lecture seule."""
    global _engine_lecture
    if _engine_lecture is None:
        if not settings.assistant_db_password:
            raise AssistantIndisponible("ASSISTANT_DB_PASSWORD n'est pas configuré.")
        url = make_url(settings.database_url).set(
            username=settings.assistant_db_user, password=settings.assistant_db_password)
        eng = create_engine(url, pool_pre_ping=True, pool_size=2, pool_recycle=3600)

        @event.listens_for(eng, "connect")
        def _session_lecture(dbapi_cx, _):
            # Chaque session du compte assistant est en lecture seule et limitée à 10 s par requête
            with dbapi_cx.cursor() as cur:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                cur.execute("SET SESSION max_statement_time = 10")
        _engine_lecture = eng
    return _engine_lecture


def _json_val(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


def executer_sql(sql: str, limite: int = MAX_LIGNES) -> dict:
    sql = sql.strip().rstrip(";").strip()
    premier = sql.split(None, 1)[0].lower() if sql else ""
    if premier not in ("select", "with"):
        raise ValueError("Seules les requêtes SELECT (ou WITH … SELECT) sont autorisées.")
    with engine_lecture().connect() as cx:
        with cx.begin():
            # exec_driver_sql : le SQL est transmis tel quel (pas d'interprétation des « :nom »)
            res = cx.exec_driver_sql(sql.replace("%", "%%"))
            colonnes = list(res.keys())
            lignes = res.fetchmany(limite + 1)
    tronque = len(lignes) > limite
    return {
        "colonnes": colonnes,
        "lignes": [[_json_val(v) for v in r] for r in lignes[:limite]],
        "tronque": tronque,
    }


def _resume_pour_claude(res: dict, max_lignes: int = 60) -> str:
    """Résultat renvoyé à Claude (compact)."""
    out = {"colonnes": res["colonnes"], "nb_lignes": len(res["lignes"]),
           "lignes": res["lignes"][:max_lignes]}
    if res["tronque"] or len(res["lignes"]) > max_lignes:
        out["remarque"] = "résultat tronqué"
    return json.dumps(out, ensure_ascii=False, default=str)


def executer_outil(nom: str, entree: dict) -> tuple[str, dict | None, bool]:
    """Renvoie (contenu du tool_result, élément à afficher ou None, est_erreur)."""
    try:
        if nom == "executer_sql":
            return _resume_pour_claude(executer_sql(entree["sql"])), None, False
        if nom == "afficher_tableau":
            res = executer_sql(entree["sql"])
            elem = {"type": "tableau", "titre": entree.get("titre", ""), **res}
            return f"Tableau affiché ({len(res['lignes'])} lignes). " + _resume_pour_claude(res, 30), elem, False
        if nom == "afficher_graphique":
            res = executer_sql(entree["sql"])
            if len(res["colonnes"]) < 2:
                raise ValueError("Il faut au moins 2 colonnes : étiquettes puis une ou plusieurs séries.")
            elem = {
                "type": "graphique", "titre": entree.get("titre", ""),
                "graphique": entree.get("type", "barres"), "unite": entree.get("unite", "autre"),
                "etiquettes": [str(r[0]) for r in res["lignes"]],
                "series": [{"nom": c, "valeurs": [r[i] if isinstance(r[i], (int, float)) else None
                                                  for r in res["lignes"]]}
                           for i, c in enumerate(res["colonnes"][1:], start=1)],
            }
            return f"Graphique affiché ({len(res['lignes'])} points). " + _resume_pour_claude(res, 30), elem, False
        return f"Outil inconnu : {nom}", None, True
    except AssistantIndisponible:
        raise
    except Exception as e:  # erreur SQL : on la renvoie à Claude pour qu'il corrige sa requête
        log.info("Erreur outil %s : %s", nom, e)
        msg = str(getattr(e, "orig", None) or e).strip().splitlines()[0][:500]
        return f"Erreur : {msg}", None, True


def _client():
    if not settings.anthropic_api_key:
        raise AssistantIndisponible("ANTHROPIC_API_KEY n'est pas configurée.")
    import anthropic
    return anthropic.Anthropic(api_key=settings.anthropic_api_key, timeout=180.0)


def repondre(messages_api: list, question: str, client=None) -> tuple[list, list]:
    """Pose `question` à Claude dans la conversation `messages_api`.

    Renvoie (messages_api mis à jour, éléments à afficher pour ce tour).
    """
    import anthropic

    client = client or _client()
    engine_lecture()  # vérifie la configuration avant d'appeler l'API
    messages = list(messages_api)
    aujourd_hui = date.today().strftime("%d/%m/%Y")
    messages.append({"role": "user", "content": f"[Date du jour : {aujourd_hui}]\n{question}"})
    elements: list[dict] = []

    for _ in range(MAX_TOURS):
        try:
            reponse = client.beta.messages.create(
                model=settings.claude_model,
                max_tokens=16000,
                system=[{"type": "text", "text": SYSTEM_PROMPT}],
                tools=OUTILS,
                messages=messages,
                thinking={"type": "adaptive"},
                output_config={"effort": settings.claude_effort},
                cache_control={"type": "ephemeral"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.AuthenticationError:
            raise AssistantIndisponible("Clé API Anthropic refusée : vérifiez ANTHROPIC_API_KEY.")
        except anthropic.RateLimitError:
            elements.append({"type": "erreur", "texte": "Trop de demandes en ce moment, réessayez dans une minute."})
            break
        except anthropic.APIConnectionError:
            elements.append({"type": "erreur", "texte": "Impossible de joindre l'API Claude (réseau)."})
            break
        except anthropic.APIStatusError as e:
            elements.append({"type": "erreur", "texte": f"Erreur de l'API Claude ({e.status_code})."})
            log.warning("Erreur API Claude : %s", e)
            break

        if reponse.stop_reason == "refusal":
            elements.append({"type": "erreur", "texte": "Claude n'a pas pu répondre à cette demande."})
            break

        messages.append({"role": "assistant", "content": [b.to_dict() for b in reponse.content]})
        for b in reponse.content:
            if b.type == "text" and b.text.strip():
                elements.append({"type": "texte", "texte": b.text})

        if reponse.stop_reason == "pause_turn":
            continue
        if reponse.stop_reason == "max_tokens":
            elements.append({"type": "erreur", "texte": "Réponse interrompue (trop longue)."})
            break
        if reponse.stop_reason != "tool_use":
            break

        resultats = []
        for b in reponse.content:
            if b.type != "tool_use":
                continue
            contenu, elem, erreur = executer_outil(b.name, b.input if isinstance(b.input, dict) else {})
            if elem:
                elements.append(elem)
            resultats.append({"type": "tool_result", "tool_use_id": b.id, "content": contenu,
                              **({"is_error": True} if erreur else {})})
        messages.append({"role": "user", "content": resultats})
    else:
        elements.append({"type": "erreur", "texte": "Analyse trop longue : reformulez la question plus précisément."})

    # La conversation doit se terminer par un tour assistant pour pouvoir être poursuivie.
    if messages and messages[-1]["role"] == "user":
        if isinstance(messages[-1]["content"], str):
            messages.pop()
        else:
            messages.append({"role": "assistant", "content": [{"type": "text", "text": "(analyse interrompue)"}]})
    return messages, elements
