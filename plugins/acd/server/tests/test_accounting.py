from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest
from conftest import FakeACD, make_session

from acd_mcp.accounting import (
    LigneSaisie,
    deplacer_lignes,
    lettrer,
    saisir_ecriture,
)
from acd_mcp.session import Refus, Session

CREATE = "/v1/compta/ecriture"
LETTER = "/v1/compta/ecriture/lettrage"
DAY = date(2025, 3, 14)


def lines(amount: str = "120.50") -> list[LigneSaisie]:
    return [
        LigneSaisie(compte="627000", debit=Decimal(amount), libelle="FRAIS FICTIFS "),
        LigneSaisie(compte="512000", credit=Decimal(amount), libelle="FRAIS FICTIFS "),
    ]


# --- Déplacement


def test_move_reverses_posts_and_letters(session: Session, fake: FakeACD) -> None:
    source = fake.line("471000", debit="120.50", Facture="F-1")
    result = deplacer_lignes(session, "D1", [source], "627000")
    assert result["etat"] == "termine" and result["non_traitees"] == []
    assert result["lignes"][0]["etat"] == "deplacee"  # type: ignore[index]
    reversal, posting = fake.rows[1:]
    assert (reversal["Cpt"], reversal["DebE"], reversal["CreE"]) == ("471000", "0", "120.50")
    assert (posting["Cpt"], posting["DebE"], posting["CreE"]) == ("627000", "120.50", "0")
    for row in (reversal, posting):
        assert row["Jnl"] == "BQ" and row["DteEcr"] == "2025-03-14T00:00:00"
        assert row["LibEcr"] == "OPERATION FICTIVE" and row["Facture"] == "F-1"
        assert row["Piece"] == f"MCP-{source}"
    assert fake.row(source)["LetN"] == reversal["LetN"] == "L1"
    assert posting["LetN"] == ""
    assert fake.current == "ACCUEIL"


def test_move_of_a_credit_to_a_customer(session: Session, fake: FakeACD) -> None:
    source = fake.line("471000", credit="75")
    result = deplacer_lignes(session, "D1", [source], "CEXEMPLE", libelle="REGLEMENT FICTIF")
    assert result["etat"] == "termine"
    reversal, posting = fake.rows[1:]
    assert (reversal["DebE"], posting["CreE"]) == ("75", "75")
    assert posting["LibEcr"] == "REGLEMENT FICTIF"


def test_preview_writes_nothing(fake: FakeACD) -> None:
    source = fake.line("471000", debit="10")
    result = deplacer_lignes(
        make_session(fake, writes=False), "D1", [source], "627000", apercu=True
    )
    assert result["etat"] == "apercu"
    assert fake.count(CREATE) == fake.count(LETTER) == 0


def test_second_call_changes_nothing(session: Session, fake: FakeACD) -> None:
    source = fake.line("471000", debit="10")
    deplacer_lignes(session, "D1", [source], "627000")
    result = deplacer_lignes(session, "D1", [source], "627000")
    assert result["etat"] == "termine"
    assert fake.count(CREATE) == fake.count(LETTER) == 1


def test_second_call_to_another_account_is_refused(session: Session, fake: FakeACD) -> None:
    source = fake.line("471000", debit="10")
    deplacer_lignes(session, "D1", [source], "627000")
    with pytest.raises(Refus, match="déjà déplacée autrement"):
        deplacer_lignes(session, "D1", [source], "658000")
    assert fake.count(CREATE) == 1


def test_lost_response_is_recovered_by_reading(session: Session, fake: FakeACD) -> None:
    source = fake.line("471000", debit="10")

    def lost(body: dict[str, Any]) -> httpx.Response:
        fake.store(body)
        raise httpx.ReadTimeout("perdu")

    fake.create = lost
    result = deplacer_lignes(session, "D1", [source], "627000")
    assert result["etat"] == "termine"
    assert fake.count(CREATE) == 1


def test_unknown_outcome_stops_and_is_never_replayed(session: Session, fake: FakeACD) -> None:
    first, second = fake.line("471000", debit="10"), fake.line("471000", debit="20")

    def lost(body: dict[str, Any]) -> httpx.Response:
        raise httpx.ReadTimeout("perdu")

    fake.create = lost
    result = deplacer_lignes(session, "D1", [first, second], "627000")
    assert result["etat"] == "interrompu" and result["non_traitees"] == [second]
    assert result["lignes"][0]["etat"] == "issue_inconnue"  # type: ignore[index]
    assert fake.count(CREATE) == 1 and fake.count(LETTER) == 0


def test_late_creation_is_found_by_the_next_call(session: Session, fake: FakeACD) -> None:
    """ACD enregistre après la relecture : relancer lettre sans créer une seconde fois."""
    source = fake.line("471000", debit="10")
    late: list[dict[str, Any]] = []

    def lost(body: dict[str, Any]) -> httpx.Response:
        late.append(body)
        raise httpx.ReadTimeout("perdu")

    fake.create = lost
    assert deplacer_lignes(session, "D1", [source], "627000")["etat"] == "interrompu"
    fake.store(late[0])
    assert deplacer_lignes(session, "D1", [source], "627000")["etat"] == "termine"
    assert fake.count(CREATE) == 1 and fake.count(LETTER) == 1


def test_failed_lettering_is_resumed(session: Session, fake: FakeACD) -> None:
    source = fake.line("471000", debit="10")
    fake.letter = lambda ids: httpx.Response(422, json={"message": "refus fictif"})
    result = deplacer_lignes(session, "D1", [source], "627000")
    assert result["etat"] == "interrompu"
    assert result["lignes"][0]["etat"] == "creee_non_lettree"  # type: ignore[index]
    fake.letter = fake.save_lettering
    assert deplacer_lignes(session, "D1", [source], "627000")["etat"] == "termine"
    assert fake.count(CREATE) == 1


def test_lost_lettering_response_is_recovered(session: Session, fake: FakeACD) -> None:
    source = fake.line("471000", debit="10")

    def lost(ids: list[int]) -> httpx.Response:
        fake.save_lettering(ids)
        raise httpx.ReadTimeout("perdu")

    fake.letter = lost
    assert deplacer_lignes(session, "D1", [source], "627000")["etat"] == "termine"
    assert fake.count(LETTER) == 1


def test_altered_entry_is_reported_and_not_lettered(session: Session, fake: FakeACD) -> None:
    source = fake.line("471000", debit="10")
    fake.create = lambda body: httpx.Response(
        200, json={"codeEcriture": fake.store(body, LibEcr="AUTRE LIBELLE")}
    )
    result = deplacer_lignes(session, "D1", [source], "627000")
    assert result["lignes"][0]["etat"] == "differente"  # type: ignore[index]
    assert fake.count(LETTER) == 0


def test_not_letterable_source_is_moved_without_lettering(session: Session, fake: FakeACD) -> None:
    source = fake.line("658000", debit="10")
    result = deplacer_lignes(session, "D1", [source], "627000")
    assert result["etat"] == "termine"
    assert result["lignes"][0]["etat"] == "deplacee_sans_lettrage"  # type: ignore[index]
    assert fake.count(LETTER) == 0
    again = deplacer_lignes(session, "D1", [source], "627000")
    assert again["etat"] == "termine" and fake.count(CREATE) == 1


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"LetN": "AA"}, "déjà lettrée"),
        ({"LetNP1": True}, "déjà lettrée"),
        ({"ISOMonnaie": "USD"}, "devise"),
        ({"CreE": "10"}, "montant"),
        ({"DebE": "-10"}, "montant"),
        ({"Jnl": "AN"}, "à-nouveau"),
        ({"Jnl": "ZZ"}, "journal ZZ"),
        ({"Cpt": "627000"}, "déjà sur le compte"),
        ({"DteEcr": "2024-06-01T00:00:00"}, "introuvables"),
    ],
)
def test_unsafe_sources_are_refused_before_any_write(
    session: Session, fake: FakeACD, changes: dict[str, Any], reason: str
) -> None:
    good = fake.line("471000", debit="5")
    bad = fake.line("471000", **{"debit": "10"})
    fake.row(bad).update(changes)
    with pytest.raises(Refus, match=reason):
        deplacer_lignes(session, "D1", [good, bad], "627000")
    assert fake.count(CREATE) == fake.count(LETTER) == 0


@pytest.mark.parametrize("compte", ["ABSENT", "400000", "409000"])
def test_unusable_target_is_refused(session: Session, fake: FakeACD, compte: str) -> None:
    source = fake.line("471000", debit="10")
    with pytest.raises(Refus, match="compte"):
        deplacer_lignes(session, "D1", [source], compte)
    assert fake.count(CREATE) == 0


def test_closed_exercise_is_refused(session: Session, fake: FakeACD) -> None:
    source = fake.line("471000", debit="10")
    with pytest.raises(Refus, match="clôturé"):
        deplacer_lignes(session, "D1", [source], "627000", exercice="2024")


# --- Saisie


def test_entry_is_created_and_read_back(session: Session, fake: FakeACD) -> None:
    result = saisir_ecriture(session, "D1", "BQ", DAY, lines())
    assert result["etat"] == "creee"
    assert [row["Cpt"] for row in fake.rows] == ["627000", "512000"]


def test_identical_entry_is_refused(session: Session, fake: FakeACD) -> None:
    saisir_ecriture(session, "D1", "BQ", DAY, lines())
    with pytest.raises(Refus, match="identique"):
        saisir_ecriture(session, "D1", "BQ", DAY, lines())
    assert fake.count(CREATE) == 1


def test_refused_entry_says_why(session: Session, fake: FakeACD) -> None:
    fake.create = lambda body: httpx.Response(
        422, json={"codeRetour": 1, "listeErreurs": [{"Description": "motif fictif"}]}
    )
    result = saisir_ecriture(session, "D1", "BQ", DAY, lines())
    assert result["etat"] == "non_creee"
    assert "motif fictif" in str(result["messages"])


def test_server_error_is_an_unknown_outcome(session: Session, fake: FakeACD) -> None:
    fake.create = lambda body: httpx.Response(500)
    result = saisir_ecriture(session, "D1", "BQ", DAY, lines())
    assert result["etat"] == "issue_inconnue"
    assert fake.count(CREATE) == 1


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (lines()[:1], "deux lignes"),
        ([lines()[0], lines("1")[1]], "équilibre"),
        (lines("1.005"), "décimales"),
        ([LigneSaisie(compte="627000", libelle="VIDE"), lines()[1]], "un seul montant"),
    ],
)
def test_malformed_entries_never_reach_acd(
    session: Session, fake: FakeACD, entry: list[LigneSaisie], reason: str
) -> None:
    with pytest.raises(Refus, match=reason):
        saisir_ecriture(session, "D1", "BQ", DAY, entry)
    assert fake.calls == []


def test_entry_outside_open_exercises_is_refused(session: Session, fake: FakeACD) -> None:
    with pytest.raises(Refus, match="Aucun exercice ouvert"):
        saisir_ecriture(session, "D1", "BQ", date(2024, 5, 1), lines())
    assert fake.count(CREATE) == 0


# --- Lettrage


def test_lettering(session: Session, fake: FakeACD) -> None:
    ids = [
        fake.line("FEXEMPLE", credit="30"),
        fake.line("FEXEMPLE", debit="10"),
        fake.line("FEXEMPLE", debit="20"),
    ]
    result = lettrer(session, "D1", ids)
    assert result["etat"] == "lettrees" and result["lettrage"] == "L1"
    assert lettrer(session, "D1", ids)["etat"] == "deja_lettrees"
    assert fake.count(LETTER) == 1


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        (("FEXEMPLE", {"debit": "29"}), "équilibrent"),
        (("CEXEMPLE", {"debit": "30"}), "même compte"),
        (("FEXEMPLE", {"debit": "30", "LetN": "A"}), "déjà lettrées"),
        (("FEXEMPLE", {"debit": "30", "ISOMonnaie": "USD"}), "devise"),
    ],
)
def test_unsafe_lettering_is_refused(
    session: Session, fake: FakeACD, second: tuple[str, dict[str, Any]], reason: str
) -> None:
    first = fake.line("FEXEMPLE", credit="30")
    other = fake.line(second[0], **second[1])
    with pytest.raises(Refus, match=reason):
        lettrer(session, "D1", [first, other])
    assert fake.count(LETTER) == 0


def test_not_letterable_account_is_refused(session: Session, fake: FakeACD) -> None:
    ids = [fake.line("512000", credit="30"), fake.line("512000", debit="30")]
    with pytest.raises(Refus, match="pas lettrable"):
        lettrer(session, "D1", ids)


def test_unopened_dossier_is_refused(session: Session, fake: FakeACD) -> None:
    fake.other["POST", "/v2/sessions/dossier"] = lambda _: httpx.Response(
        200, json={"UUID": "session-inventee"}
    )
    with pytest.raises(Refus, match="n'a pas ouvert"):
        lettrer(session, "D1", [1, 2])
    assert fake.count(LETTER) == 0
