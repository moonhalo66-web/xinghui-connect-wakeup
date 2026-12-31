import os
from pathlib import Path

MEMORY_HOME = Path(os.environ.get("SELF_MEMORY_ROOT") or Path(__file__).resolve().parent).resolve()
