"""New products prepared for an import are resolved against the current TN catalog."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP.parent / "analysis" / "tools" / "vendor"))
import server  # noqa: E402

CATALOG = {"product_catalog": [
    {"CODE": 1, "PRODUCTCODE": "PRO0652", "NAME": "Monitor Samsung 32  S7", "ISFOLDER": None, "DISABLED": None, "PRODUCTTYPE": 45},
    {"CODE": 2, "PRODUCTCODE": "PRO0653", "NAME": "Cablu vechi", "ISFOLDER": None, "DISABLED": "1", "PRODUCTTYPE": 45},
    {"CODE": 3, "PRODUCTCODE": "", "NAME": "Monitoare", "ISFOLDER": "1", "DISABLED": None, "PRODUCTTYPE": None},
]}


def draft(code, name, auto=True):
    return {"code": code, "name": name, "auto_code": auto, "parent_id": None, "unit_id": 1, "with_serial": True}


def model(*lines):
    return {"summary": {"current_balance_usd": "0", "expected_balance_usd": "0"}, "documents": [
        {"id": "d1", "kind": "receipt", "status": "new", "selected": True, "amount_usd": "10", "source_number": "1",
         "lines": [{"id": f"l{i}", "article": f"A{i}", "name": f"src {i}", "amount_usd": "1", "product_id": None,
                    "create_product": item} for i, item in enumerate(lines)]}]}


class ResolutionTests(unittest.TestCase):
    def test_existing_name_reuses_the_tn_product(self):
        run = model(draft("PRO0700", "monitor samsung 32 s7"))
        result = server.resolve_new_products(run, CATALOG)
        line = run["documents"][0]["lines"][0]
        self.assertEqual((line["product_id"], line["create_product"], line["mapping_confidence"]), (1, None, "auto_name"))
        self.assertEqual(result["reused"][0]["product_code"], "PRO0652")

    def test_same_new_product_twice_is_created_once(self):
        run = model(draft("PRO0700", "Cablu nou"), draft("PRO0701", "Cablu  NOU"))
        result = server.resolve_new_products(run, CATALOG)
        codes = {line["create_product"]["code"] for line in run["documents"][0]["lines"]}
        self.assertEqual(codes, {"PRO0700"})
        self.assertEqual(result["merged"][0]["dropped_code"], "PRO0701")

    def test_taken_automatic_code_gets_next_free_code(self):
        run = model(draft("PRO0652", "Produs complet nou"))
        result = server.resolve_new_products(run, CATALOG)
        self.assertEqual(run["documents"][0]["lines"][0]["create_product"]["code"], "PRO0654")
        self.assertEqual(result["recoded"][0]["old_code"], "PRO0652")

    def test_only_disabled_match_blocks_with_explanation(self):
        run = model(draft("PRO0700", "Cablu vechi"))
        result = server.resolve_new_products(run, CATALOG)
        self.assertIn("dezactivat", result["blocked"][0]["message"])

    def test_manual_taken_code_blocks(self):
        run = model(draft("PRO0652", "Alt produs", auto=False))
        self.assertTrue(server.resolve_new_products(run, CATALOG)["blocked"])

    def test_balance_check(self):
        self.assertTrue(server.balance_check({"current_balance_usd": "5", "projected_balance_usd": "10.00", "expected_balance_usd": "10"})["matches"])
        check = server.balance_check({"current_balance_usd": "5", "projected_balance_usd": "9.99", "expected_balance_usd": "10"})
        self.assertEqual((check["matches"], check["difference_usd"]), (False, "-0.01"))

    def test_analysis_auto_match_by_exact_name(self):
        run = {"documents": [{"lines": [{"name": "Monitor  Samsung 32 S7", "product_id": None, "create_product": None},
                                        {"name": "Cablu vechi", "product_id": None, "create_product": None}]}]}
        self.assertEqual(server.auto_match_by_name(run, CATALOG), 1)
        self.assertEqual(run["documents"][0]["lines"][0]["product_id"], 1)
        self.assertIsNone(run["documents"][0]["lines"][1]["product_id"])

    def test_excel_export_builds(self):
        from report_export import build_workbook
        run = model(draft("PRO0700", "X"))
        run.update(supplier={"name": "ULTRA"}, source={"filename": "a.xls", "period_start": "2026-01-01", "period_end": "2026-02-01"})
        raw = build_workbook(run, [{"status": "applied", "balance_check": {"projected_usd": "1", "report_usd": "1", "matches": True}}])
        self.assertTrue(raw.startswith(b"PK"))


if __name__ == "__main__":
    unittest.main()


class ExistingReceiptPairingTests(unittest.TestCase):
    DATA = {"receipt_lines": [
        {"DOCORDMAINCODE": 50, "LINENUM": 1, "HARDCODE": 11, "QTY": "2", "AMOUNT": "0", "PRODUCTCODE": "PRO0011", "PRODUCT_NAME": "Ubiquiti UniFi U7 Pro Wall"},
        {"DOCORDMAINCODE": 50, "LINENUM": 2, "HARDCODE": 12, "QTY": "1", "AMOUNT": "0", "PRODUCTCODE": "PRO0012", "PRODUCT_NAME": "MFD Canon i-Sensys MF754Cdw II"},
    ]}

    def run_model(self, lines):
        return {"documents": [{"id": "u", "kind": "receipt", "status": "update", "selected": True, "existing_id": 50,
                               "existing_document_number": "208", "source_number": "S1", "lines": lines}]}

    def test_wrong_products_are_paired_to_the_received_tn_lines(self):
        lines = [{"name": "MFD Canon i-Sensys MF754Cdw II", "quantity": "1", "unit_factor": "1", "amount_usd": "300", "product_id": None,
                  "create_product": {"code": "PRO0723", "name": "MFD Canon i-Sensys MF754Cdw II"}, "existing_line_no": None},
                 {"name": "Wi-Fi 7 Access Point Ubiquiti U7-Pro-Wall", "quantity": "2", "unit_factor": "1", "amount_usd": "500", "product_id": 99,
                  "create_product": None, "existing_line_no": None}]
        model = self.run_model(lines)
        result = server.pair_existing_lines(model, self.DATA)
        self.assertEqual([(l["product_id"], l["existing_line_no"], l["create_product"]) for l in lines], [(12, 2, None), (11, 1, None)])
        self.assertFalse(result["unmatched_tn"])

    def test_last_remaining_line_is_paired(self):
        lines = [{"name": "Ubiquiti UniFi U7 Pro Wall", "quantity": "2", "unit_factor": "1", "amount_usd": "500", "product_id": 11, "existing_line_no": None},
                 {"name": "Imprimanta multifunctionala", "quantity": "1", "unit_factor": "1", "amount_usd": "300", "product_id": None, "existing_line_no": None}]
        server.pair_existing_lines(self.run_model(lines), self.DATA)
        self.assertEqual(lines[1]["existing_line_no"], 2)

    def test_uncovered_tn_line_is_reported_before_writing(self):
        lines = [{"name": "Ubiquiti UniFi U7 Pro Wall", "quantity": "2", "unit_factor": "1", "amount_usd": "800", "product_id": 11, "existing_line_no": 1}]
        result = server.pair_existing_lines(self.run_model(lines), self.DATA)
        self.assertEqual(len(result["unmatched_tn"]), 1)
        self.assertIn("MF754Cdw", result["unmatched_tn"][0]["message"])


class JoinedInvoicesTests(unittest.TestCase):
    """TN receipt 223 entered without value holds three supplier invoices (server case 2026-11-24)."""
    DATA = {"receipt_lines": [
        {"DOCORDMAINCODE": 223, "LINENUM": 1, "HARDCODE": 788, "QTY": "15", "AMOUNT": "0", "PRODUCTCODE": "P1", "PRODUCT_NAME": "AC Deepcool AG400 BK ARGB"},
        {"DOCORDMAINCODE": 223, "LINENUM": 2, "HARDCODE": 781, "QTY": "10", "AMOUNT": "0", "PRODUCTCODE": "P2", "PRODUCT_NAME": "Power Supply ATX 550W Deepcool"},
        {"DOCORDMAINCODE": 223, "LINENUM": 3, "HARDCODE": 789, "QTY": "10", "AMOUNT": "0", "PRODUCTCODE": "P3", "PRODUCT_NAME": "Power Supply ATX 750W Deepcool"},
        {"DOCORDMAINCODE": 223, "LINENUM": 4, "HARDCODE": 703, "QTY": "1", "AMOUNT": "0", "PRODUCTCODE": "PRO0703", "PRODUCT_NAME": "MFD Canon i-Sensys MF754Cdw II"},
        {"DOCORDMAINCODE": 223, "LINENUM": 5, "HARDCODE": 704, "QTY": "1", "AMOUNT": "0", "PRODUCTCODE": "PRO0704", "PRODUCT_NAME": "Headset MCHOSE V9 Turbo, Berry Red"},
        {"DOCORDMAINCODE": 223, "LINENUM": 6, "HARDCODE": 705, "QTY": "1", "AMOUNT": "0", "PRODUCTCODE": "PRO0705", "PRODUCT_NAME": "Backpack 15,6\" Thule Accent TACBP2216, 28L"},
    ]}

    @staticmethod
    def line(identifier, name, quantity, amount, product_id=None, line_no=None):
        return {"id": identifier, "name": name, "quantity": quantity, "unit_factor": "1", "amount_usd": amount,
                "product_id": product_id, "create_product": None, "existing_line_no": line_no}

    def test_new_invoices_already_received_in_the_tn_receipt_are_joined(self):
        model = {"summary": {"current_balance_usd": "0", "expected_balance_usd": "0"}, "documents": [
            {"id": "a", "kind": "receipt", "status": "update", "selected": True, "existing_id": 223, "existing_document_number": "223",
             "existing_amount_usd": "0", "source_number": "304061", "contract_id": 14, "amount_usd": "1175.00", "lines": [
                self.line("l1", "AC Deepcool AG400 BK ARGB", "15", "285.00", 788, 1),
                self.line("l2", "Power Supply ATX 550W Deepcool", "10", "380.00", 788, 2),
                self.line("l3", "Power Supply ATX 750W Deepcool", "10", "510.00", 789, 3)]},
            {"id": "b", "kind": "receipt", "status": "new", "selected": True, "source_number": "304062", "contract_id": 14, "amount_usd": "218.00", "lines": [
                self.line("l4", "Backpack Thule Accent TACBP2216 15.6", "1", "103.00"),
                self.line("l5", "Gaming Wireless Headset MCHOSE V9 Turbo Berry Red", "1", "115.00")]},
            {"id": "c", "kind": "receipt", "status": "new", "selected": True, "source_number": "304167", "contract_id": 14, "amount_usd": "515.00", "lines": [
                self.line("l6", "MFD Canon i-Sensys MF754Cdw", "1", "515.00", 790)]},
        ]}
        result = server.pair_existing_lines(model, self.DATA)
        update, second, third = model["documents"]
        self.assertFalse(result["unmatched_tn"], result["unmatched_tn"])
        self.assertEqual(update["amount_usd"], "1908.00")
        self.assertEqual(sorted(l["existing_line_no"] for l in update["lines"]), [1, 2, 3, 4, 5, 6])
        self.assertEqual({l["id"]: l["product_id"] for l in update["lines"]}["l6"], 703)
        self.assertEqual([(d["selected"], d["status"], d["lines"]) for d in (second, third)], [(False, "matched", []), (False, "matched", [])])
        self.assertEqual({d["document"] for d in result["joined_documents"]}, {"304062", "304167"})
        # A second preview/apply over the saved model must give the same plan.
        again = server.pair_existing_lines(model, self.DATA)
        self.assertFalse(again["unmatched_tn"], again["unmatched_tn"])
        self.assertEqual(update["amount_usd"], "1908.00")
        self.assertEqual(sorted(l["existing_line_no"] for l in update["lines"]), [1, 2, 3, 4, 5, 6])
        self.assertEqual({d["document"]: d["amount_usd"] for d in again["joined_documents"]}, {"304062": "218.00", "304167": "515.00"})
