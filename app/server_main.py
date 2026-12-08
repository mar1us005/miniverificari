"""Entry point used by the launcher: records the PID, then runs the local server."""
from __future__ import annotations

import io
import os
from pathlib import Path
import sys

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP.parent / "analysis" / "tools" / "vendor"))


def main():
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            setattr(sys, name, io.StringIO())
        elif hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", line_buffering=True)
    import server
    argv = sys.argv[1:]
    data_dir = Path(argv[argv.index("--data-dir") + 1]) if "--data-dir" in argv else APP.parent / "data"
    pid_file = data_dir / "server.pid"
    data_dir.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(os.getpid()), encoding="ascii")
    try:
        return server.main(argv)
    finally:
        try:
            if pid_file.read_text(encoding="ascii").strip() == str(os.getpid()):
                pid_file.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
