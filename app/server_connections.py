"""Server-local connection settings and explicit read-only connection probes."""
from __future__ import annotations

import configparser
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading

DEFAULT_TN_FOLDER = r"D:\Tn\Data"
DEFAULT_ONE_C_FOLDER = r"D:\1C Data\1C - 2026 01 10"
PROG_IDS = ("V77.Application", "V77S.Application", "V77L.Application", "V77M.Application")
MAX_TN_INI_BYTES = 1024 * 1024
TN_IMPORT_TARGET_FIELDS = frozenset(("folder", "database_path", "host", "port", "database", "client_library"))


class ConnectionError(ValueError):
    pass


def _text(value, name, limit=1024):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ConnectionError(name + " nu este valid.")
    return value.strip()


def _folder(value, name):
    text = _text(value, name)
    path = Path(text).expanduser()
    if not text or not path.is_absolute() or text.startswith(("\\\\", "//")):
        raise ConnectionError(name + " trebuie să fie o cale locală absolută de pe server.")
    return str(path.resolve())


def _password(value):
    if not isinstance(value, str) or len(value) > 512 or any(ord(c) < 32 for c in value):
        raise ConnectionError("Parola nu este validă.")
    return value


def _read_tn_ini(path):
    """Read the existing server file; parser diagnostics must never expose INI lines."""
    source = Path(_folder(str(path), "Calea Tn.ini"))
    if source.name.casefold() != "tn.ini" or str(source).startswith(("\\\\", "//")):
        raise ConnectionError("Alege fișierul local Tn.ini de pe server.")
    try:
        with source.open("rb") as stream:
            raw = stream.read(MAX_TN_INI_BYTES + 1)
    except FileNotFoundError:
        raise ConnectionError("Fișierul Tn.ini nu a fost găsit pe server. Verifică calea din Opțiuni Firebird.") from None
    except OSError:
        raise ConnectionError("Fișierul Tn.ini nu poate fi citit de contul serverului MiniTN.") from None
    if len(raw) > MAX_TN_INI_BYTES:
        raise ConnectionError("Fișierul Tn.ini depășește limita de 1 MiB.")
    try:
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw.decode("utf-16")
        else:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("cp1251")
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.read_string(text)
        # TN reads literal INI sections and does not inherit Python's DEFAULT
        # values into [ServSettings] or [Database].
        parser.defaults().clear()
    except (UnicodeError, configparser.Error):
        raise ConnectionError("Fișierul Tn.ini nu are un format valid. Setările existente au fost păstrate.") from None
    return source, parser


def _ini_section(parser, name):
    return next((section for section in parser.sections() if section.casefold() == name.casefold()), None)


def _ini_active_database(parser, folder):
    section = _ini_section(parser, "Database")
    value = parser.get(section, "ServerPath", fallback="").strip() if section else ""
    if not value or any(ord(character) < 32 for character in value):
        return None
    candidate = Path(value)
    if not candidate.is_absolute():
        # Only the active [Database] profile may resolve an unselected local file.
        # The [ServSettings] ServerPath is often an obsolete service profile.
        match = re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[0-9]{1,5})?:([A-Za-z]:[\\/].+)", value)
        if not match:
            return None
        candidate = Path(match.group(1))
    candidate = candidate.resolve()
    if (str(candidate).startswith(("\\\\", "//")) or candidate.parent != Path(folder).resolve()
            or candidate.suffix.lower() not in (".gdb", ".fdb") or not candidate.is_file()):
        return None
    return str(candidate)


def discover_tn(folder, selected=""):
    directory = Path(folder).resolve()
    result = {"status": "missing_folder", "candidates": [], "selected": None}
    if not directory.is_dir():
        return result
    candidates = sorted(str(file.resolve()) for file in directory.iterdir()
        if file.is_file() and file.suffix.lower() in (".gdb", ".fdb") and file.resolve().parent == directory)
    result["candidates"] = candidates
    if selected:
        chosen = Path(selected).resolve()
        if chosen.parent != directory or str(chosen) not in candidates:
            result["status"] = "invalid_selection"
            return result
        result.update(status="ready", selected=str(chosen))
    elif len(candidates) == 1:
        result.update(status="ready", selected=candidates[0])
    else:
        result["status"] = "no_database" if not candidates else "ambiguous"
    return result


def discover_one_c(folder):
    directory = Path(folder).resolve()
    result = {"status": "missing_folder", "metadata_exists": False, "storage": "unknown"}
    if not directory.is_dir():
        return result
    files = {file.name.casefold(): file for file in directory.iterdir() if file.is_file()}
    result["metadata_exists"] = "1cv7.md" in files
    result["storage"] = "sql" if "1cv7.dba" in files else "dbf" if any(name.endswith(".dbf") for name in files) else "unknown"
    result["status"] = "ready" if result["metadata_exists"] and result["storage"] != "unknown" else "incomplete_base"
    return result


def registered_one_c_prog_ids():
    if os.name != "nt":
        return []
    import winreg
    found = []
    for prog_id in PROG_IDS:
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id + r"\CLSID", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_32KEY):
                found.append(prog_id)
        except OSError:
            pass
    return found


class ConnectionSettings:
    """Passwords stay in the private server file, never in public API data."""
    def __init__(self, store_path, app_root):
        self.path = Path(store_path)
        self.app_root = Path(app_root).resolve()
        self.lock = threading.RLock()

    def _defaults(self):
        return {"tn": {"folder": DEFAULT_TN_FOLDER, "database_path": "", "host": "127.0.0.1", "port": 3050,
                       "database": "", "username": "", "password": "", "client_library": ""},
                "one_c": {"folder": DEFAULT_ONE_C_FOLDER, "username": "", "password": "", "prog_id": PROG_IDS[0]},
                "updated_at": None}

    def _read(self):
        data = self._defaults()
        if self.path.is_file():
            try:
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(saved, dict):
                    raise ValueError()
                for kind in ("tn", "one_c"):
                    if isinstance(saved.get(kind), dict):
                        data[kind].update({key: value for key, value in saved[kind].items() if key in data[kind]})
                data["updated_at"] = saved.get("updated_at")
            except (OSError, ValueError):
                raise ConnectionError("Setările conexiunilor de pe server nu pot fi citite.") from None
        return data

    def _merge(self, current, payload):
        if not isinstance(payload, dict) or any(key not in ("tn", "one_c") for key in payload):
            raise ConnectionError("Setările conexiunilor nu sunt valide.")
        result = deepcopy(current)
        for kind in ("tn", "one_c"):
            if kind not in payload:
                continue
            section = payload[kind]
            allowed = set(result[kind]) | {"clear_password"}
            if not isinstance(section, dict) or any(key not in allowed for key in section):
                raise ConnectionError("Câmpuri necunoscute în setările " + kind + ".")
            for key, value in section.items():
                if key in ("password", "clear_password"):
                    continue
                if key == "port":
                    if isinstance(value, bool) or not str(value).isdigit() or not 1 <= int(value) <= 65535:
                        raise ConnectionError("Portul Firebird trebuie să fie între 1 și 65535.")
                    result[kind][key] = int(value)
                elif key == "folder":
                    result[kind][key] = _folder(value, "Folderul bazei")
                else:
                    result[kind][key] = _text(value, key)
            if section.get("clear_password") is True:
                result[kind]["password"] = ""
            if "password" in section:
                password = _password(section["password"])
                if password:
                    result[kind]["password"] = password
            if '"' in result[kind]["username"] or '"' in result[kind]["folder"]:
                raise ConnectionError("Numele utilizatorului și folderul nu pot conține ghilimele.")
        tn = result["tn"]
        host = tn["host"]
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", host):
            raise ConnectionError("Adresa serverului Firebird nu este validă; indică numele sau adresa IPv4.")
        if tn["database_path"]:
            tn["database_path"] = _folder(tn["database_path"], "Calea bazei TN")
            if Path(tn["database_path"]).parent != Path(tn["folder"]).resolve() or Path(tn["database_path"]).suffix.lower() not in (".gdb", ".fdb"):
                raise ConnectionError("Selectează o bază .GDB/.FDB din folderul TN configurat.")
        database = tn["database"]
        if database and not (re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", database) or Path(database).is_absolute()):
            raise ConnectionError("Indică aliasul Firebird sau calea absolută a bazei, fără numele serverului.")
        if database and Path(database).is_absolute():
            discovery = discover_tn(tn["folder"], tn["database_path"])
            if Path(database).resolve().parent != Path(tn["folder"]).resolve() or (discovery["selected"] and Path(database).resolve() != Path(discovery["selected"])):
                raise ConnectionError("Calea Firebird trebuie să corespundă exact bazei TN selectate.")
        if tn["client_library"]:
            tn["client_library"] = _folder(tn["client_library"], "Biblioteca Firebird")
            if Path(tn["client_library"]).suffix.lower() != ".dll":
                raise ConnectionError("Biblioteca Firebird trebuie să fie un fișier DLL 32-bit compatibil.")
        if result["one_c"]["prog_id"] not in PROG_IDS:
            raise ConnectionError("Identificatorul OLE 1C 7.7 nu este acceptat.")
        if '"' in result["one_c"]["password"]:
            raise ConnectionError("Parola 1C nu poate conține ghilimele pentru conexiunea OLE 7.7.")
        return result

    def public_settings(self):
        with self.lock:
            data = self._read()
        public = {"updated_at": data["updated_at"]}
        for kind in ("tn", "one_c"):
            public[kind] = {key: value for key, value in data[kind].items() if key != "password"}
            public[kind]["password_set"] = bool(data[kind].get("password"))
        public["tn"]["discovery"] = discover_tn(data["tn"]["folder"], data["tn"]["database_path"])
        if public["tn"]["discovery"]["selected"]:
            public["tn"]["database_path"] = public["tn"]["discovery"]["selected"]
        public["tn"]["ini_path"] = str(Path(data["tn"]["folder"]).resolve().parent / "Tn.ini")
        public["one_c"]["discovery"] = discover_one_c(data["one_c"]["folder"])
        return public

    def update(self, payload):
        with self.lock:
            data = self._merge(self._read(), payload)
            data["updated_at"] = datetime.now(timezone.utc).isoformat()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(prefix=".connections-", suffix=".json", dir=self.path.parent)
            temporary = Path(name)
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    json.dump(data, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
        return self.public_settings()

    def import_tn_ini(self, ini_path=None, settings_override=None):
        """Follow TN's initial login, retaining only a verified working identity."""
        source_path, profile = None, None
        with self.lock:
            def outcome(ok, status, message, connections=None):
                return {"result": {"ok": ok, "status": status, "message": message,
                                   "source_path": source_path, "profile": profile},
                        "connections": connections if connections is not None else self.public_settings()}

            try:
                if settings_override is not None and (not isinstance(settings_override, dict)
                        or any(key not in TN_IMPORT_TARGET_FIELDS for key in settings_override)):
                    raise ConnectionError("Preluarea din Tn.ini acceptă numai câmpurile bazei TN, fără utilizator sau parolă din client.")
                data = self._read()
                if settings_override is not None:
                    data = self._merge(data, {"tn": settings_override})
                if ini_path is not None and not isinstance(ini_path, str):
                    raise ConnectionError("Calea Tn.ini nu este validă.")
                source_path = str(Path(data["tn"]["folder"]).resolve().parent / "Tn.ini") if not ini_path else ini_path
                source, parser = _read_tn_ini(source_path)
                source_path = str(source)
            except (ConnectionError, OSError) as exc:
                return outcome(False, "invalid_ini", str(exc) if isinstance(exc, ConnectionError)
                               else "Setările Tn.ini nu pot fi citite pe server.")

            # The initial DBPASS identity is intentionally limited to the
            # GET_DBPASSWORD procedure. It must never become the saved worker.
            identities = []
            for name in ("Settings", "ServSettings"):
                section = _ini_section(parser, name)
                if not section:
                    continue
                username = parser.get(section, "dbUserName", fallback="").strip()
                password = parser.get(section, "dbUserPasswd", fallback="")
                if username and password and (name == "Settings" or username.casefold() != "dbpass"):
                    identities.append((name, username, password))
                    if name == "ServSettings":
                        # Some TN releases encode the optional INI profile;
                        # accept it only after the normal read-only probe.
                        from tn_passwords import decode_ini_password
                        try:
                            decoded = decode_ini_password(password)
                        except ValueError:
                            decoded = None
                        if decoded and decoded != password:
                            identities.append(("ServSettings (TN)", username, decoded))
            if not identities:
                return outcome(False, "credentials_missing", "Tn.ini nu conține datele de conectare TN în [Settings] sau [ServSettings].")

            # Internal subprocess diagnostics are never returned verbatim:
            # they can echo both initial and resolved working credentials.
            secrets = {category["password"] for category in data.values()
                       if isinstance(category, dict) and category.get("password")}
            for name in parser.sections():
                secrets.update(value for key, value in parser.items(name, raw=True)
                               if value and re.search(r"pass|pwd", key, re.IGNORECASE))
            secrets.update(password for _, _, password in identities)

            if not data["tn"]["database_path"]:
                selected = _ini_active_database(parser, data["tn"]["folder"])
                if selected:
                    data["tn"]["database_path"] = selected
            verified, failures = None, []
            from tn_adapter import probe_server_connection, resolve_server_connection
            for name, username, password in identities:
                profile = "Settings → GET_DBPASSWORD" if name == "Settings" else name
                try:
                    candidate = self._merge(data, {"tn": {"username": username, "password": password}})
                except ValueError as exc:
                    failures.append(str(exc))
                    continue
                try:
                    descriptor = self._tn_target(candidate)
                except (ValueError, OSError) as exc:
                    message = str(exc)
                    for secret in sorted(secrets, key=len, reverse=True):
                        message = message.replace(secret, "[redactat]")
                    return outcome(False, "connection_failed", message)
                try:
                    if name == "Settings":
                        resolved = resolve_server_connection(descriptor)
                        if isinstance(resolved, dict) and isinstance(resolved.get("password"), str):
                            secrets.add(resolved["password"])
                        immutable = ("mode", "database_path", "host", "port", "database", "client_library")
                        if not isinstance(resolved, dict) or any(resolved.get(key) != descriptor[key] for key in immutable):
                            raise ConnectionError("Conexiunea de lucru TN nu a fost confirmată pentru baza selectată.")
                        work_user, work_password = resolved.get("user"), resolved.get("password")
                        if not isinstance(work_user, str) or not work_user.strip() or work_user.strip().casefold() == "dbpass" or not isinstance(work_password, str) or not work_password:
                            raise ConnectionError("Contul de lucru TN nu a fost confirmat.")
                        candidate = self._merge(candidate, {"tn": {"username": work_user, "password": work_password}})
                    else:
                        checked = probe_server_connection(descriptor)
                        if not isinstance(checked, dict) or checked.get("connected") is not True:
                            raise ConnectionError("Conexiunea TN nu a fost confirmată.")
                    candidate["tn"]["database_path"] = descriptor["database_path"]
                    verified = candidate
                    break
                except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                    failures.append(str(exc))
            if verified is None:
                auth_error = all(re.search(r"335544472|user name and password|autentific", failure, re.IGNORECASE) for failure in failures)
                message = ("Firebird nu a acceptat autentificarea TN din Tn.ini. Verifică fișierul folosit de TN-ul vechi."
                           if auth_error else "Conectarea TN folosind Tn.ini nu a reușit. Verifică fișierul activ, baza selectată și serviciul Firebird.")
                return outcome(False, "connection_failed", message + " Setările existente au fost păstrate.")

            try:
                connections = self.update({"tn": verified["tn"]})
            except (ValueError, OSError):
                return outcome(False, "save_failed", "Conexiunea TN a fost verificată, dar datele nu au putut fi salvate pe server.")
            return outcome(True, "imported", "Datele Firebird au fost preluate din Tn.ini, verificate și salvate pe server.", connections)

    def _tn_target(self, data):
        tn = data["tn"]
        discovery = discover_tn(tn["folder"], tn["database_path"])
        messages = {"missing_folder": "Folderul TN nu există pe server.", "no_database": "Nu există baze .GDB/.FDB în folderul TN.",
                    "ambiguous": "Sunt mai multe baze TN. Selectează explicit fișierul corect.", "invalid_selection": "Baza selectată nu există în folderul TN."}
        if discovery["status"] != "ready":
            raise ConnectionError(messages[discovery["status"]])
        if not tn["username"] or not tn["password"]:
            raise ConnectionError("Configurează utilizatorul și parola serviciului Firebird; accesul embedded nu se folosește în rețea.")
        client = tn["client_library"] or str(self.app_root.parent / "analysis" / "engine" / "fb25-x86" / "fbclient.dll")
        if not Path(client).is_file():
            raise ConnectionError("Biblioteca Firebird 32-bit compatibilă nu a fost găsită pe server.")
        return {"mode": "server", "database_path": discovery["selected"], "host": tn["host"], "port": tn["port"],
                "database": tn["database"] or discovery["selected"], "user": tn["username"], "password": tn["password"], "client_library": client}

    def tn_target(self):
        with self.lock:
            return self._tn_target(self._read())

    def probe(self, kind, settings_override=None):
        if kind not in ("tn", "one_c"):
            raise ConnectionError("Alege conexiunea TN sau 1C.")
        with self.lock:
            data = self._read()
            if settings_override is not None:
                data = self._merge(data, {kind: settings_override})
        try:
            if kind == "tn":
                from tn_adapter import probe_server_connection
                result = probe_server_connection(self._tn_target(data))
                return {"ok": True, "status": "connected", "message": "Conexiunea TN a fost verificată doar prin citire.", "details": result}
            discovery = discover_one_c(data["one_c"]["folder"])
            if discovery["status"] != "ready":
                return {"ok": False, "status": discovery["status"], "message": "Folderul 1C nu conține o bază 7.7 completă (1Cv7.MD și DBF sau configurare SQL).", "details": discovery}
            registered = registered_one_c_prog_ids()
            if data["one_c"]["prog_id"] not in registered:
                return {"ok": False, "status": "connector_missing", "message": "Componenta OLE 1C 7.7 32-bit nu este înregistrată pentru acest cont de pe server.", "details": {**discovery, "registered_prog_ids": registered}}
            if not data["one_c"]["username"] or not data["one_c"]["password"]:
                return {"ok": False, "status": "credentials_required", "message": "Configurează un utilizator 1C cu drepturi de citire și parola sa. Autentificarea interactivă nu este automatizată.", "details": discovery}
            result = self._probe_one_c(data["one_c"])
            if isinstance(result.get("message"), str):
                result["message"] = result["message"].replace(data["one_c"]["password"], "[redactat]")
            return {"ok": bool(result.get("connected")), "status": "connected" if result.get("connected") else "connection_failed",
                    "message": "Conexiune 1C verificată. Preia facturile din Verificare 1C ↔ e-Factura." if result.get("connected") else result.get("message", "Conexiunea 1C nu a reușit."), "details": {**discovery, **result, "invoice_extraction_ready": False}}
        except (ConnectionError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            message = str(exc)
            for category in data.values():
                if isinstance(category, dict) and category.get("password"):
                    message = message.replace(category["password"], "[redactat]")
            return {"ok": False, "status": "connection_failed", "message": message, "details": {}}

    def _probe_one_c(self, settings):
        executable = self.app_root / "runtime" / "python32" / "python.exe"
        if not executable.is_file():
            raise ConnectionError("Python 32-bit necesar conectorului 1C nu este disponibil în pachetul serverului.")
        script = self.app_root / "one_c_probe.py"
        if not script.is_file():
            raise ConnectionError("Componenta de testare 1C lipsește din pachetul serverului.")
        result = subprocess.run([str(executable), "-I", str(script)],
            input=json.dumps(settings, ensure_ascii=True).encode("ascii"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            output = json.loads(result.stdout.decode("utf-8-sig"))
        except (ValueError, UnicodeError):
            raise ConnectionError("Conectorul 1C nu a răspuns corect. Verifică funcționarea în sesiunea Windows a serverului.") from None
        if not isinstance(output, dict):
            raise ConnectionError("Răspuns invalid al conectorului 1C.")
        return output

    def extract_one_c(self, period):
        from one_c_import import normalize_extraction, validate_period
        period = validate_period(period)
        with self.lock:
            settings = deepcopy(self._read()["one_c"])
        discovery = discover_one_c(settings["folder"])
        if discovery["status"] != "ready":
            raise ConnectionError("Baza 1C 7.7 nu este disponibilă în folderul configurat pe server.")
        if settings["prog_id"] not in registered_one_c_prog_ids():
            raise ConnectionError("Componenta OLE 1C 7.7 nu este disponibilă pentru contul serverului.")
        if not settings["username"] or not settings["password"]:
            raise ConnectionError("Configurează conexiunea 1C în Setări server.")
        executable = self.app_root / "runtime" / "python32" / "python.exe"
        script = self.app_root / "one_c_invoices.py"
        if not executable.is_file() or not script.is_file():
            raise ConnectionError("Conectorul de facturi 1C lipsește. Actualizează serverul MiniTN.")
        try:
            result = subprocess.run([str(executable), "-I", str(script)],
                input=json.dumps({"settings": settings, "period": period}, ensure_ascii=True).encode("ascii"),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise ConnectionError("Preluarea din 1C a depășit timpul disponibil. Alege o perioadă mai scurtă.") from None
        except OSError:
            raise ConnectionError("Conectorul 1C nu a putut fi pornit pe server.") from None
        if len(result.stdout) > 32 * 1024 * 1024:
            raise ConnectionError("Răspunsul 1C este prea mare. Alege o perioadă mai scurtă.")
        try:
            output = json.loads(result.stdout.decode("utf-8-sig"))
        except (ValueError, UnicodeError):
            raise ConnectionError("1C nu a returnat un rezultat valid. Verifică sesiunea de pe server.") from None
        if not isinstance(output, dict):
            raise ConnectionError("Răspuns invalid al conectorului 1C.")
        if output.get("connected") is not True or output.get("complete") is not True:
            errors = output.get("errors")
            message = output.get("message") or (errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], str) else None) or "Preluarea registrelor TVA din 1C nu este completă."
            if isinstance(message, str):
                message = message.replace(settings["password"], "[redactat]")
            else:
                message = "Preluarea registrelor TVA din 1C nu este completă."
            raise ConnectionError(message[:2000])
        return normalize_extraction(output, period)
