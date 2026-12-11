"""Run from a checkout or the installed runtime; no third-party dependencies."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from grok_umbrella.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
