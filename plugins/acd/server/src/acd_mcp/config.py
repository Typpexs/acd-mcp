"""Connexion ACD : variables d'environnement, puis trousseau du système.

Aucun fichier `.env` n'est lu : le dossier courant est celui du projet de l'utilisateur,
et un `.env` étranger ne doit jamais désigner un autre compte ACD.
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import keyring
from acd_client import ACDSettings
from acd_client.exceptions import ACDConfigurationError
from keyring.errors import KeyringError

SERVICE = "acd-mcp"
# Les valeurs que `acd-mcp configurer` range dans le trousseau.
STORED = ("base_url", "username", "password", "api_key")
_AUTH = ("username", "password", "uuid", "api_key")
_OPTIONS = ("client_ip", "ca_bundle", "timeout")
_TRUE = {"1", "true", "yes", "oui", "on"}
_FALSE = {"0", "false", "no", "non", "off"}
_PLACEHOLDER = re.compile(r"\$\{[\w.]+\}")

HELP = (
    "Connexion ACD non configurée. Dans l'application Claude : réglages de l'extension ACD. "
    "Dans Claude Code : `/plugin configure acd@acd-mcp`. Sinon : `acd-mcp configurer` une fois "
    "sur ce poste. Il faut l'adresse de l'API "
    "(https://…/cnx/api), puis soit un identifiant et un mot de passe, soit une clé API."
)


class ConfigProblem(ValueError):
    """Configuration absente ou incohérente ; le message ne contient aucune valeur."""


@dataclass(frozen=True, slots=True)
class Configuration:
    settings: ACDSettings
    allow_writes: bool
    allow_deletes: bool


def clean(value: str | None) -> str | None:
    """Une option de plugin laissée vide peut arriver vide ou non remplacée."""
    if value is None or not value.strip() or _PLACEHOLDER.fullmatch(value.strip()):
        return None
    return value.strip()


def secret(value: str | None) -> str | None:
    """Un mot de passe se garde tel quel, espaces compris."""
    return value if clean(value) is not None else None


def stored(name: str) -> str | None:
    try:
        value = keyring.get_password(SERVICE, name)
    except KeyringError:
        return None
    return secret(value) if name == "password" else clean(value)


def flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    value = clean(env.get(name))
    if value is None:
        return default
    if value.casefold() in _TRUE:
        return True
    if value.casefold() in _FALSE:
        return False
    raise ConfigProblem(f"{name} doit valoir true ou false.")


def allowed(env: Mapping[str, str] | None = None) -> tuple[bool, bool]:
    env = os.environ if env is None else env
    return flag(env, "ACD_ALLOW_WRITES", True), flag(env, "ACD_ALLOW_DELETES", False)


def load(env: Mapping[str, str] | None = None) -> Configuration:
    env = os.environ if env is None else env
    values: dict[str, str | None] = {
        name: clean(env.get("ACD_" + name.upper())) for name in ("base_url", *_AUTH, *_OPTIONS)
    }
    values["password"] = secret(env.get("ACD_PASSWORD"))
    if values["base_url"] is None:
        values["base_url"] = stored("base_url")
    # Un mode complet vient d'une seule source : jamais un mot de passe du trousseau
    # avec un identifiant des variables.
    if not any(values[name] for name in _AUTH):
        for name in ("username", "password", "api_key"):
            values[name] = stored(name)
    if values["base_url"] is None or not any(values[name] for name in _AUTH):
        raise ConfigProblem(HELP)
    if (values["username"] is None) != (values["password"] is None):
        raise ConfigProblem("L'identifiant et le mot de passe ACD vont ensemble : il en manque un.")
    modes = sum(values[name] is not None for name in ("username", "uuid", "api_key"))
    if modes != 1:
        raise ConfigProblem(
            "Renseigner un seul mode de connexion ACD : identifiant et mot de passe, ou clé API."
        )
    timeout = values.pop("timeout")
    ca_bundle = values.pop("ca_bundle")
    try:
        seconds = float(timeout) if timeout else 30.0
    except ValueError:
        raise ConfigProblem("ACD_TIMEOUT doit être un nombre de secondes.") from None
    try:
        settings = ACDSettings(
            _env_file=None,
            **values,
            ca_bundle=Path(ca_bundle).expanduser() if ca_bundle else None,
            timeout=seconds,
        )
    except ACDConfigurationError:
        raise ConfigProblem(
            "Configuration ACD refusée : l'adresse doit être une URL https complète, "
            "sans paramètre, en général terminée par /cnx/api."
        ) from None
    writes, deletes = allowed(env)
    return Configuration(settings, writes, deletes)
