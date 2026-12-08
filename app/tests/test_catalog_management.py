"""Catalog mutations use disposable Firebird copies, never the live workspace."""
from __future__ import annotations

import base64
import copy
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import server
from catalog import build_catalog
from tn_adapter import catalog_item, catalog_mutate, snapshot, TNError


class CatalogCompatibility(unittest.TestCase):
    def test_new_display_metadata_does_not_stale_old_saved_analyses(self):
        old = {"product_catalog": [{"CODE": 7, "NAME": "Existing", "PRODUCTCODE": "PRO0652"}]}
        fresh = copy.deepcopy(old)
        fresh["product_catalog"][0].update(ORDERNUM=0, BARCODE=None, SHORTNAME=None, DESCRIPTION=None)
        self.assertEqual(server.snapshot_fingerprint(old), server.snapshot_fingerprint(fresh))
        fresh["product_catalog"][0]["PRODUCTCODE"] = "OTHER"
        self.assertNotEqual(server.snapshot_fingerprint(old), server.snapshot_fingerprint(fresh))

    def test_catalog_join_changes_do_not_hide_financial_changes_for_rebase(self):
        before = {"receipt_lines": [{"HARDCODE": 1, "AMOUNTINTER": "20", "PRODUCT_NAME": "Old", "WITHSERIAL": None}], "cash_payments": [{"AMOUNTINTER": "3"}]}
        renamed = copy.deepcopy(before)
        renamed["receipt_lines"][0]["PRODUCT_NAME"] = "New"
        self.assertEqual(server.non_catalog_fingerprint(before), server.non_catalog_fingerprint(renamed))
        renamed["cash_payments"][0]["AMOUNTINTER"] = "4"
        self.assertNotEqual(server.non_catalog_fingerprint(before), server.non_catalog_fingerprint(renamed))


class CatalogManagement(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = APP.parent / "Data/TN.GDB"
        cls.source_hash = hashlib.sha256(cls.source.read_bytes()).hexdigest()
        cls.temporary = tempfile.TemporaryDirectory(prefix="catalog-editor-test-", dir=APP / "data")
        cls.folder = Path(cls.temporary.name).resolve()
        cls.database = cls.folder / "catalog.GDB"

    @classmethod
    def tearDownClass(cls):
        assert hashlib.sha256(cls.source.read_bytes()).hexdigest() == cls.source_hash
        assert cls.folder.parent == (APP / "data").resolve() and cls.folder.name.startswith("catalog-editor-test-")
        cls.temporary.cleanup()

    def setUp(self):
        shutil.copyfile(self.source, self.database)

    def save(self, kind, values, identifier=None, expected=None):
        return catalog_mutate(self.database, {"action": "save", "kind": kind,
            "values": values, "id": identifier, "expected": expected})

    def revision(self, identifier):
        from catalog import catalog_revision
        return catalog_revision(catalog_item(self.database, identifier)["row"])

    def fixture_write(self, statement, args=()):
        script = "import json,sys; sys.path.insert(0,sys.argv[1]); import tn_worker as w; c=w.connect(sys.argv[2]); p=json.loads(sys.argv[3]); w.sql(c,'EXECUTE PROCEDURE LOGINREGISTER_SIMPLE(?)',(4,)); w.sql(c,p['sql'],p['args']); c.commit(); c.close()"
        subprocess.run([str(APP / "runtime/python32/python.exe"), "-c", script, str(APP), str(self.database), json.dumps({"sql": statement, "args": args})], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def disable_automatic_tax_defaults_in_fixture(self):
        # The legacy insert trigger adds tax links to every HARD row, even an
        # empty folder. Exercise true unreferenced deletion on a test-only
        # configuration; production code never removes these references.
        self.fixture_write("UPDATE MAINCONST SET AUTOADDHARDTOCUSTOMTAX1=NULL,AUTOADDHARDTOCUSTOMTAX2=NULL")

    def test_folder_product_create_edit_move_and_unused_delete(self):
        self.disable_automatic_tax_defaults_in_fixture()
        parent = self.save("folder", {"name": "Editor QA category", "parent_id": 258, "with_serial": None})
        child = self.save("folder", {"name": "Editor QA subcategory", "parent_id": parent["id"]})
        created = self.save("product", {"name": "Editor QA notebook", "parent_id": child["id"],
            "unit_id": 1, "product_type": 45, "vat_percent": "20", "sort_order": 0,
            "vendor_product_code": "SUP-123", "barcode": "0123456789", "part_number": "MODEL-123",
            "article": "ART-123", "short_name": "QA notebook", "description": "Line one\nLine two"})
        row = created["after"]
        self.assertEqual(row["PRODUCTCODE"], "PRO0653")
        self.assertEqual(row["WITHSERIAL"], 1)
        self.assertEqual(row["DESCRIPTION"], "Line one\nLine two")
        self.assertEqual(row["ORDERNUM"], 0)
        self.assertTrue(catalog_item(self.database, created["id"])["usage"]["can_delete"])
        edited = self.save("product", {"name": "Editor QA renamed notebook", "code": "QA-RENAMED",
            "parent_id": parent["id"], "with_serial": False}, created["id"], self.revision(created["id"]))
        self.assertEqual(edited["id"], created["id"])
        self.assertIsNone(edited["after"]["WITHSERIAL"])
        self.assertEqual(edited["after"]["PARENTCODE"], parent["id"])
        projection = build_catalog(snapshot(self.database))
        item = next(p for p in projection["products"] if p["id"] == created["id"])
        self.assertEqual(item["path_ids"][-2:], [258, parent["id"]])
        self.assertIn(item["vat_percent"], projection["vat_percents"])
        self.assertEqual(item["vendor_product_code"], "SUP-123")
        self.assertTrue(catalog_item(self.database, created["id"])["usage"]["can_delete"])
        catalog_mutate(self.database, {"action": "delete", "id": created["id"], "expected": self.revision(created["id"])})
        catalog_mutate(self.database, {"action": "delete", "id": child["id"], "expected": self.revision(child["id"])})
        catalog_mutate(self.database, {"action": "delete", "id": parent["id"], "expected": self.revision(parent["id"])})
        self.assertFalse(any(p["CODE"] == created["id"] for p in snapshot(self.database)["product_catalog"]))

    def test_automatic_tax_configuration_allows_metadata_and_serial_edits(self):
        category = self.save("folder", {"name": "Editor tax category", "unit_id": 1, "product_type": 45, "vat_percent": "0"})
        moved = self.save("folder", {"name": "Editor renamed tax category", "parent_id": 258}, category["id"], self.revision(category["id"]))
        self.assertEqual(moved["after"]["PARENTCODE"], 258)
        created = self.save("product", {"name": "Editor tax-only notebook", "parent_id": category["id"], "unit_id": None, "product_type": None, "vat_percent": None})
        self.assertEqual(Decimal(created["after"]["VATPERCENT"]), Decimal(0))
        usage = catalog_item(self.database, created["id"])["usage"]
        self.assertGreater(usage["reference_count"], 0)
        self.assertFalse(usage["structural_fields_locked"])
        self.assertTrue(all(ref["table"] == "CUSTOMTAX_HARDLINK" for ref in usage["references"]))
        self.save("product", {"with_serial": False, "unit_id": 1}, created["id"], self.revision(created["id"]))
        with self.assertRaisesRegex(TNError, "utilizat"):
            catalog_mutate(self.database, {"action": "delete", "id": created["id"], "expected": self.revision(created["id"])})

    def test_legacy_null_product_defaults_survive_a_name_edit(self):
        created = self.save("product", {"name": "Editor legacy null defaults"})
        self.fixture_write("UPDATE HARD SET UNITOFMEASURE=NULL,PRODUCTTYPE=NULL,VATPERCENT=NULL WHERE CODE=?", (created["id"],))
        edited = self.save("product", {"name": "Editor legacy null defaults renamed", "unit_id": None, "product_type": None, "vat_percent": None}, created["id"], self.revision(created["id"]))
        self.assertTrue(all(edited["after"][field] is None for field in ("UNITOFMEASURE", "PRODUCTTYPE", "VATPERCENT")))

    def test_original_database_is_protected_by_worker(self):
        with self.assertRaisesRegex(TNError, "protejată"):
            catalog_mutate(self.source, {"action": "save", "kind": "folder", "values": {"name": "Never written"}})

    def test_cycle_duplicate_and_nonempty_folder_guards(self):
        parent = self.save("folder", {"name": "Editor parent"})
        child = self.save("folder", {"name": "Editor child", "parent_id": parent["id"]})
        with self.assertRaisesRegex(TNError, "circular"):
            self.save("folder", {"parent_id": child["id"]}, parent["id"], self.revision(parent["id"]))
        with self.assertRaisesRegex(TNError, "conține"):
            catalog_mutate(self.database, {"action": "delete", "id": parent["id"], "expected": self.revision(parent["id"])})
        with self.assertRaisesRegex(TNError, "active"):
            self.save("folder", {"disabled": True}, parent["id"], self.revision(parent["id"]))
        with self.assertRaisesRegex(TNError, "există deja"):
            self.save("folder", {"name": "Editor child", "parent_id": parent["id"]})
        with self.assertRaisesRegex(TNError, "Codul există"):
            self.save("product", {"name": "Unique editor QA", "code": "PRO0652", "unit_id": 1, "product_type": 45})

    def test_used_product_guards_and_stale_editor_preserve_history(self):
        before = snapshot(self.database)
        identifier = before["receipt_lines"][0]["HARDCODE"]
        detail = catalog_item(self.database, identifier)
        self.assertGreater(detail["usage"]["reference_count"], 0)
        self.assertTrue(detail["usage"]["structural_fields_locked"])
        self.assertFalse(detail["usage"]["can_delete"])
        with self.assertRaisesRegex(TNError, "utilizat"):
            self.save("product", {"with_serial": not bool(detail["row"]["WITHSERIAL"])}, identifier, self.revision(identifier))
        with self.assertRaisesRegex(TNError, "utilizat"):
            catalog_mutate(self.database, {"action": "delete", "id": identifier, "expected": self.revision(identifier)})
        revision = self.revision(identifier)
        self.save("product", {"name": detail["row"]["NAME"] + " - editor QA", "disabled": True}, identifier, revision)
        with self.assertRaisesRegex(TNError, "între timp"):
            self.save("product", {"name": "Stale overwrite"}, identifier, revision)
        after = snapshot(self.database)
        for table in ("receipts", "journal", "stock_moves", "vendor_moves", "cash_payments"):
            self.assertEqual(after[table], before[table], table)


class CatalogServerRebase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="catalog-server-test-", dir=APP / "data")
        self.folder = Path(self.temporary.name).resolve()
        self.database = self.folder / "working.GDB"
        self.source = APP.parent / "Data/TN.GDB"
        self.original_hash = hashlib.sha256(self.source.read_bytes()).hexdigest()
        shutil.copyfile(self.source, self.database)
        self.override = patch.multiple(server, DATA=self.folder, UPLOADS=self.folder / "uploads",
            BACKUPS=self.folder / "backups", STATE=self.folder / "state.sqlite3", WORKING_DATABASE=self.database,
            SOURCE_DATABASE=self.source, SNAPSHOT_CACHE={"path": None, "time": 0, "data": None})
        self.override.start()
        server.initialize()

    def tearDown(self):
        self.override.stop()
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(), self.original_hash)
        assert self.folder.parent == (APP / "data").resolve() and self.folder.name.startswith("catalog-server-test-")
        self.temporary.cleanup()

    def prepare_run(self):
        files = json.loads((APP.parent / "analysis/statements.json").read_text(encoding="utf-8"))["files"]
        source = next(Path(item["path"]) for item in files if Path(item["path"]).name.casefold() == "demotrade srl(3).xls")
        result = server.analyze_upload({"filename": source.name, "content_base64": base64.b64encode(source.read_bytes()).decode(), "supplier_id": 7})
        model = result.get("run", result)
        for doc in model["documents"]:
            doc["selected"] = doc["source_number"] == "00000242643"
            if doc["selected"]:
                doc["lines"][0]["create_product"] = {"code": "QA-REBASE", "name": "Editor QA staged notebook", "parent_id": 258, "unit_id": 1, "with_serial": True}
        server.save_draft(model["id"], {"documents": model["documents"]})
        return model

    def test_new_folder_preserves_draft_and_allows_apply_with_new_parent(self):
        model = self.prepare_run()
        change = server.catalog_change({"kind": "folder", "values": {"name": "Editor QA during prepare", "parent_id": 258}, "run_id": model["id"]}, "save")
        self.assertTrue(change["success"])
        self.assertTrue(Path(change["backup_path"]).is_file())
        self.assertTrue(change["run_rebased"])
        self.assertEqual(change["run"]["documents"], json.loads(server.run_record(model["id"])["model"])["documents"])
        for doc in model["documents"]:
            if doc["selected"]:
                doc["lines"][0]["create_product"]["parent_id"] = change["id"]
        applied = server.apply_run(model["id"], {"documents": model["documents"]})
        self.assertTrue(applied["success"])
        after = snapshot(self.database)
        row = next(row for row in after["product_catalog"] if row["PRODUCTCODE"] == "QA-REBASE")
        self.assertEqual(row["PARENTCODE"], change["id"])
        with server.connection() as db:
            self.assertEqual(db.execute("SELECT status FROM catalog_changes").fetchone()[0], "applied")

    def test_stale_run_is_not_blessed_by_a_new_catalog_change(self):
        model = self.prepare_run()
        before = server.run_record(model["id"])["snapshot_fingerprint"]
        # Simulate an external financial change observed before the catalog edit.
        original_snapshot = server.snapshot
        def altered_snapshot(force=False):
            data = original_snapshot(force)
            data["cash_payments"][0]["AMOUNTINTER"] = "-999999"
            return data
        with patch.object(server, "snapshot", side_effect=altered_snapshot):
            result = server.catalog_change({"kind": "folder", "values": {"name": "Editor QA stale base"}, "run_id": model["id"]}, "save")
        self.assertFalse(result["run_rebased"])
        self.assertTrue(result["requires_reanalysis"])
        self.assertEqual(server.run_record(model["id"])["snapshot_fingerprint"], before)

    def test_deleting_a_category_referenced_by_a_draft_requires_reanalysis(self):
        CatalogManagement.fixture_write(self, "UPDATE MAINCONST SET AUTOADDHARDTOCUSTOMTAX1=NULL,AUTOADDHARDTOCUSTOMTAX2=NULL")
        model = self.prepare_run()
        created = server.catalog_change({"kind": "folder", "values": {"name": "Editor draft-only category"}, "run_id": model["id"]}, "save")
        self.assertTrue(created["run_rebased"])
        model = created["run"]
        for document in model["documents"]:
            if document["selected"]:
                document["lines"][0]["create_product"]["parent_id"] = created["id"]
        server.save_draft(model["id"], {"documents": model["documents"]})
        before = server.run_record(model["id"])["snapshot_fingerprint"]
        deleted = server.catalog_change({"id": created["id"], "expected": created["item"]["revision"], "run_id": model["id"]}, "delete")
        self.assertTrue(deleted["success"])
        self.assertFalse(deleted["run_rebased"])
        self.assertTrue(deleted["requires_reanalysis"])
        self.assertEqual(server.run_record(model["id"])["snapshot_fingerprint"], before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
