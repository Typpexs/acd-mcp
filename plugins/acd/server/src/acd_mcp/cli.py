"""`acd-mcp` : le serveur, et la configuration du trousseau de ce poste."""

import argparse
import getpass
import sys

import keyring
from acd_client.exceptions import ACDError
from keyring.errors import KeyringError, PasswordDeleteError

from acd_mcp.config import SERVICE, STORED, ConfigProblem
from acd_mcp.errors import explain
from acd_mcp.server import build
from acd_mcp.session import Session


def _forget(*names: str) -> None:
    for name in names:
        try:
            keyring.delete_password(SERVICE, name)
        except PasswordDeleteError:
            continue


def oublier() -> int:
    _forget(*STORED)
    print("Connexion ACD retirée du trousseau de ce poste.")
    return 0


def tester() -> int:
    session = Session()
    try:
        with session.client() as acd:
            acd.authenticate()
    except (ConfigProblem, ACDError) as error:
        print(explain(error), file=sys.stderr)
        return 1
    finally:
        session.reset()
    print("Connexion ACD : ok.")
    return 0


def configurer() -> int:
    print("Connexion ACD, rangée dans le trousseau de ce poste.")
    address = input("Adresse de l'API (https://…/cnx/api) : ").strip()
    key_mode = input("Connexion par clé API ? (o/N) : ").strip().casefold() in {"o", "oui"}
    if key_mode:
        values = {"api_key": getpass.getpass("Clé API (saisie masquée) : ").strip()}
    else:
        values = {
            "username": input("Identifiant ACD : ").strip(),
            "password": getpass.getpass("Mot de passe (saisie masquée) : "),
        }
    if not address or not all(values.values()):
        print("Rien n'a été enregistré : une valeur est vide.", file=sys.stderr)
        return 1
    _forget(*STORED)
    for name, value in {"base_url": address, **values}.items():
        keyring.set_password(SERVICE, name, value)
    return tester()


def main() -> int:
    parser = argparse.ArgumentParser(prog="acd-mcp", description="Serveur MCP pour ACD.")
    parser.add_argument(
        "action",
        nargs="?",
        default="servir",
        choices=("servir", "configurer", "tester", "oublier"),
    )
    action = parser.parse_args().action
    if action == "servir":
        build().run(transport="stdio")
        return 0
    try:
        return {"configurer": configurer, "tester": tester, "oublier": oublier}[action]()
    except KeyringError:
        print(
            "Le trousseau de ce poste n'est pas disponible : utiliser les variables ACD_*.",
            file=sys.stderr,
        )
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nInterrompu.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
