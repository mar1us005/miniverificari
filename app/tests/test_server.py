"""Real HTTP-to-Firebird workflow on one disposable, isolated TN database.

Run in its own Python process. Original XLS inputs and original TN database are
read-only sources; all SQLite, uploads, backups and Firebird writes are temporary.
"""
from __future__ import annotations

import base64
import copy
import gc
from decimal import Decimal
import hashlib
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

APP = Path(__file__).resolve().parents[1]
PROJECT = APP.parent
sys.path.insert(0, str(APP))
import server
from tn_adapter import snapshot as tn_snapshot


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_product_name(name):
    """Simulate an operator shortening a source name for the legacy catalog."""
    replacements = {"“": '"', "”": '"', "″": '"', "’": "'", "‘": "'", "–": "-", "—": "-",
                    "…": "...", "ș": "s", "Ș": "S", "ț": "t", "Ț": "T", "ă": "a", "Ă": "A",
                    "â": "a", "Â": "A", "î": "i", "Î": "I", "\xa0": " "}
    for original, replacement in replacements.items():
        name = name.replace(original, replacement)
    # Source brand/model prefixes are retained; unsupported decorative symbols
    # are omitted instead of substituting any different product model.
    return name.encode("cp1251", errors="ignore").decode("cp1251")[:250].strip()


class QuietHandler(server.Handler):
    def log_message(self, *_args):
        pass


class ServerEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        parent = APP / "data"
        parent.mkdir(parents=True, exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(prefix="server-test-", dir=parent)
        cls.folder = Path(cls.temporary.name).resolve()
        if cls.folder.parent != parent.resolve() or not cls.folder.name.startswith("server-test-"):
            raise AssertionError("Unexpected integration-test directory")
        cls.original = PROJECT / "Data" / "TN.GDB"
        cls.original_hash = digest(cls.original)
        exported = json.loads((PROJECT / "analysis" / "statements.json").read_text(encoding="utf-8"))["files"]
        cls.sources = {"ACCENT": Path(exported[0]["path"]), "ULTRA": Path(exported[1]["path"])}
        cls.input_hashes = {name: digest(path) for name, path in cls.sources.items()}
        server.DATA = cls.folder
        server.UPLOADS = cls.folder / "uploads"
        server.BACKUPS = cls.folder / "backups"
        server.STATE = cls.folder / "state.sqlite3"
        server.WORKING_DATABASE = cls.folder / "TN-work.GDB"
        server.SOURCE_DATABASE = cls.original
        server.invalidate_snapshot()
        server.initialize()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"
        cls.token = None
        status, cls.boot = cls.request("GET", "/api/bootstrap")
        if status != 200:
            raise AssertionError(cls.boot)
        cls.token = cls.boot["csrf_token"]

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=10)
        try:
            if digest(cls.original) != cls.original_hash:
                raise AssertionError("The original TN database was modified")
            for name, path in cls.sources.items():
                if digest(path) != cls.input_hashes[name]:
                    raise AssertionError("A source spreadsheet was modified")
        finally:
            if cls.folder.parent != (APP / "data").resolve() or not cls.folder.name.startswith("server-test-"):
                raise AssertionError("Refusing cleanup outside the isolated integration-test directory")
            # sqlite3's transaction context commits/rolls back but the connection
            # can remain in a reference cycle until GC; release Windows handles.
            gc.collect()
            cls.temporary.cleanup()

    @classmethod
    def request(cls, method, path, payload=None, token=True):
        headers = {"Origin": cls.base}
        if token and cls.token:
            headers["X-CSRF-Token"] = cls.token
        raw = None
        if payload is not None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(cls.base + path, data=raw, headers=headers, method=method)
        try:
            with urlopen(request, timeout=240) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            return error.code, json.loads(error.read().decode("utf-8"))

    def upload(self, supplier):
        source = self.sources[supplier]
        status, result = self.request("POST", "/api/analyze", {"filename": source.name,
            "content_base64": base64.b64encode(source.read_bytes()).decode("ascii"),
            "supplier_id": 7 if supplier == "ULTRA" else 10})
        self.assertEqual(status, 200, result)
        return result

    def ready_documents(self, run):
        documents = copy.deepcopy(run["documents"])
        supplier = run["supplier"]["id"]
        catalog = self.boot["products"]
        exact_known = {(10, "TR_24908"): 304, (7, "241388"): 785}
        pending_new = {}
        for document in documents:
            if not document.get("selected"):
                continue
            for line in document["lines"]:
                if line.get("existing_line_no"):
                    self.assertTrue(line.get("product_id"), "An existing stock line must keep its product")
                    continue
                if line.get("product_id"):
                    continue
                name = source_product_name(line["name"])
                self.assertTrue(name)
                existing = next((p for p in catalog if p["name"].strip().casefold() == name.casefold()), None)
                selected_id = exact_known.get((supplier, line["article"])) or (existing["id"] if existing else None)
                line["mapping_confidence"] = "manual"
                if selected_id:
                    line["product_id"] = selected_id
                    line["create_product"] = None
                else:
                    key = (supplier, line["article"])
                    if key not in pending_new:
                        suffix = hashlib.sha256(f"{supplier}|{line['article']}".encode()).hexdigest()[:12]
                        pending_new[key] = {"code": f"E2E{supplier}-{suffix}", "name": name,
                                            "unit_id": 1, "with_serial": False}
                    line["product_id"] = None
                    line["create_product"] = dict(pending_new[key])
        return documents

    def save(self, run, documents):
        status, result = self.request("POST", f"/api/runs/{run['id']}/draft", {"documents": documents})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["summary"]["pending_product_mappings"], 0)
        return result

    def restore_backup(self, backup):
        engine = PROJECT / "analysis" / "engine" / "fb25-x86"
        restored = self.folder / "restored-first-backup.GDB"
        result = subprocess.run([str(engine / "gbak.exe"), "-c", "-user", "SYSDBA", str(backup), str(restored)],
            cwd=str(engine), env=dict(os.environ, FIREBIRD=str(engine)),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        self.assertTrue(restored.is_file())
        return tn_snapshot(restored)

    def test_01_http_guards_and_upload_validation(self):
        self.assertTrue(self.boot["database"]["is_working_copy"])
        self.assertEqual(Path(self.boot["database"]["path"]).resolve(), server.WORKING_DATABASE.resolve())
        self.assertEqual(self.boot["config"]["cash_account_id"], 3)
        self.assertEqual(self.boot["config"]["currency"], "USD")
        status, result = self.request("POST", "/api/analyze", {"filename": "invalid.xls", "content_base64": "AAAA"}, token=False)
        self.assertEqual(status, 403, result)
        status, result = self.request("POST", "/api/analyze", {"filename": "invalid.xls", "content_base64": "AAAA"})
        self.assertEqual(status, 400, result)
        self.assertIn("error", result)
        status, _ = self.request("GET", "/../server.py")
        self.assertNotEqual(status, 200)

    def test_02_both_actual_statements_full_import_rollback_and_reimport(self):
        original_copy = tn_snapshot(server.WORKING_DATABASE)
        ultra = self.upload("ULTRA")
        self.assertEqual(ultra["summary"]["counts"], {"new": 7, "update": 0, "matched": 99, "review": 0})
        ultra_documents = self.ready_documents(ultra)
        ultra_draft = self.save(ultra, ultra_documents)
        self.assertEqual(ultra_draft["summary"]["selected_document_count"], 7)

        # An invalid choice in the final receipt tests rollback of earlier
        # chronological payments, goods and new catalog products in the batch.
        invalid = copy.deepcopy(ultra_documents)
        last_receipt = max((d for d in invalid if d["selected"] and d["kind"] == "receipt"), key=lambda d: d["date"])
        last_receipt["lines"][-1].update(product_id=99999999, create_product=None, mapping_confidence="manual")
        status, failure = self.request("POST", f"/api/runs/{ultra['id']}/apply", {"documents": invalid})
        self.assertEqual(status, 400, failure)
        self.assertFalse(failure.get("success", False))
        after_failure = tn_snapshot(server.WORKING_DATABASE)
        for table in ("receipts", "receipt_lines", "cash_payments", "journal", "vendor_moves", "customer_moves", "product_catalog", "stock_moves"):
            self.assertEqual(after_failure[table], original_copy[table], "Rollback failed for " + table)
        backups = sorted(server.BACKUPS.glob("*.fbk"))
        self.assertTrue(backups)
        self.assertTrue(all(path.stat().st_size > 0 for path in backups))
        restored = self.restore_backup(backups[0])
        for table in ("receipts", "receipt_lines", "cash_payments", "vendor_moves", "product_catalog"):
            self.assertEqual(restored[table], original_copy[table], "Restored backup differs in " + table)

        # Analyze Accent now, then make it stale by committing Ultra first.
        accent_stale = self.upload("ACCENT")
        stale_documents = self.ready_documents(accent_stale)
        self.save(accent_stale, stale_documents)

        status, ultra_result = self.request("POST", f"/api/runs/{ultra['id']}/apply", {"documents": ultra_documents})
        self.assertEqual(status, 200, ultra_result)
        self.assertTrue(ultra_result["success"])
        self.assertEqual(ultra_result["run"]["summary"]["current_balance_usd"], "23784.59")
        self.assertEqual(ultra_result["run"]["summary"]["counts"]["new"], 0)
        self.assertEqual(ultra_result["run"]["summary"]["counts"]["update"], 0)
        self.assertEqual(len(ultra_result["result"]["documents"]), 7)
        self.assertGreater(len(ultra_result["result"]["created_products"]), 0)

        backup_count = len(list(server.BACKUPS.glob("*.fbk")))
        status, stale = self.request("POST", f"/api/runs/{accent_stale['id']}/apply", {"documents": stale_documents})
        self.assertEqual(status, 400, stale)
        self.assertIn("schimbat", stale["error"])
        self.assertEqual(len(list(server.BACKUPS.glob("*.fbk"))), backup_count)

        accent = self.upload("ACCENT")
        self.assertEqual(accent["summary"]["counts"], {"new": 8, "update": 2, "matched": 50, "review": 0})
        accent_documents = self.ready_documents(accent)
        accent_draft = self.save(accent, accent_documents)
        self.assertEqual(accent_draft["summary"]["selected_document_count"], 10)
        status, accent_result = self.request("POST", f"/api/runs/{accent['id']}/apply", {"documents": accent_documents})
        self.assertEqual(status, 200, accent_result)
        self.assertEqual(accent_result["run"]["summary"]["current_balance_usd"], "552.78")
        self.assertEqual(accent_result["run"]["summary"]["counts"]["new"], 0)
        self.assertEqual(accent_result["run"]["summary"]["counts"]["update"], 0)

        final = tn_snapshot(server.WORKING_DATABASE)
        self.assertEqual(len(final["receipts"]), len(original_copy["receipts"]) + 10)
        self.assertEqual(len(final["cash_payments"]), len(original_copy["cash_payments"]) + 5)
        self.assertEqual(len(final["returns"]), len(original_copy["returns"]))
        old_payments = {p["CODE"] for p in original_copy["cash_payments"]}
        payments = [p for p in final["cash_payments"] if p["CODE"] not in old_payments]
        self.assertEqual(len(payments), 5)
        for payment in payments:
            self.assertEqual(payment["ACCLOCATIONCODE"], 3)
            self.assertEqual(payment["AMOUNTCC"], 1)
            self.assertEqual(payment["OPERTYPE"], 5)
            self.assertEqual(payment["ISENTRY"], 1)
            self.assertLess(Decimal(payment["AMOUNT"]), 0)
        for code in (294, 296):
            prior = next(line for line in original_copy["receipt_lines"] if line["DOCORDMAINCODE"] == code and line["LINENUM"] == 1)
            updated = next(line for line in final["receipt_lines"] if line["DOCORDMAINCODE"] == code and line["LINENUM"] == 1)
            self.assertEqual(updated["QTY"], prior["QTY"])
            self.assertEqual(updated["HARDCODE"], prior["HARDCODE"])
            self.assertEqual(updated["ORDPRODCODE"], prior["ORDPRODCODE"])
        self.assertEqual(len([line for line in final["receipt_lines"] if line["DOCORDMAINCODE"] == 294]), 2)
        self.assertEqual(next(d for d in final["receipts"] if d["CODE"] == 294)["DOCDATE"], "2026-08-24")

        # A fresh upload also exercises persisted product mappings and journal
        # import markers, not just the original run's applied status.
        for supplier, expected in (("ULTRA", "23784.59"), ("ACCENT", "552.78")):
            reuploaded = self.upload(supplier)
            self.assertEqual(reuploaded["summary"]["counts"]["new"], 0)
            self.assertEqual(reuploaded["summary"]["counts"]["update"], 0)
            self.assertEqual(reuploaded["summary"]["selected_document_count"], 0)
            self.assertEqual(reuploaded["summary"]["current_balance_usd"], expected)
        self.assertEqual(digest(self.original), self.original_hash)
        print("\nHTTP end-to-end: Ultra 23,784.59 USD; Accent 552.78 USD; 10 new receipts + 5 Casa USD payments + 2 repriced receipts; reimports add zero; rollback and backup restore verified.", flush=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
