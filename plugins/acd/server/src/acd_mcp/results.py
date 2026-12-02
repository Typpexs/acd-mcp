"""Mise en forme des réponses ACD : compacte, paginée, fichiers enregistrés à part."""

import base64
import binascii
import json
import mimetypes
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from acd_client.models.documents import DownloadedDocument
from acd_client.models.mutations import OpaqueResponse
from pydantic import BaseModel
from pydantic_core import to_jsonable_python

from acd_mcp.session import Refus

MAX_CHARACTERS = 60_000
MAX_ROWS = 1000

_directory: Path | None = None


def dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def downloads() -> Path:
    """Dossier privé de ce serveur ; les pièces n'y restent pas au-delà du système."""
    global _directory
    if _directory is None:
        chosen = os.environ.get("ACD_DOWNLOAD_DIR", "").strip()
        if chosen and not chosen.startswith("${"):
            _directory = Path(chosen).expanduser()
            _directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        else:
            _directory = Path(tempfile.mkdtemp(prefix="acd-mcp-"))
    return _directory


def save(content: bytes, *, name: str | None, content_type: str | None) -> dict[str, object]:
    media = (content_type or "").split(";", 1)[0].strip().lower() or None
    base = re.sub(r"[^\w.\- ]", "_", Path((name or "document").replace("\\", "/")).name).strip(". ")
    base = base[:120] or "document"
    if not Path(base).suffix:
        guess = ".pdf" if content.startswith(b"%PDF-") else mimetypes.guess_extension(media or "")
        base += guess or ".bin"
    stem, suffix = Path(base).stem, Path(base).suffix
    path = downloads() / base
    number = 1
    while path.exists():
        number += 1
        path = downloads() / f"{stem}-{number}{suffix}"
    path.write_bytes(content)
    path.chmod(0o600)
    return {"fichier": str(path), "taille": len(content), "type": media}


def to_data(value: object) -> Any:
    if isinstance(value, DownloadedDocument):
        return save(value.content, name=value.filename, content_type=value.content_type)
    if isinstance(value, OpaqueResponse):
        data = value.json_data
        if data is not None or not value.content:
            return {"statut_http": value.status_code, "donnees": to_jsonable_python(data)}
        return {
            "statut_http": value.status_code,
            **save(value.content, name=None, content_type=value.content_type),
        }
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", by_alias=False)
    if isinstance(value, bytes):
        return save(value, name=None, content_type=None)
    if isinstance(value, (list, tuple)):
        return [to_data(item) for item in value]
    if is_dataclass(value) and not isinstance(value, type):
        return to_jsonable_python(asdict(value))
    return to_jsonable_python(value)


def _empty(value: object) -> bool:
    return value is None or value == "" or value == [] or value == {}


def table(
    rows: Sequence[dict[str, Any]],
    *,
    decalage: int = 0,
    limite: int = 200,
    champs: list[str] | None = None,
) -> dict[str, object]:
    """Lignes d'une liste uniforme, colonnes vides retirées, page bornée en taille."""
    known = list(dict.fromkeys(name for row in rows for name in row))
    if champs:
        unknown = [name for name in champs if name not in known]
        if unknown and rows:
            raise Refus(
                f"Champs inconnus : {', '.join(unknown)}. Disponibles : {', '.join(known)}."
            )
        columns = [name for name in champs if name in known]
    else:
        columns = [name for name in known if any(not _empty(row.get(name)) for row in rows)]
    page: list[list[Any]] = []
    size = 0
    for row in rows[decalage : decalage + limite]:
        line = [row.get(name) for name in columns]
        size += len(dumps(line)) + 1
        if page and size > MAX_CHARACTERS:
            break
        page.append(line)
    end = decalage + len(page)
    return {
        "total": len(rows),
        "decalage": decalage,
        "renvoyes": len(page),
        "suite": end if end < len(rows) else None,
        "colonnes": columns,
        "lignes": page,
    }


def present(
    value: object,
    *,
    decalage: int = 0,
    limite: int = 200,
    champs: list[str] | None = None,
    fec: bool = False,
) -> dict[str, object]:
    if decalage < 0 or not 1 <= limite <= MAX_ROWS:
        raise Refus(f"decalage doit être positif et limite comprise entre 1 et {MAX_ROWS}.")
    if fec and isinstance(value, str):
        try:
            content = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            raise Refus("Le FEC renvoyé par ACD n'est pas lisible.") from None
        return save(content, name="FEC.txt", content_type="text/plain")
    data = to_data(value)
    if isinstance(data, list):
        if data and all(isinstance(item, dict) for item in data):
            return table(data, decalage=decalage, limite=limite, champs=champs)
        end = decalage + limite
        return {
            "total": len(data),
            "decalage": decalage,
            "suite": end if end < len(data) else None,
            "elements": data[decalage:end],
        }
    result = data if isinstance(data, dict) else {"resultat": data}
    encoded = dumps(result)
    if len(encoded) > MAX_CHARACTERS:
        # Jamais de troncature silencieuse : le contenu entier est dans le fichier.
        stored = save(encoded.encode(), name="resultat.json", content_type="application/json")
        return {"trop_long": True, "cles": list(result), **stored}
    return result
