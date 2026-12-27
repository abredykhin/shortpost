"""Module entrypoint for `python -m shortpost`."""

from __future__ import annotations

import sys

from shortpost.cli import main

if __name__ == "__main__":
    sys.exit(main())
