"""Read supplier statements and prepare a non-mutating USD import proposal.

No workbook totals, report dates, filenames or database document identifiers are
hard-coded. Amounts are Decimal-derived strings; workbook files are only read.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from itertools import combinations
from pathlib import Path
import io
import re
import sys
import unicodedata

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "analysis" / "tools" / "vendor"))
CENT = Decimal("0.01")
ZERO = Decimal(0)


class AnalysisError(ValueError):
    pass


def decimal(value):
    if value is None or value == "":
        return ZERO
    if isinstance(value, str):
        value = value.strip().replace("\xa0", "").replace(" ", "").replace(",", ".")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise AnalysisError("Valoare numerică invalidă în bilanț.") from exc
    if not result.is_finite():
        raise AnalysisError("Bilanțul conține o valoare numerică nevalidă.")
    return result


def money(value):
    return decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def amount(value):
    return format(money(value), ".2f")


def quantity(value):
    return format(decimal(value).normalize(), "f")


def _int(value, default=0):
    try:
        return int(decimal(value))
    except (AnalysisError, ValueError, TypeError):
        return default


def _flag(value):
    return str(value or "").strip().lower() in ("1", "t", "true", "yes")


def _date(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()[:10]
    text = str(value or "")
    match = re.search(r"\d{2}\.\d{2}\.\d{4}", text)
    if match:
        return datetime.strptime(match[0], "%d.%m.%Y").date().isoformat()
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError as exc:
        raise AnalysisError("Nu pot determina data documentului: " + text) from exc


def _text(value):
    return str(value or "").strip()


def _normalize(value):
    text = unicodedata.normalize("NFKD", str(value or "")).lower()
    return re.sub(r"[^a-zа-яё0-9]+", " ", text).strip()


def name_score(left, right):
    a, b = set(_normalize(left).split()), set(_normalize(right).split())
    a, b = {t for t in a if len(t) > 1}, {t for t in b if len(t) > 1}
    if not a or not b:
        return 0.0
    weight = lambda words: sum(2.5 if any(c.isdigit() for c in t) and any(c.isalpha() for c in t) else 1 for t in words)
    score = weight(a & b) / min(weight(a), weight(b))
    compact_left = re.sub(r"[^a-z0-9]", "", _normalize(left))
    for token in re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", str(right or "").lower()):
        compact = re.sub(r"[^a-z0-9]", "", token)
        if len(compact) >= 5 and any(c.isdigit() for c in compact) and any(c.isalpha() for c in compact) and not re.fullmatch(r"\d+(gb|tb|mb|mhz|hz|mm|va|w|v)", compact) and compact in compact_left:
            score = max(score, 0.85)
    return score


def _model_conflict(left, right):
    """Do not bless known different brands/models merely for matching money."""
    a, b = _normalize(left).split(), _normalize(right).split()
    brands = {"lenovo", "dell", "asus", "acer", "hp", "poly", "trust", "apc", "samsung"}
    ba, bb = set(a) & brands, set(b) & brands
    if ba and bb and ba.isdisjoint(bb):
        return True
    # The Poly headset models in these reports are different products.
    if "poly" in a and "poly" in b:
        ma = {x for x in a if re.fullmatch(r"32\d{2}", x)}
        mb = {x for x in b if re.fullmatch(r"32\d{2}", x)}
        if ma and mb and ma.isdisjoint(mb):
            return True
    return False


def _balance(left, right):
    # Some exports put a signed credit in I/M, others use an unsigned credit.
    return money(left) - abs(money(right))


def _extract_rows(path):
    path = Path(path)
    if path.suffix.lower() == ".xlsx":
        import openpyxl
        book = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            sheets = [(sheet.title, [(i, {j: c for j, c in enumerate(row, 1) if c is not None}) for i, row in enumerate(sheet.iter_rows(values_only=True), 1)]) for sheet in book]
        finally:
            book.close()
    else:
        import xlrd
        book = xlrd.open_workbook(str(path), on_demand=True, logfile=io.StringIO())
        try:
            sheets = []
            for sheet in book.sheets():
                rows = []
                for ri in range(sheet.nrows):
                    row = {}
                    for ci in range(sheet.ncols):
                        cell = sheet.cell(ri, ci)
                        if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                            continue
                        value = xlrd.xldate_as_datetime(cell.value, book.datemode) if cell.ctype == xlrd.XL_CELL_DATE else cell.value
                        row[ci + 1] = value
                    rows.append((ri + 1, row))
                sheets.append((sheet.name, rows))
        finally:
            book.release_resources()
    return sheets


def _allocate(total, weights):
    total = money(total)
    weights = [abs(decimal(w)) for w in weights]
    denominator = sum(weights, ZERO)
    if not weights or denominator == 0:
        raise AnalysisError("Documentul are linii fără valori pentru repartizarea sumei USD.")
    values, rest = [], total
    for i, weight in enumerate(weights):
        value = rest if i == len(weights) - 1 else (total * weight / denominator).quantize(CENT, rounding=ROUND_HALF_UP)
        values.append(value)
        rest -= value
    return values


def parse_rows(rows, sheet_name="Sheet1", filename="statement.xls", format_hint=None):
    """Parse extracted cells. Public to allow deterministic parser tests."""
    texts = "\n".join(str(v) for _, row in rows[:20] for v in row.values())
    report_format = format_hint or ("accent" if "Отчет по клиенту" in texts else "ultra" if "Акт сверки" in texts or "Дата нач:" in texts else None)
    if report_format not in ("accent", "ultra"):
        raise AnalysisError("Formatul nu este recunoscut. Încarcă un bilanț Ultra sau Accent cu documente și produse.")
    transactions, contracts = [], {}
    current, current_contract = None, "Основной" if report_format == "accent" else "Principal"
    opening, closing, period_start, period_end = None, None, None, None
    controls = []
    for rowno, v in rows:
        for value in v.values():
            if not isinstance(value, str):
                continue
            if report_format == "accent" and "за период" in value.lower():
                dates = re.findall(r"\d{2}\.\d{2}\.\d{4}", value)
                if len(dates) >= 2:
                    period_start, period_end = _date(dates[0]), _date(dates[1])
            if report_format == "ultra" and "Дата нач:" in value:
                period_start = _date(value)
            if report_format == "ultra" and "Дата кон:" in value:
                period_end = _date(value)
            if report_format == "ultra" and "Договор контрагента" in value:
                quoted = re.search(r'"([^"]+)"', value)
                if quoted:
                    current_contract = quoted[1]
        if report_format == "accent":
            label = _text(v.get(2))
            contract_match = re.search(r"Остаток на (начало|конец) по (.+?)\s+USD\s*$", label, re.I)
            if contract_match:
                direction, current_contract = contract_match[1].lower(), contract_match[2]
                contracts.setdefault(current_contract, {})["opening" if direction == "начало" else "closing"] = amount(v.get(12))
                current = None
            if "на начало суммарно" in label.lower():
                opening = money(v.get(12))
            if label.lower() == "остаток на конец":
                closing = money(v.get(12))
            if _text(v.get(1)).lower() == "остаток на начало" and 4 in v:
                controls.append(("opening", money(v[4])))
            if _text(v.get(1)).lower() == "остаток на конец" and 4 in v:
                controls.append(("closing", money(v[4])))
            text = _text(v.get(3))
            is_document = isinstance(v.get(1), (int, float)) and bool(text)
            if is_document:
                match = re.search(r"(.+?)\s+№\s*(\d+)\s+от\s+(\d{2}\.\d{2}\.\d{4})", text)
                types = {"Расход товара": "goods_receipt", "Возврат от покупателя": "goods_return", "Банк приход": "bank_payment", "Касса приход": "cash_payment"}
                if not match or match[1].strip() not in types:
                    raise AnalysisError(f"Operație necunoscută la rândul {rowno}: {text}")
                current = {"row": rowno, "document": text, "number": match[2], "date": _date(v.get(2) or match[3]), "kind": types[match[1].strip()], "contract": current_contract, "currency": "USD", "amount_signed": amount(v.get(11)), "running_balance": amount(v.get(12)), "receipt_mdl": amount(v.get(10)), "payment_or_return_mdl": amount(v.get(9)), "remarks": _text(v.get(7)), "products": []}
                transactions.append(current)
            elif current and v.get(2) and v.get(3) and isinstance(v.get(9), (int, float)):
                is_return = current["kind"] == "goods_return"
                current["products"].append({"row": rowno, "article": _text(v[2]), "name": _text(v[3]), "qty": quantity(v[9]), "price": str(v.get(10) or 0), "currency": "MDL" if is_return else "USD", "amount": amount(v.get(11)), "amount_mdl": amount(v.get(11) if is_return else v.get(15))})
        else:
            text = _text(v.get(1))
            prefixes = ("Расходная накладная", "Платежное поручение", "Возврат товаров")
            if text.startswith(prefixes):
                match = re.search(r"(\d+)\s+от\s+(\d{2}\.\d{2}\.\d{4})(?:\s+(\d{1,2}:\d{2}:\d{2}))?", text)
                if not match:
                    raise AnalysisError(f"Număr sau dată lipsă la rândul {rowno}.")
                kind = "goods_receipt" if text.startswith(prefixes[0]) else "bank_payment" if text.startswith(prefixes[1]) else "goods_return"
                current = {"row": rowno, "document": text, "number": match[1], "date": _date(match[2]), "kind": kind, "contract": current_contract, "currency": "USD", "amount_signed": amount(money(v.get(10)) - money(v.get(11))), "running_balance": amount(_balance(v.get(12), v.get(13))), "opening_balance": amount(_balance(v.get(8), v.get(9))), "remarks": _text(v.get(6)), "products": []}
                transactions.append(current)
            elif current and text.isdigit() and v.get(4) and isinstance(v.get(8), (int, float)):
                current["products"].append({"row": rowno, "article": text, "name": _text(v[4]), "qty": quantity(v[8]), "price": str(v.get(9) or 0), "amount": amount(v.get(10)), "currency": "USD"})
            elif not transactions and text and isinstance(v.get(10), (int, float)) and isinstance(v.get(11), (int, float)) and any(isinstance(v.get(col), (int, float)) for col in (8, 9, 12, 13)):
                row_open, row_close = _balance(v.get(8), v.get(9)), _balance(v.get(12), v.get(13))
                if opening is None:
                    opening, closing = row_open, row_close
                elif opening != row_open or closing != row_close:
                    raise AnalysisError("Totalurile de control repetate ale bilanțului nu coincid.")
    if not transactions:
        raise AnalysisError("Bilanțul nu conține documente recunoscute.")
    if opening is None:
        opening = next((value for name, value in controls if name == "opening"), None)
    if closing is None:
        closing = next((value for name, value in controls if name == "closing"), None)
    if opening is None or closing is None:
        raise AnalysisError("Soldul inițial sau final nu este identificat în bilanț.")
    for name, value in controls:
        if value != (opening if name == "opening" else closing):
            raise AnalysisError("Totalurile bilanțului diferă de soldurile din tabel.")
    if not period_start or not period_end:
        raise AnalysisError("Perioada bilanțului nu poate fi identificată.")
    grouped = defaultdict(list)
    seen = set()
    for transaction in transactions:
        if not period_start <= transaction["date"] <= period_end:
            raise AnalysisError(f"Documentul din rândul {transaction['row']} este în afara perioadei.")
        key = (transaction["contract"], transaction["kind"], transaction["number"], transaction["date"])
        if key in seen:
            raise AnalysisError(f"Document sursă repetat la rândul {transaction['row']}.")
        seen.add(key)
        grouped[transaction["contract"]].append(transaction)
        kind, signed = transaction["kind"], money(transaction["amount_signed"])
        if signed == 0 or (kind == "goods_receipt" and signed < 0) or (kind != "goods_receipt" and signed > 0):
            raise AnalysisError(f"Semnul sumei este neașteptat la rândul {transaction['row']}.")
        products = transaction["products"]
        if kind.startswith("goods_"):
            if not products or any(decimal(p["qty"]) <= 0 for p in products):
                raise AnalysisError(f"Produse sau cantități lipsă la documentul din rândul {transaction['row']}.")
            local_return = kind == "goods_return" and report_format == "accent"
            expected = abs(money(transaction["payment_or_return_mdl"])) if local_return else abs(signed)
            if sum((money(p["amount"]) for p in products), ZERO) != expected:
                raise AnalysisError(f"Suma produselor nu corespunde documentului din rândul {transaction['row']}.")
            usd_values = _allocate(abs(signed), [p["amount"] for p in products]) if local_return else [abs(money(p["amount"])) for p in products]
            for product, usd in zip(products, usd_values):
                product["amount_usd"] = amount(usd)
                product["unit_price_usd"] = format((usd / decimal(product["qty"])).quantize(Decimal("0.000000000001")), "f")
    if len(grouped) == 1 and not contracts:
        contract = next(iter(grouped))
        contracts[contract] = {"opening": amount(opening), "closing": amount(closing)}
    for contract, records in grouped.items():
        contract_control = contracts.get(contract)
        if not contract_control or "opening" not in contract_control:
            raise AnalysisError("Soldul inițial pe contract lipsește: " + contract)
        running = money(contract_control["opening"])
        for transaction in records:
            if "opening_balance" in transaction and running != money(transaction["opening_balance"]):
                raise AnalysisError(f"Soldul de pornire al documentului nu coincide la rândul {transaction['row']}.")
            running += money(transaction["amount_signed"])
            if running != money(transaction["running_balance"]):
                raise AnalysisError(f"Soldul intermediar nu se închide la rândul {transaction['row']}.")
        if "closing" in contract_control and running != money(contract_control["closing"]):
            raise AnalysisError("Soldul final pe contract nu se închide: " + contract)
        contract_control["closing"] = amount(running)
    if sum((money(c["opening"]) for c in contracts.values()), ZERO) != opening or sum((money(c["closing"]) for c in contracts.values()), ZERO) != closing:
        raise AnalysisError("Soldurile pe contracte nu corespund totalului bilanțului.")
    if opening + sum((money(t["amount_signed"]) for t in transactions), ZERO) != closing:
        raise AnalysisError("Soldul final nu rezultă din soldul inițial și documente.")
    return {"name": filename, "format": report_format, "sheet_name": sheet_name, "transactions": transactions,
            "summary": {"currency": "USD", "period_start": period_start, "period_end": period_end, "opening": amount(opening), "closing": amount(closing), "contracts": [{"name": name, **values} for name, values in contracts.items()]}}


def parse_statement(path):
    path = Path(path)
    sheets = _extract_rows(path)
    for sheet_name, rows in sheets:
        first_text = " ".join(str(v) for _, row in rows[:20] for v in row.values())
        if any(text in first_text for text in ("Отчет по клиенту", "Акт сверки", "Дата нач:")):
            result = parse_rows(rows, sheet_name, path.name)
            result["sha256"] = sha256(path.read_bytes()).hexdigest()
            return result
    raise AnalysisError("Nu am găsit o foaie de bilanț Ultra sau Accent în fișier.")


def _db_documents(snapshot):
    lines = {"receipts": defaultdict(list), "returns": defaultdict(list)}
    for table, line_table, foreign in (("receipts", "receipt_lines", "DOCORDMAINCODE"), ("returns", "return_lines", "DOCRETURNORDMAINCODE")):
        for line in snapshot.get(line_table, []):
            lines[table][_int(line[foreign])].append(line)
    journals = {(_int(j["DOCTYPE"]), _int(j["DOCCODE"])): j for j in snapshot.get("journal", [])}
    docs = []
    for table, kind, party_field, contract_field, doctype in (("receipts", "goods_receipt", "VENDORCODE", "VENDORCONTRACTCODE", 4), ("returns", "goods_return", "VENDORCODE", "VENDORCONTRACTCODE", 8), ("cash_payments", "payment", "CLIENTCODE", "CLIENTCONTRACTCODE", 14), ("bank_payments", "payment", "CLIENTCODE", "CLIENTCONTRACTCODE", 16)):
        for raw in snapshot.get(table, []):
            if not _flag(raw.get("ISENTRY")):
                continue
            code = _int(raw["CODE"])
            journal = journals.get((doctype, code), {})
            value = money(raw.get("AMOUNTINTER", raw.get("AMOUNT")))
            if kind == "goods_return":
                value = -abs(value)
            elif kind == "payment":
                if value >= 0 or _int(raw.get("OPERTYPE")) not in (2, 5):
                    continue
            else:
                value = abs(value)
            docs.append({"id": f"{table}:{code}", "table": table, "code": code, "kind": kind, "date": _date(raw["DOCDATE"]), "party": _int(raw[party_field]), "contract": _int(raw.get(contract_field)), "amount": amount(value), "amount_mdl": raw.get("AMOUNTMAINCC"), "currency_code": _int(raw.get("AMOUNTCC")), "journal_code": _int(journal.get("CODE")) or None, "internal_document_number": journal.get("DOCNUM"), "note": journal.get("NOTE") or "", "lines": lines.get(table, {}).get(code, []), "raw": raw})
    return docs


def _product_score(source, database):
    if not source["products"] or not database["lines"]:
        return 1.0 if not source["products"] and not database["lines"] else 0.0
    best = []
    for product in source["products"]:
        scores = []
        for line in database["lines"]:
            name = name_score(product["name"], line.get("PRODUCT_NAME", ""))
            qty = decimal(product["qty"]) == decimal(line["QTY"])
            sums = money(product["amount_usd"]) == money(line["AMOUNT"])
            scores.append(name * (0.5 + 0.25 * qty + 0.25 * sums))
        best.append(max(scores, default=0))
    return sum(best) / len(best)


def _contracts(snapshot):
    return snapshot.get("all_contracts") or snapshot.get("contracts") or []


def _select_party(file, snapshot, docs, supplier_id):
    parties = snapshot.get("all_partners") or snapshot.get("partners") or []
    if isinstance(parties, dict):
        parties = list(parties.values())
    available = {_int(c["CLIENTCODE"]) for c in _contracts(snapshot)}
    if supplier_id:
        chosen = _int(supplier_id)
        if chosen not in available:
            raise AnalysisError("Furnizorul selectat nu are contracte în TN.")
    else:
        scored = []
        for party in available:
            candidates = [d for d in docs if d["party"] == party]
            score = ZERO
            for transaction in file["transactions"]:
                kind = "payment" if "payment" in transaction["kind"] else transaction["kind"]
                same = [d for d in candidates if d["kind"] == kind and d["date"] == transaction["date"] and money(d["amount"]) == money(transaction["amount_signed"])]
                if same:
                    score += Decimal(str(max(_product_score(transaction, d) for d in same))) + 1
            scored.append((score, party))
        scored.sort(reverse=True)
        if not scored or scored[0][0] < 2 or (len(scored) > 1 and scored[0][0] == scored[1][0]):
            raise AnalysisError("Furnizorul nu poate fi identificat sigur. Selectează Ultra sau Accent la încărcare.")
        chosen = scored[0][1]
    partner = next((p for p in parties if _int(p.get("CODE", p.get("id"))) == chosen), {})
    name = partner.get("IDENTIFICATION") or partner.get("NAME") or partner.get("name") or next((str(c.get("CLIENTNAME")) for c in _contracts(snapshot) if _int(c["CLIENTCODE"]) == chosen and c.get("CLIENTNAME")), None)
    return {"id": chosen, "name": name or f"Furnizor TN {chosen}", "base_contract_id": _int(partner.get("BASECONTRACTCODE")) or None}


def _contract_map(file, snapshot, party):
    contracts = [c for c in _contracts(snapshot) if _int(c["CLIENTCODE"]) == party["id"] and not _flag(c.get("ISCLOSED"))]
    if not contracts:
        raise AnalysisError("Furnizorul nu are contracte active.")
    base = next((c for c in contracts if _int(c["CODE"]) == party.get("base_contract_id")), None)
    if base is None:
        base = next((c for c in contracts if _normalize(c.get("NAME")) in ("transfer", "основной", "principal")), contracts[0])
    mapping = {}
    for source_contract in (c["name"] for c in file["summary"]["contracts"]):
        normalized = _normalize(source_contract)
        exact = next((c for c in contracts if _normalize(c.get("NAME")) == normalized), None)
        if exact:
            target = exact
        elif normalized in ("залог", "cash", "numerar"):
            target = next((c for c in contracts if _normalize(c.get("NAME")) in ("cash", "numerar", "залог")), None)
            if target is None:
                raise AnalysisError("Contractul pentru «Залог»/numerar nu este identificat în TN.")
        else:
            target = base
        if _int(target.get("BASECC")) != 1:
            raise AnalysisError("Contractul selectat nu este în USD. Aplicația folosește contracte în dolari.")
        mapping[source_contract] = _int(target["CODE"])
    return mapping


def document_import_key(supplier_id, kind, number, day, contract_id):
    return sha256(f"{supplier_id}|{kind}|{number}|{day}|{contract_id}".encode("utf-8")).hexdigest()[:24]


def _match(file, party, contractmap, docs):
    source = file["transactions"]
    relevant = [d for d in docs if d["party"] == party and file["summary"]["period_start"] <= d["date"] <= file["summary"]["period_end"] and d["contract"] in set(contractmap.values())]
    used, links, partial, reviews = set(), {}, {}, {}
    kind = lambda s: "payment" if "payment" in s["kind"] else s["kind"]
    canonical = lambda s: "receipt" if s["kind"] == "goods_receipt" else "return" if s["kind"] == "goods_return" else "payment"
    # Explicit app import markers are stronger than heuristic historical matching.
    for transaction in source:
        key = document_import_key(party, canonical(transaction), transaction["number"], transaction["date"], contractmap[transaction["contract"]])
        candidates = [d for d in relevant if f"TNM:{key}" in d["note"]]
        if len(candidates) > 1:
            raise AnalysisError("Registrul de import conține mai multe documente cu aceeași cheie.")
        if candidates:
            candidate = candidates[0]
            if money(candidate["amount"]) == money(transaction["amount_signed"]):
                links[transaction["row"]] = candidate
            else:
                reviews[transaction["row"]] = candidate
            used.add(candidate["id"])
    def score(s, d):
        gap = abs((date.fromisoformat(d["date"]) - date.fromisoformat(s["date"])).days)
        return 100 * (gap == 0) + 40 * _product_score(s, d) - min(gap, 90)
    for transaction in source:
        if transaction["row"] in links or transaction["row"] in reviews:
            continue
        candidates = [d for d in relevant if d["id"] not in used and d["kind"] == kind(transaction) and d["contract"] == contractmap[transaction["contract"]] and money(d["amount"]) == money(transaction["amount_signed"]) and d["date"] == transaction["date"]]
        candidates.sort(key=lambda d: score(transaction, d), reverse=True)
        if candidates:
            links[transaction["row"]] = candidates[0]
            used.add(candidates[0]["id"])
    groups = []
    for database in relevant:
        if database["id"] in used or database["kind"] != "goods_receipt" or money(database["amount"]) == 0:
            continue
        candidates = [s for s in source if s["row"] not in links and s["row"] not in reviews and kind(s) == "goods_receipt" and s["date"] == database["date"] and contractmap[s["contract"]] == database["contract"]]
        # Keep exponential group search bounded even for very large reports.
        if len(candidates) > 18:
            for transaction in candidates:
                if _product_score(transaction, database) >= .6:
                    reviews[transaction["row"]] = database
            if any(d is database for d in reviews.values()):
                used.add(database["id"])
            continue
        found = []
        for size in range(2, min(len(candidates), 6) + 1):
            for group in combinations(candidates, size):
                if sum((money(s["amount_signed"]) for s in group), ZERO) != money(database["amount"]):
                    continue
                combined = {"products": [p for s in group for p in s["products"]]}
                if _product_score(combined, database) >= 0.6:
                    found.append(group)
        if len(found) == 1:
            for transaction in found[0]:
                links[transaction["row"]] = database
            used.add(database["id"])
            groups.append({"source_rows": [s["row"] for s in found[0]], "database_id": database["code"], "source_numbers": [s["number"] for s in found[0]]})
        elif len(found) > 1:
            for transaction in {s["row"]: s for group in found for s in group}.values():
                reviews[transaction["row"]] = database
            used.add(database["id"])
    for transaction in source:
        if transaction["row"] in links or transaction["row"] in reviews:
            continue
        candidates = [d for d in relevant if d["id"] not in used and d["kind"] == kind(transaction) and d["contract"] == contractmap[transaction["contract"]] and money(d["amount"]) == money(transaction["amount_signed"])]
        candidates.sort(key=lambda d: score(transaction, d), reverse=True)
        if not candidates:
            continue
        candidate = candidates[0]
        gap = abs((date.fromisoformat(candidate["date"]) - date.fromisoformat(transaction["date"])).days)
        ambiguous = len(candidates) > 1 and abs(score(transaction, candidates[0]) - score(transaction, candidates[1])) < 10
        if ambiguous or gap > 31 and _product_score(transaction, candidate) < 0.7:
            continue
        links[transaction["row"]] = candidate
        used.add(candidate["id"])
    for transaction in source:
        if transaction["row"] in links or transaction["row"] in reviews or kind(transaction) != "goods_receipt":
            continue
        candidates = []
        for database in relevant:
            if database["id"] in used or database["kind"] != "goods_receipt" or database["contract"] != contractmap[transaction["contract"]]:
                continue
            gap = abs((date.fromisoformat(database["date"]) - date.fromisoformat(transaction["date"])).days)
            supported = [p for p in transaction["products"] if any(decimal(p["qty"]) == decimal(line["QTY"]) and name_score(p["name"], line.get("PRODUCT_NAME")) >= .65 and not _model_conflict(p["name"], line.get("PRODUCT_NAME")) for line in database["lines"])]
            if gap <= 7 and supported:
                candidates.append((len(supported), -gap, database))
        candidates.sort(key=lambda candidate: candidate[:2], reverse=True)
        if len(candidates) == 1:
            candidate = candidates[0][2]
            if money(candidate["amount"]) == 0:
                partial[transaction["row"]] = candidate
            else:
                reviews[transaction["row"]] = candidate
            used.add(candidate["id"])
    return links, partial, reviews, groups, [d for d in relevant if d["id"] not in used]


def _line_association(product, database):
    ranked = []
    for line in database.get("lines", []):
        ns = name_score(product["name"], line.get("PRODUCT_NAME"))
        qty = decimal(product["qty"]) == decimal(line["QTY"])
        sums = money(product["amount_usd"]) == money(line["AMOUNT"])
        ranked.append((ns + .5 * qty + .5 * sums, ns, line, qty, sums))
    ranked.sort(key=lambda item: item[0], reverse=True)
    if not ranked:
        return None
    _, ns, line, qty, sums = ranked[0]
    conflict = _model_conflict(product["name"], line.get("PRODUCT_NAME"))
    factor = decimal(line["QTY"]) / decimal(product["qty"])
    roll = factor == 305 and "305" in product["name"]
    supported = ns >= .5 and not conflict and (qty or roll)
    return {"product_id": _int(line["HARDCODE"]), "line_no": _int(line["LINENUM"]), "unit_factor": quantity(factor if roll else 1), "supported": supported, "score": ns, "same_amount": sums, "line": line}


def _catalog_candidates(product, catalog):
    ranked = []
    for local in catalog:
        if _flag(local.get("ISFOLDER")) or _flag(local.get("DISABLED")):
            continue
        if _model_conflict(product["name"], local.get("NAME")):
            continue
        score = name_score(product["name"], local.get("NAME"))
        fields = [local.get(k) for k in ("PRODUCTCODE", "VENDORPRODCODE", "ARTICUL", "ATRICUL", "PARTNUMBER")]
        if any(_text(value).lower() == product["article"].lower() for value in fields if value):
            score += 2
        if score >= .25:
            ranked.append({"product_id": _int(local["CODE"]), "code": local.get("PRODUCTCODE") or "", "name": local.get("NAME") or "", "score": round(score, 3)})
    ranked.sort(key=lambda item: (-item["score"], item["code"]))
    return ranked[:6]


def _mapping(saved, supplier_id, article):
    if not saved:
        return None
    if isinstance(saved, list):
        return next((m for m in saved if _int(m.get("supplier_id"), supplier_id) == supplier_id and str(m.get("article", m.get("supplier_article", ""))) == article), None)
    return saved.get(f"{supplier_id}:{article}") or saved.get(article)


def _mapping_matches_product(mapped, product):
    if not product:
        return False
    # A file replaced at the same path may reuse numeric HARD codes. Scoped
    # links also carry the local product identity to detect that replacement.
    if "product_code" in mapped:
        code = _text(mapped.get("product_code"))
        if code:
            return code.casefold() == _text(product.get("PRODUCTCODE")).casefold()
        return bool(_text(mapped.get("product_name"))) and _text(mapped["product_name"]).casefold() == _text(product.get("NAME")).casefold()
    return True


def summarize_documents(documents, current_balance_usd, expected_balance_usd):
    counts = Counter(document["status"] for document in documents)
    selected = [d for d in documents if d.get("selected") and d["status"] in ("new", "update")]
    new_receipts = sum((money(d["amount_usd"]) for d in selected if d["status"] == "new" and d["kind"] == "receipt"), ZERO)
    new_payments = sum((money(d["amount_usd"]) for d in selected if d["status"] == "new" and d["kind"] == "payment"), ZERO)
    new_returns = sum((money(d["amount_usd"]) for d in selected if d["status"] == "new" and d["kind"] == "return"), ZERO)
    updates = sum(((money(d["amount_usd"]) - money(d.get("existing_amount_usd"))) * (-1 if d["kind"] in ("payment", "return") else 1) for d in selected if d["status"] == "update"), ZERO)
    projected = money(current_balance_usd) + new_receipts - new_payments - new_returns + updates
    return {"current_balance_usd": amount(current_balance_usd), "expected_balance_usd": amount(expected_balance_usd), "projected_balance_usd": amount(projected), "projected_difference_usd": amount(projected - money(expected_balance_usd)), "counts": {key: counts[key] for key in ("new", "update", "matched", "review")}, "new_receipts_usd": amount(new_receipts), "new_payments_usd": amount(new_payments), "new_returns_usd": amount(new_returns), "updates_delta_usd": amount(updates), "selected_count": len(selected), "unmapped_selected_lines": sum(not line.get("product_id") and not line.get("create_product") for document in selected if document["kind"] in ("receipt", "return") for line in document["lines"])}


def analyze_statement(file_path, snapshot, supplier_id=None, saved_mappings=None):
    file = parse_statement(file_path)
    dbdocs = _db_documents(snapshot)
    party = _select_party(file, snapshot, dbdocs, supplier_id)
    contractmap = _contract_map(file, snapshot, party)
    matched, partial, reviews, consolidated, extras = _match(file, party["id"], contractmap, dbdocs)
    catalog = snapshot.get("product_catalog") or snapshot.get("products") or []
    valid_products = {_int(p["CODE"]): p for p in catalog if not _flag(p.get("ISFOLDER"))}
    # Harvest associations only from this supplier's historical matching records.
    history = defaultdict(list)
    associations, grouped_lines = {}, defaultdict(list)
    for transaction in file["transactions"]:
        database = matched.get(transaction["row"])
        if database:
            for product in transaction["products"]:
                association = _line_association(product, database)
                associations[(transaction["row"], product["row"])] = association
                if association:
                    grouped_lines[(database["id"], association["line_no"])].append((product, association))
    for records in grouped_lines.values():
        if len(records) > 1:
            line = records[0][1]["line"]
            if all(a["score"] >= .5 and not _model_conflict(p["name"], line.get("PRODUCT_NAME")) for p, a in records) and sum((decimal(p["qty"]) for p, _ in records), ZERO) == decimal(line["QTY"]) and sum((money(p["amount_usd"]) for p, _ in records), ZERO) == money(line["AMOUNT"]):
                for _, association in records:
                    association["supported"] = True
                    association["unit_factor"] = "1"
    for transaction in file["transactions"]:
        for product in transaction["products"]:
            association = associations.get((transaction["row"], product["row"]))
            if association and association["supported"]:
                history[product["article"]].append(association)
    documents, warnings, candidate_cache = [], [], {}
    for transaction in file["transactions"]:
        row = transaction["row"]
        status = "matched" if row in matched else "update" if row in partial else "review" if row in reviews else "new"
        database = matched.get(row) or partial.get(row) or reviews.get(row)
        canonical_kind = "receipt" if transaction["kind"] == "goods_receipt" else "return" if transaction["kind"] == "goods_return" else "payment"
        contract_id = contractmap[transaction["contract"]]
        key = document_import_key(party["id"], canonical_kind, transaction["number"], transaction["date"], contract_id)
        notes = []
        if row in partial:
            notes.append("Intrare existentă fără valoare: se completează prețurile și liniile lipsă, fără dublarea mărfii.")
        if row in reviews:
            notes.append("Posibil document existent cu altă sumă. Verifică înainte de a alege redactarea.")
        if database and database["date"] != transaction["date"]:
            notes.append(f"Data TN este {database['date']}; data sursei este {transaction['date']}. Data recepției existente se păstrează implicit.")
        if canonical_kind == "payment":
            notes.append("Plată în USD din Casa USD.")
        if status == "new" and canonical_kind == "return":
            notes.append("Retur nou: necesită verificarea loturilor/stocului și este exclus implicit din import.")
        lines = []
        for product in transaction["products"]:
            association = associations.get((row, product["row"])) or (_line_association(product, database) if database else None)
            mapped = _mapping(saved_mappings, party["id"], product["article"])
            local_id, factor, confidence = None, "1", "unmapped"
            if isinstance(mapped, (int, str)):
                mapped = {"product_id": _int(mapped)}
            if mapped and _mapping_matches_product(mapped, valid_products.get(_int(mapped.get("product_id", mapped.get("hardcode"))))):
                local_id = _int(mapped.get("product_id", mapped.get("hardcode")))
                factor, confidence = quantity(mapped.get("unit_factor", 1)), "manual"
            elif association and association["supported"]:
                local_id, factor, confidence = association["product_id"], association["unit_factor"], "history"
            else:
                historical_links = history.get(product["article"], [])
                codes = {a["product_id"] for a in historical_links}
                factors = {a["unit_factor"] for a in historical_links}
                if len(codes) == 1 and len(factors) == 1:
                    local_id, factor, confidence = next(iter(codes)), next(iter(factors)), "history"
            candidate_key = (product["article"], product["name"])
            if candidate_key not in candidate_cache:
                candidate_cache[candidate_key] = _catalog_candidates(product, catalog)
            candidates = [dict(candidate) for candidate in candidate_cache[candidate_key]]
            if confidence == "unmapped" and candidates:
                confidence = "suggested"
            if association and not association["supported"]:
                notes.append(f"Produs de verificat: {product['article']} — {product['name']} față de {association['line'].get('PRODUCT_NAME', '')} în TN.")
            existing_line_no = association["line_no"] if association and association["supported"] and local_id == association["product_id"] else None
            lines.append({"id": f"src-line-{product['row']}", "article": product["article"], "name": product["name"], "quantity": product["qty"], "amount_usd": product["amount_usd"], "unit_price_usd": product["unit_price_usd"], "product_id": local_id, "unit_factor": factor, "mapping_confidence": confidence, "existing_line_no": existing_line_no, "create_product": None, "candidates": candidates, "source_row": product["row"]})
        documents.append({"id": f"src-row-{row}", "source_key": key, "import_key": key, "kind": canonical_kind, "source_kind": transaction["kind"], "status": status, "source_number": transaction["number"], "source_row": row, "date": transaction["date"], "contract_id": contract_id, "contract_name": transaction["contract"], "amount_usd": amount(abs(money(transaction["amount_signed"]))), "selected": status in ("new", "update") and canonical_kind != "return", "existing_id": database["code"] if database else None, "existing_journal_id": database["journal_code"] if database else None, "existing_date": database["date"] if database else None, "existing_amount_usd": amount(abs(money(database["amount"]))) if database else None, "existing_document_number": database["internal_document_number"] if database else None, "notes": list(dict.fromkeys(notes)), "lines": lines, "preserve_existing_date": bool(database and database["date"] != transaction["date"]), "source_running_balance_usd": transaction["running_balance"]})
    included = set(contractmap.values())
    def ledger(cutoff):
        return -sum((money(m.get("AMOUNTINTER")) for table in ("vendor_moves", "customer_moves") for m in snapshot.get(table, []) if _int(m.get("ORGCODE"), 1) == 1 and _int(m.get("CONTRACTCODE")) in included and _date(m["ACTDATE"]) <= cutoff and not _flag(m.get("DISABLED"))), ZERO)
    current = ledger(file["summary"]["period_end"])
    opening_db = ledger((date.fromisoformat(file["summary"]["period_start"]) - timedelta(days=1)).isoformat())
    if opening_db != money(file["summary"]["opening"]):
        warnings.append({"level": "warning", "message": f"Sold inițial TN {amount(opening_db)} USD, sursă {file['summary']['opening']} USD. Diferența trebuie analizată înainte de import."})
    if consolidated:
        warnings.append({"level": "info", "message": f"{len(consolidated)} grupuri de facturi sunt deja reunite în intrări TN; acestea nu se importă din nou."})
    discrepancy_count = sum(any("Produs de verificat:" in note for note in d["notes"]) for d in documents)
    if discrepancy_count:
        warnings.append({"level": "warning", "message": f"{discrepancy_count} documente regăsite financiar au produse de verificat. Sumele egale nu confirmă identitatea produsului."})
    if extras:
        warnings.append({"level": "info", "message": f"{len(extras)} documente TN din perioadă nu au corespondent în sursă; nu sunt eliminate automat."})
    source = {"filename": file["name"], "sha256": file["sha256"], "format": file["format"], "sheet_name": file["sheet_name"], "period_start": file["summary"]["period_start"], "period_end": file["summary"]["period_end"], "opening_usd": file["summary"]["opening"], "closing_usd": file["summary"]["closing"], "contracts": file["summary"]["contracts"]}
    summary = summarize_documents(documents, current, source["closing_usd"])
    summary["database_opening_usd"] = amount(opening_db)
    summary["source_document_count"] = len(documents)
    return {"supplier": {"id": party["id"], "name": party["name"]}, "source": source, "summary": summary, "documents": documents, "warnings": warnings, "contract_map": contractmap, "consolidated_documents": consolidated, "extra_database_documents": [{k: d[k] for k in ("id", "code", "date", "kind", "amount", "contract")} for d in extras], "cash_account_id": 3, "stock_id": 1, "org_id": 1, "currency": "USD"}
