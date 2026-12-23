"""Makes Flash importable, as it is when Flash runs the extension: from
FLASH_REPO, or a Flash checkout beside this one."""

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent

try:
    import flash  # noqa: F401
except ImportError:
    sys.path.insert(0, os.environ.get("FLASH_REPO")
                    or str(HERE.parent / "Flash"))

sys.path.insert(0, str(HERE))
