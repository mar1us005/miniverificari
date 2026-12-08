"""Process-isolated access to the legacy 32-bit Firebird engine."""
from __future__ import annotations

import json
from copy import deepcopy
import os
from pathlib import Path
import subprocess
import threading

ROOT = Path(__file__).resolve().parent
_LOCK = threading.RLock()
_SERVER_CONNECTION = None
_RESOLVE_ERROR = "Conectarea inițială TN nu a permis obținerea și verificarea contului de lucru. Verifică Tn.ini și baza selectată."


class TNError(RuntimeError):
    """An actionable database validation or legacy-engine error."""


def configure_server_connection(descriptor=None):
    """Bind this central process to one explicit Firebird service target."""
    global _SERVER_CONNECTION
    with _LOCK:
        _SERVER_CONNECTION = deepcopy(descriptor) if descriptor is not None else None


def _redact(text, descriptor):
    secret = (descriptor or {}).get("password")
    return str(text).replace(secret, "[redactat]") if secret else str(text)


def _perform(operation, database_path, server_connection=None, _timeout=240, **payload):
    private_result = operation == "resolve_credentials"
    runtime = ROOT / "runtime" / "python32" / "python.exe"
    if not runtime.is_file():
        raise TNError("Lipsește runtime-ul local Python 32-bit al aplicației.")
    request = {"operation": operation, "database_path": str(Path(database_path).resolve()), **payload}
    if server_connection is not None:
        request["server_connection"] = deepcopy(server_connection)
    with _LOCK:
        try:
            result = subprocess.run(
                [str(runtime), str(ROOT / "tn_worker.py")],
                input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=str(ROOT), timeout=_timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            if private_result:
                raise TNError(_RESOLVE_ERROR) from None
            raise TNError("Motorul TN nu a răspuns: " + _redact(exc, server_connection)) from None
    try:
        response = json.loads(result.stdout.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        if private_result:
            # A credential resolver must not surface any child diagnostics:
            # they could contain an identity not yet known to this process.
            raise TNError(_RESOLVE_ERROR) from None
        diagnostic = _redact(result.stderr.decode("utf-8", errors="replace")[-2500:], server_connection)
        raise TNError("Răspuns invalid al motorului Firebird. " + diagnostic) from exc
    if not isinstance(response, dict) or not response.get("ok") or "result" not in response:
        if private_result:
            raise TNError(_RESOLVE_ERROR) from None
        if not isinstance(response, dict):
            raise TNError("Răspuns invalid al motorului Firebird.")
        raise TNError(_redact(response.get("error", "Operația TN a eșuat."), server_connection))
    return response["result"]


def _call(operation, database_path, **payload):
    with _LOCK:
        descriptor = deepcopy(_SERVER_CONNECTION)
        if descriptor is not None and Path(database_path).resolve() != Path(descriptor["database_path"]).resolve():
            raise TNError("Baza cerută diferă de conexiunea Firebird configurată pe server. Reanalizează documentul.")
        return _perform(operation, database_path, descriptor, **payload)


def probe_server_connection(descriptor):
    return _perform("probe", descriptor["database_path"], descriptor, _timeout=30)


def resolve_server_connection(descriptor):
    """Resolve TN's working identity through its configured service bootstrap.

    The successful child response is private IPC and must never be returned by
    an HTTP endpoint. Only an unchanged target plus verified credentials leave
    this function; the caller persists them in the private connection store.
    """
    if not isinstance(descriptor, dict) or descriptor.get("mode") != "server" or not isinstance(descriptor.get("database_path"), str):
        raise TNError(_RESOLVE_ERROR)
    resolved = _perform("resolve_credentials", descriptor["database_path"], descriptor, _timeout=30)
    if not isinstance(resolved, dict) or resolved.get("connected") is not True or resolved.get("access") != "read_only":
        raise TNError(_RESOLVE_ERROR)
    username, password = resolved.get("user"), resolved.get("password")
    target = resolved.get("database_path")
    if (not isinstance(username, str) or not username or len(username) > 128 or username.casefold() == "dbpass"
            or any(ord(character) < 32 for character in username) or '"' in username
            or not isinstance(password, str) or not password or len(password) > 512
            or any(ord(character) < 32 for character in password)
            or not isinstance(target, str) or Path(target).resolve() != Path(descriptor["database_path"]).resolve()):
        raise TNError(_RESOLVE_ERROR)
    result = deepcopy(descriptor)
    result.update(user=username, password=password)
    return result


def backup_server_database(database_path, backup_path):
    with _LOCK:
        descriptor = deepcopy(_SERVER_CONNECTION)
        if descriptor is None or Path(database_path).resolve() != Path(descriptor["database_path"]).resolve():
            raise TNError("Conexiunea Firebird a copiei de siguranță nu este configurată pentru această bază.")
        target = Path(backup_path).resolve()
        if target.exists() or target.suffix.lower() != ".fbk" or not target.parent.is_dir():
            raise TNError("Calea copiei de siguranță trebuie să fie un fișier .fbk nou într-un folder existent.")
        engine = ROOT.parent / "analysis" / "engine" / "fb25-x86"
        utility = engine / "gbak.exe"
        if not utility.is_file():
            raise TNError("Utilitarul gbak compatibil lipsește din pachetul serverului.")
        dsn = f"{descriptor['host']}/{int(descriptor['port'])}:{descriptor['database']}"
        environment = dict(os.environ, FIREBIRD=str(engine), ISC_USER=descriptor["user"], ISC_PASSWORD=descriptor["password"])
        try:
            result = subprocess.run([str(utility), "-b", "-g", dsn, str(target)], env=environment, cwd=engine,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TNError("Copia de siguranță Firebird nu a răspuns: " + _redact(exc, descriptor)) from None
        if result.returncode or not target.is_file() or not target.stat().st_size:
            raise TNError("Copia de siguranță Firebird a eșuat. Importul nu a fost pornit: " + _redact(result.stderr.decode("utf-8", errors="replace")[-1800:], descriptor))
        return target


def snapshot(database_path):
    return _call("snapshot", database_path)


def inventory_snapshot(database_path):
    """Products, physical SN identities and stock quantities in one read-only view."""
    return _call("inventory_snapshot", database_path)


def inventory_catalog(database_path):
    """Product/category/unit/location metadata without serial or stock reads."""
    return _call("inventory_catalog", database_path)


def apply_plan(database_path, plan, import_id):
    return _call("apply", database_path, plan=plan, import_id=str(import_id))


def catalog_item(database_path, identifier):
    return _call("catalog_item", database_path, id=int(identifier))


def catalog_mutate(database_path, change):
    return _call("catalog_mutate", database_path, change=change)

