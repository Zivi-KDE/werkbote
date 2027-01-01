"""Damit 'python3 -m unittest' auch im frischen Klon ohne Installation geht."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
