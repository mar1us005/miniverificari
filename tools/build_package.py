"""Build dist/MiniVerificari-<version>.zip: application only, no databases, data or secrets."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
INCLUDE = ["Instaleaza.cmd", "MiniVerificari.cmd", "Opreste.cmd", "Citeste-ma.txt", "app", "analysis/engine/fb25-x86", "analysis/tools/vendor"]
EXCLUDED_PARTS = {"__pycache__", "tests", "data", "doc"}
FORBIDDEN_SUFFIXES = {".gdb", ".fdb", ".fbk", ".sqlite3", ".pem", ".key", ".pyc"}
FORBIDDEN_NAMES = {"conexiune-tn.json", "tn.ini", "server.pid"}


def files():
    for entry in INCLUDE:
        path = ROOT / entry
        candidates = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
        for file in candidates:
            relative = file.relative_to(ROOT)
            if EXCLUDED_PARTS & set(relative.parts[:-1]) and not relative.parts[0] == "Citeste-ma.txt":
                continue
            if file.suffix.lower() in FORBIDDEN_SUFFIXES or file.name.lower() in FORBIDDEN_NAMES:
                continue
            yield file, relative


def main():
    version = json.loads((ROOT / "app" / "version.json").read_text(encoding="utf-8"))["version"]
    target = ROOT / "dist" / f"MiniVerificari-{version}.zip"
    target.parent.mkdir(exist_ok=True)
    count = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for file, relative in files():
            archive.write(file, Path("MiniVerificari") / relative)
            count += 1
    with zipfile.ZipFile(target) as archive:
        names = [name.lower() for name in archive.namelist()]
    bad = [n for n in names if Path(n).suffix in FORBIDDEN_SUFFIXES or Path(n).name in FORBIDDEN_NAMES or "/data/" in n or "/tests/" in n]
    if bad:
        target.unlink()
        raise SystemExit("Pachet respins, conține fișiere interzise: " + ", ".join(bad[:10]))
    print(f"{target} ({count} fișiere, {target.stat().st_size / 1048576:.1f} MB)")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
