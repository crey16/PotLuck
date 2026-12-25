"""Put this directory (and the repo root) on ``sys.path``.

``scripts/coach-eval`` has a hyphen, so it cannot be a package; its modules
import each other as top-level names (``import localonly``).
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for path in (str(HERE), str(ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)
