"""Permite executar o pacote com `python -m openprotocol_simulator`."""

import sys

if __package__:
    from .main import main
else:
    from main import main

if __name__ == "__main__":
    sys.exit(main())
