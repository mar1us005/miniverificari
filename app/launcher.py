"""MiniVerificări launcher: start the local server if needed, then open its window.

Run with the bundled runtime: runtime\\python32\\pythonw.exe app\\launcher.py [--stop|--shortcut|--no-browser]
The server listens on 127.0.0.1 only, so it is reachable just from this computer (RDP).
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

APP = Path(__file__).resolve().parent
ROOT = APP.parent
DATA = ROOT / "data"
PORT = 8770
URL = f"http://127.0.0.1:{PORT}/"
TITLE = "MiniVerificări"
PYTHONW = APP / "runtime" / "python32" / "pythonw.exe"
PID_FILE = DATA / "server.pid"
LOG_FILE = DATA / "logs" / "server.log"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def message(text, error=False):
    if sys.stdout is not None and sys.stdout.isatty():
        print(text)
        return
    try:
        ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10 if error else 0x40)
    except Exception:
        pass


def health():
    try:
        with _OPENER.open(URL + "api/health", timeout=2) as response:
            data = json.loads(response.read().decode("utf-8"))
            return data.get("application") == "MiniVerificari"
    except Exception:
        return False


def start_server():
    if not PYTHONW.is_file():
        raise RuntimeError("Lipsește runtime-ul Python din folderul aplicației: " + str(PYTHONW))
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log = LOG_FILE.open("a", encoding="utf-8")
    flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
    process = subprocess.Popen([str(PYTHONW), str(APP / "server_main.py"), "--port", str(PORT), "--data-dir", str(DATA)],
                               cwd=str(APP), stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                               creationflags=flags, close_fds=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if health():
            return
        if process.poll() is not None:
            if health():  # another session won the race and is serving
                return
            raise RuntimeError("Serverul local nu a pornit. Detalii în jurnal: " + str(LOG_FILE))
        time.sleep(0.3)
    raise RuntimeError("Serverul local nu a răspuns în 30 de secunde. Detalii în jurnal: " + str(LOG_FILE))


def edge():
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            candidate = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if candidate.is_file():
                return candidate
    return None


def open_window():
    browser = edge()
    if browser:
        profile = Path(os.environ.get("LOCALAPPDATA", str(DATA))) / "MiniVerificari" / "edge-profile"
        profile.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([str(browser), "--app=" + URL, "--user-data-dir=" + str(profile),
                          "--no-first-run", "--disable-features=Translate", "--window-size=1500,950"],
                         creationflags=0x08000000)
    else:
        os.startfile(URL)


def stop():
    if not PID_FILE.is_file() or not health():
        # A stale PID file (e.g. after an RDP logoff) must never stop an unrelated process.
        PID_FILE.unlink(missing_ok=True)
        message("MiniVerificări nu rulează.")
        return 0
    try:
        pid = int(PID_FILE.read_text(encoding="ascii").strip())
    except ValueError:
        PID_FILE.unlink(missing_ok=True)
        return 0
    result = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
    PID_FILE.unlink(missing_ok=True)
    message("MiniVerificări a fost oprit." if result.returncode == 0 else "Procesul nu mai rula.")
    return 0


def create_shortcut(desktop=None):
    if desktop is not None:
        desktop = Path(desktop)
    else:
        desktop = desktop_directory()
    link = desktop / "MiniVerificari.lnk"
    return _write_shortcut(link)


def desktop_directory():
    desktop = Path(os.path.expandvars(r"%USERPROFILE%\Desktop"))
    try:
        buffer = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buffer) == 0:  # CSIDL_DESKTOPDIRECTORY
            desktop = Path(buffer.value)
    except Exception:
        pass
    return desktop


def _write_shortcut(link):
    icon = APP / "assets" / "minitn.ico"
    script = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:MV_LINK);"
              "$s.TargetPath=$env:MV_TARGET;$s.Arguments=$env:MV_ARGS;$s.WorkingDirectory=$env:MV_DIR;"
              "$s.IconLocation=$env:MV_ICON;$s.Description='MiniVerificari - verificari agenti TN';$s.Save()")
    environment = dict(os.environ, MV_LINK=str(link), MV_TARGET=str(PYTHONW), MV_ARGS='"' + str(APP / "launcher.py") + '"',
                       MV_DIR=str(ROOT), MV_ICON=str(icon) + ",0")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                            env=environment, capture_output=True, creationflags=0x08000000)
    if result.returncode or not link.is_file():
        raise RuntimeError("Scurtătura nu a putut fi creată: " + result.stderr.decode("utf-8", "replace")[-500:])
    return link


def main(argv):
    try:
        if "--stop" in argv:
            return stop()
        if "--shortcut" in argv:
            link = create_shortcut()
            message("Scurtătura a fost creată pe desktop:\n" + str(link))
            return 0
        if not health():
            start_server()
        if "--no-browser" not in argv:
            open_window()
        return 0
    except Exception as exc:
        message(str(exc), error=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
