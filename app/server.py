"""MiniVerificări: local-only TN supplier statement verification and import.

Derived from the MiniTN 1.7.1 standalone supplier module. Uploads and edits are
staged in SQLite. Firebird changes happen only through the explicit Apply
endpoint, after validation and a consistent gbak backup. The HTTP server binds
to 127.0.0.1 only: the application is used on the server itself (RDP).
"""
from __future__ import annotations

import argparse
import base64
import copy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from urllib.parse import unquote, urlsplit
import uuid

APP = Path(__file__).resolve().parent
PROJECT = APP.parent
sys.path.insert(0, str(APP))
sys.path.insert(0, str(PROJECT / "analysis" / "tools" / "vendor"))
from catalog import build_catalog

DATA = APP / "data"
UPLOADS = DATA / "uploads"
BACKUPS = DATA / "backups"
STATE = DATA / "state.sqlite3"
WORKING_DATABASE = DATA / "TN-work.GDB"
SOURCE_DATABASE = PROJECT / "Data" / "TN.GDB"
LOCK = threading.RLock()
CSRF = secrets.token_urlsafe(32)
REQUEST_CONTEXT = threading.local()
NETWORK_RUNTIME = None
SNAPSHOT_CACHE = {"path": None, "time": 0, "data": None}
MAX_UPLOAD = 20 * 1024 * 1024
DEFAULT_PORT = 8770
APPLICATION_NAME = "MiniVerificari"


def use_data_dir(directory):
    """Keep installation data outside the replaceable application folder."""
    global DATA, UPLOADS, BACKUPS, STATE, WORKING_DATABASE
    DATA = Path(directory).resolve()
    UPLOADS, BACKUPS = DATA / "uploads", DATA / "backups"
    STATE, WORKING_DATABASE = DATA / "state.sqlite3", DATA / "TN-work.GDB"


class LocalRuntime:
    """Firebird-service target for the TN database, read from the local config file."""
    def __init__(self, config_path):
        from server_connections import ConnectionSettings
        self.connections = ConnectionSettings(config_path, APP)
        self.auto_import_attempted = False

    def configured(self):
        tn = self.connections._read()["tn"]
        return bool(tn["username"] and tn["password"])

    def ensure_configured(self):
        # First start on the server: follow TN's own Tn.ini login automatically.
        if not self.configured() and not self.auto_import_attempted:
            self.auto_import_attempted = True
            try:
                self.connections.import_tn_ini()
            except Exception:
                traceback.print_exc()

    def require_tn_target(self):
        self.ensure_configured()
        try:
            from tn_adapter import configure_server_connection
            target = self.connections.tn_target()
            configure_server_connection(target)
            path = str(Path(target["database_path"]).resolve())
            with connection() as db:
                db.execute("INSERT OR REPLACE INTO settings VALUES('database_path',?)", (path,))
                db.execute("INSERT OR REPLACE INTO settings VALUES('mode','selected_database')")
            return target
        except Exception as exc:
            raise UserError("Conexiunea la baza TN nu este configurată sau nu răspunde: " + str(exc)
                            + " Deschide Setări TN (butonul din dreapta sus).") from exc
CENT = Decimal("0.01")


class UserError(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


def money(value):
    try:
        number = Decimal(str(value).replace(",", "."))
        if not number.is_finite():
            raise ValueError()
        return number.quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        raise UserError("Suma trebuie să fie un număr valid în USD.") from None


def stable_json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, trace):
        try:
            return super().__exit__(exc_type, exc_value, trace)
        finally:
            self.close()


def connection():
    db = sqlite3.connect(STATE, timeout=30, factory=ClosingConnection)
    db.row_factory = sqlite3.Row
    return db


def csrf_token():
    return getattr(REQUEST_CONTEXT, "csrf_token", None) or CSRF


def initialize(create_working_copy=True):
    for directory in (DATA, UPLOADS, BACKUPS):
        directory.mkdir(parents=True, exist_ok=True)
    with connection() as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, source_path TEXT NOT NULL,
                source_sha256 TEXT NOT NULL, database_path TEXT NOT NULL,
                snapshot_fingerprint TEXT NOT NULL, model TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mappings (
                supplier_id INTEGER NOT NULL, article TEXT NOT NULL,
                value TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY(supplier_id,article)
            );
            CREATE TABLE IF NOT EXISTS database_mappings (
                database_path TEXT NOT NULL, supplier_id INTEGER NOT NULL, article TEXT NOT NULL,
                value TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY(database_path,supplier_id,article)
            );
            CREATE TABLE IF NOT EXISTS imports (
                id TEXT PRIMARY KEY, run_id TEXT NOT NULL, status TEXT NOT NULL,
                backup_path TEXT, result TEXT, started_at TEXT NOT NULL, finished_at TEXT
            );
            CREATE TABLE IF NOT EXISTS catalog_changes (
                id TEXT PRIMARY KEY, database_path TEXT NOT NULL, action TEXT NOT NULL,
                item_id INTEGER, status TEXT NOT NULL, backup_path TEXT NOT NULL,
                result TEXT, started_at TEXT NOT NULL, finished_at TEXT
            );
        """)
        # Preserve the old, unscoped mappings table as a migration archive.
        # Its rows have no database provenance, so assigning them to the
        # currently selected database could silently choose another product.
        if create_working_copy and not db.execute("SELECT 1 FROM settings WHERE key='database_path'").fetchone():
            if not WORKING_DATABASE.exists():
                if not SOURCE_DATABASE.is_file():
                    raise UserError("Baza TN.GDB nu a fost găsită în folderul Data.")
                before = SOURCE_DATABASE.stat()
                source_hash = hashlib.sha256(SOURCE_DATABASE.read_bytes()).hexdigest()
                shutil.copy2(SOURCE_DATABASE, WORKING_DATABASE)
                after = SOURCE_DATABASE.stat()
                copied_hash = hashlib.sha256(WORKING_DATABASE.read_bytes()).hexdigest()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or source_hash != copied_hash:
                    raise UserError("Baza s-a schimbat în timpul copierii. Închide TN și repornește miniaplicația.")
            db.execute("INSERT INTO settings VALUES('database_path',?)", (str(WORKING_DATABASE),))
            db.execute("INSERT INTO settings VALUES('mode','working_copy')")


def settings():
    with connection() as db:
        result = dict(db.execute("SELECT key,value FROM settings"))
    path = Path(result.get("database_path", str(WORKING_DATABASE))).resolve()
    is_copy = path == WORKING_DATABASE.resolve()
    if NETWORK_RUNTIME is not None:
        configured = "database_path" in result
        return {"database_path": str(path) if configured else "", "mode": "selected_database",
                "database": {"path": str(path) if configured else "", "label": ("TN · " + path.name) if configured else "TN neconfigurat",
                             "is_working_copy": False, "configured": configured},
                "config": {"currency": "USD", "cash_account_id": 3,
                    "cash_account_name": "Casa USD", "stock_id": 1, "stock_name": "Principal",
                    "org_id": 1, "product_code_max_length": 25, "product_name_max_length": 250}}
    return {"database_path": str(path), "mode": "working_copy" if is_copy else "selected_database",
            "database": {"path": str(path), "label": "Copie de lucru TN" if is_copy else path.name,
                         "is_working_copy": is_copy},
            "config": {"currency": "USD", "cash_account_id": 3,
                "cash_account_name": "Casa USD", "stock_id": 1, "stock_name": "Principal",
                "org_id": 1, "product_code_max_length": 25, "product_name_max_length": 250}}


def tn_connection_settings():
    """Public TN connection settings: never contains the Firebird password."""
    if NETWORK_RUNTIME is None:
        return {"available": False}
    public = NETWORK_RUNTIME.connections.public_settings()
    return {"available": True, "tn": public["tn"], "updated_at": public["updated_at"],
            "configured": NETWORK_RUNTIME.configured()}


def _tn_payload(payload):
    allowed = ("folder", "database_path", "host", "port", "database", "username", "password",
               "clear_password", "client_library")
    section = payload.get("tn") if isinstance(payload.get("tn"), dict) else {}
    return {key: value for key, value in section.items() if key in allowed}


def save_tn_connection(payload):
    if NETWORK_RUNTIME is None:
        raise UserError("Setările conexiunii TN sunt disponibile doar în aplicația instalată.")
    previous = NETWORK_RUNTIME.connections._read()
    NETWORK_RUNTIME.connections.update({"tn": _tn_payload(payload)})
    try:
        from tn_adapter import probe_server_connection
        target = NETWORK_RUNTIME.connections.tn_target()
        checked = probe_server_connection(target)
        if not isinstance(checked, dict) or checked.get("connected") is not True:
            raise UserError("Conexiunea TN nu a fost confirmată.")
    except Exception:
        # Keep the last working configuration when the new one cannot connect.
        NETWORK_RUNTIME.connections.update({"tn": previous["tn"]})
        raise
    invalidate_snapshot()
    NETWORK_RUNTIME.require_tn_target()
    return {"ok": True, "message": "Conexiunea TN a fost verificată și salvată.", "connection": tn_connection_settings()}


def import_tn_connection(payload):
    if NETWORK_RUNTIME is None:
        raise UserError("Preluarea din Tn.ini este disponibilă doar în aplicația instalată.")
    override = {key: value for key, value in _tn_payload(payload).items()
                if key in ("folder", "database_path", "host", "port", "database", "client_library")}
    ini_path = payload.get("ini_path") or None
    outcome = NETWORK_RUNTIME.connections.import_tn_ini(ini_path, override or None)
    if outcome["result"]["ok"]:
        invalidate_snapshot()
        NETWORK_RUNTIME.require_tn_target()
    return {"ok": outcome["result"]["ok"], "message": outcome["result"]["message"],
            "source_path": outcome["result"].get("source_path"), "connection": tn_connection_settings()}


def test_tn_connection(payload):
    if NETWORK_RUNTIME is None:
        raise UserError("Testul conexiunii este disponibil doar în aplicația instalată.")
    section = _tn_payload(payload)
    outcome = NETWORK_RUNTIME.connections.probe("tn", section or None)
    return outcome


def update_settings(payload):
    if NETWORK_RUNTIME is not None:
        return save_tn_connection(payload)
    mode = payload.get("mode", "selected_database")
    path = WORKING_DATABASE if mode == "working_copy" else Path(str(payload.get("database_path", "")))
    path = path.expanduser().resolve()
    if not path.is_file() or path.suffix.lower() not in (".gdb", ".fdb"):
        raise UserError("Selectează calea completă către o bază .GDB sau .FDB existentă.")
    from tn_adapter import snapshot
    snapshot(str(path))  # Verify connectivity before persisting a target.
    with connection() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES('database_path',?)", (str(path),))
        db.execute("INSERT OR REPLACE INTO settings VALUES('mode',?)", (mode,))
    invalidate_snapshot()
    return settings()


def invalidate_snapshot():
    SNAPSHOT_CACHE.update(path=None, time=0, data=None)


def snapshot(force=False):
    if NETWORK_RUNTIME is not None:
        NETWORK_RUNTIME.require_tn_target()
    target = settings()["database_path"]
    if not force and SNAPSHOT_CACHE["path"] == target and time.monotonic() - SNAPSHOT_CACHE["time"] < 15:
        return copy.deepcopy(SNAPSHOT_CACHE["data"])
    from tn_adapter import snapshot as read_snapshot
    result = read_snapshot(target)
    SNAPSHOT_CACHE.update(path=target, time=time.monotonic(), data=result)
    return copy.deepcopy(result)


def snapshot_fingerprint(data):
    names = ("receipts", "receipt_lines", "returns", "return_lines", "bank_payments",
             "cash_payments", "opening_balances", "vendor_moves", "customer_moves", "journal",
             "contracts", "all_contracts", "product_catalog", "exchange_rates")
    material = {key: data.get(key) for key in names}
    # ORDERNUM only controls the catalog's visual ordering. Older saved
    # analyses did not read that column; adding it must not invalidate drafts.
    if isinstance(material.get("product_catalog"), list):
        material["product_catalog"] = [
            {key: value for key, value in row.items() if key not in ("ORDERNUM", "BARCODE", "SHORTNAME", "DESCRIPTION")}
            for row in material["product_catalog"]
        ]
    return hashlib.sha256(stable_json(material).encode()).hexdigest()


def database_scope(database_path):
    return os.path.normcase(str(Path(database_path).expanduser().resolve()))


def saved_mappings(supplier_id=None, database_path=None):
    target = database_path if database_path is not None else settings()["database_path"]
    with connection() as db:
        rows = db.execute("SELECT supplier_id,article,value FROM database_mappings WHERE database_path=?",
                          (database_scope(target),)).fetchall()
    result = {}
    for row in rows:
        value = json.loads(row["value"])
        result[f"{row['supplier_id']}:{row['article']}"] = value
        if supplier_id is not None and row["supplier_id"] == int(supplier_id):
            result[row["article"]] = value
    return result


def remember_mapping(db, database_path, supplier_id, line, product_id, identity):
    # Pre-migration drafts do not contain a catalog identity. They remain
    # importable, but their numeric IDs alone must not become reusable links.
    if not product_id or not line.get("article") or identity is None:
        return
    value = {"product_id": int(product_id), "unit_factor": line.get("unit_factor", "1"),
             "product_code": str(identity.get("code") or "").strip(),
             "product_name": str(identity.get("name") or "").strip()}
    db.execute("INSERT OR REPLACE INTO database_mappings VALUES(?,?,?,?,?)",
        (database_scope(database_path), int(supplier_id), line["article"], stable_json(value), now()))


def bootstrap():
    data = snapshot()
    nomenclature = build_catalog(data)
    partners = data.get("all_partners") or data.get("partners") or []
    suppliers = [{"id": int(p.get("CODE", p.get("id"))),
                  "name": p.get("IDENTIFICATION") or p.get("NAME") or p.get("name")}
                 for p in partners if p.get("CODE", p.get("id")) is not None]
    if not suppliers:
        suppliers = [{"id": 7, "name": "ULTRA"}, {"id": 10, "name": "ACCENT"}]
    # Existing statements and contract matching are supported for these two suppliers.
    suppliers = [s for s in suppliers if s["id"] in (7, 10)]
    units = [{"id": int(u.get("CODE", u.get("id", 1))),
              "name": str(u.get("NAME") or u.get("name") or u.get("SHORTNAME") or "buc.").strip()}
             for u in data.get("units", [])]
    with connection() as db:
        recent = db.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT 30")
        runs = [{"id": row["id"], "filename": row["filename"],
                 "supplier": json.loads(row["model"]).get("supplier", {}),
                 "created_at": row["created_at"], "status": row["status"]}
                for row in recent]
    return {**settings(), "csrf_token": csrf_token(), "suppliers": suppliers,
            **nomenclature,
            "units": units or [{"id": 1, "name": "buc."}], "runs": runs}


def suggest_product(payload):
    """Prepare editable values without reserving or writing any HARD row."""
    from product_defaults import next_product_code, suggest_product_name, suggest_product_category
    source_name = payload.get("source_name")
    if not isinstance(source_name, str) or not source_name.strip():
        raise UserError("Denumirea din bilanț lipsește pentru propunerea produsului.")
    reserved = payload.get("reserved_codes", [])
    if not isinstance(reserved, list) or any(not isinstance(code, str) for code in reserved):
        raise UserError("Lista codurilor pregătite nu este validă.")
    parent_id = payload.get("parent_id")
    if parent_id not in (None, ""):
        try:
            parent_id = int(parent_id)
        except (ValueError, TypeError):
            raise UserError("Grupa propusă nu este validă.") from None
    else:
        parent_id = None
    data = snapshot()
    nomenclature = build_catalog(data)
    category = {"parent_id": parent_id, "confidence": "none", "reason": ""}
    if payload.get("infer_category") is True:
        category = suggest_product_category(source_name, nomenclature["products"], nomenclature["product_folders"])
        parent_id = category["parent_id"]
    if parent_id is not None:
        parent = next((folder for folder in nomenclature["product_folders"] if folder["id"] == parent_id), None)
        if not parent or parent["disabled"] or not parent["hierarchy_valid"]:
            raise UserError("Grupa produsului nu există, este dezactivată sau are o structură invalidă.")
    return {"code": next_product_code(data.get("product_catalog", data.get("products", [])), reserved),
            "name": suggest_product_name(source_name, nomenclature["products"], parent_id),
            "with_serial": True, "auto_code": True, "parent_id": parent_id,
            "category_confidence": category["confidence"], "category_reason": category["reason"]}


def catalog_detail(identifier):
    if NETWORK_RUNTIME is not None:
        NETWORK_RUNTIME.require_tn_target()
    from tn_adapter import catalog_item
    result = catalog_item(settings()["database_path"], identifier)
    data = snapshot(force=True)
    if not any(row["CODE"] == result["row"]["CODE"] for row in data["product_catalog"]):
        raise UserError("Produsul sau grupa a fost șters între timp. Reîncarcă nomenclatorul.")
    data["product_catalog"] = [result["row"] if row["CODE"] == result["row"]["CODE"] else row for row in data["product_catalog"]]
    projection = build_catalog(data)
    item = next(item for item in projection["products"] + projection["product_folders"] if item["id"] == result["row"]["CODE"])
    return {"item": item, "usage": result["usage"]}


def non_catalog_fingerprint(data):
    copy_data = copy.deepcopy(data)
    copy_data.pop("product_catalog", None)
    joined = {"PRODUCTCODE", "PRODUCT_NAME", "VENDORPRODCODE", "ARTICUL", "ATRICUL", "PARTNUMBER", "WITHSERIAL"}
    for group in ("receipt_lines", "return_lines"):
        copy_data[group] = [{key: value for key, value in row.items() if key not in joined} for row in copy_data.get(group, [])]
    return snapshot_fingerprint(copy_data)


def catalog_change(payload, action):
    """Backed-up atomic catalog edit; optionally keep a current draft usable."""
    from tn_adapter import catalog_mutate
    target = settings()["database_path"]
    before = snapshot(force=True)
    run = None
    if payload.get("run_id"):
        run = run_record(str(payload["run_id"]))
    rebase_candidate = bool(run and run["status"] not in ("applied", "applying") and
        Path(run["database_path"]).resolve() == Path(target).resolve() and
        run["snapshot_fingerprint"] == snapshot_fingerprint(before))
    change_id = uuid.uuid4().hex
    backup = make_backup(target, "catalog-" + change_id)
    change = {"action": action, "kind": payload.get("kind"), "id": payload.get("id"),
        "values": payload.get("values"), "expected": payload.get("expected"),
        "allow_selected_source_write": settings()["mode"] == "selected_database"}
    with connection() as db:
        db.execute("INSERT INTO catalog_changes VALUES(?,?,?,?,?,?,?,?,?)", (change_id, target, action,
            payload.get("id"), "applying", str(backup), None, now(), None))
    try:
        result = catalog_mutate(target, change)
    except Exception as exc:
        with connection() as db:
            db.execute("UPDATE catalog_changes SET status='failed',result=?,finished_at=? WHERE id=?", (stable_json({"error": str(exc)}), now(), change_id))
        invalidate_snapshot()
        raise
    invalidate_snapshot()
    response = {"success": True, "change_id": change_id, "id": result["id"], "action": action,
        "backup_path": str(backup), "run_rebased": False, "requires_reanalysis": bool(run)}
    try:
        with connection() as db:
            db.execute("UPDATE catalog_changes SET status='applied',item_id=?,result=?,finished_at=? WHERE id=?",
                (result["id"], stable_json(result), now(), change_id))
        after = snapshot(force=True)
        projection = build_catalog(after)
        response["catalog"] = projection
        response["item"] = next((item for item in projection["products"] + projection["product_folders"] if item["id"] == result["id"]), None)
        before_other = [row for row in before["product_catalog"] if row["CODE"] != result["id"]]
        after_other = [row for row in after["product_catalog"] if row["CODE"] != result["id"]]
        deleted_draft_reference = action == "delete" and run and any(
            line.get("product_id") == result["id"] or (line.get("create_product") or {}).get("parent_id") == result["id"]
            for document in json.loads(run["model"]).get("documents", []) for line in document.get("lines", []))
        safe = rebase_candidate and not deleted_draft_reference and non_catalog_fingerprint(before) == non_catalog_fingerprint(after) and stable_json(before_other) == stable_json(after_other)
        if safe:
            model = json.loads(run["model"])
            # Keep documents, amounts, selections and operator edits intact.
            model["_catalog_identities"] = {str(row["CODE"]): {"code": row.get("PRODUCTCODE"), "name": row.get("NAME")}
                for row in after["product_catalog"] if not row.get("ISFOLDER")}
            with connection() as db:
                db.execute("UPDATE runs SET snapshot_fingerprint=?,model=?,updated_at=? WHERE id=?",
                    (snapshot_fingerprint(after), stable_json(model), now(), run["id"]))
            response.update(run_rebased=True, requires_reanalysis=False, run=model)
        elif run:
            response["warning"] = "Nomenclatorul a fost salvat. Baza s-a schimbat față de analiză; reanalizează bilanțul înainte de import. Pregătirea este păstrată."
    except Exception as exc:
        # The transaction already committed: never tell the operator to retry a
        # successful create/delete as if it were rolled back.
        response.update(refresh_required=True, requires_reanalysis=True,
            warning="Modificarea nomenclatorului a fost salvată. Reîncarcă nomenclatorul și reanalizează bilanțul: " + str(exc))
    return response


def stamp_model(model, run_id, data):
    model["id"] = run_id
    model["database"] = settings()["database"]
    model["config"] = settings()["config"]
    model["_catalog_identities"] = {str(p["CODE"]): {"code": p.get("PRODUCTCODE"), "name": p.get("NAME")}
        for p in data.get("product_catalog", data.get("products", [])) if not p.get("ISFOLDER")}
    for document in model.get("documents", []):
        key = "|".join(str(v) for v in (model["supplier"]["id"], document["kind"],
                    document["source_number"], document["date"], document["contract_id"]))
        document["import_key"] = hashlib.sha256(key.encode()).hexdigest()[:24]
        document.setdefault("notes", [])
        document.setdefault("selected", document["status"] in ("new", "update"))
        document["amount_usd"] = str(abs(money(document["amount_usd"])))
        if document["status"] == "update" and document.get("existing_date"):
            # Preserve physical receipt chronology; keep supplier invoice date as context.
            document["source_date"] = document["date"]
            document["date"] = document["existing_date"][:10]
        for line in document.get("lines", []):
            line.setdefault("create_product", None)
            line.setdefault("unit_factor", "1")
    return recompute_summary(model)


def recompute_summary(model):
    summary = model.setdefault("summary", {})
    current = money(summary.get("current_balance_usd", 0))
    delta, receipts, payments, updates = (Decimal(0) for _ in range(4))
    counts = {key: 0 for key in ("new", "update", "matched", "review")}
    pending = 0
    for doc in model.get("documents", []):
        counts[doc["status"]] = counts.get(doc["status"], 0) + 1
        if not doc.get("selected") or doc["status"] not in ("new", "update"):
            continue
        amount = abs(money(doc["amount_usd"]))
        signed = amount if doc["kind"] == "receipt" else -amount
        if doc["status"] == "update":
            previous = abs(money(doc.get("existing_amount_usd", 0)))
            old_signed = previous if doc["kind"] == "receipt" else -previous
            change = signed - old_signed
            updates += change
        else:
            change = signed
            if doc["kind"] == "receipt": receipts += amount
            if doc["kind"] == "payment": payments += amount
        delta += change
        pending += sum(1 for line in doc.get("lines", []) if not line.get("product_id") and not line.get("create_product"))
    summary.update(counts=counts, projected_balance_usd=str((current + delta).quantize(CENT)),
        new_receipts_usd=str(receipts.quantize(CENT)), new_payments_usd=str(payments.quantize(CENT)),
        updates_delta_usd=str(updates.quantize(CENT)), pending_product_mappings=pending,
        unmapped_selected_lines=pending,
        projected_difference_usd=str((current + delta - money(summary.get("expected_balance_usd", model.get("source", {}).get("closing_usd", 0)))).quantize(CENT)),
        selected_count=sum(bool(d.get("selected")) and d["status"] in ("new", "update") for d in model["documents"]),
        selected_document_count=sum(bool(d.get("selected")) and d["status"] in ("new", "update") for d in model["documents"]))
    return model


def auto_match_by_name(model, data):
    """Unmapped supplier lines whose name is exactly a TN product name use that product."""
    rows = [row for row in data.get("product_catalog") or [] if row.get("ISFOLDER") in (None, "", 0, "0")]
    by_name = {}
    for row in sorted(rows, key=lambda item: int(item["CODE"])):
        if row.get("DISABLED") in (None, "", "0", 0) and str(row.get("PRODUCTTYPE")) != "26":
            by_name.setdefault(" ".join(str(row.get("NAME") or "").split()).upper(), row)
    matched = 0
    for doc in model.get("documents", []):
        for line in doc.get("lines", []):
            if line.get("product_id") or line.get("create_product"):
                continue
            row = by_name.get(" ".join(str(line.get("name") or "").split()).upper())
            if row:
                line["product_id"], line["mapping_confidence"] = int(row["CODE"]), "auto_name"
                matched += 1
    if matched:
        model.setdefault("warnings", []).append({"level": "info", "message": f"{matched} poziții au fost asociate automat cu produse TN cu aceeași denumire."})
    return matched


def analyze_upload(payload):
    name = re.split(r"[/\\]", str(payload.get("filename", "")))[-1]
    if Path(name).suffix.lower() not in (".xls", ".xlsx"):
        raise UserError("Încarcă un bilanț Excel .xls sau .xlsx.")
    try:
        raw = base64.b64decode(payload.get("content_base64", ""), validate=True)
    except Exception:
        raise UserError("Fișierul nu a fost transmis corect.") from None
    if len(raw) > MAX_UPLOAD or len(raw) < 100:
        raise UserError("Fișierul este gol sau depășește limita de 20 MB.")
    if not (raw.startswith(b"\xd0\xcf\x11\xe0") or raw.startswith(b"PK")):
        raise UserError("Conținutul nu este un fișier Excel recunoscut.")
    run_id = uuid.uuid4().hex
    directory = UPLOADS / run_id
    directory.mkdir()
    source_path = directory / name
    source_path.write_bytes(raw)
    data = snapshot(force=True)
    database_path = settings()["database_path"]
    from analyzer import analyze_statement
    model = analyze_statement(source_path, data, payload.get("supplier_id"), saved_mappings(payload.get("supplier_id"), database_path))
    auto_match_by_name(model, data)
    model = stamp_model(model, run_id, data)
    source_sha = hashlib.sha256(raw).hexdigest()
    model["source"]["sha256"] = source_sha
    with connection() as db:
        db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?,?)",
            (run_id, name, str(source_path), source_sha, database_path,
             snapshot_fingerprint(data), stable_json(model), "analyzed", now(), now()))
    return model


def run_record(run_id):
    with connection() as db:
        row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row:
        raise UserError("Analiza nu a fost găsită.")
    return dict(row)


def merge_documents(model, edits):
    if not isinstance(edits, list) or len(edits) != len(model["documents"]):
        raise UserError("Lista documentelor este incompletă. Reîncarcă analiza.")
    original = {d["id"]: d for d in model["documents"]}
    if len({d.get("id") for d in edits}) != len(original):
        raise UserError("Lista documentelor conține duplicate.")
    result = []
    for edited in edits:
        if edited.get("id") not in original:
            raise UserError("Document necunoscut în plan.")
        doc = copy.deepcopy(original[edited["id"]])
        doc["selected"] = bool(edited.get("selected", False))
        new_status = edited.get("status", doc["status"])
        if new_status != doc["status"]:
            if new_status == "update" and doc.get("existing_id"):
                grouped = [other for other in original.values()
                           if other["kind"] == doc["kind"] and other.get("existing_id") == doc["existing_id"]]
                if len(grouped) > 1:
                    raise UserError("Documentul TN cuprinde mai multe facturi sursă. Redactarea se face pe întregul document grupat în TN.")
                doc["status"] = "update"
                doc["existing_amount_usd"] = doc.get("existing_amount_usd", doc["amount_usd"])
                doc["force_update"] = True
            elif new_status == "new" and doc["status"] == "review":
                doc["status"] = "new"
                doc["existing_id"] = None
                doc["existing_journal_id"] = None
                for source_line in doc.get("lines", []):
                    source_line["existing_line_no"] = None
            else:
                raise UserError("Acțiunea documentului nu poate fi schimbată în acest mod.")
        if doc["selected"] and doc["status"] not in ("new", "update"):
            raise UserError("Verifică întâi documentele marcate pentru revizuire.")
        doc["date"] = str(edited.get("date", doc["date"]))[:10]
        try:
            datetime.strptime(doc["date"], "%Y-%m-%d")
        except ValueError:
            raise UserError("Data documentului nu este validă.") from None
        doc["amount_usd"] = str(abs(money(edited.get("amount_usd", doc["amount_usd"]))))
        old_lines = {line["id"]: line for line in doc.get("lines", [])}
        submitted = edited.get("lines", [])
        if len(submitted) != len(old_lines) or {line.get("id") for line in submitted} != set(old_lines):
            raise UserError("Pozițiile documentului sunt incomplete sau duplicate.")
        lines = []
        for changed in submitted:
            line = copy.deepcopy(old_lines[changed["id"]])
            for field in ("quantity", "unit_factor", "product_id", "create_product", "mapping_confidence"):
                if field in changed:
                    line[field] = changed[field]
            line["amount_usd"] = str(abs(money(changed.get("amount_usd", line["amount_usd"]))))
            try:
                qty = Decimal(str(line["quantity"]).replace(",", "."))
                factor = Decimal(str(line.get("unit_factor", 1)).replace(",", "."))
                if not qty.is_finite() or not factor.is_finite() or qty <= 0 or factor <= 0:
                    raise ValueError()
            except Exception:
                raise UserError("Cantitatea și coeficientul unității trebuie să fie pozitive.") from None
            line["quantity"], line["unit_factor"] = str(qty), str(factor)
            line["unit_price_usd"] = str((money(line["amount_usd"]) / qty).quantize(Decimal("0.000001")))
            if line.get("product_id"):
                line["product_id"] = int(line["product_id"])
                line["create_product"] = None
            elif line.get("create_product"):
                new = line["create_product"]
                if not isinstance(new, dict) or not str(new.get("code", "")).strip() or not str(new.get("name", "")).strip():
                    raise UserError("Produsul nou trebuie să aibă denumire și cod.")
                if not isinstance(new.get("with_serial", True), bool) or not isinstance(new.get("auto_code", False), bool):
                    raise UserError("Opțiunile pentru numere de serie și cod automat trebuie să fie bifate sau debifate.")
                line["create_product"] = {"code": str(new["code"]).strip(), "name": str(new["name"]).strip(),
                    "parent_id": int(new["parent_id"]) if new.get("parent_id") else None,
                    "unit_id": int(new.get("unit_id") or 1), "with_serial": bool(new.get("with_serial", True)),
                    "auto_code": bool(new.get("auto_code", False))}
                if line["create_product"]["auto_code"]:
                    automatic = re.fullmatch(r"PRO(\d{4,})", line["create_product"]["code"])
                    if not automatic or int(automatic[1]) < 652:
                        raise UserError("Codul automat trebuie să fie în seria PRO0652, PRO0653 și următoarele.")
                if new.get("product_type") is not None:
                    line["create_product"]["product_type"] = int(new["product_type"])
                if new.get("vat_percent") is not None:
                    vat_percent = money(new["vat_percent"])
                    if vat_percent < 0 or vat_percent > 100:
                        raise UserError("Cota TVA a produsului nu este validă.")
                    line["create_product"]["vat_percent"] = str(vat_percent)
            lines.append(line)
        doc["lines"] = lines
        if doc["selected"] and doc["kind"] == "receipt":
            total = sum((money(line["amount_usd"]) for line in lines), Decimal(0))
            if total != money(doc["amount_usd"]):
                raise UserError(f"Documentul {doc['source_number']}: suma produselor {total} USD diferă de totalul {doc['amount_usd']} USD.")
        result.append(doc)
    model["documents"] = result
    return recompute_summary(model)


def save_draft(run_id, payload):
    row = run_record(run_id)
    if row["status"] == "applying":
        raise UserError("Importul acestei analize este în curs.")
    model = merge_documents(json.loads(row["model"]), payload.get("documents"))
    with connection() as db:
        db.execute("UPDATE runs SET model=?,updated_at=? WHERE id=?", (stable_json(model), now(), run_id))
        for doc in model["documents"]:
            for line in doc.get("lines", []):
                if line.get("mapping_confidence") == "manual" and line.get("product_id") and line.get("article"):
                    identity = model.get("_catalog_identities", {}).get(str(line["product_id"]))
                    remember_mapping(db, row["database_path"], model["supplier"]["id"], line, line["product_id"], identity)
    return model


def _name_key(value):
    return " ".join(str(value or "").split()).upper()


def _active_product(row):
    return row.get("DISABLED") in (None, "", "0", 0) and str(row.get("PRODUCTTYPE")) != "26"


def _decimal_or_none(value):
    try:
        number = Decimal(str(value).replace(",", "."))
        return number if number.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def pair_existing_lines(model, data):
    """For receipts that already exist in TN (status "update"), tie every statement line
    to the TN line it prices. TN keeps the received product and quantity; the statement
    only brings the value. A TN receipt entered without value may hold several supplier
    invoices: invoices proposed as "new" whose lines are exactly the remaining TN lines are
    joined to it instead of being received a second time. Unpaired TN lines are reported
    before anything is written."""
    from analyzer import name_score
    tn_lines = {}
    for row in data.get("receipt_lines") or []:
        tn_lines.setdefault(int(row["DOCORDMAINCODE"]), []).append(row)
    result = {"paired": [], "unmatched_tn": [], "added_lines": [], "joined_documents": []}

    def qty(line):
        amount, factor = _decimal_or_none(line.get("quantity")), _decimal_or_none(line.get("unit_factor") or 1)
        return None if amount is None or factor is None else amount * factor

    def same_qty(line, row):
        return qty(line) is not None and qty(line) == _decimal_or_none(row.get("QTY"))

    def plan(lines, rows, free, allow_last=True):
        """Pairs (line, row, how) for the given lines over the free TN rows, best first."""
        free, pairs, pending = set(free), [], []
        for line in lines:
            number = line.get("existing_line_no")
            if number is not None and int(number) in free and same_qty(line, rows[int(number)]):
                pairs.append((line, rows[int(number)], "linia propusă la analiză"))
                free.discard(int(number))
            else:
                pending.append(line)
        for line in list(pending):
            matches = [n for n in free if line.get("product_id") and int(rows[n]["HARDCODE"]) == int(line["product_id"]) and same_qty(line, rows[n])]
            if len(matches) == 1:
                pairs.append((line, rows[matches[0]], "același produs"))
                free.discard(matches[0])
                pending.remove(line)
        scored = sorted(((name_score(line.get("name"), rows[n].get("PRODUCT_NAME"))
                          + (0.5 if _decimal_or_none(line.get("amount_usd")) == _decimal_or_none(rows[n].get("AMOUNT")) else 0), index, n)
                         for index, line in enumerate(pending) for n in free if same_qty(line, rows[n])), reverse=True)
        used = set()
        for score, index, n in scored:
            if index in used or n not in free or score < 0.3:
                continue
            pairs.append((pending[index], rows[n], "aceeași cantitate și denumire apropiată"))
            used.add(index)
            free.discard(n)
        pending = [line for index, line in enumerate(pending) if index not in used]
        if allow_last and len(pending) == 1 and len(free) == 1:
            pairs.append((pending[0], rows[next(iter(free))], "singura linie TN rămasă"))
            free, pending = set(), []
        return pairs, pending, free

    def assign(doc, line, row, how):
        before = line.get("product_id")
        line["product_id"], line["create_product"] = int(row["HARDCODE"]), None
        line["existing_line_no"], line["mapping_confidence"] = int(row["LINENUM"]), "existing_line"
        if not same_qty(line, row) and qty(line):
            line["unit_factor"] = str((_decimal_or_none(row["QTY"]) / _decimal_or_none(line.get("quantity"))).normalize())
        result["paired"].append({"document": doc.get("source_number"), "tn_document": doc.get("existing_document_number"),
            "source_name": line.get("name"), "article": line.get("article"), "line_no": int(row["LINENUM"]),
            "product_code": str(row.get("PRODUCTCODE") or "").strip(), "product_name": row.get("PRODUCT_NAME"),
            "quantity": str(row.get("QTY")), "changed": before != int(row["HARDCODE"]), "how": how})

    documents = model.get("documents", [])
    for doc in documents:
        if not (doc.get("selected") and doc["status"] == "update" and doc["kind"] == "receipt" and doc.get("existing_id")):
            continue
        rows = {int(row["LINENUM"]): row for row in tn_lines.get(int(doc["existing_id"]), [])}
        # All lines of the document, including invoices joined by an earlier preview (idempotent).
        pairs, pending, free = plan(list(doc.get("lines", [])), rows, set(rows), allow_last=False)
        for other in documents:
            if other is not doc and other.get("joined_into") == doc.get("source_number") and str(other.get("existing_id")) == str(doc.get("existing_id")):
                result["joined_documents"].append({"document": other.get("source_number"), "tn_document": doc.get("existing_document_number"),
                    "into": doc.get("source_number"), "amount_usd": sum((money(l["amount_usd"]) for l in doc["lines"] if l.get("joined_from") == other.get("source_number")), Decimal(0))})
        # Invoices received together in this TN receipt: join "new" invoices that fit exactly.
        if free:
            for other in documents:
                if other is doc or not other.get("selected") or other["status"] != "new" or other["kind"] != "receipt":
                    continue
                if other.get("contract_id") != doc.get("contract_id") or not other.get("lines"):
                    continue
                trial, rest, left = plan(other["lines"], rows, free, allow_last=False)
                if rest or len(trial) != len(other["lines"]):
                    continue
                for line in other["lines"]:
                    line["joined_from"] = other.get("source_number")
                doc["lines"].extend(other["lines"])
                doc["amount_usd"] = str((money(doc["amount_usd"]) + money(other["amount_usd"])).quantize(CENT))
                pairs.extend(trial)
                free = left
                result["joined_documents"].append({"document": other.get("source_number"), "tn_document": doc.get("existing_document_number"),
                    "into": doc.get("source_number"), "amount_usd": other.get("amount_usd")})
                doc.setdefault("joined_documents", []).append(other.get("source_number"))
                other.update(selected=False, status="matched", lines=[], joined_into=doc.get("source_number"),
                             existing_id=doc.get("existing_id"), existing_document_number=doc.get("existing_document_number"))
                other.setdefault("notes", []).append(f"Recepționată deja în intrarea TN {doc.get('existing_document_number')} împreună cu actul {doc.get('source_number')}; se completează acolo.")
                if not free:
                    break
        if pending and len(pending) == 1 and len(free) == 1:
            pairs.append((pending[0], rows[next(iter(free))], "singura linie TN rămasă"))
            pending, free = [], set()
        for line, row, how in pairs:
            assign(doc, line, row, how)
        for line in pending:
            line["existing_line_no"] = None
            result["added_lines"].append({"document": doc.get("source_number"), "source_name": line.get("name"), "quantity": line.get("quantity")})
        for n in sorted(free):
            row = rows[n]
            result["unmatched_tn"].append({"document": doc.get("source_number"), "line_no": n,
                "message": f"Intrarea TN {doc.get('existing_document_number') or doc.get('existing_id')} (act {doc.get('source_number')}) are linia {n}: "
                           f"{str(row.get('PRODUCTCODE') or '').strip()} {row.get('PRODUCT_NAME') or ''}, cantitate {row.get('QTY')}, "
                           "fără poziție corespunzătoare în actul agentului. Alege în document produsul acestei linii pentru poziția potrivită "
                           "sau deselectează documentul și completează-l manual în TN."})
    if any(isinstance(item.get("amount_usd"), str) for item in result["joined_documents"]):
        recompute_summary(model)
    for item in result["joined_documents"]:
        item["amount_usd"] = str(money(item["amount_usd"]))
    return result


def resolve_new_products(model, data):
    """Turn prepared new products into safe actions against the current TN catalog.

    - a product with the same name already exists in TN -> use that product;
    - the same new product prepared on several lines -> create it once;
    - an automatic PRO code taken meanwhile -> next free PRO code.
    Lines are changed in place; the returned dict lists every decision.
    """
    rows = data.get("product_catalog") or []
    products = [row for row in rows if row.get("ISFOLDER") in (None, "", 0, "0")]
    by_name = {}
    for row in sorted(products, key=lambda item: int(item["CODE"])):
        by_name.setdefault(_name_key(row.get("NAME")), []).append(row)
    taken = {str(row.get("PRODUCTCODE") or "").strip().upper() for row in rows}
    selected = [d for d in model.get("documents", []) if d.get("selected") and d["status"] in ("new", "update")]
    drafts = [(d, line) for d in selected for line in d.get("lines", []) if line.get("create_product")]
    reserved = {str(line["create_product"]["code"]).strip().upper() for _, line in drafts}
    identities = model.setdefault("_catalog_identities", {})
    result = {"reused": [], "merged": [], "recoded": [], "blocked": []}
    first_by_name = {}
    from product_defaults import next_product_code
    for doc, line in drafts:
        draft = line["create_product"]
        key = _name_key(draft["name"])
        where = {"document": doc.get("source_number"), "article": line.get("article"), "source_name": line.get("name")}
        candidates = by_name.get(key, [])
        active = [row for row in candidates if _active_product(row)]
        if active:
            chosen = active[0]
            line["product_id"], line["create_product"] = int(chosen["CODE"]), None
            line["mapping_confidence"] = "auto_name"
            identities[str(int(chosen["CODE"]))] = {"code": chosen.get("PRODUCTCODE"), "name": chosen.get("NAME")}
            result["reused"].append({**where, "planned_code": draft["code"], "product_id": int(chosen["CODE"]),
                                     "product_code": str(chosen.get("PRODUCTCODE") or "").strip(), "product_name": chosen.get("NAME")})
            continue
        if candidates:
            existing = candidates[0]
            result["blocked"].append({**where, "message": "Denumirea „" + draft["name"] + "” există în TN la produsul "
                + str(existing.get("PRODUCTCODE") or existing["CODE"]).strip()
                + ", care este dezactivat sau serviciu. Activează-l în nomenclator sau schimbă denumirea produsului nou."})
            continue
        if key in first_by_name:
            first = first_by_name[key]
            if first["code"] != draft["code"]:
                result["merged"].append({**where, "code": first["code"], "dropped_code": draft["code"], "name": first["name"]})
            line["create_product"] = copy.deepcopy(first)
            continue
        code = str(draft["code"]).strip().upper()
        if code in taken:
            if draft.get("auto_code"):
                reserved.discard(code)
                replacement = next_product_code(rows, reserved | taken)
                reserved.add(replacement)
                result["recoded"].append({**where, "old_code": draft["code"], "code": replacement, "name": draft["name"]})
                draft["code"] = replacement
            else:
                result["blocked"].append({**where, "message": "Codul " + draft["code"] + " există deja în nomenclator. Alege produsul existent sau alt cod."})
                continue
        first_by_name[key] = draft
    recompute_summary(model)
    return result


def _folder_path(rows, parent_id):
    folders = {int(row["CODE"]): row for row in rows if row.get("ISFOLDER") not in (None, "", 0, "0")}
    names, seen, current = [], set(), parent_id
    while current and int(current) in folders and int(current) not in seen:
        seen.add(int(current))
        names.append(str(folders[int(current)].get("NAME") or "").strip())
        current = folders[int(current)].get("PARENTCODE")
    return " / ".join(reversed(names)) or "Fără grupă"


def balance_check(summary):
    """USD balance of TN (after the selected import) compared with the supplier report."""
    projected = money(summary.get("projected_balance_usd", 0))
    expected = money(summary.get("expected_balance_usd", 0))
    return {"current_usd": str(money(summary.get("current_balance_usd", 0))), "projected_usd": str(projected),
            "report_usd": str(expected), "difference_usd": str((projected - expected).quantize(CENT)),
            "matches": projected == expected}


def change_list(model, resolution, data):
    """Everything an Apply would write, for the confirmation screen."""
    rows = data.get("product_catalog") or []
    names = {int(row["CODE"]): row for row in rows if row.get("ISFOLDER") in (None, "", 0, "0")}
    selected = [d for d in model.get("documents", []) if d.get("selected") and d["status"] in ("new", "update")]
    documents, new_products = [], {}
    for doc in selected:
        lines = []
        for line in doc.get("lines", []):
            target = line.get("create_product")
            if target:
                entry = new_products.setdefault(target["code"].upper(), {"code": target["code"], "name": target["name"],
                    "category": _folder_path(rows, target.get("parent_id")), "with_serial": target.get("with_serial", True), "lines": 0})
                entry["lines"] += 1
                product = {"code": target["code"], "name": target["name"], "new": True}
            else:
                row = names.get(int(line["product_id"])) if line.get("product_id") else None
                product = {"code": str((row or {}).get("PRODUCTCODE") or "").strip(), "name": (row or {}).get("NAME"),
                           "new": False, "auto": line.get("mapping_confidence") == "auto_name"}
            lines.append({"article": line.get("article"), "source_name": line.get("name"), "quantity": line.get("quantity"),
                          "amount_usd": line.get("amount_usd"), "product": product})
        documents.append({"id": doc["id"], "kind": doc["kind"], "action": "update" if doc["status"] == "update" else "create",
            "number": doc.get("source_number"), "date": doc.get("date"), "amount_usd": doc.get("amount_usd"),
            "existing_amount_usd": doc.get("existing_amount_usd"), "existing_document_number": doc.get("existing_document_number"),
            "contract": doc.get("contract_name"), "lines": lines})
    return {"documents": documents, "new_products": list(new_products.values()), **resolution,
            "balance": balance_check(model.get("summary", {})), "period_end": model.get("source", {}).get("period_end"),
            "database_path": settings()["database_path"]}


def preview_run(run_id, payload):
    row = run_record(run_id)
    if row["status"] in ("applied", "applying"):
        raise UserError("Această analiză a fost deja importată sau este în curs. Încarcă din nou bilanțul pentru o comparație nouă.")
    model = save_draft(run_id, payload)
    fresh = snapshot(force=True)
    stale = snapshot_fingerprint(fresh) != row["snapshot_fingerprint"]
    pairing = pair_existing_lines(model, fresh)
    resolution = resolve_new_products(model, fresh)
    resolution.update(pairing)
    with connection() as db:
        db.execute("UPDATE runs SET model=?,updated_at=? WHERE id=?", (stable_json(model), now(), run_id))
    changes = change_list(model, resolution, fresh)
    issues = [item["message"] for item in resolution["blocked"] + pairing["unmatched_tn"]]
    if stale:
        issues.insert(0, "Baza TN s-a schimbat de la analiză. Reîncarcă bilanțul pentru o comparație actualizată; selecțiile sunt salvate.")
    return {"run": model, "changes": changes, "issues": issues}


def import_history(run_id=None, limit=100):
    query = """SELECT imports.*, runs.filename, runs.model AS run_model FROM imports JOIN runs ON runs.id=imports.run_id"""
    args = ()
    if run_id:
        query += " WHERE imports.run_id=?"
        args = (run_id,)
    query += " ORDER BY imports.started_at DESC LIMIT ?"
    items = []
    with connection() as db:
        for row in db.execute(query, args + (int(limit),)):
            try:
                result = json.loads(row["result"] or "{}")
            except ValueError:
                result = {}
            try:
                supplier = json.loads(row["run_model"]).get("supplier", {}).get("name")
            except ValueError:
                supplier = None
            items.append({"id": row["id"], "run_id": row["run_id"], "filename": row["filename"], "supplier": supplier,
                          "status": row["status"], "started_at": row["started_at"], "finished_at": row["finished_at"],
                          "backup_path": row["backup_path"], "error": result.get("error"),
                          "documents": len(result.get("documents") or []), "products": len(result.get("created_products") or []),
                          "balance_check": result.get("balance_check")})
    return items


def export_run(run_id):
    from report_export import build_workbook
    model = json.loads(run_record(run_id)["model"])
    return build_workbook(model, import_history(run_id))


def make_backup(database_path, import_id):
    if NETWORK_RUNTIME is not None:
        NETWORK_RUNTIME.require_tn_target()
        from tn_adapter import backup_server_database
        backup_path = BACKUPS / f"{datetime.now():%Y%m%d-%H%M%S}-{import_id}.fbk"
        backup_server_database(database_path, str(backup_path))
        return backup_path
    engine = PROJECT / "analysis" / "engine" / "fb25-x86"
    utility = engine / "gbak.exe"
    if not utility.exists():
        installed = Path(r"C:\Program Files (x86)\Firebird\Firebird_2_5\bin\gbak.exe")
        if not installed.exists():
            raise UserError("Utilitarul gbak necesar copiei de siguranță nu a fost găsit.")
        shutil.copy2(installed, utility)
    backup_path = BACKUPS / f"{datetime.now():%Y%m%d-%H%M%S}-{import_id}.fbk"
    process = subprocess.run([str(utility), "-b", "-g", "-user", "SYSDBA", str(database_path), str(backup_path)],
        env=dict(os.environ, FIREBIRD=str(engine)), cwd=engine,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if process.returncode or not backup_path.is_file() or backup_path.stat().st_size == 0:
        raise UserError("Copia de siguranță Firebird a eșuat. Importul nu a fost pornit: " + process.stderr.decode("utf-8", errors="replace")[-1800:])
    return backup_path


def apply_run(run_id, payload):
    row = run_record(run_id)
    if row["status"] in ("applied", "applying"):
        raise UserError("Această analiză a fost deja importată sau este în curs. Încarcă din nou bilanțul pentru o comparație nouă.")
    if Path(row["database_path"]).resolve() != Path(settings()["database_path"]).resolve():
        raise UserError("Baza selectată s-a schimbat. Analizează din nou bilanțul pe noua bază.")
    model = save_draft(run_id, payload)
    selected = [d for d in model["documents"] if d.get("selected") and d["status"] in ("new", "update")]
    if not selected:
        raise UserError("Selectează cel puțin un document nou sau de redactat.")
    if model["summary"]["pending_product_mappings"]:
        raise UserError("Alege un produs din nomenclator sau pregătește un produs nou pentru fiecare poziție selectată.")
    for doc in selected:
        if doc["kind"] == "return":
            raise UserError("Returul nou trebuie introdus în TN cu alegerea loturilor/seriilor. Nu a fost modificat niciun document.")
    fresh = snapshot(force=True)
    if snapshot_fingerprint(fresh) != row["snapshot_fingerprint"]:
        raise UserError("Baza TN s-a schimbat de la analiză. Reîncarcă bilanțul pentru o comparație actualizată; selecțiile sunt salvate.")
    pairing = pair_existing_lines(model, fresh)
    resolution = resolve_new_products(model, fresh)
    resolution.update(pairing)
    problems = resolution["blocked"] + pairing["unmatched_tn"]
    if problems:
        raise UserError(problems[0]["message"] + " Nu a fost modificat niciun document.")
    planned_balance = balance_check(model["summary"])
    with connection() as db:
        db.execute("UPDATE runs SET model=?,updated_at=? WHERE id=?", (stable_json(model), now(), run_id))
    target = settings()["database_path"]
    import_id = uuid.uuid4().hex
    backup = make_backup(target, import_id)
    plan = {"supplier_id": int(model["supplier"]["id"]), "org_id": 1, "stock_id": 1,
            "cash_account_id": 3, "currency": "USD", "documents": selected,
            "source_sha256": row["source_sha256"],
            "allow_selected_source_write": settings()["mode"] == "selected_database"}
    for document in plan["documents"]:
        if document["status"] == "update":
            document["expected_existing_amount_usd"] = document.get("existing_amount_usd", "0")
    with connection() as db:
        db.execute("UPDATE runs SET status='applying',model=?,updated_at=? WHERE id=?", (stable_json(model), now(), run_id))
        db.execute("INSERT INTO imports VALUES(?,?,?,?,?,?,?)", (import_id, run_id, "applying", str(backup), None, now(), None))
    try:
        from tn_adapter import apply_plan
        result = apply_plan(target, plan, import_id)
    except Exception as exc:
        with connection() as db:
            db.execute("UPDATE imports SET status='failed',result=?,finished_at=? WHERE id=?", (stable_json({"error": str(exc)}), now(), import_id))
            db.execute("UPDATE runs SET status='analyzed',updated_at=? WHERE id=?", (now(), run_id))
        invalidate_snapshot()
        raise
    invalidate_snapshot()
    with connection() as db:
        db.execute("UPDATE imports SET status='applied',result=?,finished_at=? WHERE id=?", (stable_json(result), now(), import_id))
        db.execute("UPDATE runs SET status='applied',updated_at=? WHERE id=?", (now(), run_id))
        for doc in selected:
            for line in doc.get("lines", []):
                product_id = line.get("product_id")
                identity = model.get("_catalog_identities", {}).get(str(product_id))
                created = result.get("created_products", [])
                if not product_id and line.get("create_product"):
                    wanted = line["create_product"]["code"]
                    if isinstance(created, dict):
                        product_id = created.get(wanted)
                    else:
                        product_id = next((p.get("id", p.get("code_id", p.get("product_id"))) for p in created if p.get("code") == wanted), None)
                    identity = {"code": wanted, "name": line["create_product"]["name"]}
                if product_id and line.get("article"):
                    remember_mapping(db, row["database_path"], model["supplier"]["id"], line, product_id, identity)
    try:
        new_data = snapshot(force=True)
        from analyzer import analyze_statement
        refreshed = analyze_statement(Path(row["source_path"]), new_data, model["supplier"]["id"], saved_mappings(model["supplier"]["id"], row["database_path"]))
        refreshed = stamp_model(refreshed, run_id, new_data)
        actual = balance_check({**refreshed["summary"], "projected_balance_usd": refreshed["summary"]["current_balance_usd"]})
        actual["planned_usd"] = planned_balance["projected_usd"]
        actual["as_planned"] = actual["projected_usd"] == planned_balance["projected_usd"]
        refreshed["import_result"] = {"import_id": import_id, "backup_path": str(backup), "result": result,
                                      "balance_check": actual, "resolution": resolution}
        with connection() as db:
            db.execute("UPDATE runs SET model=?,snapshot_fingerprint=?,updated_at=? WHERE id=?",
                (stable_json(refreshed), snapshot_fingerprint(new_data), now(), run_id))
            db.execute("UPDATE imports SET result=? WHERE id=?", (stable_json({**result, "balance_check": actual, "resolution": resolution}), import_id))
        return {"success": True, "import_id": import_id, "backup_path": str(backup), "result": result, "run": refreshed,
                "balance_check": actual, "resolution": resolution}
    except Exception as exc:
        # The database transaction already committed. Report that fact, even if
        # a later refresh failed, rather than suggesting the import rolled back.
        for document in model["documents"]:
            if document.get("selected"):
                document["selected"] = False
                document["status"] = "matched"
        model.setdefault("warnings", []).append({"level": "warning", "message": "Importul a fost aplicat. Reîncarcă bilanțul pentru soldurile actualizate: " + str(exc)})
        model["import_result"] = {"import_id": import_id, "backup_path": str(backup), "result": result}
        model["refresh_required"] = True
        with connection() as db:
            db.execute("UPDATE runs SET model=?,updated_at=? WHERE id=?", (stable_json(model), now(), run_id))
        return {"success": True, "import_id": import_id, "backup_path": str(backup), "result": result,
                "run": model, "refresh_required": True}


class Handler(BaseHTTPRequestHandler):
    server_version = "MiniVerificari/1.0"

    def allowed_host(self):
        return self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

    def allowed_origin(self):
        origin = self.headers.get("Origin")
        return not origin or origin in {f"http://127.0.0.1:{self.server.server_port}", f"http://localhost:{self.server.server_port}"}

    def json(self, payload, status=200):
        encoded = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(encoded)
        if status >= 400:
            self._discard_rejected_body()

    def _discard_rejected_body(self):
        # A Windows socket may reset an early rejection while POST data is unread.
        if self.command != "POST" or getattr(self, "request_body_read", False):
            return
        try:
            remaining = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if not 0 < remaining <= MAX_UPLOAD * 2:
            return
        previous_timeout = self.connection.gettimeout()
        deadline = time.monotonic() + 0.25
        try:
            self.wfile.flush()
            while remaining:
                budget = deadline - time.monotonic()
                if budget <= 0:
                    break
                self.connection.settimeout(budget)
                chunk = self.rfile.read1(min(remaining, 65536))
                if not chunk:
                    break
                remaining -= len(chunk)
            self.request_body_read = remaining == 0
        except OSError:
            pass
        finally:
            try:
                self.connection.settimeout(previous_timeout)
            except OSError:
                pass

    def do_GET(self):
        try:
            if not self.allowed_host():
                return self.json({"error": "Gazdă nepermisă."}, 403)
            path = urlsplit(self.path).path
            if path == "/api/health":
                return self.json({"ok": True, "application": APPLICATION_NAME})
            if path == "/api/session":
                return self.json({"mode": "standalone", "network_mode": False, "authenticated": True, "user": None, "csrf_token": csrf_token()})
            if path.startswith("/api/"):
                with LOCK:
                    if path == "/api/bootstrap": return self.json(bootstrap())
                    if path == "/api/catalog": return self.json(build_catalog(snapshot()))
                    item_match = re.fullmatch(r"/api/catalog/item/(\d+)", path)
                    if item_match: return self.json(catalog_detail(int(item_match[1])))
                    if path == "/api/settings": return self.json(settings())
                    if path == "/api/tn-connection": return self.json(tn_connection_settings())
                    if path == "/api/imports": return self.json({"imports": import_history()})
                    export = re.fullmatch(r"/api/runs/([a-f0-9]{32})/export\.xlsx", path)
                    if export:
                        raw = export_run(export[1])
                        model = json.loads(run_record(export[1])["model"])
                        name = re.sub(r"[^A-Za-z0-9._-]+", "-", f"Verificare-{model.get('supplier', {}).get('name', 'agent')}-{model.get('source', {}).get('period_end', '')}") + ".xlsx"
                        self.send_response(200)
                        self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                        self.send_header("Content-Length", str(len(raw)))
                        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    match = re.fullmatch(r"/api/runs/([a-f0-9]{32})", path)
                    if match: return self.json(json.loads(run_record(match[1])["model"]))
                return self.json({"error": "Resursa nu există."}, 404)
            relative = "index.html" if path == "/" else unquote(path).lstrip("/")
            target = (APP / "static" / relative).resolve()
            if not target.is_relative_to((APP / "static").resolve()) or not target.is_file():
                return self.json({"error": "Fișier negăsit."}, 404)
            raw = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", (mimetypes.guess_type(target.name)[0] or "application/octet-stream") + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(raw)
        except (UserError, ValueError) as exc:
            self.json({"error": str(exc)}, 400)
        except Exception as exc:
            traceback.print_exc()
            self.json({"error": str(exc)}, 500)

    def do_POST(self):
        self.request_body_read = False
        try:
            if not self.allowed_host() or not self.allowed_origin():
                return self.json({"error": "Origine nepermisă."}, 403)
            if not secrets.compare_digest(self.headers.get("X-CSRF-Token", ""), csrf_token()):
                return self.json({"error": "Sesiunea a expirat. Reîncarcă pagina."}, 403)
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_UPLOAD * 2:
                raise UserError("Cererea este goală sau prea mare.")
            raw = self.rfile.read(length)
            self.request_body_read = True
            payload = json.loads(raw)
            path = urlsplit(self.path).path
            with LOCK:
                if path == "/api/analyze": return self.json(analyze_upload(payload))
                if path == "/api/products/suggest": return self.json(suggest_product(payload))
                if path == "/api/catalog/save": return self.json(catalog_change(payload, "save"))
                if path == "/api/catalog/delete": return self.json(catalog_change(payload, "delete"))
                if path == "/api/settings": return self.json(update_settings(payload))
                if path == "/api/tn-connection/import-tn-ini": return self.json(import_tn_connection(payload))
                if path == "/api/tn-connection/test": return self.json(test_tn_connection(payload))
                match = re.fullmatch(r"/api/runs/([a-f0-9]{32})/(draft|apply|preview)", path)
                if match:
                    action = {"draft": save_draft, "apply": apply_run, "preview": preview_run}[match[2]]
                    return self.json(action(match[1], payload))
            self.json({"error": "Resursa nu există."}, 404)
        except (UserError, ValueError) as exc:
            self.json({"error": str(exc)}, 400)
        except Exception as exc:
            traceback.print_exc()
            # Firebird domain errors have actionable text; avoid claiming success after failure.
            self.json({"error": str(exc), "success": False}, 400)

    def log_message(self, fmt, *args):
        print(f"{datetime.now():%H:%M:%S} {fmt % args}", flush=True)


class LocalHTTPServer(ThreadingHTTPServer):
    """Loopback-only server; a second instance must fail instead of sharing the port."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        import socket
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main(argv=None):
    global NETWORK_RUNTIME
    parser = argparse.ArgumentParser(description="MiniVerificări – server local (127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data-dir", default=str(PROJECT / "data"))
    # Development/testing only: open a disposable copy directly (embedded engine).
    parser.add_argument("--dev-embedded-database", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    use_data_dir(args.data_dir)
    DATA.mkdir(parents=True, exist_ok=True)
    if args.dev_embedded_database:
        initialize(create_working_copy=False)
        with connection() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES('database_path',?)", (str(Path(args.dev_embedded_database).resolve()),))
            db.execute("INSERT OR REPLACE INTO settings VALUES('mode','selected_database')")
    else:
        NETWORK_RUNTIME = LocalRuntime(DATA / "conexiune-tn.json")
        initialize(create_working_copy=False)
    try:
        server = LocalHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as exc:
        print(f"Portul 127.0.0.1:{args.port} este ocupat ({exc}). Probabil aplicația rulează deja.", flush=True)
        return 3
    print(f"{APPLICATION_NAME}: http://127.0.0.1:{args.port}", flush=True)
    print("Date: " + str(DATA), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
