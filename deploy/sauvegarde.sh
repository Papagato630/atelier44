#!/bin/sh
# Sauvegarde quotidienne de la base MariaDB (à lancer par cron, voir README).
set -eu
cd "$(dirname "$0")/.."
DEST=${DEST:-/srv/sauvegardes/atelier44}
mkdir -p "$DEST"
FICHIER="$DEST/atelier44-$(date +%Y%m%d-%H%M).sql.gz"
if docker compose ps --status running --services 2>/dev/null | grep -qx db; then
 MariaDB installée sur le serveur : identifiants lus dans /root/.my.cnf# MariaDB fournie avec l'application (conteneur « db »)
 MariaDB installée sur le serveur : identifiants lus dans /root/.my.cnfdocker compose exec -T db sh -c 'exec mariadb-dump -uroot -p"$MARIADB_ROOT_PASSWORD" --single-transaction --routines --triggers atelier44' | gzip > "$FICHIER"
else
 MariaDB installée sur le serveur : identifiants lus dans /root/.my.cnf# MariaDB installée sur le serveur : identifiants lus dans /root/.my.cnf
 MariaDB installée sur le serveur : identifiants lus dans /root/.my.cnfmariadb-dump --single-transaction --routines --triggers atelier44 | gzip > "$FICHIER"
fi
# conserve 60 jours de sauvegardes
find "$DEST" -name 'atelier44-*.sql.gz' -mtime +60 -delete
echo "Sauvegarde : $FICHIER"
