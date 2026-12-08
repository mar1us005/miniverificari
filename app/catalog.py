"""Faithful, non-mutating projection of the TN HARD nomenclature.

HARD.ISFOLDER and HARD.PARENTCODE define product groups. PRODUCTTYPE is a
separate technical field and must never be mistaken for that group hierarchy.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import hashlib
import json


CATALOG_TEXT_FIELDS = {"vendor_product_code": "VENDORPRODCODE", "barcode": "BARCODE",
    "part_number": "PARTNUMBER", "article": "ARTICUL", "short_name": "SHORTNAME", "description": "DESCRIPTION"}


def catalog_revision(row):
    """Stable optimistic revision shared by the projection and transaction writer."""
    number = row.get("VATPERCENT")
    try:
        number = format(Decimal(str(number)).normalize(), "f") if number is not None else None
    except (InvalidOperation, ValueError):
        number = str(number)
    values = {key: row.get(key) for key in ("CODE", "PRODUCTCODE", "NAME", "PARENTCODE", "UNITOFMEASURE", "PRODUCTTYPE", "ORDERNUM")}
    values.update(ISFOLDER=_flag(row.get("ISFOLDER")), DISABLED=_flag(row.get("DISABLED")),
        WITHSERIAL=None if row.get("WITHSERIAL") is None else _flag(row.get("WITHSERIAL")), VATPERCENT=number)
    values.update({field: row.get(field) for field in CATALOG_TEXT_FIELDS.values()})
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _id(value):
    if value is None or value == "":
        return None
    return int(value)


def _flag(value):
    return str(value or "").strip().lower() in ("1", "t", "true", "yes")


def _number(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _decimal_text(value):
    if value is None or value == "":
        return None
    try:
        return format(Decimal(str(value)).normalize(), "f")
    except (InvalidOperation, ValueError):
        return str(value)


def build_catalog(snapshot):
    """Return all rows, paths and a checked folder tree, without changing IDs.

    Rows with invalid parents or cycles remain in the flat nomenclature and
    diagnostics. They are not silently moved to another group or duplicated in
    the normal tree. Root products are valid and stay parentless.
    """
    rows = snapshot.get("product_catalog", [])
    units = {_id(u.get("CODE", u.get("id"))): str(u.get("NAME", u.get("name", ""))).strip()
             for u in snapshot.get("units", [])}
    nodes, source_order, duplicate_ids = {}, {}, []
    for index, row in enumerate(rows):
        code = _id(row["CODE"])
        if code in nodes:
            duplicate_ids.append(code)
            continue
        source_order[code] = index
        nodes[code] = row
    is_folder = {code: _flag(row.get("ISFOLDER")) for code, row in nodes.items()}
    parents = {code: _id(row.get("PARENTCODE")) for code, row in nodes.items()}
    folders = {code for code in nodes if is_folder[code]}
    product_ids = set(nodes) - folders
    roots = {code for code in folders if parents[code] in (None, 0)}
    unfiled = {code for code in product_ids if parents[code] in (None, 0)}
    orphans = {code for code in nodes if parents[code] not in (None, 0) and parents[code] not in nodes}
    parent_not_folder = {code for code in nodes if parents[code] in nodes and not is_folder[parents[code]]}
    cycle_ids, paths, invalid_paths = set(), {}, set()
    for code in nodes:
        chain, positions, current, valid = [], {}, code, True
        while current in nodes:
            if current in positions:
                cycle_ids.update(chain[positions[current]:])
                valid = False
                break
            positions[current] = len(chain)
            chain.append(current)
            parent = parents[current]
            if parent in (None, 0):
                break
            if parent not in nodes or not is_folder.get(parent):
                valid = False
                break
            current = parent
        paths[code] = list(reversed(chain))
        if not valid:
            invalid_paths.add(code)

    def ordering(code):
        order = _number(nodes[code].get("ORDERNUM"))
        # Explicit TN order comes first; source query is ordered by HARD.CODE.
        return (order if order is not None else code, source_order[code])

    child_folders, direct_products = defaultdict(list), defaultdict(list)
    for code in sorted(nodes, key=ordering):
        parent = parents[code]
        if is_folder[code]:
            if parent in folders and code not in invalid_paths:
                child_folders[parent].append(code)
        else:
            direct_products[parent].append(code)
    type_counts = Counter(_id(nodes[code].get("PRODUCTTYPE")) for code in product_ids
                          if nodes[code].get("PRODUCTTYPE") is not None)
    types = [{"id": code, "name": f"Tip TN {code}", "product_count": count,
              "source": "HARD.PRODUCTTYPE"} for code, count in sorted(type_counts.items())]

    def ancestors_for(code):
        return [ancestor for ancestor in paths[code] if is_folder[ancestor]]

    def entry(code):
        row = nodes[code]
        ancestors = ancestors_for(code)
        group_names = [str(nodes[ancestor].get("NAME") or "") for ancestor in ancestors]
        name = str(row.get("NAME") or "")
        name_path = group_names if is_folder[code] else group_names + [name]
        unit = _id(row.get("UNITOFMEASURE"))
        ptype = _id(row.get("PRODUCTTYPE"))
        return {"id": code, "code": row.get("PRODUCTCODE") or "", "name": name,
                "revision": catalog_revision(row),
                **{key: row.get(field) or "" for key, field in CATALOG_TEXT_FIELDS.items()},
                "parent_id": parents[code], "source_parent_id": parents[code],
                "is_folder": is_folder[code], "disabled": _flag(row.get("DISABLED")),
                "disabled_raw": row.get("DISABLED"), "unit_id": unit,
                "unit_name": units.get(unit), "product_type": ptype,
                "product_type_name": f"Tip TN {ptype}" if ptype is not None else None,
                "with_serial": row.get("WITHSERIAL"),
                "vat_percent": _decimal_text(row.get("VATPERCENT")),
                "sort_order": _number(row.get("ORDERNUM")), "source_order": source_order[code],
                "path_ids": ancestors, "path_names": group_names,
                "path": " / ".join(name_path), "full_path": " / ".join(name_path),
                "folder_path": " / ".join(group_names[:-1] if is_folder[code] else group_names),
                "depth": max(0, len(ancestors) - 1) if is_folder[code] else len(ancestors),
                "hierarchy_valid": code not in invalid_paths}

    entries = {code: entry(code) for code in nodes}

    def defaults(code, descendant_ids):
        # These are suggested creation defaults, never replacement source values.
        lineage = list(reversed(ancestors_for(code)))
        value = {}
        for source_key, output_key in (("UNITOFMEASURE", "unit_id"), ("PRODUCTTYPE", "product_type"),
                                       ("VATPERCENT", "vat_percent"), ("WITHSERIAL", "with_serial")):
            inherited = next((nodes[a][source_key] for a in lineage if nodes[a].get(source_key) is not None), None)
            if inherited is None and source_key in ("UNITOFMEASURE", "PRODUCTTYPE"):
                observed = {nodes[p].get(source_key) for group in descendant_ids for p in direct_products[group]
                            if nodes[p].get(source_key) is not None}
                if len(observed) == 1:
                    inherited = next(iter(observed))
            if source_key == "PRODUCTTYPE" and inherited is None and len(type_counts) == 1:
                inherited = next(iter(type_counts))
            value[output_key] = _decimal_text(inherited) if source_key == "VATPERCENT" else inherited
        return value

    flat_folder_ids = []

    def tree_node(code):
        nested = [tree_node(child) for child in child_folders[code]]
        descendant_ids = [code] + [descendant for child in nested for descendant in child["descendant_folder_ids"]]
        item = dict(entries[code])
        item.update(children=nested, product_count_direct=len(direct_products[code]),
                    product_count_total=len(direct_products[code]) + sum(c["product_count_total"] for c in nested),
                    descendant_folder_ids=descendant_ids, defaults=defaults(code, descendant_ids))
        entries[code].update({k: item[k] for k in ("product_count_direct", "product_count_total", "descendant_folder_ids", "defaults")})
        return item

    tree = [tree_node(code) for code in sorted(roots, key=ordering)]

    def flatten(items):
        for item in items:
            flat_folder_ids.append(item["id"])
            flatten(item["children"])
    flatten(tree)
    # Keep invalid groups accessible in the flat source representation.
    tree_folder_ids = set(flat_folder_ids)
    flat_folder_ids += [code for code in sorted(folders, key=ordering) if code not in tree_folder_ids]
    for code in flat_folder_ids:
        entries[code].setdefault("product_count_direct", len(direct_products[code]))
        entries[code].setdefault("product_count_total", len(direct_products[code]))
        entries[code].setdefault("descendant_folder_ids", [code])
        if "defaults" not in entries[code]:
            entries[code]["defaults"] = defaults(code, [code])
    duplicates = defaultdict(list)
    folder_names = defaultdict(list)
    for code, row in nodes.items():
        if row.get("PRODUCTCODE") and str(row["PRODUCTCODE"]).strip():
            duplicates[str(row["PRODUCTCODE"]).strip().casefold()].append(code)
        if is_folder[code]:
            folder_names[str(row.get("NAME") or "").casefold()].append(code)
    duplicate_codes = [{"code": nodes[codes[0]]["PRODUCTCODE"], "ids": codes}
                       for codes in duplicates.values() if len(codes) > 1]
    duplicate_names = [{"name": nodes[codes[0]]["NAME"], "ids": codes,
                        "paths": [entries[c]["full_path"] for c in codes]}
                       for codes in folder_names.values() if len(codes) > 1]
    integrity = {"source": "HARD.CODE / HARD.PARENTCODE / HARD.ISFOLDER",
        "total_records": len(rows), "unique_records": len(nodes),
        "folder_count": len(folders), "product_count": len(product_ids),
        "root_folder_count": len(roots), "nested_folder_count": len(folders - roots),
        "root_product_count": len(unfiled), "unfiled_product_count": len(unfiled),
        "disabled_product_count": sum(entries[c]["disabled"] for c in product_ids),
        "disabled_folder_count": sum(entries[c]["disabled"] for c in folders),
        "parent_links_checked": len(nodes), "orphan_ids": sorted(orphans),
        "parent_not_folder_ids": sorted(parent_not_folder), "cycle_ids": sorted(cycle_ids),
        "invalid_path_ids": sorted(invalid_paths), "duplicate_ids": sorted(set(duplicate_ids)),
        "duplicate_codes": duplicate_codes, "duplicate_folder_names": duplicate_names,
        "ok": not (orphans or parent_not_folder or cycle_ids or duplicate_ids or duplicate_codes)}
    return {"products": [entries[c] for c in sorted(product_ids, key=ordering)],
            "product_folders": [entries[c] for c in flat_folder_ids],
            "catalog_tree": tree, "catalog_integrity": integrity,
            "unfiled_products": [entries[c] for c in sorted(unfiled, key=ordering)],
            "units": [{"id": identifier, "name": name} for identifier, name in units.items() if identifier is not None],
            "product_types": types,
            "vat_percents": [_decimal_text(r.get("PERCENTVALUE")) for r in snapshot.get("vat_percents", [])]}
