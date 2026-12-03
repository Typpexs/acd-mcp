# acd-mcp

Plugin Claude pour ACD Suite Expert. Chaque personne s'en sert avec **son propre compte ACD**,
depuis **son poste** : questions sur les dossiers, écritures, lettrage, déplacement de lignes,
comptes, GED, paniers.

Le plugin ne dépend d'aucun autre service. Il appelle l'API ACD du cabinet depuis le poste, par
la bibliothèque `acd-client` qu'il embarque.

## Installer dans l'application Claude (le plus simple)

1. Télécharger `acd-<version>.mcpb` dans la dernière release :
   <https://github.com/Typpexs/acd-mcp/releases/latest> (il faut un accès au dépôt).
2. Dans l'application Claude de bureau : Réglages, Application de bureau, « Gérer » à côté
   d'Extensions (ou Réglages, Extensions dans l'ancienne présentation), puis Paramètres avancés,
   section Extension Developer, « Install Extension… », et choisir le fichier.
3. Remplir le formulaire : adresse de l'API, puis identifiant et mot de passe, ou clé API.
   Mot de passe et clé API sont rangés dans le trousseau de l'ordinateur.
4. Dans une conversation, demander par exemple « vérifie la connexion ACD ».

L'application installe elle-même Python et les dépendances : rien à installer à la main, pas de
terminal. Au premier lancement, la préparation peut prendre une minute.

Ce qui change par rapport à Claude Code :

- l'extension marche dans l'application de bureau (Mac, Windows), pas sur le web ni le mobile ;
- un fichier téléchargé d'ACD (FEC, pièce) est rangé dans `Téléchargements/ACD` ; Claude n'y a
  accès que si une extension de fichiers le lui permet ;
- une nouvelle version s'installe en ouvrant le nouveau fichier `.mcpb`.

Un administrateur d'organisation Claude peut bloquer les extensions : dans ce cas, voir avec lui.

## Installer dans Claude Code

Prérequis : accès à ce dépôt GitHub, [uv](https://docs.astral.sh/uv/) installé et visible dans le
`PATH`, et un compte autorisé à utiliser l'API ACD.

Dans Claude Code (terminal, éditeur ou onglet Code de l'application) :

```text
/plugin marketplace add Typpexs/acd-mcp
/plugin install acd@acd-mcp
```

Claude demande alors l'adresse de l'API et les identifiants. Au premier démarrage, uv télécharge
les dépendances : si le serveur n'est pas prêt à temps, le relancer par `/mcp`.

Le plugin ne marche pas dans le chat web ou mobile : il tourne sur le poste. Dans Cowork, il
demande une session exécutée sur l'ordinateur et une connexion dans le trousseau (ci-dessous).

## Connexion

Deux façons, au choix :

1. **Options du plugin** : `/plugin configure acd@acd-mcp`. Mot de passe et clé API vont dans le
   stockage sécurisé de Claude.
2. **Trousseau du poste**, si les options sont vides. À lancer dans un terminal, depuis un clone
   de ce dépôt :

   ```bash
   uv run --project plugins/acd/server acd-mcp configurer
   ```

   `acd-mcp tester` vérifie la connexion, `acd-mcp oublier` l'efface.

| Option | Variable | Rôle |
|---|---|---|
| `base_url` | `ACD_BASE_URL` | adresse `https://…/cnx/api` |
| `username`, `password` | `ACD_USERNAME`, `ACD_PASSWORD` | identifiant et mot de passe |
| `api_key` | `ACD_API_KEY` | à la place de l'identifiant et du mot de passe |
| `allow_writes` | `ACD_ALLOW_WRITES` | écritures, oui par défaut |
| `allow_deletes` | `ACD_ALLOW_DELETES` | suppressions, non par défaut |
| | `ACD_UUID`, `ACD_CLIENT_IP`, `ACD_CA_BUNDLE`, `ACD_TIMEOUT`, `ACD_DOWNLOAD_DIR` | cas particuliers, par l'environnement |

Aucun fichier `.env` n'est lu.

## Outils

| Outil | Effet |
|---|---|
| `etat` | teste la connexion, donne les droits du plugin |
| `catalogue` | méthodes ACD disponibles et leurs arguments |
| `lire` | toute méthode de lecture d'`acd-client` |
| `ecrire` | toute méthode d'écriture d'`acd-client` |
| `supprimer` | toute méthode de suppression, si autorisé |
| `saisir_ecriture` | écriture équilibrée, contrôlée puis relue |
| `lettrer` | lettrage contrôlé puis relu |
| `deplacer_lignes` | contre-passation, report sur le bon compte, lettrage |

Les trois derniers acceptent `apercu` : tout est contrôlé, rien n'est écrit.

## À savoir

- Les droits sont ceux du compte ACD utilisé, plus les deux interrupteurs du plugin.
- Claude demande l'autorisation avant chaque outil, selon le mode de permission choisi. Un mode
  qui accepte tout laisse Claude écrire dans ACD sans demander.
- Ce que Claude lit dans ACD est transmis à Anthropic pour être traité, comme toute conversation.
- L'API ACD ne permet ni de modifier, ni de supprimer, ni de délettrer une écriture.
- Une demande d'écriture n'est jamais renvoyée. Si la réponse se perd, le plugin relit ACD et dit
  ce qui existe, ou « issue inconnue ».
- Éviter d'écrire dans un dossier pendant qu'un autre automatisme y écrit : rien ne les synchronise.

## Développer

```bash
cd plugins/acd/server
uv sync
uv run pytest -q
uv run ruff check src tests
uv run mypy --strict src
```

Les tests n'appellent jamais ACD et n'utilisent que des données inventées.

`vendor/acd_client-0.1.0-py3-none-any.whl` vient d'`acd-client`, commit
`8e1c4386d1dba5a57e1ec088c335aba5a98d2d40`. Pour le remplacer : construire la nouvelle roue
(`uv build --wheel`), la déposer dans `vendor/`, ajuster `pyproject.toml`, puis `uv lock`.

## Construire l'extension

```bash
python3 plugins/acd/server/build_mcpb.py
```

Le fichier sort dans `dist/acd-<version>.mcpb`, à partager avec le cabinet. Il contient le code du
serveur, `acd-client` et `uv.lock`, sans aucun identifiant. Le manifeste est
`plugins/acd/server/mcpb/manifest.json` ; sa version est reprise de `pyproject.toml`.

## Nouvelle version

1. Changer la même `version` dans `plugins/acd/server/pyproject.toml` et
   `plugins/acd/.claude-plugin/plugin.json` (le script refuse si elles diffèrent).
2. Commiter et pousser.
3. Poser le tag correspondant et le pousser : GitHub construit l'extension et publie la release.

   ```bash
   git tag v0.2.0
   git push origin v0.2.0
   ```
