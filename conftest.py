"""Put src/ first on the path so `pytest` runs against the working tree, not an
installed copy, and so the local project dir named `arbiter` can't shadow the
package when pytest is invoked from the repo root."""
import sys
from pathlib import Path

_SRC = str((Path(__file__).parent / "src").resolve())
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
