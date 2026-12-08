"""Product suggestion contract and atomic catalog creation on disposable data."""
from __future__ import annotations

import copy
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import server
from tn_adapter import TNError, apply_plan, snapshot


def source_model():
    return {"summary": {"current_balance_usd": "0", "expected_balance_usd": "12.34"},
        "documents": [document("draft")]}


def document(identifier, code=None, with_serial=None):
    draft = {"code": code, "name": "Backend serial product " + identifier,
        "parent_id": 258, "unit_id": 1, "auto_code": True} if code else None
    if draft is not None and with_serial is not None:
        draft["with_serial"] = with_serial
    return {"id": identifier, "kind": "receipt", "status": "new", "selected": True,
        "source_number": identifier, "source_row": 1, "date": "2026-10-23", "contract_id": 14,
        "amount_usd": "12.34", "lines": [{"id": "line1", "article": identifier, "name": "Source notebook",
            "quantity": "2", "amount_usd": "12.34", "unit_price_usd": "6.17",
            "product_id": None, "unit_factor": "1", "existing_line_no": None,
            "create_product": draft}]}


def plan(*documents):
    return {"supplier_id": 7, "org_id": 1, "stock_id": 1, "cash_account_id": 3,
        "documents": list(documents)}


class ProductSuggestionContract(unittest.TestCase):
    def setUp(self):
        self.catalog = {"product_catalog": [
            {"CODE": 258, "NAME": "NOTEBOOK", "ISFOLDER": 1, "PARENTCODE": None,
                "UNITOFMEASURE": 1, "PRODUCTTYPE": None, "VATPERCENT": 20, "WITHSERIAL": None},
            {"CODE": 773, "PRODUCTCODE": "PRO0652", "NAME": "Notebook HP existing model",
                "ISFOLDER": None, "PARENTCODE": 258, "UNITOFMEASURE": 1, "PRODUCTTYPE": 45,
                "WITHSERIAL": None}], "units": [{"CODE": 1, "NAME": "buc."}]}

    def test_http_suggestion_skips_committed_and_draft_codes_without_writes(self):
        class QuietHandler(server.Handler):
            def log_message(self, *_args):
                pass
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = "http://127.0.0.1:" + str(httpd.server_port)
        request = Request(base + "/api/products/suggest", method="POST",
            data=json.dumps({"source_name": 'NB HP 16.0" EliteBook 8 G1i 16 Silver',
                "parent_id": 258, "reserved_codes": ["PRO0653"]}).encode(),
            headers={"Content-Type": "application/json", "Origin": base, "X-CSRF-Token": server.CSRF})
        original = copy.deepcopy(self.catalog)
        try:
            with patch.object(server, "snapshot", return_value=self.catalog), \
                 patch.object(server, "connection", side_effect=AssertionError("Suggestions must not write state")):
                with urlopen(request, timeout=10) as response:
                    value = json.load(response)
            self.assertEqual(value["code"], "PRO0654")
            self.assertTrue(value["with_serial"])
            self.assertTrue(value["auto_code"])
            self.assertTrue(value["name"].strip())
            self.assertLessEqual(len(value["name"]), 250)
            self.assertEqual(self.catalog, original)
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    def test_suggestion_rejects_invalid_group_and_reserved_payload(self):
        with patch.object(server, "snapshot", return_value=self.catalog):
            with self.assertRaisesRegex(server.UserError, "Grupa"):
                server.suggest_product({"source_name": "Notebook", "parent_id": 999})
            with self.assertRaisesRegex(server.UserError, "Lista codurilor"):
                server.suggest_product({"source_name": "Notebook", "reserved_codes": "PRO0653"})

    def test_draft_defaults_to_serial_and_preserves_automatic_preview(self):
        model = source_model()
        edited = copy.deepcopy(model["documents"])
        edited[0]["lines"][0]["create_product"] = {"code": "PRO0653", "name": "Notebook HP test", "auto_code": True}
        result = server.merge_documents(model, edited)
        draft = result["documents"][0]["lines"][0]["create_product"]
        self.assertTrue(draft["with_serial"])
        self.assertTrue(draft["auto_code"])
        self.assertEqual(draft["code"], "PRO0653")
        edited[0]["lines"][0]["create_product"].update(with_serial=False, auto_code=False, code="MANUAL-CODE")
        manual = server.merge_documents(source_model(), edited)["documents"][0]["lines"][0]["create_product"]
        self.assertFalse(manual["with_serial"])
        self.assertFalse(manual["auto_code"])
        self.assertEqual(manual["code"], "MANUAL-CODE")

    def test_invalid_automatic_code_is_rejected_before_apply(self):
        edited = copy.deepcopy(source_model()["documents"])
        edited[0]["lines"][0]["create_product"] = {"code": "PRO0001", "name": "Notebook HP test", "auto_code": True}
        with self.assertRaisesRegex(server.UserError, "Codul automat"):
            server.merge_documents(source_model(), edited)


class ProductCreationIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parent = APP / "data"
        cls.temporary = tempfile.TemporaryDirectory(prefix="product-defaults-test-", dir=cls.parent)
        cls.folder = Path(cls.temporary.name).resolve()
        cls.database = cls.folder / "test.GDB"
        cls.source = APP.parent / "Data" / "TN.GDB"
        cls.original_hash = hashlib.sha256(cls.source.read_bytes()).hexdigest()

    @classmethod
    def tearDownClass(cls):
        assert hashlib.sha256(cls.source.read_bytes()).hexdigest() == cls.original_hash
        assert cls.folder.parent == cls.parent.resolve() and cls.folder.name.startswith("product-defaults-test-")
        cls.temporary.cleanup()

    def setUp(self):
        shutil.copyfile(self.source, self.database)

    def test_two_preview_codes_and_serial_default_are_stored_exactly(self):
        from product_defaults import next_product_code
        before = snapshot(self.database)
        first = next_product_code(before["product_catalog"])
        second = next_product_code(before["product_catalog"], [first])
        result = apply_plan(self.database, plan(document("auto-first", first),
            document("auto-second", second, False)), "serial-defaults")
        after = snapshot(self.database)
        self.assertEqual({item["code"] for item in result["created_products"]}, {first, second})
        products = {item["PRODUCTCODE"]: item for item in after["product_catalog"] if item["PRODUCTCODE"] in (first, second)}
        self.assertEqual(products[first]["WITHSERIAL"], 1)
        self.assertIsNone(products[second]["WITHSERIAL"])
        self.assertEqual(products[first]["PARENTCODE"], 258)
        self.assertEqual(products[first]["PRODUCTTYPE"], 45)
        self.assertEqual(len(after["receipts"]), len(before["receipts"]) + 2)
        self.assertEqual(len(after["stock_moves"]), len(before["stock_moves"]) + 2)

    def test_stale_automatic_code_rolls_back_other_new_product_and_receipt(self):
        from product_defaults import next_product_code
        initial = snapshot(self.database)
        first = next_product_code(initial["product_catalog"])
        second = next_product_code(initial["product_catalog"], [first])
        apply_plan(self.database, plan(document("auto-seed", first)), "auto-seed")
        before = snapshot(self.database)
        with self.assertRaisesRegex(TNError, "Codul automat.*a fost folosit"):
            apply_plan(self.database, plan(document("a-prepared", second), document("z-stale", first)), "auto-stale")
        after = snapshot(self.database)
        for field in ("receipts", "receipt_lines", "journal", "vendor_moves", "product_catalog", "stock_moves"):
            self.assertEqual(after[field], before[field], field)
        self.assertFalse(any(row["PRODUCTCODE"] == second for row in after["product_catalog"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
