"""32-bit Firebird helper. JSON stdin/stdout; all business writes are atomic."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
WORKSPACE = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(WORKSPACE / "analysis" / "tools" / "vendor"))
import fdb
from catalog import catalog_revision

CENT = Decimal("0.01")
ZERO = Decimal(0)


class ValidationError(ValueError):
    pass


def encode(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (dt.date, dt.time, dt.datetime)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("cp1251", errors="replace")
    raise TypeError(type(value).__name__)


def money(value, label="Sumă"):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValidationError(label + " invalidă.")
    if not number.is_finite() or abs(number) > Decimal("99999999999.99"):
        raise ValidationError(label + " în afara limitelor TN.")
    return number.quantize(CENT, rounding=ROUND_HALF_UP)


def quantity(value, label="Cantitate"):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValidationError(label + " invalidă.")
    if not number.is_finite() or number <= 0 or number > Decimal("999999999"):
        raise ValidationError(label + " trebuie să fie pozitivă.")
    if number != number.quantize(Decimal("0.001")):
        raise ValidationError(label + " acceptă maximum trei zecimale în TN.")
    return number


def sql(connection, statement, args=()):
    cursor = connection.cursor()
    cursor.execute(statement, args)
    if not cursor.description:
        return []
    names = [part[0].strip() for part in cursor.description]
    return [{name: value.read() if hasattr(value, "read") else value for name, value in zip(names, row)}
            for row in cursor]


def one(connection, statement, args=()):
    rows = sql(connection, statement, args)
    return rows[0] if rows else None


def connect(path, readonly=False, allow_source_write=False, server_connection=None):
    database = Path(path).resolve()
    if not database.is_file() or database.suffix.lower() not in (".gdb", ".fdb"):
        raise ValidationError("Selectează o bază TN locală existentă, .GDB sau .FDB.")
    source = (WORKSPACE / "Data" / "TN.GDB").resolve()
    analysis_source = (WORKSPACE / "analysis" / "data" / "TN-analysis.GDB").resolve()
    if not readonly and (database == analysis_source or (database == source and not allow_source_write)):
        raise ValidationError("Această bază este sursa protejată a analizei. Importul se execută pe copia de lucru.")
    engine = WORKSPACE / "analysis" / "engine" / "fb25-x86"
    if server_connection is not None:
        descriptor = server_connection
        if not isinstance(descriptor, dict) or descriptor.get("mode") != "server" or Path(descriptor.get("database_path", "")).resolve() != database:
            raise ValidationError("Conexiunea Firebird de server nu corespunde bazei selectate.")
        host = descriptor.get("host", "")
        port = descriptor.get("port")
        if not isinstance(host, str) or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", host) or isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValidationError("Serverul sau portul Firebird nu este valid.")
        target = descriptor.get("database", "")
        if not isinstance(target, str) or not target or any(ord(c) < 32 for c in target) or not descriptor.get("user") or not descriptor.get("password"):
            raise ValidationError("Aliasul și datele de acces Firebird trebuie configurate pe server.")
        library = Path(descriptor.get("client_library", ""))
        if not library.is_file() or library.suffix.lower() != ".dll":
            raise ValidationError("Biblioteca Firebird 32-bit compatibilă nu a fost găsită.")
        # A host-prefixed DSN always uses the service, never the embedded database.
        connection_options = dict(dsn=f"{host}/{port}:{target}", user=descriptor["user"], password=descriptor["password"], charset="WIN1251")
    else:
        library = engine / "fbembed.dll"
        connection_options = dict(database=str(database), user="SYSDBA", password="", charset="WIN1251")
    global _DLL_DIRECTORY
    _DLL_DIRECTORY = os.add_dll_directory(str(library.parent))
    os.environ["FIREBIRD"] = str(engine)
    fdb.load_api(str(library))
    connection = fdb.connect(**connection_options)
    if server_connection is not None:
        try:
            actual_database = connection.database_name
            if not isinstance(actual_database, str) or os.path.normcase(os.path.normpath(actual_database)) != os.path.normcase(str(database)):
                raise ValidationError("Aliasul Firebird nu indică baza TN selectată. Conexiunea a fost închisă înainte de citirea sau modificarea documentelor.")
        except BaseException:
            connection.close()
            raise
    connection.default_tpb = (fdb.isc_tpb_read if readonly else fdb.isc_tpb_write,
        fdb.isc_tpb_read_committed, fdb.isc_tpb_rec_version, fdb.isc_tpb_nowait)
    return connection


SNAPSHOT_QUERIES = {
    "organizations": "SELECT CODE,NAME,LOCALCURRENCYCODE,MAINCURRENCY,PROTECTTODATE FROM ORGSINFO ORDER BY CODE",
    "currencies": "SELECT * FROM CURRENCYTABLE ORDER BY CODE",
    "contracts": "SELECT * FROM CONTRACTS ORDER BY CLIENTCODE,CODE",
    "client_contracts": "SELECT * FROM CLIENTCONTRACT ORDER BY CLIENTCODE,CODE",
    "all_partners": "SELECT CODE,IDENTIFICATION,NAME,BASECONTRACTCODE,DISABLED,ISFOLDER FROM CLIENTS ORDER BY CODE",
    "doc_types": "SELECT CODE,NAME,TABLENAME,GENERATORNAME,DISPLAYNAME FROM DOCTYPES ORDER BY CODE",
    "receipts": "SELECT * FROM DOCORDMAIN ORDER BY DOCDATE,CODE",
    "receipt_lines": """SELECT L.*,H.PRODUCTCODE,H.NAME AS PRODUCT_NAME,H.VENDORPRODCODE,
        H.ARTICUL,H.ATRICUL,H.PARTNUMBER,H.WITHSERIAL FROM DOCORDMAINTBL L
        LEFT JOIN HARD H ON L.HARDCODE=H.CODE ORDER BY L.DOCORDMAINCODE,L.LINENUM""",
    "returns": "SELECT * FROM DOCRETURNORDMAIN ORDER BY DOCDATE,CODE",
    "return_lines": """SELECT L.*,H.PRODUCTCODE,H.NAME AS PRODUCT_NAME,H.VENDORPRODCODE,
        H.ARTICUL,H.ATRICUL,H.PARTNUMBER FROM DOCRETURNORDMAINTBL L
        LEFT JOIN HARD H ON L.HARDCODE=H.CODE ORDER BY L.DOCRETURNORDMAINCODE,L.LINENUM""",
    "bank_payments": "SELECT * FROM DOCBANK ORDER BY DOCDATE,CODE",
    "cash_payments": "SELECT * FROM DOCCASH ORDER BY DOCDATE,CODE",
    "opening_balances": "SELECT * FROM DOCENTERCLIENTSREST ORDER BY DOCDATE,CODE",
    "journal": """SELECT CODE,ORGCODE,DOCNUM,DOCDATE,DOCTYPE,DOCCODE,AUTHORCODE,NOTE,
        DCLIENTCODE,AMOUNT,ISENTRY,AMOUNTCC,CREATETIME,CLIENTCONTRACTCODE,DOCCONTRACTCODE
        FROM JORNALDOC ORDER BY DOCDATE,CODE""",
    "vendor_moves": "SELECT * FROM VENDORSMOVE ORDER BY ACTDATE,DOCTYPE,DOCCODE,DOCLINE",
    "customer_moves": "SELECT * FROM CUSTOMERSMOVE ORDER BY ACTDATE,DOCTYPE,DOCCODE,DOCLINE",
    "vendor_totals": "SELECT * FROM VENDORSTOTALS ORDER BY TOTALDATE,ORGCODE,CONTRACTCODE",
    "customer_totals": "SELECT * FROM CUSTOMERSTOTALS ORDER BY TOTALDATE,ORGCODE,CONTRACTCODE",
    "stock_locations": "SELECT * FROM STOCKS ORDER BY CODE",
    "product_catalog": """SELECT CODE,PRODUCTCODE,NAME,ISFOLDER,PARENTCODE,UNITOFMEASURE,DISABLED,
        PRODUCTTYPE,VATPERCENT,VENDORPRODCODE,ARTICUL,ATRICUL,PARTNUMBER,WITHSERIAL,
        VENDORCODE,ORDERNUM,BARCODE,SHORTNAME,DESCRIPTION FROM HARD ORDER BY CODE""",
    "vendor_product_links": "SELECT * FROM HARD_VENDORINFO",
    "document_links": "SELECT * FROM DOCLINKS",
    "balances_move_documents": "SELECT * FROM DOCCLIENTBALANCEMOVE",
    "account_locations": """SELECT CODE,ORGCODE,CLIENTCODE,LOCATIONNAME,ACCOUNTTYPE,ACCOUNTCC,
        AUTOACCLOCATIONCODE,AUTOORGCODECODE,DISABLED FROM ACCLOCATION ORDER BY CODE""",
    "main_constants": """SELECT FIRST 1 LOCALCURRENCYCODE,MAINCURRENCY,PROTECTTODATE,
        NEGATIVECASH,DONOTCREATEBOOKPURCHASE,USEBUHENTRY,USEBASEPRICEINRECALCMAINCC
        FROM MAINCONST""",
    "exchange_rates": "SELECT * FROM EXCHANGERATES ORDER BY RATEDATE,RATECC",
    "units": "SELECT * FROM MEASUREUNITS ORDER BY CODE",
    "vat_percents": "SELECT PERCENTVALUE FROM VATPERCENTS ORDER BY PERCENTVALUE",
    "app_users": "SELECT CODE,NAME,FULLNAME,DISABLED FROM WAREUSERS ORDER BY CODE",
    "cash_journal": "SELECT * FROM JDOCCASH WHERE ACCLOCATIONCODE=3 ORDER BY DOCDATE,DOCTIME",
    "stock_moves": "SELECT * FROM HARDSTOCKMOVE ORDER BY DOCTYPE,DOCCODE,DOCLINE,LINEACTNO",
    "purchase_books": "SELECT * FROM DOCBOOKPURCHASE ORDER BY CODE",
    "purchase_book_lines": "SELECT * FROM DOCBOOKPURCHASETBL ORDER BY DOCBOOKPURCHASECODE,LINENUM",
}


def snapshot(connection):
    data = {name: sql(connection, statement) for name, statement in SNAPSHOT_QUERIES.items()}
    data["all_contracts"] = data["contracts"]
    data["product_folder_fields"] = [p for p in data["product_catalog"] if p["ISFOLDER"] in (1, "1")]
    return data


def next_id(connection, generator):
    if generator not in {"HARD_GEN", "DOCORDMAIN_GEN", "DOCCASH_GEN", "JORNALDOC_GEN"}:
        raise ValidationError("Generator TN invalid.")
    return int(one(connection, "SELECT GEN_ID(" + generator + ",1) AS GENERATED_ID FROM RDB$DATABASE")["GENERATED_ID"])


def convert(connection, amount, target_currency, date):
    if target_currency == 1:
        return money(amount)
    result = one(connection, "SELECT DMONEY FROM CALCEXCHANGEMONEYEX(?,?,?,?,0)",
                 (amount, 1, target_currency, date))
    converted = money(result["DMONEY"] if result else None)
    if amount != 0 and converted == 0:
        raise ValidationError("Lipsește cursul USD valid pentru " + str(date) + ".")
    return converted


def clean_text(value, name, limit):
    value = str(value or "").strip()
    if not value or len(value) > limit:
        raise ValidationError(name + " trebuie să conțină între 1 și " + str(limit) + " caractere.")
    try:
        value.encode("cp1251")
    except UnicodeEncodeError:
        raise ValidationError(name + " conține caractere incompatibile cu baza veche TN (WIN1251).")
    return value


def product(connection, line, created_products):
    draft = line.get("create_product")
    if draft:
        code = clean_text(draft.get("code"), "Codul produsului", 25)
        name = clean_text(draft.get("name"), "Denumirea produsului", 250)
        if not isinstance(draft.get("with_serial", True), bool) or not isinstance(draft.get("auto_code", False), bool):
            raise ValidationError("Opțiunile pentru numere de serie și cod automat trebuie să fie bifate sau debifate.")
        automatic = draft.get("auto_code") is True
        if automatic:
            serial = re.fullmatch(r"PRO(\d{4,})", code)
            if not serial or int(serial[1]) < 652:
                raise ValidationError("Codul automat trebuie să fie în seria PRO0652, PRO0653 și următoarele.")
        key = code.upper()
        if key in created_products:
            existing = created_products[key]
            if existing["NAME"] != name:
                raise ValidationError("Același cod nou are denumiri diferite: " + code)
            if bool(existing["WITHSERIAL"]) != bool(draft.get("with_serial", True)):
                raise ValidationError("Același cod nou are opțiuni diferite pentru numerele de serie: " + code)
            return existing
        # HARD.PRODUCTCODE has no unique key in the legacy schema. Serialize
        # creation through a stable catalog row before checking the preview
        # code, so two import transactions cannot insert the same code.
        one(connection, "SELECT FIRST 1 CODE FROM HARD ORDER BY CODE WITH LOCK")
        if one(connection, "SELECT CODE FROM HARD WHERE UPPER(TRIM(PRODUCTCODE))=UPPER(?)", (code,)):
            if automatic:
                raise ValidationError("Codul automat " + code + " a fost folosit între timp. Reanalizează și generează din nou codul produsului; nu a fost importat niciun document.")
            raise ValidationError("Codul există deja în nomenclator: " + code + ". Selectează produsul existent.")
        matches = sql(connection, """SELECT CODE,PRODUCTCODE,NAME,UNITOFMEASURE,VATPERCENT,PRODUCTTYPE,WITHSERIAL,ISFOLDER,DISABLED
            FROM HARD WHERE UPPER(TRIM(NAME))=UPPER(?) AND ISFOLDER IS NULL ORDER BY CODE""", (name,))
        active = [row for row in matches if row["DISABLED"] in (None, "", "0") and row["PRODUCTTYPE"] != 26]
        same_name = active[0] if active else (matches[0] if matches else None)
        if same_name:
            # The product already exists (e.g. created meanwhile): receive into it, never duplicate it.
            if same_name["DISABLED"] not in (None, "", "0") or same_name["PRODUCTTYPE"] == 26:
                raise ValidationError("Denumirea „" + name + "” există deja în nomenclator la produsul " + str(same_name["PRODUCTCODE"] or same_name["CODE"]).strip()
                                      + ", care este dezactivat sau serviciu. Activează-l sau schimbă denumirea produsului nou.")
            return same_name
        parent_id = draft.get("parent_id")
        parent = one(connection, "SELECT CODE,PARENTCODE,ISFOLDER,DISABLED,PRODUCTTYPE,UNITOFMEASURE,VATPERCENT,WITHSERIAL FROM HARD WHERE CODE=?", (int(parent_id),)) if parent_id else None
        lineage, visited, ancestor = [], set(), parent
        while ancestor:
            if ancestor["CODE"] in visited:
                raise ValidationError("Grupa selectată are o legătură circulară în nomenclatorul TN.")
            visited.add(ancestor["CODE"])
            if ancestor["ISFOLDER"] not in (1, "1") or ancestor["DISABLED"] not in (None, "", "0", 0, "F"):
                raise ValidationError("Grupa produsului nu există sau este dezactivată.")
            lineage.append(ancestor)
            if not ancestor["PARENTCODE"]:
                break
            ancestor = one(connection, "SELECT CODE,PARENTCODE,ISFOLDER,DISABLED,PRODUCTTYPE,UNITOFMEASURE,VATPERCENT,WITHSERIAL FROM HARD WHERE CODE=?", (ancestor["PARENTCODE"],))
            if ancestor is None:
                raise ValidationError("Părintele grupei nu există în nomenclatorul TN.")
        if parent_id and not parent:
            raise ValidationError("Grupa produsului nu există.")
        unit_id = int(draft.get("unit_id") or (parent or {}).get("UNITOFMEASURE") or 1)
        if not one(connection, "SELECT CODE FROM MEASUREUNITS WHERE CODE=?", (unit_id,)):
            raise ValidationError("Unitatea de măsură a produsului nu există.")
        inherited_vat = next((r["VATPERCENT"] for r in lineage if r["VATPERCENT"] is not None), Decimal(20))
        vat = money(draft.get("vat_percent", inherited_vat), "TVA")
        if not one(connection, "SELECT PERCENTVALUE FROM VATPERCENTS WHERE PERCENTVALUE=?", (vat,)):
            raise ValidationError("Cota TVA a produsului nu există în TN.")
        inherited_type = next((r["PRODUCTTYPE"] for r in lineage if r["PRODUCTTYPE"] is not None), None)
        known_types = [r["PRODUCTTYPE"] for r in sql(connection, "SELECT DISTINCT PRODUCTTYPE FROM HARD WHERE ISFOLDER IS NULL AND PRODUCTTYPE IS NOT NULL")]
        selected_type = draft.get("product_type", inherited_type)
        if selected_type is None:
            selected_type = known_types[0] if len(known_types) == 1 else 45
        selected_type = int(selected_type)
        if selected_type not in known_types or selected_type == 26:
            raise ValidationError("Tipul produsului trebuie să fie un tip de marfă existent în nomenclatorul TN.")
        hard_id = next_id(connection, "HARD_GEN")
        values = {"CODE": hard_id, "PRODUCTCODE": code, "NAME": name, "PARENTCODE": int(parent_id) if parent_id else None,
                  "UNITOFMEASURE": unit_id, "VATPERCENT": vat,
                  "PRODUCTTYPE": selected_type,
                  "WITHSERIAL": 1 if draft.get("with_serial", True) else None, "PLACEQTY": Decimal(1), "WEIGHTCOEF": Decimal(1)}
        insert(connection, "HARD", values)
        result = one(connection, "SELECT CODE,PRODUCTCODE,NAME,UNITOFMEASURE,VATPERCENT,PRODUCTTYPE,WITHSERIAL,ISFOLDER,DISABLED FROM HARD WHERE CODE=?", (hard_id,))
        created_products[key] = result
        return result
    if not line.get("product_id"):
        raise ValidationError("Alege sau creează produsul pentru articolul " + str(line.get("article", "")) + ".")
    result = one(connection, "SELECT CODE,PRODUCTCODE,NAME,UNITOFMEASURE,VATPERCENT,PRODUCTTYPE,WITHSERIAL,ISFOLDER,DISABLED FROM HARD WHERE CODE=?", (int(line["product_id"]),))
    if not result or result["ISFOLDER"] is not None or result["DISABLED"] not in (None, "", "0"):
        raise ValidationError("Produsul selectat nu există, este o grupă sau este dezactivat.")
    if result["PRODUCTTYPE"] == 26:
        raise ValidationError("Produsul selectat este serviciu, nu marfă recepționabilă.")
    return result


def insert(connection, table, values):
    fields = list(values)
    sql(connection, "INSERT INTO " + table + " (" + ",".join(fields) + ") VALUES (" + ",".join("?" for _ in fields) + ")", tuple(values[name] for name in fields))


def marker_for(supplier, document):
    if document.get("import_key"):
        import_key = str(document["import_key"])
        if len(import_key) != 24 or any(c not in "0123456789abcdef" for c in import_key):
            raise ValidationError("Identificator de import invalid.")
        return "TNM:" + import_key
    identity = "|".join(str(v) for v in (supplier, document.get("kind"), document.get("source_number"),
                       document.get("source_identity_date", document.get("date")), document.get("contract_id")))
    return "TNM:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def note_with_marker(old, marker, number=""):
    old = str(old or "").strip()
    if marker in old:
        return old
    note = ((old + " | ") if old else "") + marker
    if number:
        note += " src " + str(number)
    if len(note) > 100:
        raise ValidationError("Nota documentului existent nu are spațiu pentru identificatorul importului.")
    return note


def journal(connection, document, kind, doccode, org, user_id, marker):
    doctype = 4 if kind == "receipt" else 14
    jid = next_id(connection, "JORNALDOC_GEN")
    docdate = dt.date.fromisoformat(document["date"][:10])
    reservation = one(connection, "SELECT DOCNUM,DOCPREFIX FROM GET_NEXTDOCNUM(?,?,?)", (org, doctype, docdate))
    if not reservation or reservation["DOCNUM"] is None:
        raise ValidationError("TN nu a rezervat un număr de document.")
    number = str(reservation["DOCPREFIX"] or "") + str(reservation["DOCNUM"]).strip()
    if len(number) > 15:
        raise ValidationError("Numărul intern generat depășește limita TN.")
    insert(connection, "JORNALDOC", {"CODE": jid, "ORGCODE": org, "DOCNUM": number,
        "DOCDATE": docdate, "DOCTYPE": doctype, "DOCCODE": doccode,
        "AUTHORCODE": user_id, "ORIGINALAUTHORCODE": user_id,
        "NOTE": note_with_marker(None, marker, document.get("source_number")),
        "DCLIENTCODE": int(document["supplier_id"]), "AMOUNT": ZERO,
        "ISENTRY": 0, "AMOUNTCC": 1, "BUHISENTRY": 0})
    return jid, number


def line_values(connection, document, line, selected_product, linenum, localcc, maincc, when):
    qty = quantity(line.get("quantity")) * quantity(line.get("unit_factor", "1"), "Coeficientul unității")
    qty = quantity(qty)
    amount = money(line.get("amount_usd"))
    if amount < 0:
        raise ValidationError("Suma liniei de intrare nu poate fi negativă.")
    local = convert(connection, amount, localcc, when)
    main = convert(connection, amount, maincc, when)
    vat_percent = money(selected_product["VATPERCENT"] or 0)
    if vat_percent < 0:
        raise ValidationError("TVA produs invalid.")
    net = (local / (Decimal(1) + vat_percent / 100)).quantize(CENT, rounding=ROUND_HALF_UP)
    return {"DOCORDMAINCODE": document, "LINENUM": linenum, "HARDCODE": int(selected_product["CODE"]),
        "QTY": qty, "MEASURECODE": selected_product["UNITOFMEASURE"] or 1,
        "VATPERCENT": vat_percent, "AMOUNT": amount, "AMOUNTVAT": local - net,
        "AMOUNTWVAT": net, "AMOUNTACC": local, "AMOUNTMAINCC": main,
        "PRICE": (amount / qty).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP),
        "LINEIDX": linenum, "QTYCOEF": Decimal(1), "INSELLPRICE": ZERO}


def payable(connection, supplier, org, contracts=None):
    if contracts is None:
        contracts = [r["CODE"] for r in sql(connection, "SELECT CODE FROM CONTRACTS WHERE CLIENTCODE=? AND BASECC=1", (supplier,))]
    total = ZERO
    for contract in contracts:
        result = one(connection, "SELECT AMOUNTINTER FROM GET_CLIENTREST_SIMPLE(NULL,?,?,?)", (org, contract, supplier))
        total -= money(result["AMOUNTINTER"] or 0)
    return total


def create_receipt(connection, document, plan, created, localcc, maincc, user_id, marker):
    when = dt.date.fromisoformat(document["date"][:10])
    code = next_id(connection, "DOCORDMAIN_GEN")
    jid, number = journal(connection, document, "receipt", code, plan["org_id"], user_id, marker)
    insert(connection, "DOCORDMAIN", {"CODE": code, "DOCDATE": when, "ORGCODE": plan["org_id"],
        "VENDORCODE": plan["supplier_id"], "VENDORCONTRACTCODE": document["contract_id"],
        "STOCKCODE": plan["stock_id"], "AMOUNT": ZERO, "AMOUNTCC": 1, "AMOUNTVAT": ZERO,
        "AMOUNTMAINCC": ZERO, "AMOUNTINTER": ZERO, "AMOUNTACC": ZERO, "AMOUNTWVAT": ZERO,
        "RATE": convert(connection, Decimal(1), 1, when) / convert(connection, Decimal(1), localcc, when),
        "USERID": user_id, "ORDDISCOUNT": 2, "ISENTRY": 0, "ISRATESET": 1, "BUHISENTRY": 0,
        "RATETYPE": 0, "ORIGINALDATE": when})
    for index, line in enumerate(document["lines"], 1):
        p = product(connection, line, created)
        insert(connection, "DOCORDMAINTBL", line_values(connection, code, line, p, index, localcc, maincc, when))
    sql(connection, "UPDATE JORNALDOC SET ISENTRY=1 WHERE CODE=?", (jid,))
    synchronize_book(connection, code)
    check_receipt(connection, code, jid, money(document["amount_usd"]))
    return {"id": document["id"], "kind": "receipt", "action": "created", "code": code, "journal_id": jid, "number": number}


def check_receipt(connection, code, jid, expected):
    actual = one(connection, "SELECT AMOUNT,AMOUNTINTER,ISENTRY FROM DOCORDMAIN WHERE CODE=?", (code,))
    j = one(connection, "SELECT ISENTRY FROM JORNALDOC WHERE CODE=?", (jid,))
    if not actual or money(actual["AMOUNT"]) != expected or money(actual["AMOUNTINTER"]) != expected or actual["ISENTRY"] != 1 or j["ISENTRY"] != 1:
        raise ValidationError("Totalul sau contabilizarea intrării TN nu corespunde planului.")
    movement = one(connection, "SELECT SUM(AMOUNTINTER) AS AMOUNT FROM VENDORSMOVE WHERE DOCTYPE=4 AND DOCCODE=?", (code,))
    if not movement or money(movement["AMOUNT"] or 0) != -expected:
        raise ValidationError("Mișcarea de datorie a intrării TN nu corespunde planului.")


def synchronize_book(connection, code):
    settings = one(connection, "SELECT DONOTCREATEBOOKPURCHASE FROM MAINCONST")
    if settings["DONOTCREATEBOOKPURCHASE"] is not None:
        return
    row = one(connection, "SELECT ORGCODE,DOCDATE,ORIGINALDATE,VENDORCODE,VENDORCONTRACTCODE,ISENTRY FROM DOCORDMAIN WHERE CODE=?", (code,))
    sql(connection, "EXECUTE PROCEDURE UPDATE_BOOKPURCHASE(?,?,?,?,?,?,?)",
        (row["ORGCODE"], row["ORIGINALDATE"] or row["DOCDATE"], 4, code, row["VENDORCODE"], row["VENDORCONTRACTCODE"], row["ISENTRY"]))
    book = one(connection, "SELECT CODE,ISENTRY FROM DOCBOOKPURCHASE WHERE BASEDOCTYPE=4 AND BASEDOCCODE=?", (code,))
    if not book or book["ISENTRY"] != row["ISENTRY"]:
        raise ValidationError("Registrul cumpărărilor nu a fost sincronizat cu intrarea TN.")
    # The legacy routine combines USD AMOUNT with local-currency AMOUNTVAT.
    # Repair only this generated subsidiary book, using consistently local
    # receipt amounts. The operational receipt and supplier ledger remain USD.
    groups = sql(connection, """SELECT VATPERCENT,SUM(AMOUNTACC) AS GROSS_LOCAL,
        SUM(AMOUNTWVAT) AS NET_LOCAL,SUM(AMOUNTVAT) AS VAT_LOCAL
        FROM DOCORDMAINTBL WHERE DOCORDMAINCODE=? GROUP BY VATPERCENT""", (code,))
    book_lines = sql(connection, "SELECT LINENUM,VATPERCENT FROM DOCBOOKPURCHASETBL WHERE DOCBOOKPURCHASECODE=?", (book["CODE"],))
    if len(groups) != len(book_lines):
        raise ValidationError("Grupele TVA din cartea cumpărărilor nu corespund intrării.")
    total_gross, total_net, total_vat = ZERO, ZERO, ZERO
    for group in groups:
        gross, net, vat = (money(group[name]) for name in ("GROSS_LOCAL", "NET_LOCAL", "VAT_LOCAL"))
        if gross != net + vat or gross < 0 or net < 0 or vat < 0:
            raise ValidationError("Sumele locale net/TVA/brut ale intrării nu sunt coerente.")
        matching = [line for line in book_lines if money(line["VATPERCENT"] or 0) == money(group["VATPERCENT"] or 0)]
        if len(matching) != 1:
            raise ValidationError("Grupă TVA ambiguă în cartea cumpărărilor.")
        sql(connection, """UPDATE DOCBOOKPURCHASETBL SET AMOUNT=?,AMOUNTWVAT=?,AMOUNTVAT=?
            WHERE DOCBOOKPURCHASECODE=? AND LINENUM=?""",
            (gross, net, vat, book["CODE"], matching[0]["LINENUM"]))
        total_gross += gross
        total_net += net
        total_vat += vat
    sql(connection, "UPDATE DOCBOOKPURCHASE SET AMOUNT=?,AMOUNTWVAT=?,AMOUNTVAT=? WHERE CODE=?",
        (total_gross, total_net, total_vat, book["CODE"]))
    localcc = one(connection, "SELECT LOCALCURRENCYCODE FROM MAINCONST")["LOCALCURRENCYCODE"]
    sql(connection, "UPDATE JORNALDOC SET AMOUNTCC=? WHERE DOCTYPE=32 AND DOCCODE=?", (localcc, book["CODE"]))
    result = one(connection, "SELECT AMOUNT,AMOUNTWVAT,AMOUNTVAT FROM DOCBOOKPURCHASE WHERE CODE=?", (book["CODE"],))
    receipt = one(connection, "SELECT AMOUNTACC,AMOUNTWVAT,AMOUNTVAT FROM DOCORDMAIN WHERE CODE=?", (code,))
    if money(result["AMOUNT"]) != money(receipt["AMOUNTACC"]) or money(result["AMOUNTWVAT"]) != money(receipt["AMOUNTWVAT"]) or money(result["AMOUNTVAT"]) != money(receipt["AMOUNTVAT"]):
        raise ValidationError("Cartea cumpărărilor nu reproduce sumele locale ale intrării.")


def update_receipt(connection, document, plan, created, localcc, maincc, marker):
    code = int(document["existing_id"])
    header = one(connection, "SELECT * FROM DOCORDMAIN WHERE CODE=?", (code,))
    if not header or header["VENDORCODE"] != plan["supplier_id"] or header["ORGCODE"] != plan["org_id"] or header["VENDORCONTRACTCODE"] != document["contract_id"]:
        raise ValidationError("Intrarea propusă pentru redactare nu corespunde furnizorului/contractului.")
    if header["AMOUNTCC"] != 1 or header["ISENTRY"] != 1 or header["FORREALISATION"] is not None or header["VENDORINVOICECODE"] is not None:
        raise ValidationError("Intrarea existentă nu este o recepție USD obișnuită contabilizată.")
    if document.get("expected_existing_amount_usd") is not None and money(header["AMOUNT"]) != money(document["expected_existing_amount_usd"]):
        raise ValidationError("Intrarea TN a fost schimbată după analiză. Reanalizează fișierul.")
    when = header["DOCDATE"]
    if document["date"][:10] != when.isoformat() and document.get("change_existing_date"):
        raise ValidationError("Schimbarea datei unei intrări istorice cere verificarea separată a stocului. Păstrează data TN.")
    journal_row = one(connection, "SELECT CODE,DOCNUM,NOTE FROM JORNALDOC WHERE DOCTYPE=4 AND DOCCODE=?", (code,))
    if not journal_row:
        raise ValidationError("Intrarea existentă nu are jurnal TN.")
    existing = {int(r["LINENUM"]): r for r in sql(connection, "SELECT * FROM DOCORDMAINTBL WHERE DOCORDMAINCODE=? ORDER BY LINENUM", (code,))}
    seen, nextline = set(), max(existing, default=0)
    before_stock = sql(connection, "SELECT DOCLINE,HARDCODE,QTY FROM HARDSTOCKMOVE WHERE DOCTYPE=4 AND DOCCODE=? ORDER BY DOCLINE,LINEACTNO", (code,))
    for line in document["lines"]:
        p = product(connection, line, created)
        ln = line.get("existing_line_no")
        if ln is None:
            candidates = [n for n, r in existing.items() if n not in seen and r["HARDCODE"] == p["CODE"]]
            if len(candidates) == 1:
                ln = candidates[0]
            elif candidates:
                raise ValidationError("Produsul apare pe mai multe linii TN. Alege linia existentă explicit.")
        if ln is not None:
            ln = int(ln)
            old = existing.get(ln)
            if not old or ln in seen:
                raise ValidationError("Linie TN existentă invalidă sau repetată.")
            values = line_values(connection, code, line, p, ln, localcc, maincc, when)
            if old["HARDCODE"] != p["CODE"] or Decimal(str(old["QTY"])) != values["QTY"]:
                raise ValidationError("Redactarea automată păstrează produsul și cantitatea deja recepționate. Verifică separat în TN această schimbare.")
            # Existing lot/stock identities remain intact; the application's AU trigger updates costs.
            mutable = {k: v for k, v in values.items() if k not in ("DOCORDMAINCODE", "LINENUM", "HARDCODE", "QTY")}
            sql(connection, "UPDATE DOCORDMAINTBL SET " + ",".join(k + "=?" for k in mutable) + " WHERE DOCORDMAINCODE=? AND LINENUM=?", tuple(mutable.values()) + (code, ln))
            seen.add(ln)
        else:
            nextline += 1
            insert(connection, "DOCORDMAINTBL", line_values(connection, code, line, p, nextline, localcc, maincc, when))
    if set(existing) != seen:
        raise ValidationError("Planul nu acoperă toate liniile intrării existente. Nu se șterg produse automat.")
    for stock in before_stock:
        current = one(connection, "SELECT QTY FROM HARDSTOCKMOVE WHERE DOCTYPE=4 AND DOCCODE=? AND DOCLINE=? AND HARDCODE=?", (code, stock["DOCLINE"], stock["HARDCODE"]))
        if not current or current["QTY"] != stock["QTY"]:
            raise ValidationError("Cantitatea existentă de stoc s-a schimbat neașteptat; operația a fost anulată.")
    sql(connection, "UPDATE JORNALDOC SET NOTE=? WHERE CODE=?", (note_with_marker(journal_row["NOTE"], marker, document.get("source_number")), journal_row["CODE"]))
    synchronize_book(connection, code)
    check_receipt(connection, code, journal_row["CODE"], money(document["amount_usd"]))
    return {"id": document["id"], "kind": "receipt", "action": "updated", "code": code,
            "journal_id": int(journal_row["CODE"]), "number": journal_row["DOCNUM"], "date_preserved": when.isoformat()}


def create_payment(connection, document, plan, localcc, maincc, user_id, marker):
    when = dt.date.fromisoformat(document["date"][:10])
    amount = -money(document["amount_usd"])
    code = next_id(connection, "DOCCASH_GEN")
    jid, number = journal(connection, document, "payment", code, plan["org_id"], user_id, marker)
    local, main = convert(connection, amount, localcc, when), convert(connection, amount, maincc, when)
    insert(connection, "DOCCASH", {"CODE": code, "DOCDATE": when, "ORGCODE": plan["org_id"],
        "ACCLOCATIONCODE": plan["cash_account_id"], "CLIENTCODE": plan["supplier_id"],
        "CLIENTCONTRACTCODE": document["contract_id"], "AMOUNT": amount, "AMOUNTCC": 1,
        "AMOUNTMAINCC": main, "AMOUNTINTER": amount, "AMOUNTACC": local,
        "RATE": amount / local if local else Decimal(1), "USERID": user_id, "OPERTYPE": 5,
        "ISENTRY": 0, "ISRATESET": 1, "FIXAMOUNTINTER": 1, "RATETYPE": 0,
        "COMMISSION": ZERO, "COMMISSIONMAINCC": ZERO, "CLIENTSUM": amount})
    sql(connection, "UPDATE JORNALDOC SET ISENTRY=1 WHERE CODE=?", (jid,))
    result = one(connection, "SELECT AMOUNT,AMOUNTCC,AMOUNTINTER,ACCLOCATIONCODE,ISENTRY FROM DOCCASH WHERE CODE=?", (code,))
    movement = one(connection, "SELECT SUM(AMOUNTINTER) AS AMOUNT FROM VENDORSMOVE WHERE DOCTYPE=14 AND DOCCODE=?", (code,))
    if result["AMOUNTCC"] != 1 or result["ACCLOCATIONCODE"] != plan["cash_account_id"] or money(result["AMOUNT"]) != amount or money(result["AMOUNTINTER"]) != amount or result["ISENTRY"] != 1 or money(movement["AMOUNT"] or 0) != -amount:
        raise ValidationError("Plata Casa USD sau efectul în sold nu corespunde planului.")
    return {"id": document["id"], "kind": "payment", "action": "created", "code": code, "journal_id": jid, "number": number}


def update_payment(connection, document, plan, localcc, maincc, marker):
    code = int(document["existing_id"])
    old = one(connection, "SELECT * FROM DOCCASH WHERE CODE=?", (code,))
    if not old or old["CLIENTCODE"] != plan["supplier_id"] or old["ORGCODE"] != plan["org_id"] or old["CLIENTCONTRACTCODE"] != document["contract_id"]:
        raise ValidationError("Plata pentru redactare nu corespunde furnizorului și contractului.")
    if old["AMOUNTCC"] != 1 or old["ACCLOCATIONCODE"] != plan["cash_account_id"] or old["OPERTYPE"] != 5 or old["ISENTRY"] != 1 or old["COPEDDOCCODE"] is not None or old["FROMCOPEDDOCCODE"] is not None:
        raise ValidationError("Redactarea plății este acceptată numai pentru o plată obișnuită din Casa USD aleasă.")
    if document.get("expected_existing_amount_usd") is not None and abs(money(old["AMOUNTINTER"])) != money(document["expected_existing_amount_usd"]):
        raise ValidationError("Plata TN a fost schimbată după analiză. Reanalizează fișierul.")
    row = one(connection, "SELECT CODE,DOCNUM,NOTE FROM JORNALDOC WHERE DOCTYPE=14 AND DOCCODE=?", (code,))
    if not row:
        raise ValidationError("Plata existentă nu are jurnal TN.")
    when = dt.date.fromisoformat(document["date"][:10])
    amount = -money(document["amount_usd"])
    local, main = convert(connection, amount, localcc, when), convert(connection, amount, maincc, when)
    sql(connection, """UPDATE DOCCASH SET DOCDATE=?,AMOUNT=?,AMOUNTINTER=?,AMOUNTMAINCC=?,
        AMOUNTACC=?,CLIENTSUM=?,RATE=?,ISRATESET=1,FIXAMOUNTINTER=1,RATETYPE=0 WHERE CODE=?""",
        (when, amount, amount, main, local, amount, amount / local if local else Decimal(1), code))
    sql(connection, "UPDATE JORNALDOC SET NOTE=? WHERE CODE=?",
        (note_with_marker(row["NOTE"], marker, document.get("source_number")), row["CODE"]))
    result = one(connection, "SELECT AMOUNT,AMOUNTINTER,ISENTRY FROM DOCCASH WHERE CODE=?", (code,))
    movement = one(connection, "SELECT SUM(AMOUNTINTER) AS AMOUNT FROM VENDORSMOVE WHERE DOCTYPE=14 AND DOCCODE=?", (code,))
    if money(result["AMOUNT"]) != amount or money(result["AMOUNTINTER"]) != amount or result["ISENTRY"] != 1 or money(movement["AMOUNT"] or 0) != -amount:
        raise ValidationError("Plata redactată nu produce efectul așteptat în soldul TN.")
    return {"id": document["id"], "kind": "payment", "action": "updated", "code": code,
            "journal_id": int(row["CODE"]), "number": row["DOCNUM"]}


def apply(connection, plan, import_id):
    for key, default in (("org_id", 1), ("stock_id", 1), ("cash_account_id", 3)):
        plan[key] = int(plan.get(key, default))
    supplier = int(plan["supplier_id"])
    plan["supplier_id"] = supplier
    selected = [d for d in plan.get("documents", []) if d.get("selected")]
    if not selected:
        raise ValidationError("Nu ai selectat documente pentru import.")
    account = one(connection, "SELECT ORGCODE,ACCOUNTCC,ACCOUNTTYPE,AUTOACCLOCATIONCODE,DISABLED FROM ACCLOCATION WHERE CODE=?", (plan["cash_account_id"],))
    if not account or account["ORGCODE"] != plan["org_id"] or account["ACCOUNTCC"] != 1 or account["ACCOUNTTYPE"] != 2 or account["DISABLED"] not in (None, "", "0") or account["AUTOACCLOCATIONCODE"] is not None:
        raise ValidationError("Contul ales trebuie să fie o casă USD activă a organizației, fără plăți oglindite.")
    stock = one(connection, "SELECT ORGCODE,ISWARRENTY,ISVIRTUAL FROM STOCKS WHERE CODE=?", (plan["stock_id"],))
    if not stock or stock["ORGCODE"] != plan["org_id"] or stock["ISWARRENTY"] is not None or stock["ISVIRTUAL"] is not None:
        raise ValidationError("Depozitul ales nu este un depozit obișnuit al organizației.")
    constants = one(connection, "SELECT LOCALCURRENCYCODE,MAINCURRENCY,USEBUHENTRY FROM MAINCONST")
    if constants["USEBUHENTRY"] not in (None, 0):
        raise ValidationError("Această bază are contabilitatea TVA activă. Integrarea curentă este verificată pentru regimul operațional al bazei analizate (USEBUHENTRY=0).")
    localcc, maincc = int(constants["LOCALCURRENCYCODE"]), int(constants["MAINCURRENCY"])
    user_id = int(plan.get("user_id", 4))
    if not one(connection, "SELECT CODE FROM WAREUSERS WHERE CODE=? AND DISABLED IS NULL", (user_id,)):
        raise ValidationError("Utilizatorul TN pentru audit nu este activ.")
    sql(connection, "EXECUTE PROCEDURE LOGINREGISTER_SIMPLE(?)", (user_id,))
    results, created, selected_contracts, expected_delta = [], {}, set(), ZERO
    ids = set()
    for document in selected:
        if str(document.get("id")) in ids:
            raise ValidationError("Document selectat de două ori în același import.")
        ids.add(str(document.get("id")))
        document["supplier_id"] = supplier
        document["contract_id"] = int(document["contract_id"])
        contract = one(connection, "SELECT CLIENTCODE,BASECC,ISCLOSED FROM CONTRACTS WHERE CODE=?", (document["contract_id"],))
        if not contract or contract["CLIENTCODE"] != supplier or contract["BASECC"] != 1 or contract["ISCLOSED"] is not None:
            raise ValidationError("Contractul documentului nu este un contract USD activ al furnizorului.")
        selected_contracts.add(document["contract_id"])
        dt.date.fromisoformat(document["date"][:10])
        total = money(document["amount_usd"])
        if total <= 0:
            raise ValidationError("Suma documentului trebuie să fie pozitivă, în USD.")
        if document.get("kind") not in ("receipt", "payment"):
            raise ValidationError("Returul nou necesită verificarea lotului și se introduce separat în TN. Nu a fost importat.")
        if document.get("kind") == "receipt":
            if not document.get("lines") or sum((money(l["amount_usd"]) for l in document["lines"]), ZERO) != total:
                raise ValidationError("Suma produselor nu coincide cu totalul intrării " + str(document.get("source_number")) + ".")
        if document.get("status") not in ("new", "update"):
            raise ValidationError("Documentul nu este marcat explicit pentru adăugare sau redactare.")
    balance_before = payable(connection, supplier, plan["org_id"], selected_contracts)
    for document in sorted(selected, key=lambda d: (d["date"], str(d["id"]))):
        marker = marker_for(supplier, document)
        prior = one(connection, "SELECT CODE,DOCTYPE,DOCCODE,AMOUNT FROM JORNALDOC WHERE NOTE CONTAINING ?", (marker,))
        if prior:
            explicit_update = document["status"] == "update" and int(document.get("existing_id") or 0) == int(prior["DOCCODE"])
            if money(prior["AMOUNT"]) != money(document["amount_usd"]) and not explicit_update:
                raise ValidationError("Documentul a fost importat deja cu altă sumă. Reanalizează înainte de redactare.")
            if money(prior["AMOUNT"]) == money(document["amount_usd"]) and not document.get("force_update"):
                results.append({"id": document["id"], "action": "already_imported", "code": int(prior["DOCCODE"]), "journal_id": int(prior["CODE"])})
                continue
            if not explicit_update:
                raise ValidationError("Planul de redactare nu indică documentul importat anterior.")
        amount = money(document["amount_usd"])
        if document["kind"] == "receipt" and document["status"] == "update":
            previous = one(connection, "SELECT AMOUNTINTER FROM DOCORDMAIN WHERE CODE=?", (int(document["existing_id"]),))
            if not previous:
                raise ValidationError("Intrarea existentă nu mai există.")
            expected_delta += amount - money(previous["AMOUNTINTER"] or 0)
            result = update_receipt(connection, document, plan, created, localcc, maincc, marker)
        elif document["kind"] == "receipt":
            expected_delta += amount
            result = create_receipt(connection, document, plan, created, localcc, maincc, user_id, marker)
        else:
            if document["status"] == "update":
                previous = one(connection, "SELECT AMOUNTINTER FROM DOCCASH WHERE CODE=?", (int(document["existing_id"]),))
                if not previous:
                    raise ValidationError("Plata existentă nu mai există.")
                expected_delta += abs(money(previous["AMOUNTINTER"] or 0)) - amount
                result = update_payment(connection, document, plan, localcc, maincc, marker)
            else:
                expected_delta -= amount
                result = create_payment(connection, document, plan, localcc, maincc, user_id, marker)
        results.append(result)
    after = payable(connection, supplier, plan["org_id"], selected_contracts)
    if after != balance_before + expected_delta:
        raise ValidationError("Soldul TN după operație diferă de modificarea calculată; tranzacția a fost anulată.")
    return {"import_id": import_id, "documents": results,
        "created_products": [{"id": p["CODE"], "code": p["PRODUCTCODE"], "name": p["NAME"]} for p in created.values()],
        "balance_before_usd": balance_before, "balance_after_usd": after,
        "balance_delta_usd": money(expected_delta), "contracts": sorted(selected_contracts)}


CATALOG_COLUMNS = "CODE,PRODUCTCODE,NAME,ISFOLDER,PARENTCODE,UNITOFMEASURE,PRODUCTTYPE,VATPERCENT,WITHSERIAL,DISABLED,ORDERNUM,VENDORPRODCODE,BARCODE,PARTNUMBER,ARTICUL,SHORTNAME,DESCRIPTION"
CATALOG_TEXT = {"vendor_product_code": ("VENDORPRODCODE", 30), "barcode": ("BARCODE", 30),
    "part_number": ("PARTNUMBER", 20), "article": ("ARTICUL", 20),
    "short_name": ("SHORTNAME", 60), "description": ("DESCRIPTION", 10000)}


def catalog_record(connection, identifier, lock=False):
    return one(connection, "SELECT " + CATALOG_COLUMNS + " FROM HARD WHERE CODE=?" + (" WITH LOCK" if lock else ""), (identifier,))


def integer(value, label, optional=False):
    if value in (None, "") and optional:
        return None
    if isinstance(value, bool) or not re.fullmatch(r"-?\d+", str(value) if value is not None else ""):
        raise ValidationError(label + " trebuie să fie un număr întreg.")
    result = int(value)
    if result < -2147483648 or result > 2147483647:
        raise ValidationError(label + " depășește limita TN.")
    return result


def flag(value, label, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, bool):
        raise ValidationError(label + " trebuie bifat sau debifat.")
    return 1 if value else None


def optional_text(value, label, limit):
    return clean_text(value, label, limit) if value not in (None, "") and str(value).strip() else None


def identifier_sql(value):
    # Identifiers originate in database metadata, never in a request body.
    return '"' + str(value).replace('"', '""') + '"'


def catalog_usage(connection, identifier):
    declared = sql(connection, """SELECT DISTINCT TRIM(R.RDB$RELATION_NAME) AS TABLENAME,
        TRIM(S.RDB$FIELD_NAME) AS FIELDNAME FROM RDB$RELATION_CONSTRAINTS R
        JOIN RDB$REF_CONSTRAINTS F ON F.RDB$CONSTRAINT_NAME=R.RDB$CONSTRAINT_NAME
        JOIN RDB$RELATION_CONSTRAINTS P ON P.RDB$CONSTRAINT_NAME=F.RDB$CONST_NAME_UQ
        JOIN RDB$INDEX_SEGMENTS S ON S.RDB$INDEX_NAME=R.RDB$INDEX_NAME
        JOIN RDB$INDEX_SEGMENTS PS ON PS.RDB$INDEX_NAME=P.RDB$INDEX_NAME AND PS.RDB$FIELD_POSITION=S.RDB$FIELD_POSITION
        WHERE R.RDB$CONSTRAINT_TYPE='FOREIGN KEY' AND P.RDB$RELATION_NAME='HARD' AND PS.RDB$FIELD_NAME='CODE'""")
    loose = sql(connection, """SELECT TRIM(F.RDB$RELATION_NAME) AS TABLENAME,TRIM(F.RDB$FIELD_NAME) AS FIELDNAME
        FROM RDB$RELATION_FIELDS F JOIN RDB$RELATIONS R ON R.RDB$RELATION_NAME=F.RDB$RELATION_NAME
        WHERE COALESCE(R.RDB$SYSTEM_FLAG,0)=0 AND R.RDB$VIEW_BLR IS NULL
        AND (F.RDB$FIELD_NAME CONTAINING 'HARDCODE'
          OR (F.RDB$RELATION_NAME='MAINCONST' AND F.RDB$FIELD_NAME IN ('DEFAULTTRANSPORTSERVICECODE','VOUCERDISCOUNTSERVICECODE'))
          OR (F.RDB$RELATION_NAME='PRICECALCCOEF' AND F.RDB$FIELD_NAME='HARDFOLDERCODE')
          OR (F.RDB$RELATION_NAME='PROPERTIES' AND F.RDB$FIELD_NAME='HARDSITEFOLDERCODE'))""")
    pairs = {(r["TABLENAME"], r["FIELDNAME"]) for r in declared + loose}
    # HARDTOPARENT is a trigger-maintained derived tree, not business use.
    pairs.discard(("HARD", "PARENTCODE"))
    pairs = {pair for pair in pairs if pair[0] != "HARDTOPARENT"}
    references = []
    for table, field in sorted(pairs):
        count = int(one(connection, "SELECT COUNT(*) AS N FROM " + identifier_sql(table) + " WHERE " + identifier_sql(field) + "=?", (identifier,))["N"])
        if count:
            references.append({"table": table, "field": field, "count": count})
    price_history = int(one(connection, """SELECT COUNT(*) AS N FROM VALUEHISTORY V
        JOIN VALUEHISTORYFIELDS F ON F.FIELD_ID=V.FIELD_ID
        WHERE F.TABLE_NAME='HARD' AND V.OBJECT_CODE=?""", (identifier,))["N"])
    if price_history:
        references.append({"table": "VALUEHISTORY", "field": "OBJECT_CODE", "count": price_history})
    children = sql(connection, "SELECT DISABLED FROM HARD WHERE PARENTCODE=?", (identifier,))
    active = sum(str(r["DISABLED"] or "").strip().upper() not in ("1", "T", "TRUE") for r in children)
    total = sum(r["count"] for r in references)
    # TN automatically attaches its current custom taxes even to brand-new
    # products. Configuration alone cannot lock unit/type/serial as history.
    historical = sum(r["count"] for r in references if r["table"] not in ("CUSTOMTAX_HARDLINK", "VALUEHISTORY"))
    return {"reference_count": total, "child_count": len(children), "active_child_count": active,
        "can_delete": not total and not children, "structural_fields_locked": bool(historical), "references": references}


def catalog_item(connection, identifier):
    identifier = integer(identifier, "Produsul/grupa")
    row = catalog_record(connection, identifier)
    if not row:
        raise ValidationError("Produsul sau grupa nu mai există în nomenclator.")
    return {"row": row, "usage": catalog_usage(connection, identifier)}


def catalog_mutate(connection, change):
    action = change.get("action")
    if action not in ("save", "delete"):
        raise ValidationError("Operație de nomenclator necunoscută.")
    user_id = integer(change.get("user_id", 4), "Utilizatorul TN")
    if not one(connection, "SELECT CODE FROM WAREUSERS WHERE CODE=? AND DISABLED IS NULL", (user_id,)):
        raise ValidationError("Utilizatorul TN pentru audit nu este activ.")
    sql(connection, "EXECUTE PROCEDURE LOGINREGISTER_SIMPLE(?)", (user_id,))
    identifier = integer(change.get("id"), "Produsul/grupa", optional=True)
    # Coordinate catalog writers and import-created products even when IDs differ.
    one(connection, "SELECT FIRST 1 CODE FROM HARD ORDER BY CODE WITH LOCK")
    current = catalog_record(connection, identifier, lock=True) if identifier is not None else None
    if identifier is not None and not current:
        raise ValidationError("Produsul sau grupa nu mai există. Reîncarcă nomenclatorul.")
    if current and change.get("expected") != catalog_revision(current):
        raise ValidationError("Produsul sau grupa a fost modificat între timp. Reîncarcă nomenclatorul înainte de salvare.")
    usage = catalog_usage(connection, identifier) if current else {"reference_count": 0, "active_child_count": 0, "child_count": 0}
    if action == "delete":
        if not current:
            raise ValidationError("Selectează produsul sau grupa de șters.")
        if usage["child_count"]:
            raise ValidationError("Grupa conține produse sau subgrupe. Mută-le înainte de ștergere.")
        if usage["reference_count"]:
            raise ValidationError("Produsul sau grupa este utilizat în documente, stocuri ori alte legături. Îl poți dezactiva, fără ștergere.")
        cursor = connection.cursor()
        cursor.execute("DELETE FROM HARD WHERE CODE=?", (identifier,))
        return {"action": "delete", "id": identifier, "before": current, "after": None}
    kind = change.get("kind")
    if kind not in ("product", "folder"):
        raise ValidationError("Alege produs sau grupă de nomenclator.")
    folder = kind == "folder"
    if current and bool(current["ISFOLDER"]) != folder:
        raise ValidationError("Un produs nu poate fi transformat în grupă sau invers.")
    values = change.get("values")
    allowed = {"code", "name", "parent_id", "unit_id", "product_type", "vat_percent", "with_serial", "disabled", "sort_order", "auto_code", *CATALOG_TEXT}
    if not isinstance(values, dict) or set(values) - allowed:
        raise ValidationError("Câmpurile nomenclatorului nu sunt valide.")
    row = dict(current or {})
    name = clean_text(values.get("name", row.get("NAME")), "Denumirea", 250)
    code = optional_text(values.get("code", row.get("PRODUCTCODE")), "Codul", 25)
    if not folder and not code and current is None:
        from product_defaults import next_product_code
        code = next_product_code(sql(connection, "SELECT PRODUCTCODE FROM HARD"))
    if not folder and not code and current is not None and row.get("PRODUCTCODE"):
        raise ValidationError("Codul produsului nu poate fi gol.")
    if code and one(connection, "SELECT CODE FROM HARD WHERE UPPER(TRIM(PRODUCTCODE))=UPPER(?) AND CODE<>?", (code, identifier or -1)):
        raise ValidationError("Codul există deja în nomenclator: " + code)
    parent = integer(values.get("parent_id", row.get("PARENTCODE")), "Grupa părinte", optional=True)
    parent = parent or None
    parent_unchanged = current is not None and parent == (row.get("PARENTCODE") or None)
    visited = {identifier} if identifier is not None else set()
    ancestor = parent
    lineage = []
    while ancestor is not None:
        if ancestor in visited:
            raise ValidationError("Grupa părinte creează o legătură circulară. Alege o grupă din afara propriei substructuri.")
        visited.add(ancestor)
        entry = catalog_record(connection, ancestor)
        if not entry or entry["ISFOLDER"] not in (1, "1") or (not parent_unchanged and str(entry["DISABLED"] or "").strip().upper() in ("1", "T", "TRUE")):
            raise ValidationError("Grupa părinte nu există, este dezactivată sau nu este o grupă.")
        lineage.append(entry)
        ancestor = entry["PARENTCODE"] or None
    duplicate = one(connection, "SELECT CODE FROM HARD WHERE UPPER(TRIM(NAME))=UPPER(?) AND CODE<>? AND " +
        ("ISFOLDER=1 AND (PARENTCODE=? OR (PARENTCODE IS NULL AND ? IS NULL))" if folder else "ISFOLDER IS NULL"),
        (name, identifier or -1, parent, parent) if folder else (name, identifier or -1))
    if duplicate:
        raise ValidationError("Denumirea există deja în această grupă." if folder else "Denumirea produsului există deja în nomenclator.")
    inherited_unit = next((entry["UNITOFMEASURE"] for entry in lineage if entry["UNITOFMEASURE"] is not None), 1)
    unit_value = values.get("unit_id", row.get("UNITOFMEASURE", None if folder else inherited_unit))
    if not folder and unit_value in (None, "") and (current is None or row.get("UNITOFMEASURE") is not None):
        unit_value = inherited_unit
    unit = integer(unit_value, "Unitatea", optional=folder or bool(current and row.get("UNITOFMEASURE") is None))
    if unit is not None and not one(connection, "SELECT CODE FROM MEASUREUNITS WHERE CODE=?", (unit,)):
        raise ValidationError("Unitatea de măsură nu există în TN.")
    known_types = [int(r["PRODUCTTYPE"]) for r in sql(connection, "SELECT DISTINCT PRODUCTTYPE FROM HARD WHERE ISFOLDER IS NULL AND PRODUCTTYPE IS NOT NULL")]
    inherited_type = next((entry["PRODUCTTYPE"] for entry in lineage if entry["PRODUCTTYPE"] is not None), known_types[0] if len(known_types) == 1 else 45)
    type_value = values.get("product_type", row.get("PRODUCTTYPE", None if folder else inherited_type))
    if not folder and type_value in (None, "") and (current is None or row.get("PRODUCTTYPE") is not None):
        type_value = inherited_type
    product_type = integer(type_value, "Tipul produsului", optional=folder or bool(current and row.get("PRODUCTTYPE") is None))
    if product_type is not None and product_type not in known_types:
        raise ValidationError("Tipul produsului trebuie să fie un tip existent în TN.")
    inherited_vat = next((entry["VATPERCENT"] for entry in lineage if entry["VATPERCENT"] is not None), "20")
    vat_value = values.get("vat_percent", row.get("VATPERCENT", None if folder else inherited_vat))
    if not folder and vat_value in (None, "") and (current is None or row.get("VATPERCENT") is not None):
        vat_value = inherited_vat
    vat = None if vat_value in (None, "") and (folder or bool(current and row.get("VATPERCENT") is None)) else money(vat_value, "TVA")
    if vat is not None and not one(connection, "SELECT PERCENTVALUE FROM VATPERCENTS WHERE PERCENTVALUE=?", (vat,)):
        raise ValidationError("Cota TVA nu există în TN.")
    serial_value = values.get("with_serial", None if folder and not current else bool(row.get("WITHSERIAL")) if current else True)
    serial = flag(serial_value, "Evidența cu numere de serie", optional=folder)
    disabled = flag(values.get("disabled", str(row.get("DISABLED") or "").strip().upper() in ("1", "T", "TRUE")), "Dezactivat")
    order = integer(values.get("sort_order", row.get("ORDERNUM")), "Ordinea", optional=True)
    if disabled and folder and usage["active_child_count"]:
        raise ValidationError("Grupa conține produse sau subgrupe active. Mută-le ori dezactivează-le înaintea grupei.")
    if current and not folder and usage["structural_fields_locked"]:
        if unit != row["UNITOFMEASURE"] or product_type != row["PRODUCTTYPE"] or bool(serial) != bool(row["WITHSERIAL"]):
            raise ValidationError("Produsul este deja utilizat. Unitatea, tipul și evidența seriilor se păstrează pentru documentele și stocurile existente.")
    updated = {"PRODUCTCODE": code, "NAME": name, "PARENTCODE": parent, "UNITOFMEASURE": unit,
        "PRODUCTTYPE": product_type, "VATPERCENT": vat, "WITHSERIAL": serial,
        "DISABLED": "1" if disabled else None, "ORDERNUM": order}
    for normal, (field, limit) in CATALOG_TEXT.items():
        updated[field] = optional_text(values.get(normal, row.get(field)), normal, limit)
    if current:
        cursor = connection.cursor()
        cursor.execute("UPDATE HARD SET " + ",".join(field + "=?" for field in updated) + " WHERE CODE=?", (*updated.values(), identifier))
    else:
        identifier = next_id(connection, "HARD_GEN")
        insert(connection, "HARD", {"CODE": identifier, "ISFOLDER": 1 if folder else None,
            "PLACEQTY": Decimal(1), "WEIGHTCOEF": Decimal(1), **updated})
    return {"action": "save", "id": identifier, "before": current, "after": catalog_record(connection, identifier)}


def probe_connection(connection):
    expected = int(one(connection, "SELECT COUNT(*) AS N FROM RDB$RELATIONS WHERE TRIM(RDB$RELATION_NAME) IN ('HARD','MAINCONST','ORGSINFO')")["N"])
    if expected != 3:
        raise ValidationError("Baza este accesibilă, dar structura TN nu a fost confirmată.")
    # A bootstrap identity can read metadata while being unable to use TN.
    # Preparing zero-row queries checks actual SELECT grants without fetching
    # products, documents or stored application credentials.
    try:
        for table, column in (("HARD", "CODE"), ("MAINCONST", "LOCALCURRENCYCODE"),
                              ("ORGSINFO", "CODE"), ("JORNALDOC", "CODE"),
                              ("DOCORDMAIN", "CODE"), ("DOCCASH", "CODE")):
            # SELECT * can prepare unrelated computed fields backed by old
            # UDF modules. Check ordinary columns actually used by MiniTN.
            sql(connection, "SELECT FIRST 0 " + column + " FROM " + table)
    except fdb.DatabaseError:
        raise ValidationError("Contul Firebird nu poate citi tabelele necesare TN. Verifică datele din [ServSettings].") from None
    return {"connected": True, "structure": "TN", "database_path": connection.database_name, "access": "read_only"}


def resolve_credentials(database_path, descriptor):
    """Follow TN's initial account -> GET_DBPASSWORD -> working account flow.

    A successful result contains private connection material for the parent
    process only. Never use this operation without an explicit service target.
    """
    failure = "Conectarea inițială TN nu a permis obținerea și verificarea contului de lucru. Verifică Tn.ini și baza selectată."
    if not isinstance(descriptor, dict) or descriptor.get("mode") != "server":
        raise ValidationError(failure)
    initial, working = None, None
    try:
        initial = connect(database_path, readonly=True, server_connection=descriptor)
        # TN stores a 200-byte encrypted packet in a TEXT BLOB. Request it as
        # binary so charset conversion cannot alter ciphertext before decoding.
        identity = one(initial, "SELECT DBUSERNAME,CAST(DBPASSWORD AS BLOB SUB_TYPE 0) AS DBPASSWORD FROM GET_DBPASSWORD")
        if not isinstance(identity, dict):
            raise ValidationError(failure)
        username, password = identity.get("DBUSERNAME"), identity.get("DBPASSWORD")
        username = username.strip() if isinstance(username, str) else username
        if isinstance(password, bytes):
            from tn_passwords import decode_database_password
            password = decode_database_password(password)
        if (not isinstance(username, str) or not username or len(username) > 128 or username.casefold() == "dbpass"
                or any(ord(character) < 32 for character in username) or '"' in username
                or not isinstance(password, str) or not password or len(password) > 512
                or any(ord(character) < 32 for character in password)):
            raise ValidationError(failure)
        # Close the bootstrap transaction before opening the verified account.
        initial.rollback()
        initial.close()
        initial = None
        working_descriptor = dict(descriptor, user=username, password=password)
        working = connect(database_path, readonly=True, server_connection=working_descriptor)
        checked = probe_connection(working)
        if checked.get("connected") is not True or checked.get("access") != "read_only":
            raise ValidationError(failure)
        return {"connected": True, "user": username, "password": password,
                "database_path": checked["database_path"], "access": "read_only"}
    except BaseException:
        # Even a driver exception can echo the derived password, which the
        # caller does not know yet. No underlying diagnostics cross this path.
        raise ValidationError(failure) from None
    finally:
        for connection in (initial, working):
            if connection is not None:
                try:
                    connection.rollback()
                except BaseException:
                    pass
                try:
                    connection.close()
                except BaseException:
                    pass


def main():
    request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    operation = request["operation"]
    if operation not in ("snapshot", "inventory_snapshot", "inventory_catalog", "apply", "catalog_item", "catalog_mutate", "probe", "resolve_credentials"):
        raise ValidationError("Operație necunoscută.")
    if operation == "resolve_credentials":
        return resolve_credentials(request["database_path"], request.get("server_connection"))
    connection = connect(request["database_path"], readonly=operation in ("snapshot", "inventory_snapshot", "inventory_catalog", "catalog_item", "probe"), server_connection=request.get("server_connection"),
        allow_source_write=(request.get("plan", {}).get("allow_selected_source_write") is True or
            request.get("change", {}).get("allow_selected_source_write") is True))
    try:
        if operation == "inventory_catalog":
            connection.default_tpb = (fdb.isc_tpb_read, fdb.isc_tpb_concurrency, fdb.isc_tpb_nowait)
            from inventory_tn import catalog_snapshot
            result = catalog_snapshot(connection)
            connection.rollback()
        elif operation == "inventory_snapshot":
            # A single consistent Firebird snapshot covers all eight reads.
            connection.default_tpb = (fdb.isc_tpb_read, fdb.isc_tpb_concurrency, fdb.isc_tpb_nowait)
            from inventory_tn import inventory_snapshot
            result = inventory_snapshot(connection)
            connection.rollback()
        elif operation == "probe":
            result = probe_connection(connection)
            connection.rollback()
        elif operation == "snapshot":
            result = snapshot(connection)
            connection.rollback()
        elif operation == "catalog_item":
            result = catalog_item(connection, request["id"])
            connection.rollback()
        elif operation == "catalog_mutate":
            result = catalog_mutate(connection, request["change"])
            connection.commit()
        else:
            result = apply(connection, request["plan"], request["import_id"])
            connection.commit()
        return result
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(json.dumps({"ok": True, "result": main()}, ensure_ascii=False, default=encode))
    except BaseException as exc:
        print(json.dumps({"ok": False, "error": str(exc), "error_type": type(exc).__name__}, ensure_ascii=False))
        sys.exit(1)
