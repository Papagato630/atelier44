#!/bin/sh
# Sauvegarde quotidienne de la base (à lancer par cron, voir README).
set -eu
cd "$(dirname "$0")/.."
DEST=${DEST:-/srv/sauvegardes/atelier44}
mkdir -p "$DEST"
FICHIER="$DEST/atelier44-$(date +%Y%m%d-%H%M).sql.gz"
docker compose exec -T db pg_dump -U atelier --clean --if-exists atelier44 | gzip > "$FICHIER"
# conserve 60 jours de sauvegardes
find "$DEST" -name 'atelier44-*.sql.gz' -mtime +60 -delete
echo "Sauvegarde : $FICHIER"
