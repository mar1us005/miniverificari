"""Nomenclature fidelity tests; database mutations use one disposable clone."""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from catalog import build_catalog
from tn_adapter import apply_plan, snapshot, TNError


def folder(code, name, parent=None, **fields):
    return {"CODE": code, "NAME": name, "PRODUCTCODE": None, "PARENTCODE": parent,
            "ISFOLDER": 1, "UNITOFMEASURE": None, "PRODUCTTYPE": None,
            "VATPERCENT": "20", "WITHSERIAL": None, "DISABLED": None, **fields}


def product(code, name, parent=None, **fields):
    return {"CODE": code, "NAME": name, "PRODUCTCODE": f"P{code}", "PARENTCODE": parent,
            "ISFOLDER": None, "UNITOFMEASURE": 1, "PRODUCTTYPE": 45,
            "VATPERCENT": "20", "WITHSERIAL": None, "DISABLED": None, **fields}


class CatalogProjection(unittest.TestCase):
    def test_units_include_full_database_nomenclature_even_when_unused_by_products(self):
        source = {"product_catalog": [product(7, "Test")],
                  "units": [{"CODE": 1, "NAME": "buc.   "}, {"CODE": 9, "NAME": "metru"}]}
        before = copy.deepcopy(source)
        result = build_catalog(source)
        self.assertEqual(result["units"], [{"id": 1, "name": "buc."}, {"id": 9, "name": "metru"}])
        self.assertEqual(source, before)

    def test_nested_paths_and_duplicate_names_remain_distinct(self):
        rows = [folder(1, "RAM UDIMM"), folder(2, "RAM SODIMM"),
                folder(3, "DDR4", 1), folder(4, "DDR4", 2),
                product(5, "Desktop memory", 3), product(6, "Notebook memory", 4),
                product(7, "Root item")]
        original = copy.deepcopy(rows)
        data = build_catalog({"product_catalog": rows, "units": [{"CODE": 1, "NAME": "buc.   "}]})
        self.assertEqual(rows, original)
        self.assertTrue(data["catalog_integrity"]["ok"])
        self.assertEqual(data["catalog_integrity"]["root_product_count"], 1)
        paths = {f["id"]: f["full_path"] for f in data["product_folders"]}
        self.assertEqual(paths[3], "RAM UDIMM / DDR4")
        self.assertEqual(paths[4], "RAM SODIMM / DDR4")
        goods = {p["id"]: p for p in data["products"]}
        self.assertEqual(goods[5]["path_ids"], [1, 3])
        self.assertEqual(goods[5]["parent_id"], 3)
        self.assertEqual(goods[5]["unit_name"], "buc.")
        self.assertEqual(goods[7]["parent_id"], None)
        self.assertEqual(data["catalog_tree"][0]["product_count_total"], 1)
        self.assertEqual(data["catalog_tree"][0]["children"][0]["defaults"]["product_type"], 45)
        self.assertEqual(len(data["catalog_integrity"]["duplicate_folder_names"]), 1)

    def test_orphans_nonfolder_parents_and_cycles_are_reported_not_reparented(self):
        rows = [folder(1, "Orphan", 99), product(2, "Under orphan", 1),
                product(3, "Wrong parent", 4), product(4, "Root product"),
                folder(5, "Loop A", 6), folder(6, "Loop B", 5), product(7, "Under loop", 5)]
        data = build_catalog({"product_catalog": rows})
        integrity = data["catalog_integrity"]
        self.assertFalse(integrity["ok"])
        self.assertEqual(integrity["orphan_ids"], [1])
        self.assertEqual(integrity["parent_not_folder_ids"], [3])
        self.assertEqual(integrity["cycle_ids"], [5, 6])
        self.assertEqual(data["catalog_tree"], [])
        self.assertEqual(next(p for p in data["products"] if p["id"] == 2)["parent_id"], 1)
        self.assertEqual(len(data["product_folders"]), 3)
        self.assertEqual(len(data["products"]), 4)

    def test_source_order_and_disabled_records_are_preserved(self):
        rows = [folder(1, "Root"), folder(2, "A", 1, ORDERNUM=20),
                folder(3, "B", 1, ORDERNUM=10), product(4, "Disabled", 3, DISABLED="T")]
        data = build_catalog({"product_catalog": rows})
        self.assertEqual([c["id"] for c in data["catalog_tree"][0]["children"]], [3, 2])
        self.assertTrue(data["products"][0]["disabled"])
        self.assertEqual(data["catalog_integrity"]["disabled_product_count"], 1)
        self.assertEqual(data["catalog_integrity"]["total_records"], 4)

    def test_duplicate_codes_and_ids_do_not_silently_pass(self):
        data = build_catalog({"product_catalog": [product(1, "One", PRODUCTCODE="ABC"),
                product(2, "Two", PRODUCTCODE="abc"), product(2, "Duplicate ID")]})
        self.assertFalse(data["catalog_integrity"]["ok"])
        self.assertEqual(data["catalog_integrity"]["duplicate_ids"], [2])
        self.assertEqual(data["catalog_integrity"]["duplicate_codes"][0]["ids"], [1, 2])

    def test_server_keeps_explicit_product_type_and_zero_vat(self):
        import server
        line = {"id": "l", "article": "sku", "name": "Source", "quantity": "1",
                "amount_usd": "1.00", "unit_factor": "1", "product_id": None,
                "create_product": {"code": "NEW", "name": "New", "parent_id": 3,
                    "unit_id": 1, "product_type": 45, "vat_percent": "0"}}
        model = {"supplier": {"id": 7}, "summary": {"current_balance_usd": "0", "expected_balance_usd": "1"},
                 "documents": [{"id": "d", "kind": "receipt", "status": "new", "source_number": "one",
                    "date": "2026-10-23", "contract_id": 14, "amount_usd": "1.00", "selected": True,
                    "lines": [line]}]}
        updated = server.merge_documents(model, copy.deepcopy(model["documents"]))
        draft = updated["documents"][0]["lines"][0]["create_product"]
        self.assertEqual(draft["product_type"], 45)
        self.assertEqual(draft["parent_id"], 3)
        self.assertEqual(draft["vat_percent"], "0.00")


class CatalogDatabaseFidelity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = APP.parent / "Data" / "TN.GDB"
        cls.original_hash = hashlib.sha256(cls.source.read_bytes()).hexdigest()
        parent = APP / "data"
        parent.mkdir(exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(prefix="catalog-test-", dir=parent)
        cls.directory = Path(cls.temporary.name).resolve()
        if cls.directory.parent != parent.resolve():
            raise AssertionError("Unexpected test directory")
        cls.database = cls.directory / "test.GDB"
        shutil.copyfile(cls.source, cls.database)
        cls.before = snapshot(cls.database)

    @classmethod
    def tearDownClass(cls):
        assert hashlib.sha256(cls.source.read_bytes()).hexdigest() == cls.original_hash
        cls.temporary.cleanup()

    def test_actual_catalog_all_rows_and_parent_links(self):
        data = build_catalog(self.before)
        integrity = data["catalog_integrity"]
        self.assertEqual((integrity["total_records"], integrity["folder_count"], integrity["product_count"]), (692, 79, 613))
        self.assertEqual((integrity["root_folder_count"], integrity["nested_folder_count"], integrity["root_product_count"]), (58, 21, 9))
        self.assertTrue(integrity["ok"])
        self.assertEqual(integrity["parent_links_checked"], 692)
        source = {p["CODE"]: p for p in self.before["product_catalog"]}
        projected = {p["id"]: p for p in data["products"] + data["product_folders"]}
        self.assertEqual(set(source), set(projected))
        for code, row in source.items():
            self.assertEqual(projected[code]["parent_id"], row["PARENTCODE"])
            self.assertEqual(projected[code]["name"], row["NAME"])
            self.assertEqual(projected[code]["product_type"], row["PRODUCTTYPE"])
        self.assertEqual(projected[611]["path_ids"], [119, 491, 611])
        self.assertEqual(projected[611]["full_path"], "BOARD / S1700 / H")
        self.assertEqual(projected[496]["full_path"], "RAM UDIMM / DDR4")
        self.assertEqual(projected[498]["full_path"], "RAM SODIMM / DDR4")
        self.assertEqual(data["product_types"], [{"id": 45, "name": "Tip TN 45", "product_count": 613, "source": "HARD.PRODUCTTYPE"}])
        self.assertEqual(sum(root["product_count_total"] for root in data["catalog_tree"]) + len(data["unfiled_products"]), 613)

    def test_new_product_keeps_selected_nested_group_and_existing_structure(self):
        document = {"id": "catalog-test", "kind": "receipt", "status": "new", "selected": True,
            "source_number": "catalog-test", "source_row": 1, "date": "2026-10-23", "contract_id": 14,
            "amount_usd": "1.00", "lines": [{"id": "l", "article": "catalog-test", "name": "Catalog test",
                "quantity": "1", "unit_factor": "1", "amount_usd": "1.00", "product_id": None,
                "create_product": {"code": "CATALOG-STRUCTURE-TEST", "name": "Catalog structure test - nested H",
                    "parent_id": 611, "unit_id": 1, "product_type": 45, "vat_percent": "20"}}]}
        result = apply_plan(self.database, {"supplier_id": 7, "org_id": 1, "stock_id": 1,
            "cash_account_id": 3, "documents": [document]}, "catalog-structure-test")
        self.assertEqual(len(result["created_products"]), 1)
        new_id = result["created_products"][0]["id"]
        after = snapshot(self.database)
        raw = {r["CODE"]: r for r in after["product_catalog"]}
        self.assertEqual(raw[new_id]["PARENTCODE"], 611)
        self.assertEqual(raw[new_id]["PRODUCTTYPE"], 45)
        self.assertEqual(raw[new_id]["UNITOFMEASURE"], 1)
        for old in self.before["product_catalog"]:
            for field in ("NAME", "PRODUCTCODE", "PARENTCODE", "ISFOLDER", "PRODUCTTYPE", "UNITOFMEASURE"):
                self.assertEqual(raw[old["CODE"]][field], old[field])
        projection = build_catalog(after)
        created = next(p for p in projection["products"] if p["id"] == new_id)
        self.assertEqual(created["path_ids"], [119, 491, 611])
        self.assertEqual(projection["catalog_integrity"]["folder_count"], 79)
        self.assertEqual(projection["catalog_integrity"]["product_count"], 614)

    def test_nonfolder_parent_is_rejected_without_new_catalog_row(self):
        before = snapshot(self.database)
        document = {"id": "bad-parent", "kind": "receipt", "status": "new", "selected": True,
            "source_number": "bad-parent", "date": "2026-10-23", "contract_id": 14, "amount_usd": "1.00",
            "lines": [{"id": "l", "article": "bad-parent", "name": "Bad parent", "quantity": "1",
                "amount_usd": "1.00", "product_id": None,
                "create_product": {"code": "BAD-CATALOG-PARENT", "name": "Bad catalog parent test", "parent_id": 522, "unit_id": 1}}]}
        with self.assertRaises(TNError):
            apply_plan(self.database, {"supplier_id": 7, "org_id": 1, "stock_id": 1,
                "cash_account_id": 3, "documents": [document]}, "catalog-bad-parent")
        self.assertEqual(len(snapshot(self.database)["product_catalog"]), len(before["product_catalog"]))


if __name__ == "__main__":
    unittest.main()
