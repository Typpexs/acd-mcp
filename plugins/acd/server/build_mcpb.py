"""Construit l'extension Claude `acd-<version>.mcpb` dans `dist/` à la racine du dépôt.

Usage : python3 plugins/acd/server/build_mcpb.py
Une seule version pour tout : celle de pyproject.toml, qui doit être celle du plugin.
"""

import json
import sys
import tomllib
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FILES = ["pyproject.toml", "uv.lock", "src/main.py"]
FOLDERS = {"src/acd_mcp": "*.py", "vendor": "*.whl"}


def main() -> int:
    version = tomllib.loads((HERE / "pyproject.toml").read_text())["project"]["version"]
    plugin = json.loads((HERE.parent / ".claude-plugin" / "plugin.json").read_text())
    if plugin["version"] != version:
        print(f"Versions différentes : plugin {plugin['version']}, serveur {version}.")
        return 1
    manifest = json.loads((HERE / "mcpb" / "manifest.json").read_text())
    manifest["version"] = version
    paths = [HERE / name for name in FILES]
    for folder, pattern in FOLDERS.items():
        paths += sorted((HERE / folder).glob(pattern))
    target = ROOT / "dist" / f"acd-{version}.mcpb"
    target.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        for path in paths:
            bundle.write(path, path.relative_to(HERE).as_posix())
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
