"""Opérations comptables composées : contrôler, écrire une seule fois, relire, dire ce qui est vrai.

ACD n'offre ni modification, ni suppression d'écriture, ni délettrage par l'API. Déplacer
une ligne consiste donc à la contre-passer sur son compte, à la reporter sur le bon, puis à
lettrer l'origine avec sa contrepartie. Une demande d'écriture n'est jamais renvoyée.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

from acd_client import ACDClient
from acd_client.exceptions import ACDError, ACDValidationError
from acd_client.models.accounting import Account, Exercise, LedgerEntry
from acd_client.models.accounting_mutations import (
    EntryCreateV1,
    EntryLettering,
    EntryLine,
    RetourEcriture,
)
from pydantic import BaseModel, ConfigDict, Field

from acd_mcp.errors import UNKNOWN, entry_errors, explain
from acd_mcp.session import Refus, Session, check_dossier

MAX_LINES = 50
MAX_LABEL = 50
MAX_PIECE = 16
DEFAULT_LABEL = "Reclassement"
CENT = Decimal("0.01")


class LigneSaisie(BaseModel):
    """Une ligne d'écriture : un compte et un seul sens, débit ou crédit."""

    model_config = ConfigDict(extra="forbid")

    compte: Annotated[str, Field(min_length=1, description="Code exact du compte ACD.")]
    debit: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)] = Decimal(0)
    credit: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)] = Decimal(0)
    libelle: Annotated[str, Field(min_length=1, max_length=MAX_LABEL)]
    piece: Annotated[str | None, Field(max_length=MAX_PIECE)] = None
    facture: str | None = None
    code_tva: str | None = None
    reference_ged: str | None = None


# --- Lecture et contrôles -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Period:
    code: str
    start: datetime
    end: datetime

    def contains(self, day: date) -> bool:
        return self.start.date() <= day <= self.end.date()


def _period(exercise: Exercise) -> Period:
    if not exercise.code or exercise.start_date is None or exercise.end_date is None:
        raise Refus("ACD renvoie un exercice sans code ou sans dates.")
    return Period(exercise.code, exercise.start_date, exercise.end_date)


def open_periods(acd: ACDClient, code: str | None = None) -> list[Period]:
    """Exercices ouverts, du plus récent au plus ancien, ou celui qui est demandé."""
    exercises = acd.list_exercises()
    if not exercises:
        raise Refus("Ce dossier n'a pas d'exercice comptable dans ACD.")
    if code is not None:
        exercises = [item for item in exercises if item.code == code]
        if not exercises:
            raise Refus(f"Exercice {code} introuvable dans ce dossier.")
        if any(item.closed for item in exercises):
            raise Refus(f"L'exercice {code} est clôturé.")
    periods = [_period(item) for item in exercises if not item.closed]
    if not periods:
        raise Refus("Tous les exercices de ce dossier sont clôturés.")
    return sorted(periods, key=lambda item: item.end, reverse=True)


def ledger(
    acd: ACDClient,
    period: Period,
    *,
    journal: str | None = None,
    entry_ids: list[int] | None = None,
    line_ids: list[int] | None = None,
) -> list[LedgerEntry]:
    rows = acd.read.accounting.get_ledger(
        period.start,
        period.end,
        journal_codes=[journal] if journal is not None else None,
        entry_ids=entry_ids,
        entry_line_ids=line_ids,
        include_entry_ids=True,
        include_partial_lettering=True,
        include_opening_balances=True,
        include_due_dates=True,
    )
    # Un filtre ignoré par ACD ne doit jamais élargir ce qui est contrôlé ou lettré.
    return [
        row
        for row in rows
        if (journal is None or row.journal == journal)
        and (entry_ids is None or row.entry_id in entry_ids)
        and (line_ids is None or row.entry_line_id in line_ids)
    ]


def row_date(row: LedgerEntry) -> date:
    try:
        return datetime.fromisoformat(row.date or "").date()
    except ValueError:
        raise Refus(f"La ligne {row.entry_line_id} a une date illisible.") from None


def brief(row: LedgerEntry) -> dict[str, object]:
    return {
        "ligne": row.entry_line_id,
        "ecriture": row.entry_id,
        "compte": row.account,
        "journal": row.journal,
        "date": (row.date or "")[:10],
        "piece": row.document or None,
        "facture": row.invoice or None,
        "libelle": row.label,
        "debit": str(row.debit),
        "credit": str(row.credit),
        "lettrage": row.lettering or None,
    }


def lettered(row: LedgerEntry) -> bool:
    return bool((row.lettering or "").strip()) or row.partial_lettering


def lettered_together(rows: Sequence[LedgerEntry]) -> bool:
    return (
        len(rows) >= 2
        and all((row.lettering or "").strip() and not row.partial_lettering for row in rows)
        and len({row.lettering for row in rows}) == 1
    )


class Accounts:
    """Comptes utilisables d'un dossier ; un compte collectif ne reçoit pas d'écriture."""

    def __init__(self, acd: ACDClient) -> None:
        chart = acd.get_chart_of_accounts()
        self._by_code: dict[str, list[Account]] = {}
        for account in (
            *chart.general_accounts,
            *chart.supplier_accounts,
            *chart.customer_accounts,
        ):
            if account.code:
                self._by_code.setdefault(account.code, []).append(account)

    def get(self, code: str) -> Account:
        found = self._by_code.get(code, [])
        if not found:
            raise Refus(f"Le compte {code} n'existe pas dans ce dossier.")
        if len(found) > 1:
            raise Refus(f"Le compte {code} existe dans plusieurs familles de comptes.")
        account = found[0]
        if account.prohibited:
            raise Refus(f"Le compte {code} est interdit à la saisie.")
        if account.inactive:
            raise Refus(f"Le compte {code} est inactif.")
        return account

    def letterable(self, code: str) -> bool:
        return self.get(code).lettering == "O"


def check_journal(acd: ACDClient, code: str) -> object:
    found = [item for item in acd.list_journals() if item.code == code]
    if len(found) != 1:
        raise Refus(f"Le journal {code} est introuvable ou ambigu dans ce dossier.")
    return found[0].nature


# --- Création -----------------------------------------------------------------------------


def _key(
    account: str | None,
    debit: Decimal,
    credit: Decimal,
    label: str | None,
    piece: str | None,
    invoice: str | None,
) -> tuple[object, ...]:
    # ACD retire les espaces de fin de libellé.
    return (account, debit, credit, (label or "").rstrip(), piece or None, invoice or None)


def match(entry: EntryCreateV1, rows: Sequence[LedgerEntry]) -> list[int] | None:
    """Identifiants ACD des lignes de l'écriture, dans l'ordre, si elle est exactement celle-là."""
    if len(rows) != len(entry.lines):
        return None
    remaining = list(rows)
    found: list[int] = []
    for line in entry.lines:
        wanted = _key(
            line.account,
            line.debit,
            line.credit,
            line.label,
            line.piece_number,
            line.invoice_number,
        )
        day = date(entry.year, entry.month, line.day)
        for row in remaining:
            if (
                row.entry_line_id is not None
                and row.journal == entry.journal
                and row_date(row) == day
                and _key(row.account, row.debit, row.credit, row.label, row.document, row.invoice)
                == wanted
            ):
                found.append(row.entry_line_id)
                remaining.remove(row)
                break
        else:
            return None
    return found


def by_entry(rows: Sequence[LedgerEntry]) -> dict[int, list[LedgerEntry]]:
    grouped: dict[int, list[LedgerEntry]] = {}
    for row in rows:
        if row.entry_id is not None:
            grouped.setdefault(row.entry_id, []).append(row)
    return grouped


@dataclass(slots=True)
class Creation:
    etat: str  # creee | differente | non_creee | issue_inconnue
    ecriture: int | None = None
    lignes: list[int] = field(default_factory=list)
    rows: list[LedgerEntry] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)

    def report(self) -> dict[str, object]:
        return {
            "etat": self.etat,
            "ecriture": self.ecriture,
            "lignes": [brief(row) for row in self.rows],
            "messages": self.messages,
        }


def create(
    acd: ACDClient, dossier: str, entry: EntryCreateV1, period: Period, known: set[int]
) -> Creation:
    """Une seule demande de création, puis la relecture dit ce qui existe vraiment.

    `known` contient les écritures du journal avant l'envoi : une écriture inconnue et
    identique à la demande est la sienne, même si la réponse d'ACD s'est perdue.
    """
    check_dossier(acd, dossier)
    refused = False
    messages: list[str] = []
    entry_id: int | None = None
    try:
        response = acd.write.accounting.create_entry(entry, code_dossier=dossier)
    except ACDError as error:
        if not error.outcome_unknown:
            raise
        refused = isinstance(error, ACDValidationError)
        messages.append(explain(error).removesuffix(" " + UNKNOWN))
    else:
        messages = entry_errors(response)
        refused = bool(messages)
        entry_id = response.code_ecriture if (response.code_ecriture or 0) > 0 else None
    try:
        if entry_id is not None and entry_id not in known:
            rows = ledger(acd, period, entry_ids=[entry_id])
            ids = match(entry, rows) if rows else None
            if ids is not None:
                return Creation("creee", entry_id, ids, rows, messages)
            if rows:
                return Creation(
                    "differente",
                    entry_id,
                    [],
                    rows,
                    [*messages, "L'écriture existe, mais ACD l'a enregistrée différemment."],
                )
        fresh = {
            key: rows
            for key, rows in by_entry(ledger(acd, period, journal=entry.journal)).items()
            if key not in known
        }
        same = [(key, ids) for key, rows in fresh.items() if (ids := match(entry, rows))]
        if len(same) == 1:
            key, ids = same[0]
            return Creation(
                "creee", key, ids, fresh[key], [*messages, "Retrouvée dans ACD à la relecture."]
            )
    except (ACDError, Refus) as error:
        messages.append("Relecture impossible. " + explain(error))
        return Creation("issue_inconnue", entry_id, messages=[*messages, UNKNOWN])
    if refused and not same:
        return Creation(
            "non_creee", messages=[*messages, "Aucune écriture correspondante à la relecture."]
        )
    return Creation("issue_inconnue", entry_id, messages=[*messages, UNKNOWN])


# --- Lettrage -----------------------------------------------------------------------------


def check_lettering(rows: Sequence[LedgerEntry], accounts: Accounts) -> None:
    codes = {row.account for row in rows}
    if len(rows) < 2:
        raise Refus("Un lettrage demande au moins deux lignes.")
    if len(codes) != 1 or None in codes:
        raise Refus("Les lignes à lettrer ne sont pas toutes sur le même compte.")
    code = rows[0].account or ""
    if not accounts.letterable(code):
        raise Refus(f"Le compte {code} n'est pas lettrable.")
    done = [row.entry_line_id for row in rows if lettered(row)]
    if done:
        raise Refus(
            f"Lignes déjà lettrées, même partiellement : {done}. "
            "L'API d'ACD ne permet pas de délettrer."
        )
    if len({(row.currency_iso, row.currency) for row in rows}) != 1:
        raise Refus("Les lignes à lettrer ne sont pas dans la même devise.")
    gap = sum((row.debit - row.credit for row in rows), Decimal(0))
    if gap != 0:
        raise Refus(f"Les lignes ne s'équilibrent pas : écart de {gap} (débit moins crédit).")


def letter(acd: ACDClient, dossier: str, ids: list[int], period: Period) -> dict[str, object]:
    """Une seule demande de lettrage, puis relecture."""
    check_dossier(acd, dossier)
    refused = False
    messages: list[str] = []
    try:
        response: RetourEcriture = acd.write.accounting.letter_entry_lines(
            EntryLettering(entry_line_ids=sorted(ids)), code_dossier=dossier
        )
    except ACDError as error:
        if not error.outcome_unknown:
            raise
        refused = isinstance(error, ACDValidationError)
        messages.append(explain(error).removesuffix(" " + UNKNOWN))
    else:
        messages = entry_errors(response)
        refused = bool(messages)
    try:
        rows = ledger(acd, period, line_ids=ids)
    except ACDError as error:
        messages += ["Relecture impossible. " + explain(error), UNKNOWN]
        return {"etat": "issue_inconnue", "messages": messages}
    complete = {row.entry_line_id for row in rows} == set(ids)
    if complete and lettered_together(rows):
        return {"etat": "lettrees", "lettrage": rows[0].lettering, "messages": messages}
    if refused and complete and not any(lettered(row) for row in rows):
        return {"etat": "non_lettrees", "messages": messages}
    return {"etat": "issue_inconnue", "messages": [*messages, UNKNOWN]}


def find_lines(
    acd: ACDClient, ids: Sequence[int], exercice: str | None
) -> dict[int, tuple[Period, LedgerEntry]]:
    """Chaque ligne demandée, avec l'exercice ouvert qui la contient."""
    if not ids:
        raise Refus("Aucune ligne indiquée.")
    if len(set(ids)) != len(ids):
        raise Refus("La même ligne est indiquée deux fois.")
    if len(ids) > MAX_LINES:
        raise Refus(f"{MAX_LINES} lignes au plus par appel.")
    found: dict[int, tuple[Period, LedgerEntry]] = {}
    for period in open_periods(acd, exercice):
        missing = [line for line in ids if line not in found]
        if not missing:
            break
        for row in ledger(acd, period, line_ids=missing):
            if row.entry_line_id in found:
                raise Refus(f"ACD renvoie deux fois la ligne {row.entry_line_id}.")
            if row.entry_line_id is not None:
                found[row.entry_line_id] = (period, row)
    missing = [line for line in ids if line not in found]
    if missing:
        raise Refus(f"Lignes introuvables dans les exercices ouverts : {missing}.")
    return found


def lettrer(
    session: Session,
    dossier: str,
    lignes: Sequence[int],
    exercice: str | None = None,
    apercu: bool = False,
) -> dict[str, object]:
    with session.dossier(dossier) as acd:
        found = find_lines(acd, lignes, exercice)
        periods = {period for period, _ in found.values()}
        if len(periods) != 1:
            raise Refus("Les lignes à lettrer ne sont pas dans le même exercice.")
        rows = [found[line][1] for line in lignes]
        base = {"dossier": dossier, "compte": rows[0].account, "lignes": [brief(r) for r in rows]}
        if lettered_together(rows):
            return {**base, "etat": "deja_lettrees", "lettrage": rows[0].lettering}
        check_lettering(rows, Accounts(acd))
        if apercu:
            return {**base, "etat": "apercu"}
        return {**base, **letter(acd, dossier, list(lignes), periods.pop())}


# --- Saisie -------------------------------------------------------------------------------


def _check_lines(lines: Sequence[LigneSaisie]) -> None:
    if len(lines) < 2:
        raise Refus("Une écriture demande au moins deux lignes.")
    for number, line in enumerate(lines, start=1):
        if (line.debit == 0) == (line.credit == 0):
            raise Refus(f"Ligne {number} : un seul montant non nul, au débit ou au crédit.")
        amount = line.debit or line.credit
        if amount != amount.quantize(CENT):
            raise Refus(f"Ligne {number} : deux décimales au plus.")
    gap = sum((line.debit - line.credit for line in lines), Decimal(0))
    if gap != 0:
        raise Refus(f"L'écriture ne s'équilibre pas : écart de {gap} (débit moins crédit).")


def _entry(journal: str, jour: date, lines: Sequence[LigneSaisie]) -> EntryCreateV1:
    built = []
    for line in lines:
        optional: dict[str, Any] = {
            "piece_number": line.piece,
            "invoice_number": line.facture,
            "vat_code": line.code_tva,
            "ged_reference": line.reference_ged,
        }
        built.append(
            EntryLine(
                day=jour.day,
                account=line.compte,
                debit=line.debit,
                credit=line.credit,
                label=line.libelle,
                **{name: value for name, value in optional.items() if value is not None},
            )
        )
    return EntryCreateV1(journal=journal, year=jour.year, month=jour.month, lines=built)


def _plan(entry: EntryCreateV1) -> dict[str, object]:
    return {
        "journal": entry.journal,
        "date": date(entry.year, entry.month, entry.lines[0].day).isoformat(),
        "lignes": [
            {
                "compte": line.account,
                "debit": str(line.debit),
                "credit": str(line.credit),
                "libelle": line.label,
                "piece": line.piece_number,
                "facture": line.invoice_number,
            }
            for line in entry.lines
        ],
    }


def saisir_ecriture(
    session: Session,
    dossier: str,
    journal: str,
    jour: date,
    lignes: Sequence[LigneSaisie],
    apercu: bool = False,
) -> dict[str, object]:
    _check_lines(lignes)
    entry = _entry(journal, jour, lignes)
    with session.dossier(dossier) as acd:
        period = next((item for item in open_periods(acd) if item.contains(jour)), None)
        if period is None:
            raise Refus(f"Aucun exercice ouvert ne contient le {jour.isoformat()}.")
        check_journal(acd, journal)
        accounts = Accounts(acd)
        for line in lignes:
            accounts.get(line.compte)
        before = by_entry(ledger(acd, period, journal=journal))
        base: dict[str, object] = {"dossier": dossier, "exercice": period.code}
        same = [key for key, rows in before.items() if match(entry, rows)]
        if same:
            # Presque toujours un second envoi : le même jour, les mêmes lignes, le même journal.
            raise Refus(
                f"Une écriture identique existe déjà dans ce journal (écriture {same}). "
                "Changer le libellé ou la pièce si c'en est bien une seconde."
            )
        if apercu:
            return {**base, "etat": "apercu", **_plan(entry)}
        return {**base, **create(acd, dossier, entry, period, set(before)).report()}


# --- Déplacement --------------------------------------------------------------------------


@dataclass(slots=True)
class Move:
    period: Period
    row: LedgerEntry
    entry: EntryCreateV1
    letterable: bool
    done: Creation | None = None  # contre-passation déjà présente dans ACD

    @property
    def line(self) -> int:
        assert self.row.entry_line_id is not None
        return self.row.entry_line_id


def marker(line: int) -> str:
    """Numéro de pièce de la contre-passation : il empêche de déplacer deux fois une ligne."""
    return f"MCP-{line}"


def _move_entry(row: LedgerEntry, compte: str, libelle: str | None) -> EntryCreateV1:
    jour = row_date(row)
    label = ((libelle or row.label or "").strip() or DEFAULT_LABEL)[:MAX_LABEL].rstrip()
    common: dict[str, Any] = {
        "day": jour.day,
        "label": label,
        "piece_number": marker(row.entry_line_id or 0),
        **({"invoice_number": row.invoice} if row.invoice else {}),
    }
    return EntryCreateV1(
        journal=row.journal or "",
        year=jour.year,
        month=jour.month,
        lines=[
            EntryLine(account=row.account or "", debit=row.credit, credit=row.debit, **common),
            EntryLine(account=compte, debit=row.debit, credit=row.credit, **common),
        ],
    )


def _check_source(
    row: LedgerEntry, compte: str, accounts: Accounts, natures: dict[str, object]
) -> None:
    if not row.account or not row.journal:
        raise Refus("compte ou journal absent")
    if row.account == compte:
        raise Refus(f"déjà sur le compte {compte}")
    if row.currency_iso != "EUR" or row.currency not in (None, "", "EUR", "E"):
        raise Refus("devise autre que l'euro")
    if min(row.debit, row.credit) < 0 or (row.debit == 0) == (row.credit == 0):
        raise Refus("montant négatif, nul, ou présent dans les deux sens")
    accounts.get(row.account)
    if natures[row.journal] == "ANouveau":
        raise Refus(
            "ligne d'à-nouveau : sa contre-passation ne se fait pas dans le journal d'à-nouveau"
        )


def _existing(move: Move, compte: str, rows: Sequence[LedgerEntry]) -> Creation | None:
    """La contre-passation de cette ligne, si un appel précédent l'a déjà créée."""
    piece = marker(move.line)
    entries = {
        key: lines
        for key, lines in by_entry(rows).items()
        if any(row.document == piece for row in lines)
    }
    if not entries:
        return None
    if len(entries) > 1:
        raise Refus(f"plusieurs écritures portent la pièce {piece} : {sorted(entries)}")
    key, lines = next(iter(entries.items()))
    wanted = {(line.account, line.debit, line.credit) for line in move.entry.lines}
    if len(lines) != 2 or {(row.account, row.debit, row.credit) for row in lines} != wanted:
        raise Refus(f"déjà déplacée autrement par l'écriture {key} (pièce {piece})")
    source = next(row for row in lines if row.account == move.row.account)
    target = next(row for row in lines if row.account == compte)
    ids = [row.entry_line_id for row in (source, target) if row.entry_line_id is not None]
    return Creation("creee", key, ids, [source, target])


def _prepare(
    acd: ACDClient,
    lignes: Sequence[int],
    compte: str,
    libelle: str | None,
    exercice: str | None,
) -> tuple[list[Move], dict[tuple[Period, str], set[int]]]:
    accounts = Accounts(acd)
    accounts.get(compte)
    found = find_lines(acd, lignes, exercice)
    natures: dict[str, object] = {}
    journals: dict[tuple[Period, str], list[LedgerEntry]] = {}
    moves: list[Move] = []
    refused: list[str] = []
    for line in lignes:
        period, row = found[line]
        try:
            if row.journal and row.journal not in natures:
                natures[row.journal] = check_journal(acd, row.journal)
            _check_source(row, compte, accounts, natures)
            assert row.account and row.journal
            move = Move(
                period,
                row,
                _move_entry(row, compte, libelle),
                accounts.letterable(row.account),
            )
            key = (period, row.journal)
            if key not in journals:
                journals[key] = ledger(acd, period, journal=row.journal)
            move.done = _existing(move, compte, journals[key])
            if move.done is None and lettered(row):
                raise Refus("déjà lettrée, même partiellement : l'API ne permet pas de délettrer")
            moves.append(move)
        except Refus as error:
            refused.append(f"ligne {line} : {error}")
    if refused:
        raise Refus("Rien n'a été écrit. " + " ; ".join(refused))
    return moves, {key: set(by_entry(rows)) for key, rows in journals.items()}


def _execute(
    acd: ACDClient, dossier: str, move: Move, known: set[int], result: dict[str, object]
) -> None:
    creation = move.done
    if creation is None:
        fresh = ledger(acd, move.period, line_ids=[move.line])
        if fresh != [move.row]:
            raise Refus("La ligne a changé dans ACD depuis sa lecture : rien n'a été écrit.")
        result["etat"] = "creation"
        creation = create(acd, dossier, move.entry, move.period, known)
        result.update(
            etat=creation.etat, ecriture=creation.ecriture, messages=list(creation.messages)
        )
        if creation.etat != "creee":
            return
        assert creation.ecriture is not None
        known.add(creation.ecriture)
    result["ecriture"] = creation.ecriture
    if not move.letterable:
        result["etat"] = "deplacee_sans_lettrage"
        result["lettrage"] = f"compte {move.row.account} non lettrable"
        return
    result["etat"] = "creee_non_lettree"
    ids = [move.line, creation.lignes[0]]
    rows = ledger(acd, move.period, line_ids=ids)
    if lettered_together(rows) and len(rows) == 2:
        result.update(etat="deplacee", lettrage=rows[0].lettering)
        return
    if len(rows) != 2 or any(lettered(row) for row in rows):
        raise Refus("L'origine ou sa contrepartie est déjà lettrée autrement.")
    outcome = letter(acd, dossier, ids, move.period)
    result["messages"] = [
        *(result.get("messages") or []),
        *(outcome["messages"] or []),  # type: ignore[misc]
    ]
    if outcome["etat"] == "lettrees":
        result.update(etat="deplacee", lettrage=outcome["lettrage"])
    else:
        result["lettrage"] = outcome["etat"]


def deplacer_lignes(
    session: Session,
    dossier: str,
    lignes: Sequence[int],
    compte: str,
    libelle: str | None = None,
    exercice: str | None = None,
    apercu: bool = False,
) -> dict[str, object]:
    with session.dossier(dossier) as acd:
        moves, known = _prepare(acd, lignes, compte, libelle, exercice)
        base: dict[str, object] = {"dossier": dossier, "compte_cible": compte}
        if apercu:
            return {
                **base,
                "etat": "apercu",
                "lignes": [
                    {
                        "ligne": move.line,
                        "contre_passation": _plan(move.entry),
                        "deja_creee": move.done.ecriture if move.done else None,
                        "lettrage": move.letterable,
                    }
                    for move in moves
                ],
            }
        results: list[dict[str, object]] = []
        for move in moves:
            result: dict[str, object] = {
                "ligne": move.line,
                "compte_origine": move.row.account,
                "etat": "non_creee",
            }
            results.append(result)
            try:
                _execute(acd, dossier, move, known[move.period, move.entry.journal], result)
            except (ACDError, Refus) as error:
                result["erreur"] = explain(error)
            if result["etat"] not in ("deplacee", "deplacee_sans_lettrage"):
                break
        left = [move.line for move in moves[len(results) :]]
        complete = not left and all(
            item["etat"] in ("deplacee", "deplacee_sans_lettrage") for item in results
        )
        return {
            **base,
            "etat": "termine" if complete else "interrompu",
            "lignes": results,
            "non_traitees": left,
        }
