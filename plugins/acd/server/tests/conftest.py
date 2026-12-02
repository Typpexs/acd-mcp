"""Faux ACD, entièrement inventé : aucun test ne sort de ce poste."""

import json
import os
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import httpx
import keyring
import pytest
from acd_client import ACDClient, ACDSettings, MutationPolicy
from keyring.backend import KeyringBackend

from acd_mcp import results
from acd_mcp.config import Configuration
from acd_mcp.server import build
from acd_mcp.session import Session

BASE = "https://acd.test/cnx/api"


class MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.values[service, username] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.values:
            raise keyring.errors.PasswordDeleteError("absent")
        del self.values[service, username]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[MemoryKeyring]:
    """Ni le trousseau, ni les variables, ni le dossier de téléchargement de ce poste."""
    for name in list(os.environ):
        if name.startswith("ACD_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("ACD_DOWNLOAD_DIR", str(tmp_path / "telechargements"))
    monkeypatch.setattr(results, "_directory", None)
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(previous)


def account(code: str, *, lettrable: bool = True, **extra: Any) -> dict[str, Any]:
    return {"Code": code, "Lib": f"Compte {code}", "Let": "O" if lettrable else "N", **extra}


class FakeACD:
    def __init__(self) -> None:
        self.current = "ACCUEIL"
        self.calls: list[tuple[str, str]] = []
        self.exercises = [
            {"Code": "2024", "DateDebut": "2024-01-01", "DateFin": "2024-12-31", "Cloture": True},
            {"Code": "2025", "DateDebut": "2025-01-01", "DateFin": "2025-12-31", "Courant": True},
        ]
        self.general = [
            account("471000"),
            account("627000", lettrable=False),
            account("658000", lettrable=False),
            account("512000", lettrable=False),
            account("400000", CptInactif=True),
            account("409000", CptInterdit=True),
        ]
        self.suppliers = [account("FEXEMPLE")]
        self.customers = [account("CEXEMPLE")]
        self.journals = [
            {"Code": "BQ", "Libelle": "Banque", "Nature": "Tresorerie"},
            {"Code": "AN", "Libelle": "A nouveau", "Nature": "ANouveau"},
        ]
        self.rows: list[dict[str, Any]] = []
        self.entries = 100
        self.lines = 1000
        self.letters = 0
        # Incidents à simuler : reçoivent la demande, agissent avant ou après l'enregistrement.
        self.create: Callable[[dict[str, Any]], httpx.Response] = self.save
        self.letter: Callable[[list[int]], httpx.Response] = self.save_lettering
        self.other: dict[tuple[str, str], Callable[[httpx.Request], httpx.Response]] = {}

    def line(self, compte: str, debit: str = "0", credit: str = "0", **extra: Any) -> int:
        """Ajoute une ligne au grand livre et renvoie son identifiant."""
        self.lines += 1
        self.entries += 1
        self.rows.append(
            {
                "Cpt": compte,
                "Jnl": "BQ",
                "DteEcr": "2025-03-14T00:00:00",
                "LibEcr": "OPERATION FICTIVE",
                "DebE": debit,
                "CreE": credit,
                "LetN": "",
                "LetNP1": False,
                "ISOMonnaie": "EUR",
                "EcritureId": self.entries,
                "LigneEcritureId": self.lines,
                **extra,
            }
        )
        return self.lines

    def row(self, line: int) -> dict[str, Any]:
        return next(row for row in self.rows if row["LigneEcritureId"] == line)

    def count(self, path: str) -> int:
        return sum(called == path for _, called in self.calls)

    def store(self, body: dict[str, Any], **changes: Any) -> int:
        self.entries += 1
        entry = self.entries
        for line in body["LignesEcriture"]:
            day = f"{body['Annee']:04}-{body['Mois']:02}-{line['Jour']:02}T00:00:00"
            self.line(
                line["Compte"],
                str(line["Debit"]),
                str(line["Credit"]),
                **{
                    "Jnl": body["Journal"],
                    "DteEcr": day,
                    "LibEcr": line.get("Libelle"),
                    "Piece": line.get("NumeroPiece") or "",
                    "Facture": line.get("NumeroFacture") or "",
                    **changes,
                },
            )
            self.rows[-1]["EcritureId"] = entry
        self.entries = entry
        return entry

    def save(self, body: dict[str, Any]) -> httpx.Response:
        return httpx.Response(200, json={"codeRetour": 0, "codeEcriture": self.store(body)})

    def save_lettering(self, ids: list[int]) -> httpx.Response:
        self.letters += 1
        for line in ids:
            self.row(line)["LetN"] = f"L{self.letters}"
        return httpx.Response(200, json={"codeRetour": 0})

    def ledger(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        start, end = body["DateDebut"][:10], body["DateFin"][:10]
        return [
            row
            for row in self.rows
            if start <= row["DteEcr"][:10] <= end
            and (not body.get("CodeJournaux") or row["Jnl"] in body["CodeJournaux"])
            and (not body.get("EcrituresIds") or row["EcritureId"] in body["EcrituresIds"])
            and (
                not body.get("LigneEcrituresIds")
                or row["LigneEcritureId"] in body["LigneEcrituresIds"]
            )
        ]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/cnx/api")
        self.calls.append((request.method, path))
        if (request.method, path) in self.other:
            return self.other[request.method, path](request)
        content = request.content
        body: Any = (
            json.loads(content, parse_float=Decimal)
            if content and request.headers.get("content-type", "").startswith("application/json")
            else None
        )
        match request.method, path:
            case "POST", "/v1/authentification":
                return httpx.Response(200, json={"UUID": "session-inventee"})
            case "GET", "/v1/sessions/dossier":
                return httpx.Response(200, json={"Code": self.current})
            case "POST", "/v2/sessions/dossier":
                self.current = body
                return httpx.Response(200, json={"UUID": "session-inventee"})
            case "GET", "/v1/compta/exercices":
                periods = [
                    {name: item[name] for name in ("DateDebut", "DateFin")} | {"Courant": 0}
                    for item in self.exercises
                ]
                return httpx.Response(200, json=periods)
            case "GET", "/v1/exercices":
                return httpx.Response(200, json=self.exercises)
            case "GET", "/v1/compta/comptes/generaux":
                return httpx.Response(200, json=self.general)
            case "GET", "/v1/compta/comptes/fournisseurs":
                return httpx.Response(200, json=self.suppliers)
            case "GET", "/v1/compta/comptes/clients":
                return httpx.Response(200, json=self.customers)
            case "GET", "/v1/compta/comptes/collectifs":
                return httpx.Response(200, json=[])
            case "GET", "/v1/compta/journal":
                return httpx.Response(200, json=self.journals)
            case "POST", "/v2/compta/grandlivre":
                return httpx.Response(200, json=self.ledger(body))
            case "POST", "/v1/compta/ecriture":
                return self.create(body)
            case "POST", "/v1/compta/ecriture/lettrage":
                return self.letter(body["CodesLignesEcriture"])
        return httpx.Response(404, json={"message": "route absente du faux ACD"})


def settings() -> ACDSettings:
    return ACDSettings(_env_file=None, base_url=BASE, username="compte", password="inventé")


def make_session(fake: FakeACD, *, writes: bool = True, deletes: bool = False) -> Session:
    configuration = Configuration(settings(), writes, deletes)

    def builder(configuration: Configuration) -> ACDClient:
        return ACDClient(
            configuration.settings,
            httpx.Client(base_url=BASE + "/", transport=httpx.MockTransport(fake)),
            mutation_policy=MutationPolicy(
                allow_writes=configuration.allow_writes,
                allow_deletes=configuration.allow_deletes,
            ),
        )

    return Session(lambda: configuration, builder)


@pytest.fixture
def fake() -> FakeACD:
    return FakeACD()


@pytest.fixture
def session(fake: FakeACD) -> Session:
    return make_session(fake)


@pytest.fixture
def server(session: Session) -> Any:
    return build(session)
