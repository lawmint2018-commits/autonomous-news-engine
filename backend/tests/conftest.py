"""pytest configuration: make the project root importable as ``backend``."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
