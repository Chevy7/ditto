"""Module entrypoint for `python -m tooling.quality.shadow`."""

from __future__ import annotations

import sys

from tooling.quality.shadow.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
