"""Save a private file without risking the old one if the write fails."""

import os
import tempfile
from pathlib import Path


def save_file(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    # NamedTemporaryFile opens a new file with permissions 0600.
    fresh = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with fresh:
            fresh.write(contents)
        os.replace(fresh.name, path)
    finally:
        Path(fresh.name).unlink(missing_ok=True)
