"""Integration tests run solely on disposable copies, never the original TN DB."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from decimal import Decimal

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from tn_adapter import TNError, apply_plan, snapshot


def receipt(number="test-receipt", amount="12.34", product_id=522):
    return {"id": number, "kind": "receipt", "status": "new", "selected": True,
        "source_number": number, "source_row": 1, "date": "2026-10-23", "contract_id": 14,
        "amount_usd": amount, "lines": [{"id": "line1", "article": "test", "name": "Test",
            "quantity": "2", "amount_usd": amount, "unit_price_usd": "6.17",
            "product_id": product_id, "unit_factor": "1", "existing_line_no": None,
            "create_product": None}]}


def plan(*documents, supplier=7):
    return {"supplier_id": supplier, "org_id": 1, "stock_id": 1, "cash_account_id": 3,
            "documents": list(documents)}


class TNAdapterIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parent = APP / "data"
        cls.parent.mkdir(parents=True, exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(prefix="tn-writer-test-", dir=cls.parent)
        cls.folder = Path(cls.temporary.name)
        cls.database = cls.folder / "test.GDB"
        cls.source = APP.parent / "Data" / "TN.GDB"
        cls.original_hash = hashlib.sha256(cls.source.read_bytes()).hexdigest()

    @classmethod
    def tearDownClass(cls):
        assert hashlib.sha256(cls.source.read_bytes()).hexdigest() == cls.original_hash
        assert cls.folder.resolve().parent == cls.parent.resolve()
        cls.temporary.cleanup()

    def setUp(self):
        shutil.copyfile(self.source, self.database)

    def assert_local_purchase_book(self, data, receipt_code):
        header = next(r for r in data["receipts"] if r["CODE"] == receipt_code)
        book = next(r for r in data["purchase_books"] if r["BASEDOCTYPE"] == 4 and int(r["BASEDOCCODE"]) == receipt_code)
        lines = [r for r in data["purchase_book_lines"] if r["DOCBOOKPURCHASECODE"] == book["CODE"]]
        self.assertTrue(lines)
        self.assertEqual(Decimal(book["AMOUNT"]), Decimal(header["AMOUNTACC"]))
        self.assertEqual(Decimal(book["AMOUNTWVAT"]), Decimal(header["AMOUNTWVAT"]))
        self.assertEqual(Decimal(book["AMOUNTVAT"]), Decimal(header["AMOUNTVAT"]))
        for line in lines:
            gross, net, vat = (Decimal(line[field]) for field in ("AMOUNT", "AMOUNTWVAT", "AMOUNTVAT"))
            self.assertEqual(gross, net + vat)
            self.assertGreaterEqual(net, 0)
            self.assertGreaterEqual(vat, 0)
        j = next(r for r in data["journal"] if r["DOCTYPE"] == 32 and int(r["DOCCODE"]) == book["CODE"])
        self.assertEqual(j["AMOUNTCC"], 0)
        self.assertEqual(Decimal(j["AMOUNT"]), Decimal(header["AMOUNTACC"]))
        self.assertEqual(Decimal(header["AMOUNT"]), Decimal(header["AMOUNTINTER"]))
        self.assertEqual(header["AMOUNTCC"], 1)

    def test_receipt_and_idempotency(self):
        before = snapshot(self.database)
        document = receipt()
        result = apply_plan(self.database, plan(document), "test-1")
        self.assertEqual(result["balance_delta_usd"], "12.34")
        after = snapshot(self.database)
        added = next(r for r in after["receipts"] if r["CODE"] == result["documents"][0]["code"])
        self.assertEqual(added["AMOUNTCC"], 1)
        self.assertEqual(added["AMOUNTINTER"], "12.34")
        self.assertEqual(added["ISENTRY"], 1)
        self.assertEqual(len(after["receipts"]), len(before["receipts"]) + 1)
        newcode = added["CODE"]
        stock = [r for r in after["stock_moves"] if r["DOCTYPE"] == 4 and int(r["DOCCODE"]) == newcode]
        self.assertEqual(len(stock), 1)
        self.assertEqual(Decimal(stock[0]["QTY"]), Decimal(2))
        book = next(r for r in after["purchase_books"] if r["BASEDOCTYPE"] == 4 and int(r["BASEDOCCODE"]) == newcode)
        self.assertEqual(book["ISENTRY"], 1)
        self.assert_local_purchase_book(after, newcode)
        replay = apply_plan(self.database, plan(document), "test-2")
        self.assertEqual(replay["documents"][0]["action"], "already_imported")
        self.assertEqual(replay["balance_delta_usd"], "0.00")
        self.assertEqual(len(snapshot(self.database)["receipts"]), len(after["receipts"]))

    def test_payment_is_outgoing_cash_usd(self):
        document = {"id": "payment", "kind": "payment", "status": "new", "selected": True,
            "source_number": "test-payment", "date": "2026-10-23", "contract_id": 14,
            "amount_usd": "10.00", "lines": []}
        result = apply_plan(self.database, plan(document), "test-pay")
        self.assertEqual(result["balance_delta_usd"], "-10.00")
        data = snapshot(self.database)
        added = next(r for r in data["cash_payments"] if r["CODE"] == result["documents"][0]["code"])
        self.assertEqual(added["AMOUNT"], "-10")
        self.assertEqual(added["AMOUNTINTER"], "-10")
        self.assertEqual(added["ACCLOCATIONCODE"], 3)
        self.assertEqual(added["AMOUNTCC"], 1)
        self.assertEqual(added["OPERTYPE"], 5)
        self.assertEqual(added["ISENTRY"], 1)
        cash = next(r for r in data["cash_journal"] if int(r["JORNALDOCCODE"]) == result["documents"][0]["journal_id"])
        self.assertEqual(Decimal(cash["EXPENDITURE"]), Decimal(10))

    def test_failure_rolls_back_all_documents(self):
        before = snapshot(self.database)
        good, bad = receipt("first"), receipt("second", product_id=99999999)
        with self.assertRaises(TNError):
            apply_plan(self.database, plan(good, bad), "test-rollback")
        after = snapshot(self.database)
        for field in ("receipts", "receipt_lines", "journal", "vendor_moves", "product_catalog"):
            self.assertEqual(after[field], before[field], field)

    def test_update_zero_receipt_preserves_existing_quantity(self):
        document = receipt("19540", "578.00", product_id=769)
        document.update(status="update", existing_id=296, existing_journal_id=1381,
                        date="2026-09-15", contract_id=22, expected_existing_amount_usd="0")
        document["lines"][0].update(existing_line_no=1, unit_price_usd="289.00")
        before = snapshot(self.database)
        oldline = next(r for r in before["receipt_lines"] if r["DOCORDMAINCODE"] == 296)
        result = apply_plan(self.database, plan(document, supplier=10), "test-update")
        self.assertEqual(result["balance_delta_usd"], "578.00")
        after = snapshot(self.database)
        newline = next(r for r in after["receipt_lines"] if r["DOCORDMAINCODE"] == 296)
        self.assertEqual(newline["QTY"], oldline["QTY"])
        self.assertEqual(newline["ORDPRODCODE"], oldline["ORDPRODCODE"])
        self.assertEqual(newline["AMOUNT"], "578")
        self.assert_local_purchase_book(after, 296)

    def test_create_product_and_complete_partial_receipt(self):
        document = receipt("18107", "798.39", product_id=766)
        document.update(status="update", existing_id=294, date="2026-08-28", contract_id=22,
                        expected_existing_amount_usd="0")
        document["lines"][0].update(quantity="5", amount_usd="795.06", existing_line_no=1)
        document["lines"].append({"id": "line2", "article": "TEST-BAT", "name": "Battery",
            "quantity": "2", "amount_usd": "3.33", "product_id": None, "unit_factor": "1",
            "create_product": {"code": "TEST-BAT-9V", "name": "Test Verbatim 9V 6LR61 battery",
                               "unit_id": 1, "vat_percent": 20}})
        result = apply_plan(self.database, plan(document, supplier=10), "test-partial")
        self.assertEqual(result["balance_delta_usd"], "798.39")
        self.assertEqual(len(result["created_products"]), 1)
        after = snapshot(self.database)
        lines = [r for r in after["receipt_lines"] if r["DOCORDMAINCODE"] == 294]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["QTY"], "5")
        self.assertEqual(lines[0]["ORDPRODCODE"], 1626)
        self.assertEqual(lines[1]["QTY"], "2")
        self.assertEqual(result["documents"][0]["date_preserved"], "2026-08-24")
        self.assert_local_purchase_book(after, 294)

    def test_duplicate_product_code_rejected(self):
        document = receipt("dup-code")
        document["lines"][0].update(product_id=None, create_product={"code": "PRO0369", "name": "Different test name"})
        with self.assertRaisesRegex(TNError, "Codul există"):
            apply_plan(self.database, plan(document), "test-dup")

    def test_update_existing_cash_payment(self):
        before = snapshot(self.database)
        old = next(r for r in before["cash_payments"] if r["CLIENTCODE"] == 7 and r["CLIENTCONTRACTCODE"] == 14 and r["AMOUNTCC"] == 1 and r["ACCLOCATIONCODE"] == 3)
        oldamount = abs(Decimal(old["AMOUNTINTER"]))
        document = {"id": "payment-update", "kind": "payment", "status": "update", "selected": True,
            "source_number": "test-existing-pay", "date": old["DOCDATE"], "contract_id": 14,
            "amount_usd": str(oldamount + 1), "expected_existing_amount_usd": str(oldamount),
            "existing_id": old["CODE"], "lines": []}
        result = apply_plan(self.database, plan(document), "test-update-pay")
        self.assertEqual(result["balance_delta_usd"], "-1.00")
        after = snapshot(self.database)
        changed = next(r for r in after["cash_payments"] if r["CODE"] == old["CODE"])
        self.assertEqual(Decimal(changed["AMOUNTINTER"]), -(oldamount + 1))

    def test_update_previously_imported_receipt_amount(self):
        document = receipt("editable-import")
        first = apply_plan(self.database, plan(document), "first-editable")
        doc_id = first["documents"][0]["code"]
        before = snapshot(self.database)
        oldline = next(r for r in before["receipt_lines"] if r["DOCORDMAINCODE"] == doc_id)
        document.update(status="update", existing_id=doc_id,
                        expected_existing_amount_usd="12.34", amount_usd="13.34")
        document["lines"][0].update(amount_usd="13.34", existing_line_no=1)
        result = apply_plan(self.database, plan(document), "second-editable")
        self.assertEqual(result["documents"][0]["action"], "updated")
        self.assertEqual(result["balance_delta_usd"], "1.00")
        after = snapshot(self.database)
        changed = next(r for r in after["receipt_lines"] if r["DOCORDMAINCODE"] == doc_id)
        self.assertEqual(changed["ORDPRODCODE"], oldline["ORDPRODCODE"])
        self.assertEqual(changed["QTY"], oldline["QTY"])
        self.assertEqual(Decimal(changed["AMOUNT"]), Decimal("13.34"))
        self.assert_local_purchase_book(after, doc_id)

    def test_purchase_book_keeps_vat_groups_in_local_currency(self):
        document = receipt("vat-groups", "15.34")
        document["lines"][0]["amount_usd"] = "12.34"
        document["lines"].append({"id": "zero-vat", "article": "ZERO-VAT", "quantity": "1",
            "amount_usd": "3.00", "product_id": None, "unit_factor": "1",
            "create_product": {"code": "TEST-ZERO-VAT", "name": "Test zero VAT goods", "vat_percent": 0}})
        result = apply_plan(self.database, plan(document), "test-vat-groups")
        data = snapshot(self.database)
        doc_id = result["documents"][0]["code"]
        self.assert_local_purchase_book(data, doc_id)
        book = next(r for r in data["purchase_books"] if r["BASEDOCTYPE"] == 4 and int(r["BASEDOCCODE"]) == doc_id)
        lines = [r for r in data["purchase_book_lines"] if r["DOCBOOKPURCHASECODE"] == book["CODE"]]
        self.assertEqual({Decimal(r["VATPERCENT"]) for r in lines}, {Decimal(0), Decimal(20)})


if __name__ == "__main__":
    unittest.main(verbosity=2)
