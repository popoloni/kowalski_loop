"""Share the real subprocess/controller fixture; only native inference is fake."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'unified'))
from test_unified import configured, running, standard
