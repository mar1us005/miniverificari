"""Read a deployed release once when a MiniTN process starts."""
from __future__ import annotations

import json
from pathlib import Path
import re


def read_release(app_dir):
    path = Path(app_dir) / "version.json"
    if not path.is_file():
        return {"version": "0.9.0", "build": 0}
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(value, dict) or not isinstance(value.get("version"), str)
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value["version"])
            or isinstance(value.get("build"), bool) or not isinstance(value.get("build"), int)
            or value["build"] < 0):
        raise ValueError("Versiunea instalată MiniTN nu este validă.")
    return {"version": value["version"], "build": value["build"]}
