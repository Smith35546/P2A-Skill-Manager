"""Run with python -I -S main.py to ignore user Python environment and site hooks."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from p2a.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
