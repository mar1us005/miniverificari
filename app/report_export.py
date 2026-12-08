"""Excel report of one supplier statement verification (read-only, from the saved run)."""
from __future__ import annotations

from decimal import Decimal
import io

STATUS = {"matched": "Există în TN", "new": "Lipsește în TN (nou)", "update": "De completat în TN", "review": "De verificat"}
KINDS = {"receipt": "Intrare", "payment": "Plată", "return": "Retur"}


def _number(value):
    try:
        return float(Decimal(str(value)))
    except Exception:
        return None


def build_workbook(model, imports=()):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    bold = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="DDE6F2")
    good, bad = PatternFill("solid", fgColor="D8F0DF"), PatternFill("solid", fgColor="F8D7D7")
    book = Workbook()

    sheet = book.active
    sheet.title = "Verificare"
    supplier, source, summary = model.get("supplier", {}), model.get("source", {}), model.get("summary", {})
    projected, expected = _number(summary.get("projected_balance_usd")), _number(summary.get("expected_balance_usd"))
    current = _number(summary.get("current_balance_usd"))
    rows = [
        ("Act de verificare cu agentul", supplier.get("name")),
        ("Fișier", source.get("filename")),
        ("Perioada", f"{source.get('period_start', '')} — {source.get('period_end', '')}"),
        ("Format", source.get("format")),
        (None, None),
        ("Sold inițial în raport (USD)", _number(source.get("opening_usd"))),
        ("Sold inițial în TN (USD)", _number(summary.get("database_opening_usd"))),
        ("Sold final în raport (USD)", expected),
        ("Sold TN la sfârșitul perioadei (USD)", current),
        ("Diferență TN - raport acum (USD)", None if current is None or expected is None else round(current - expected, 2)),
        ("Sold TN după documentele selectate (USD)", projected),
        ("Diferență după înregistrare (USD)", _number(summary.get("projected_difference_usd"))),
    ]
    for label, value in rows:
        sheet.append([label, value])
    for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row):
        row[0].font = bold
        if isinstance(row[1].value, float):
            row[1].number_format = "#,##0.00"
    difference_now = sheet.cell(row=10, column=2)
    difference_now.fill = good if difference_now.value == 0 else bad
    difference_after = sheet.cell(row=12, column=2)
    difference_after.fill = good if difference_after.value == 0 else bad
    sheet.append([])
    sheet.append(["Situația documentelor", "Număr"])
    sheet.cell(row=sheet.max_row, column=1).font = bold
    for key, label in STATUS.items():
        sheet.append([label, summary.get("counts", {}).get(key, 0)])
    for warning in model.get("warnings", []):
        sheet.append(["Observație", warning.get("message")])
    sheet.column_dimensions["A"].width = 44
    sheet.column_dimensions["B"].width = 60

    documents = book.create_sheet("Documente")
    headers = ["Tip", "Nr. în raport", "Data raport", "Sumă raport USD", "Stare", "Doc. TN", "Data TN", "Sumă TN USD", "Diferență USD", "Contract", "Sold curent raport", "Observații"]
    documents.append(headers)
    for doc in model.get("documents", []):
        amount, existing = _number(doc.get("amount_usd")), _number(doc.get("existing_amount_usd"))
        documents.append([KINDS.get(doc.get("kind"), doc.get("kind")), doc.get("source_number"), doc.get("date"), amount,
                          STATUS.get(doc.get("status"), doc.get("status")), doc.get("existing_document_number"), doc.get("existing_date"),
                          existing, None if existing is None or amount is None else round(amount - existing, 2),
                          doc.get("contract_name"), _number(doc.get("source_running_balance_usd")), "; ".join(doc.get("notes") or [])])
        row = documents.max_row
        documents.cell(row=row, column=5).fill = good if doc.get("status") == "matched" else bad
    for doc in model.get("extra_database_documents", []):
        documents.append([KINDS.get(doc.get("kind"), doc.get("kind")), None, None, None, "Doar în TN (lipsește din raport)",
                          doc.get("code"), doc.get("date"), _number(doc.get("amount")), None, doc.get("contract"), None, ""])
        documents.cell(row=documents.max_row, column=5).fill = bad

    lines = book.create_sheet("Produse")
    lines.append(["Document", "Data", "Articol furnizor", "Denumire furnizor", "Cantitate", "Sumă USD", "Produs TN (id)", "Produs nou (cod)", "Produs nou (denumire)", "Potrivire"])
    for doc in model.get("documents", []):
        for line in doc.get("lines", []):
            new = line.get("create_product") or {}
            lines.append([doc.get("source_number"), doc.get("date"), line.get("article"), line.get("name"), _number(line.get("quantity")),
                          _number(line.get("amount_usd")), line.get("product_id"), new.get("code"), new.get("name"), line.get("mapping_confidence")])

    if imports:
        log = book.create_sheet("Înregistrări")
        log.append(["Data", "Stare", "Documente", "Produse create", "Sold TN după", "Sold raport", "Coincide", "Copie de siguranță"])
        for item in imports:
            check = item.get("balance_check") or {}
            log.append([item.get("started_at"), item.get("status"), item.get("documents"), item.get("products"),
                        _number(check.get("projected_usd")), _number(check.get("report_usd")),
                        None if not check else ("DA" if check.get("matches") else "NU"), item.get("backup_path")])

    for ws in (documents, lines) + ((book["Înregistrări"],) if imports else ()):
        for cell in ws[1]:
            cell.font, cell.fill = bold, header_fill
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.freeze_panes = "A2"
        for index, column in enumerate(ws.columns, 1):
            width = max((len(str(cell.value)) for cell in column if cell.value is not None), default=8)
            ws.column_dimensions[get_column_letter(index)].width = min(max(width + 2, 10), 60)
            for cell in column[1:]:
                if isinstance(cell.value, float):
                    cell.number_format = "#,##0.00"
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()
