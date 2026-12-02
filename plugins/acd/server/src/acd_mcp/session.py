"""Une session ACD par serveur, un appel à la fois.

ACD garde le dossier courant dans la session : deux appels simultanés sur deux
dossiers écriraient l'un chez l'autre.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import RLock

from acd_client import ACDClient, MutationPolicy
from acd_client.exceptions import ACDAuthenticationError, ACDError

from acd_mcp.config import Configuration, load


class Refus(ValueError):
    """Refus prévu, expliqué à l'utilisateur. Rien n'a été envoyé à ACD."""


def _build(configuration: Configuration) -> ACDClient:
    return ACDClient(
        configuration.settings,
        mutation_policy=MutationPolicy(
            allow_writes=configuration.allow_writes, allow_deletes=configuration.allow_deletes
        ),
    )


class Session:
    def __init__(
        self,
        loader: Callable[[], Configuration] = load,
        builder: Callable[[Configuration], ACDClient] = _build,
    ) -> None:
        self._loader = loader
        self._builder = builder
        self._lock = RLock()
        self._client: ACDClient | None = None
        self._configuration: Configuration | None = None

    @property
    def configuration(self) -> Configuration:
        with self._lock:
            if self._configuration is None:
                self._configuration = self._loader()
            return self._configuration

    @contextmanager
    def client(self) -> Iterator[ACDClient]:
        with self._lock:
            if self._client is None:
                self._client = self._builder(self.configuration)
            try:
                yield self._client
            except ACDAuthenticationError:
                # Identifiants changés ou session expirée : repartir de zéro au prochain appel.
                self.reset()
                raise

    @contextmanager
    def dossier(self, code: str) -> Iterator[ACDClient]:
        if not code.strip():
            raise Refus("Le code du dossier est vide.")
        with self.client() as acd:
            selection = acd.use_dossier(code)
            selection.__enter__()
            try:
                check_dossier(acd, code)
                yield acd
            except BaseException as error:
                selection.__exit__(type(error), error, error.__traceback__)
                raise
            try:
                selection.__exit__(None, None, None)
            except ACDError:
                # Le travail est fait : rendre le dossier précédent ne doit pas masquer son
                # résultat. La session, elle, n'est plus sûre.
                self.reset()

    def reset(self) -> None:
        with self._lock:
            client, self._client, self._configuration = self._client, None, None
            if client is not None:
                client.close()


def check_dossier(acd: ACDClient, code: str) -> None:
    """Dernière vérification avant une lecture ou un envoi, sur cette session même."""
    if acd.read.dossiers.current().code != code:
        raise Refus(f"ACD n'a pas ouvert le dossier {code}. Vérifier le code exact du dossier.")
