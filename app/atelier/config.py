"""Configuration lue dans les variables d'environnement (fichier .env en production)."""
import os
from dataclasses import dataclass, field


def _list(name: str) -> list[str]:
    return [x.strip() for x in os.environ.get(name, "").split(",") if x.strip()]


@dataclass(frozen=True)
class Settings:
    # Connexion principale (propriétaire du schéma)
    database_url: str = os.environ.get(
        "DATABASE_URL", "mysql+pymysql://atelier:atelier@localhost:3306/atelier44?charset=utf8mb4"
    )
    # Compte MariaDB en LECTURE SEULE utilisé par l'assistant Claude
    assistant_db_user: str = os.environ.get("ASSISTANT_DB_USER", "assistant_lecture")
    assistant_db_password: str = os.environ.get("ASSISTANT_DB_PASSWORD", "")
    # Assistant Claude
    anthropic_api_key: str = os.environ.get("ANTHROPIC_API_KEY", "")
    claude_model: str = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
    claude_effort: str = os.environ.get("CLAUDE_EFFORT", "medium")
    # Filtrage IP applicatif (en plus du filtrage fait par Caddy). Vide = désactivé.
    allowed_ips: list[str] = field(default_factory=lambda: _list("ALLOWED_IPS"))
    # Proxys de confiance dont on accepte l'en-tête X-Forwarded-For
    trusted_proxies: list[str] = field(
        default_factory=lambda: _list("TRUSTED_PROXIES") or ["127.0.0.1", "172.16.0.0/12", "10.0.0.0/8"]
    )
    nom_atelier: str = os.environ.get("NOM_ATELIER", "Atelier 44")


settings = Settings()
