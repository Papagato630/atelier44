-- Exécuté une seule fois, à la création de la base par le conteneur MariaDB.
-- Le compte « atelier » de l'application doit pouvoir créer le compte en lecture seule de l'assistant
-- et lui accorder le droit SELECT sur les tables métier (et rien d'autre).
GRANT ALL PRIVILEGES ON `atelier44`.* TO 'atelier'@'%' WITH GRANT OPTION;
GRANT CREATE USER ON *.* TO 'atelier'@'%';
FLUSH PRIVILEGES;
