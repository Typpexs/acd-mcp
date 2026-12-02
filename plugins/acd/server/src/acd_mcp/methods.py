"""Catalogue des méthodes d'acd-client et appel contrôlé de l'une d'elles.

Les méthodes exposées sont celles, publiques et nommées, des espaces `read`, `write` et
`delete` d'acd-client. Aucune route arbitraire n'est accessible.
"""

import dataclasses
import inspect
import mimetypes
import typing
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any, Literal

from acd_client import ACDClient
from acd_client._namespaces import _DeleteNamespace, _ReadNamespace, _WriteNamespace
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from acd_mcp.session import Refus

Access = Literal["lire", "ecrire", "supprimer"]

_NAMESPACES: dict[Access, tuple[str, type]] = {
    "lire": ("read", _ReadNamespace),
    "ecrire": ("write", _WriteNamespace),
    "supprimer": ("delete", _DeleteNamespace),
}
# Ces domaines portent sur le dossier courant de la session : il doit être nommé.
_DOSSIER_DOMAINS = {"accounting", "accounts", "journals", "panieres", "parameters", "reports"}
_DOSSIER_METHODS = {"dossiers.get_accounting_dossier"}
# Le serveur choisit lui-même le dossier et le rend ensuite.
_HIDDEN = {"dossiers.select"}
_FILE = Field(description="Chemin d'un fichier de ce poste, envoyé à ACD.")


@dataclasses.dataclass(frozen=True, slots=True)
class Method:
    name: str
    access: Access
    needs_dossier: bool
    function: Callable[..., Any]
    arguments: type[BaseModel]
    file_parameters: tuple[str, ...]
    route: str | None
    summary: str

    def line(self) -> dict[str, object]:
        return {
            "methode": self.name,
            "acces": self.access,
            "dossier": self.needs_dossier,
            "route": self.route or "",
            "resume": self.summary,
        }

    def schema(self) -> dict[str, Any]:
        return self.arguments.model_json_schema(by_alias=False)


def _mentions_io(annotation: object) -> bool:
    if typing.get_origin(annotation) is typing.IO or annotation is typing.IO:
        return True
    return any(_mentions_io(item) for item in typing.get_args(annotation))


def _method(access: Access, domain: str, name: str, function: Callable[..., Any]) -> Method:
    hints = typing.get_type_hints(function, include_extras=True)
    fields: dict[str, Any] = {}
    files: list[str] = []
    for parameter in list(inspect.signature(function).parameters.values())[1:]:
        annotation = hints[parameter.name]
        default: Any = ... if parameter.default is inspect.Parameter.empty else parameter.default
        if _mentions_io(annotation):
            files.append(parameter.name)
            fields[parameter.name] = (typing.Annotated[str, _FILE], default)
        else:
            fields[parameter.name] = (annotation, default)
    operation = getattr(function, "__acd_operation__", None)
    full = f"{domain}.{name}"
    return Method(
        name=full,
        access=access,
        needs_dossier=domain in _DOSSIER_DOMAINS or full in _DOSSIER_METHODS,
        function=function,
        arguments=create_model(
            name, __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=True), **fields
        ),
        file_parameters=tuple(files),
        route=f"{operation.route.method} {operation.route.path}" if operation else None,
        summary=(inspect.getdoc(function) or "").split("\n", 1)[0],
    )


@cache
def catalogue() -> dict[tuple[Access, str], Method]:
    found: dict[tuple[Access, str], Method] = {}
    for access, (_, namespace) in _NAMESPACES.items():
        hints = typing.get_type_hints(namespace)
        for domain, service in hints.items():
            for name, function in inspect.getmembers(service, inspect.isfunction):
                if name.startswith("_") or f"{domain}.{name}" in _HIDDEN:
                    continue
                method = _method(access, domain, name, function)
                found[access, method.name] = method
    return found


def find(access: Access, name: str) -> Method:
    method = catalogue().get((access, name))
    if method is not None:
        return method
    for other, known in catalogue():
        if known == name:
            raise Refus(f"{name} s'appelle avec l'outil `{other}`, pas `{access}`.")
    raise Refus(f"Méthode inconnue : {name}. L'outil `catalogue` donne les noms exacts.")


def _explain(error: ValidationError) -> str:
    details = [
        f"{'.'.join(str(part) for part in item['loc']) or 'arguments'} : {item['msg']}"
        for item in error.errors(include_input=False, include_url=False, include_context=False)
    ]
    return "Arguments refusés — " + " ; ".join(details)


def prepare(method: Method, arguments: dict[str, Any], dossier: str | None) -> dict[str, Any]:
    """Arguments validés, avant toute connexion à ACD."""
    if method.needs_dossier and not dossier:
        raise Refus(f"{method.name} porte sur un dossier : indiquer `dossier`.")
    arguments = dict(arguments)
    if "code_dossier" in method.arguments.model_fields and dossier:
        if arguments.get("code_dossier") not in (None, dossier):
            raise Refus("code_dossier et dossier désignent deux dossiers différents.")
        arguments["code_dossier"] = dossier
    if method.name == "panieres.delete_documents" and not arguments.get("document_ids"):
        # Sans identifiants, la route d'ACD n'est pas bornée.
        raise Refus("Indiquer les identifiants des documents à supprimer (document_ids).")
    try:
        model = method.arguments.model_validate(arguments)
    except ValidationError as error:
        raise Refus(_explain(error)) from None
    values = {name: getattr(model, name) for name in model.model_fields_set}
    for name in method.file_parameters:
        if name not in values:
            continue
        path = Path(values[name]).expanduser()
        if not path.is_file():
            raise Refus(f"Fichier introuvable : {path}")
        values[name] = path.read_bytes()
        fields = method.arguments.model_fields
        if "filename" in fields and values.get("filename") is None:
            values["filename"] = path.name
        if "content_type" in fields and "content_type" not in values:
            guess = mimetypes.guess_type(path.name)[0]
            if guess:
                values["content_type"] = guess
    return values


def call(acd: ACDClient, method: Method, values: dict[str, Any]) -> object:
    if (method.access, method.name) == ("lire", "accounting.list_exercises"):
        # Façade d'acd-client : les périodes que le grand livre accepte.
        return acd.list_exercises()
    domain, name = method.name.split(".", 1)
    namespace = getattr(acd, _NAMESPACES[method.access][0])
    return getattr(getattr(namespace, domain), name)(**values)
