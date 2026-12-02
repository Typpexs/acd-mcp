"""Messages d'erreur : utiles à l'utilisateur, sans jamais citer un identifiant de connexion."""

from acd_client.exceptions import (
    ACDAmbiguousResultError,
    ACDAPIError,
    ACDAuthenticationError,
    ACDError,
    ACDMutationDisabledError,
    ACDNotFoundError,
    ACDPermissionError,
    ACDResponseError,
    ACDTimeoutError,
    ACDTransportError,
    ACDValidationError,
)
from acd_client.models.accounting_mutations import RetourEcriture
from acd_client.models.mutations import OpaqueResponse

MAX_DETAIL = 1000

UNKNOWN = (
    "Issue inconnue : ACD a peut-être pris en compte la demande. "
    "Relire le dossier avant de recommencer."
)


def entry_errors(result: RetourEcriture) -> list[str]:
    """Ce qu'ACD reproche à une écriture, tel qu'il le dit."""
    errors = [
        " : ".join(part for part in (item.error, item.description) if part)
        for item in result.liste_erreurs or []
    ]
    if not errors and result.description and result.code_ecriture is None:
        errors = [result.description]
    return [error for error in errors if error]


def detail(error: ACDError) -> str | None:
    if not isinstance(error, ACDAPIError):
        return None
    if isinstance(error.result, RetourEcriture):
        reasons = entry_errors(error.result)
        if reasons:
            return " ; ".join(reasons)[:MAX_DETAIL]
    # La réponse d'une connexion refusée n'apporte rien et pourrait citer l'identifiant.
    if isinstance(error.response, OpaqueResponse) and not isinstance(error, ACDAuthenticationError):
        text = error.response.content.decode("utf-8", errors="replace").strip()
        if text and "<html" not in text[:500].casefold():
            return text[:MAX_DETAIL]
    return error.detail


def _summary(error: ACDError) -> str:
    if isinstance(error, ACDMutationDisabledError):
        return "Opération désactivée dans la configuration du plugin. Rien n'a été envoyé."
    if isinstance(error, ACDAuthenticationError):
        return (
            "Connexion refusée ou expirée. Réessayer une fois ; "
            "si le refus persiste, vérifier les identifiants ACD du plugin."
        )
    if isinstance(error, ACDPermissionError):
        return "Ce compte ACD n'a pas le droit de faire cette opération."
    if isinstance(error, ACDNotFoundError):
        return "Élément introuvable dans ACD."
    if isinstance(error, ACDValidationError):
        return "ACD a refusé la demande."
    if isinstance(error, ACDAmbiguousResultError):
        return "Plusieurs éléments ACD correspondent : préciser."
    if isinstance(error, ACDTimeoutError):
        return "ACD n'a pas répondu à temps."
    if isinstance(error, ACDTransportError):
        return "ACD est injoignable depuis ce poste (adresse, réseau ou VPN)."
    if isinstance(error, ACDResponseError):
        return "ACD a renvoyé une réponse que le plugin ne sait pas lire."
    return "ACD a renvoyé une erreur."


def explain(error: Exception) -> str:
    if not isinstance(error, ACDError):
        return str(error)
    parts = [_summary(error)]
    if isinstance(error, ACDAPIError) and error.status_code is not None:
        parts.append(f"(HTTP {error.status_code})")
    reason = detail(error)
    if reason:
        parts.append(f"Réponse d'ACD : {reason}")
    if error.outcome_unknown:
        parts.append(UNKNOWN)
    return " ".join(parts)
