"""Standard-library checks. Scratch paths are explicit and all fixtures are trusted."""
import argparse
from pathlib import Path
import sys
import tempfile
import unittest

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root))
parser = argparse.ArgumentParser()
parser.add_argument("--scratch", type=Path, required=True)
args = parser.parse_args()
args.scratch.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(args.scratch.resolve())
suite = unittest.defaultTestLoader.discover(str(root / "tests"))
result = unittest.TextTestRunner(verbosity=2).run(suite)
raise SystemExit(0 if result.wasSuccessful() else 1)
