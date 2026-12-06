# Atelier 44 – gestion des ventes, des stocks et des points de vente

Application web qui remplace le fichier Excel « VENTE ET STOCK 2026 ». Elle sert à :

- **saisir les ventes** (salon, vente directe, Wix, commandes pro) en quelques clics, avec le prix proposé automatiquement ;
- **gérer les dépôts-ventes** : un seul écran « Passage » enregistre les ventes constatées, le réassort et les reprises ;
- **suivre le stock** de l'atelier et de chaque dépôt. Le stock n'est jamais saisi à la main, il est calculé à partir des mouvements ;
- **consulter les statistiques** : CA mensuel comparé sur plusieurs années, canaux de vente, points de vente, gammes, top produits, rentabilité des salons, stock dormant ;
- **interroger Claude** en langage naturel. La réponse s'affiche sous forme de texte, de tableau ou de graphique.

L'architecture détaillée est décrite dans [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

---

## 1. Installation sur le serveur OVH

Prérequis : un serveur Linux (Debian/Ubuntu) dont vous êtes administratrice, et un sous-domaine (par exemple `gestion.mondomaine.fr`).

### 1.1 DNS
Dans l'espace client OVH, rubrique **Noms de domaine → Zone DNS**, ajoutez un enregistrement **A** (et **AAAA** si vous avez de l'IPv6). Il fait pointer le sous-domaine vers l'adresse IP du serveur.

### 1.2 Docker
```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER   # puis se reconnecter
```

### 1.3 Récupérer l'application et la configurer
```bash
sudo mkdir -p /srv && cd /srv
git clone https://github.com/papagato630/atelier44.git
cd atelier44
cp .env.example .env
nano .env
```
### 1.3 bis Préparer la base dans votre MariaDB
L'application utilise la MariaDB déjà installée sur le serveur (version 10.6 ou plus récente ; `mariadb --version` l'affiche). Elle a sa propre base, `atelier44`, séparée de vos autres bases.

1. Connectez-vous en administrateur avec `sudo mariadb`, puis créez la base et le compte de l'application. Remplacez le mot de passe par un mot de passe long, par exemple généré avec `openssl rand -hex 24` :
   ```sql
   CREATE DATABASE atelier44 CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
   CREATE USER 'atelier'@'localhost' IDENTIFIED BY 'MOT_DE_PASSE_ATELIER';
   GRANT ALL PRIVILEGES ON atelier44.* TO 'atelier'@'localhost' WITH GRANT OPTION;
   GRANT CREATE USER ON *.* TO 'atelier'@'localhost';
   ```
   Les deux derniers droits permettent à l'application de créer elle-même le compte en lecture seule de l'assistant Claude, avec un accès limité à la base `atelier44`.
   Vous préférez ne pas les accorder ? Donnez seulement `GRANT ALL PRIVILEGES ON atelier44.* TO 'atelier'@'localhost';`. Après le premier démarrage (§ 1.4), lancez `docker compose exec app python -m atelier.schema --sql-compte-lecture`, puis exécutez les commandes affichées avec `sudo mariadb`.
2. Vérifiez où se trouve le socket de MariaDB : `sudo mariadb -e "SELECT @@socket"`. Sur Debian ou Ubuntu, c'est en général `/run/mysqld/mysqld.sock`.

**Comment l'application se connecte :** par ce socket local. Le dossier du socket est partagé avec le conteneur. Vous n'avez donc rien à changer dans la configuration de MariaDB, et elle reste fermée au réseau.

Dans `.env`, renseignez :

| Variable | Rôle |
|---|---|
| `DOMAINE` | votre sous-domaine |
| `IPS_AUTORISEES` / `ALLOWED_IPS` | les adresses IP autorisées : celle de la box à la maison, éventuellement celle du téléphone ou du dépôt. La première liste est séparée par des espaces, la seconde par des virgules. **Les valeurs du fichier d'exemple (`203.0.113.10`, `2001:db8:…`) sont des adresses fictives, réservées à la documentation : remplacez-les par les vôtres.** Votre IP actuelle est affichée sur https://mon-ip.io |
| `DATABASE_URL` | remplacez `MOT_DE_PASSE_ATELIER` par le mot de passe choisi au § 1.3 bis. Si ce mot de passe contient des caractères spéciaux (`@ : / ? # &`), préférez-en un fait de lettres et de chiffres (`openssl rand -hex 24`) |
| `MARIADB_SOCKET_DIR` | le dossier du socket trouvé au § 1.3 bis (par défaut `/run/mysqld`) |
| `ASSISTANT_DB_PASSWORD` | un autre mot de passe long, pour le compte en lecture seule de l'assistant |
| `ANTHROPIC_API_KEY` | la clé API Claude (voir § 4) |

> **Votre adresse IP change-t-elle ?** Beaucoup de box ont une IP fixe (c'est le cas chez Free et Orange en général), d'autres non. Si la vôtre change, il faudra mettre à jour `.env` puis relancer `docker compose up -d`. Autre solution : décommenter la protection par mot de passe dans `deploy/Caddyfile` (voir § 5).

### 1.4 Démarrer
```bash
docker compose up -d --build
docker compose ps        # les services app et caddy doivent être « running/healthy »
docker compose logs app  # en cas de problème de connexion à la base
```
Caddy obtient automatiquement le certificat HTTPS. Les ports 80 et 443 du serveur doivent être libres et ouverts. Au premier démarrage, l'application crée elle-même ses tables, ses vues et le compte en lecture seule de l'assistant.

> **Variante : utiliser une MariaDB dédiée, dans un conteneur.** Dans `.env`, supprimez `DATABASE_URL`, mettez `COMPOSE_PROFILES=db,caddy` et renseignez `DB_PASSWORD` et `DB_ROOT_PASSWORD`. Une MariaDB 11.4 est alors lancée dans le conteneur `db`, avec ses données dans un volume Docker.

> **Un Nginx ou un Apache tourne déjà sur le serveur ?** Videz `COMPOSE_PROFILES` dans `.env` pour ne pas lancer Caddy. L'application écoute alors sur `127.0.0.1:8044` : ajoutez un *virtual host* qui y renvoie le trafic, avec le filtrage IP. Exemple Nginx :
> ```nginx
> server {
>   server_name gestion.mondomaine.fr;
>   allow 203.0.113.10;  deny all;   # remplacer par VOTRE adresse IP
>   location / { proxy_pass http://127.0.0.1:8044;
>                proxy_set_header X-Forwarded-For $remote_addr; proxy_read_timeout 300s; }
>   # + certificat : sudo certbot --nginx -d gestion.mondomaine.fr
> }
> ```

### 1.5 Reprendre les données du fichier Excel (une seule fois)
Copiez le fichier `VENTE ET STOCK 2026.xlsx` dans le dossier `import/` du serveur (par exemple avec `scp`, ou WinSCP sous Windows), puis lancez :
```bash
docker compose exec app python -m atelier.import_excel "/import/VENTE ET STOCK 2026.xlsx"
```
Le script affiche un compte rendu. À titre de contrôle, voici le résultat obtenu sur votre fichier :
- 118 ventes 2026, soit **5 566,73 €** : identique au fichier, mois par mois ;
- 37 dépenses 2026, soit **2 111,72 €** : identique aux charges 2026 du fichier ;
- le stock actuel de chaque dépôt (solde de décembre de « STOCK ACTIVITE »), soit 103 pièces ;
- l'historique mensuel 2024-2025 et le récapitulatif annuel 2023-2025.

### 1.6 Premier inventaire de l'atelier
Le fichier Excel ne contient pas de stock d'atelier fiable. Le stock de l'atelier part donc de zéro. Allez dans **Stock → Inventaire**, choisissez « Atelier » et saisissez les quantités comptées. Faites de même pour Lo Depaus Venda (LDV), dont le stock n'était pas suivi dans le fichier.

### 1.7 Sauvegardes automatiques
```bash
sudo crontab -e
# ajouter la ligne : sauvegarde chaque nuit à 3 h
0 3 * * * /srv/atelier44/deploy/sauvegarde.sh >> /var/log/atelier44-sauvegarde.log 2>&1
```
Le script utilise `mariadb-dump` en administrateur (root se connecte à MariaDB sans mot de passe sous Debian/Ubuntu ; sinon, mettez ses identifiants dans `/root/.my.cnf`).
Pour restaurer une sauvegarde : `gunzip -c fichier.sql.gz | sudo mariadb atelier44`. Avec la variante en conteneur : `gunzip -c fichier.sql.gz | docker compose exec -T db sh -c 'mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" atelier44'`.
Conseil : copiez aussi régulièrement `/srv/sauvegardes` hors du serveur, par exemple sur le stockage de sauvegarde OVH.

### 1.8 Mettre à jour l'application
```bash
cd /srv/atelier44 && git pull && docker compose up -d --build
```

---

## 2. Utilisation au quotidien

| Situation | Écran | Ce qu'il faut saisir |
|---|---|---|
| Je termine des pièces à l'atelier | Stock → **Production** | la quantité par modèle |
| Je passe chez un dépôt-vente | Dépôts-ventes → **Passage** | pour chaque produit, le nombre vendu **ou** le nombre restant compté, plus le réassort apporté. Ventes, sorties de stock et transfert depuis l'atelier sont enregistrés en une seule fois |
| Je vends sur un salon ou en direct | **+ Nouvelle vente** | le point de vente, puis la recherche d'un produit suivie d'Entrée, autant de fois que nécessaire. Le prix est proposé automatiquement |
| Commande Wix | **+ Nouvelle vente** → Site Wix | idem ; le prix proposé inclut la majoration de +4 € |
| Je dépose des pièces sans relevé | Stock → **Déposer / reprendre** | l'emplacement de départ, l'emplacement d'arrivée et les quantités |
| J'ai payé une facture | **Dépenses** | la date, la catégorie, le montant, et éventuellement le salon ou le dépôt concerné |
| Nouveau salon, nouveau dépôt | **Points de vente → +** | le nom, le type et, si besoin, des tarifs propres au lieu (prix net/public) |

Principes :
- **Chaque information n'est saisie qu'une fois.** Une vente met à jour le stock ; un passage met à jour la vente, le stock du dépôt et celui de l'atelier.
- **Modifier ou supprimer une vente** remet automatiquement le stock d'aplomb.
- **Pour un dépôt-vente, le montant enregistré est le prix net qui vous revient**, comme dans le fichier Excel. Les tarifs net/public de chaque dépôt ont été repris.
- **Un stock négatif** signale une pièce vendue qui n'avait pas été comptée : un inventaire de l'emplacement corrige l'écart.

## 3. Statistiques
Le **Tableau de bord** et la page **Statistiques** affichent :
- le CA du mois et de l'année comparé à N-1 ;
- le CA mensuel et le CA cumulé sur 2024, 2025 et 2026 ;
- le CA, les charges et le solde par an depuis 2023 ;
- la répartition par canal, par point de vente et par gamme ;
- le top des produits et la rentabilité des salons (CA moins les frais d'emplacement) ;
- le suivi des dépôts (stock en dépôt, ventes sur 90 jours) et le stock dormant.

## 4. Assistant Claude
1. Créez un compte sur la console Claude (https://platform.claude.com), ajoutez un moyen de paiement et créez une **clé API**.
2. Copiez-la dans `.env` (`ANTHROPIC_API_KEY=...`), puis lancez `docker compose up -d`.
3. Dans le menu **Assistant Claude**, posez vos questions, par exemple :
   « Compare mon CA de septembre à décembre entre 2025 et 2026 en graphique », « Quels produits n'ai-je pas vendus depuis 6 mois ? », « Combien me rapporte La Bardane par mois en moyenne ? ».

Fonctionnement : Claude écrit des requêtes SQL et le serveur les exécute avec un compte MariaDB **en lecture seule**. Claude ne peut donc rien modifier. Les chiffres des tableaux et graphiques viennent directement de la base. Les conversations sont conservées et peuvent être reprises.

Coût : facturation à l'usage. Avec le modèle par défaut (`claude-opus-5-5`, 4 $ par million de jetons en entrée, 20 $ en sortie), une question coûte en général **quelques centimes**. Pour réduire le coût, mettez `CLAUDE_EFFORT=low` ; pour plus de précision, `high`. Vous pouvez aussi définir une limite de dépense mensuelle dans la console Claude.

## 5. Sécurité
- **Filtrage IP à deux niveaux** : Caddy refuse toute adresse non listée (erreur 403), et l'application refait le même contrôle.
- **HTTPS** automatique (Let's Encrypt).
- **La base de données n'est pas exposée sur Internet** : seul le réseau Docker interne y accède.
- **L'assistant passe par un compte MariaDB dédié** : droit `SELECT` sur les seules tables métier, session en lecture seule, 10 s maximum par requête, sans accès aux conversations ni aux fichiers du serveur (pas de droit `FILE`).
- **Mot de passe en plus (facultatif)** : générez une empreinte avec `docker compose exec caddy caddy hash-password`, mettez-la dans `.env` (`MOT_DE_PASSE_HACHE=...`, en doublant chaque `$` en `$$`), puis décommentez le bloc `basic_auth` du `deploy/Caddyfile` et relancez.

## 6. Développement local
```bash
cd app
pip install -r requirements.txt
export DATABASE_URL="mysql+pymysql://atelier:atelier@localhost:3306/atelier44?charset=utf8mb4" ASSISTANT_DB_PASSWORD=dev
python -m atelier.import_excel chemin/vers/fichier.xlsx
uvicorn atelier.main:app --reload --port 8044
```
