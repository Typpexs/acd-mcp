"""Point d'entrée de l'extension Claude (.mcpb) : `uv run src/main.py`."""

import sys

from acd_mcp.cli import main

if __name__ == "__main__":
    sys.exit(main())
