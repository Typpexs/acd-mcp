import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import FakeACD, make_session
from mcp import Client

from acd_mcp.config import load
from acd_mcp.server import build
from acd_mcp.session import Session

pytestmark = pytest.mark.asyncio


async def call(server: Any, tool: str, **arguments: Any) -> tuple[bool, Any]:
    async with Client(server) as client:
        result = await client.call_tool(tool, arguments)
    text = result.content[0].text
    return result.is_error, text if result.is_error else json.loads(text)


async def test_server_starts_without_configuration() -> None:
    server = build(Session(lambda: load({})))
    failed, text = await call(server, "etat")
    assert failed and "non configurée" in text
    failed, data = await call(server, "catalogue", methode="accounting.get_ledger")
    assert not failed and "start_date" in data[0]["arguments"]["properties"]


async def test_read_tools_are_marked_read_only(server: Any) -> None:
    async with Client(server) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(tools) == {
        "etat",
        "catalogue",
        "lire",
        "ecrire",
        "supprimer",
        "saisir_ecriture",
        "lettrer",
        "deplacer_lignes",
    }
    readers = {name for name, tool in tools.items() if tool.annotations.read_only_hint}
    assert readers == {"etat", "catalogue", "lire"}


async def test_etat_shows_no_secret(server: Any) -> None:
    failed, data = await call(server, "etat")
    assert not failed
    assert data["connexion"] == "ok" and data["serveur"] == "acd.test"
    assert "inventé" not in json.dumps(data, ensure_ascii=False)


async def test_catalogue_covers_the_client_and_hides_session_selection(server: Any) -> None:
    failed, data = await call(server, "catalogue")
    assert not failed
    names = {(row[1], row[0]) for row in data["lignes"]}
    assert data["total"] == 95
    assert ("ecrire", "accounting.create_entry") in names
    assert ("supprimer", "ged.delete_documents") in names
    assert not any(name == "dossiers.select" for _, name in names)


async def test_every_method_has_a_schema() -> None:
    from acd_mcp.methods import catalogue

    for method in catalogue().values():
        assert method.schema()["type"] == "object"


async def test_ledger_is_paginated_and_restores_the_dossier(server: Any, fake: FakeACD) -> None:
    for amount in range(1, 6):
        fake.line("471000", debit=str(amount))
    failed, data = await call(
        server,
        "lire",
        methode="accounting.get_ledger",
        arguments={"start_date": "2025-01-01", "end_date": "2025-12-31"},
        dossier="D1",
        champs=["entry_line_id", "debit"],
        limite=2,
        decalage=2,
    )
    assert not failed
    assert data["colonnes"] == ["entry_line_id", "debit"]
    assert [row[1] for row in data["lignes"]] == ["3", "4"]
    assert (data["total"], data["suite"]) == (5, 4)
    assert fake.current == "ACCUEIL"


async def test_dossier_is_required_for_accounting(server: Any, fake: FakeACD) -> None:
    failed, text = await call(server, "lire", methode="journals.list_journals")
    assert failed and "indiquer `dossier`" in text
    assert fake.calls == []


async def test_wrong_tool_and_unknown_method_are_explained(server: Any, fake: FakeACD) -> None:
    failed, text = await call(
        server, "lire", methode="accounting.create_entry", arguments={}, dossier="D1"
    )
    assert failed and "`ecrire`" in text
    failed, text = await call(server, "lire", methode="accounting.inconnue", dossier="D1")
    assert failed and "inconnue" in text
    assert fake.calls == []


async def test_unknown_argument_is_refused_before_acd(server: Any, fake: FakeACD) -> None:
    failed, text = await call(
        server,
        "lire",
        methode="accounting.get_ledger",
        arguments={"debut": "2025-01-01"},
        dossier="D1",
    )
    assert failed and "debut" in text
    assert fake.calls == []


async def test_writes_and_deletes_follow_the_configuration(fake: FakeACD) -> None:
    closed = build(make_session(fake, writes=False))
    entry = {"journal": "BQ", "year": 2025, "month": 3, "lines": []}
    failed, text = await call(
        closed,
        "ecrire",
        methode="accounting.create_entry",
        arguments={"entry": entry},
        dossier="D1",
    )
    assert failed and "désactivées" in text
    failed, text = await call(closed, "lettrer", dossier="D1", lignes=[1, 2])
    assert failed and "désactivées" in text
    failed, text = await call(
        build(make_session(fake)),
        "supprimer",
        methode="ged.delete_documents",
        arguments={"document_ids": [1]},
    )
    assert failed and "suppressions" in text
    assert fake.calls == []


async def test_unbounded_basket_deletion_is_refused(fake: FakeACD) -> None:
    failed, text = await call(
        build(make_session(fake, deletes=True)),
        "supprimer",
        methode="panieres.delete_documents",
        dossier="D1",
    )
    assert failed and "identifiants" in text
    assert fake.calls == []


async def test_generic_write_is_sent_once_in_the_right_dossier(server: Any, fake: FakeACD) -> None:
    seen: list[str] = []

    def create(request: httpx.Request) -> httpx.Response:
        seen.append(fake.current)
        return httpx.Response(422, json={"message": "compte déjà présent"})

    fake.other["POST", "/v1/compta/comptes/generaux"] = create
    failed, schema = await call(server, "catalogue", methode="accounts.create_general_account")
    definitions = schema[0]["arguments"]["$defs"]
    required = next(iter(definitions.values())).get("required", [])
    arguments = {"account": {name: "606999" for name in required}}
    failed, text = await call(
        server,
        "ecrire",
        methode="accounts.create_general_account",
        arguments=arguments,
        dossier="D1",
    )
    assert failed and "Issue inconnue" in text
    assert seen == ["D1"]
    assert fake.current == "ACCUEIL"


async def test_document_upload_takes_a_local_path(
    server: Any, fake: FakeACD, tmp_path: Path
) -> None:
    sent: list[bytes] = []

    def upload(request: httpx.Request) -> httpx.Response:
        sent.append(request.read())
        return httpx.Response(200, json={})

    fake.other["POST", "/v1/ged/documents/emails"] = upload
    path = tmp_path / "message.eml"
    path.write_bytes(b"contenu fictif")
    failed, text = await call(
        server, "ecrire", methode="ged.add_email", arguments={"file": str(path / "absent")}
    )
    assert failed and "introuvable" in text and not sent
    await call(server, "ecrire", methode="ged.add_email", arguments={"file": str(path)})
    assert len(sent) == 1 and b"contenu fictif" in sent[0] and b"message.eml" in sent[0]


async def test_fec_is_saved_to_a_file(server: Any, fake: FakeACD) -> None:
    content = base64.b64encode(b"JournalCode\tEcritureLib\n").decode()
    fake.other["POST", "/v1/compta/fec"] = lambda _: httpx.Response(200, json=content)
    failed, schema = await call(server, "catalogue", methode="reports.get_fec")
    definition = next(iter(schema[0]["arguments"]["$defs"].values()))
    values = {"string": "2025-01-01", "boolean": True, "integer": 1}
    arguments = {
        "filter": {
            name: values[definition["properties"][name].get("type", "string")]
            for name in definition.get("required", [])
        }
    }
    failed, data = await call(
        server, "lire", methode="reports.get_fec", arguments=arguments, dossier="D1"
    )
    assert not failed, data
    assert Path(data["fichier"]).read_bytes() == b"JournalCode\tEcritureLib\n"


async def test_session_survives_a_failed_restoration(server: Any, fake: FakeACD) -> None:
    def select(request: httpx.Request) -> httpx.Response:
        code = json.loads(request.content)
        if code == "ACCUEIL":
            return httpx.Response(500)
        fake.current = code
        return httpx.Response(200, json={"UUID": "session-inventee"})

    fake.other["POST", "/v2/sessions/dossier"] = select
    failed, data = await call(server, "lire", methode="journals.list_journals", dossier="D1")
    assert not failed and data["total"] == 2


async def test_rejected_login_is_explained_without_the_secret(server: Any, fake: FakeACD) -> None:
    fake.other["POST", "/v1/authentification"] = lambda _: httpx.Response(
        401, json={"message": "compte inventé"}
    )
    failed, text = await call(server, "etat")
    assert failed and "identifiants" in text and "inventé" not in text


async def test_extension_manifest_matches_the_server(server: Any) -> None:
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "mcpb" / "manifest.json").read_text())
    plugin = json.loads((root.parent / ".claude-plugin" / "plugin.json").read_text())
    async with Client(server) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
    assert [tool["name"] for tool in manifest["tools"]] == names
    assert set(manifest["user_config"]) == set(plugin["userConfig"])
    for key, value in manifest["server"]["mcp_config"]["env"].items():
        if "user_config" in value:
            assert key == "ACD_" + value.removeprefix("${user_config.").removesuffix("}").upper()
