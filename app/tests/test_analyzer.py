from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))
from analyzer import AnalysisError, analyze_statement, parse_rows, parse_statement, summarize_documents


def fixture_snapshot():
    data = json.loads((ROOT / "analysis" / "business.json").read_text(encoding="utf-8"))
    data.update(json.loads((ROOT / "analysis" / "native_business.json").read_text(encoding="utf-8")))
    data["all_partners"] = json.loads((ROOT / "analysis" / "partners.json").read_text(encoding="utf-8"))
    return data


class AnalyzerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snapshot = fixture_snapshot()
        cls.sources = json.loads((ROOT / "analysis" / "statements.json").read_text(encoding="utf-8"))["files"]
        cls.accent_path = Path(cls.sources[0]["path"])
        cls.ultra_path = Path(cls.sources[1]["path"])
        cls.accent = analyze_statement(cls.accent_path, cls.snapshot)
        cls.ultra = analyze_statement(cls.ultra_path, cls.snapshot)

    def test_accent_exact_plan_without_duplicating_received_stock(self):
        result = self.accent
        self.assertEqual(result["supplier"]["id"], 10)
        self.assertEqual(result["summary"]["counts"], {"new": 8, "update": 2, "matched": 50, "review": 0})
        self.assertEqual(result["summary"]["projected_balance_usd"], "552.78")
        self.assertEqual(result["summary"]["database_opening_usd"], "2046.29")
        partial = next(d for d in result["documents"] if d["existing_id"] == 294)
        self.assertTrue(partial["selected"])
        self.assertEqual(partial["lines"][0]["product_id"], 766)
        self.assertEqual(partial["lines"][0]["existing_line_no"], 1)
        self.assertIsNone(partial["lines"][1]["existing_line_no"])
        self.assertEqual(partial["existing_date"], "2026-08-24")
        self.assertTrue(partial["preserve_existing_date"])

    def test_ultra_exact_plan_and_consolidated_documents(self):
        result = self.ultra
        self.assertEqual(result["supplier"]["id"], 7)
        self.assertEqual(result["summary"]["counts"], {"new": 7, "update": 0, "matched": 99, "review": 0})
        self.assertEqual(result["summary"]["new_receipts_usd"], "2788.34")
        self.assertEqual(result["summary"]["new_payments_usd"], "7029.00")
        self.assertEqual(result["summary"]["projected_balance_usd"], "23784.59")
        self.assertEqual(len(result["consolidated_documents"]), 4)
        group = [d for d in result["documents"] if d["source_row"] in (21, 26, 29)]
        self.assertEqual({d["existing_id"] for d in group}, {116})
        self.assertTrue(all(d["status"] == "matched" and not d["selected"] for d in group))
        self.assertEqual(set(result["contract_map"].values()), {14})

    def test_usd_return_lines_and_roll_units(self):
        returned = next(d for d in self.accent["documents"] if d["source_row"] == 58)
        self.assertEqual(returned["kind"], "return")
        self.assertEqual(returned["amount_usd"], "90.05")
        self.assertEqual(returned["lines"][0]["amount_usd"], "90.05")
        line = next(line for d in self.ultra["documents"] for line in d["lines"] if line["source_row"] == 131)
        self.assertEqual(line["quantity"], "2")
        self.assertEqual(line["unit_factor"], "305")
        self.assertEqual(line["mapping_confidence"], "history")
        samsung = [line for d in self.ultra["documents"] for line in d["lines"] if line["article"] in ("234070", "125621")]
        self.assertEqual({line["product_id"] for line in samsung}, {118})
        self.assertTrue(all(line["unit_factor"] == "1" for line in samsung))

    def test_conflicting_product_does_not_become_automatic_mapping(self):
        document = next(d for d in self.ultra["documents"] if d["source_row"] == 305)
        self.assertEqual(document["existing_id"], 301)
        self.assertEqual(document["status"], "matched")
        self.assertIsNone(document["lines"][0]["product_id"])
        self.assertTrue(any("Produs de verificat" in note for note in document["notes"]))
        poly = next(line for d in self.accent["documents"] for line in d["lines"] if line["article"] == "8X229A6")
        self.assertIsNone(poly["product_id"])
        self.assertNotIn(755, [candidate["product_id"] for candidate in poly["candidates"]])

    def test_filename_is_not_used_for_parser_or_supplier(self):
        with tempfile.TemporaryDirectory(prefix="tn-analyzer-test-") as directory:
            source = Path(directory) / "a-different-upload-name.xls"
            source.write_bytes(self.ultra_path.read_bytes())
            result = analyze_statement(source, self.snapshot)
        self.assertEqual(result["supplier"]["id"], 7)
        self.assertEqual(result["source"]["filename"], "a-different-upload-name.xls")
        self.assertEqual(result["summary"]["counts"]["new"], 7)
        self.assertEqual(result["source"]["sha256"], self.ultra["source"]["sha256"])

    def test_dynamic_period_opening_and_negative_credit_column(self):
        rows = [
            (1, {1: "Акт сверки взаиморасчетов"}),
            (2, {3: "Дата нач: 01.02.2031 0:00:00"}),
            (3, {3: "Дата кон: 28.02.2031 23:59:59"}),
            (4, {3: 'Договор контрагента Равно "A contract"'}),
            (5, {1: "Customer", 8: 123.45, 10: 1.00, 11: 200.00, 13: -75.55}),
            (6, {1: "Расходная накладная (РН) 000001 от 02.02.2031 10:00:00", 8: 123.45, 10: 1, 12: 124.45}),
            (7, {1: "123456", 4: "Example product", 8: 3, 9: .33, 10: 1.00}),
            (8, {1: "Платежное поручение входящее 000002 от 03.02.2031 10:00:00", 8: 124.45, 11: 200, 13: -75.55}),
        ]
        result = parse_rows(rows)
        self.assertEqual(result["summary"]["period_start"], "2031-02-01")
        self.assertEqual(result["summary"]["period_end"], "2031-02-28")
        self.assertEqual(result["summary"]["opening"], "123.45")
        self.assertEqual(result["summary"]["closing"], "-75.55")
        self.assertEqual(result["transactions"][0]["products"][0]["amount_usd"], "1.00")
        self.assertEqual(result["transactions"][0]["products"][0]["unit_price_usd"], "0.333333333333")
        rows[-1][1][13] = -75.54
        with self.assertRaisesRegex(AnalysisError, "intermediar"):
            parse_rows(rows)

    def test_reimport_markers_and_live_ledger_remove_completed_actions(self):
        snapshot = copy.deepcopy(self.snapshot)
        for index, document in enumerate(d for d in self.ultra["documents"] if d["status"] == "new"):
            code = 90000 + index
            receipt = document["kind"] == "receipt"
            header = {"CODE": code, "DOCDATE": document["date"], "ISENTRY": 1, "AMOUNTCC": 1, "AMOUNTINTER": document["amount_usd"] if receipt else "-" + document["amount_usd"]}
            if receipt:
                header.update(VENDORCODE=7, VENDORCONTRACTCODE=14)
            else:
                header.update(CLIENTCODE=7, CLIENTCONTRACTCODE=14, OPERTYPE=5)
            snapshot["receipts" if receipt else "cash_payments"].append(header)
            snapshot["journal"].append({"CODE": 95000 + index, "DOCTYPE": 4 if receipt else 14, "DOCCODE": code, "NOTE": "TNM:" + document["import_key"], "DOCNUM": str(index)})
            snapshot["vendor_moves"].append({"ORGCODE": 1, "CONTRACTCODE": 14, "ACTDATE": document["date"], "AMOUNTINTER": "-" + document["amount_usd"] if receipt else document["amount_usd"], "DISABLED": None})
        result = analyze_statement(self.ultra_path, snapshot)
        self.assertEqual(result["summary"]["counts"], {"new": 0, "update": 0, "matched": 106, "review": 0})
        self.assertEqual(result["summary"]["current_balance_usd"], "23784.59")
        self.assertEqual(result["summary"]["selected_count"], 0)

    def test_saved_mappings_and_selection_totals(self):
        result = analyze_statement(self.ultra_path, self.snapshot, saved_mappings={"7:241388": {"product_id": 785, "unit_factor": "1"}})
        mapped = next(line for document in result["documents"] for line in document["lines"] if line["article"] == "241388")
        self.assertEqual(mapped["product_id"], 785)
        self.assertEqual(mapped["mapping_confidence"], "manual")
        selected = copy.deepcopy(result["documents"])
        for document in selected:
            if document["kind"] == "payment":
                document["selected"] = False
        summary = summarize_documents(selected, result["summary"]["current_balance_usd"], result["source"]["closing_usd"])
        self.assertEqual(summary["new_payments_usd"], "0.00")
        self.assertEqual(summary["projected_difference_usd"], "7029.00")

    def test_same_model_date_quantity_with_different_amount_requires_review(self):
        parsed = parse_statement(self.accent_path)
        parsed["transactions"][0]["amount_signed"] = "12.40"
        parsed["transactions"][0]["products"][0]["amount_usd"] = "12.40"
        with patch("analyzer.parse_statement", return_value=parsed):
            result = analyze_statement(self.accent_path, self.snapshot)
        document = result["documents"][0]
        self.assertEqual(document["status"], "review")
        self.assertEqual(document["existing_id"], 128)
        self.assertFalse(document["selected"])


if __name__ == "__main__":
    unittest.main()
