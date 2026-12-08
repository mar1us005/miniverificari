"""Local, editable product proposals based on the TN catalog's naming style.

These helpers never reserve a code or create a product. The transaction writer
must still check the proposed code against the current database at apply time.
"""
from __future__ import annotations

from collections import Counter
import re
import unicodedata
from typing import Iterable


PRODUCT_CODE_START = 652
_CODE = re.compile(r"^PRO([0-9]{4,})$", re.IGNORECASE)
_CAPACITY = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(GB|TB)\b", re.IGNORECASE)
_SCREEN = re.compile(r"(?<!\w)(\d{1,2}(?:[.,]\d+)?)\s*(?:\"|''|inch\b)", re.IGNORECASE)
_QUOTED = re.compile(r'"([^"\r\n]+)"')
_CPU = re.compile(
    r"\b(?:(?:Intel|AMD)\s+)?(?:Core\s+)?"
    r"(?:Ultra\s+[3579]\s+\d{3,5}[A-Z0-9-]*|i[3579]-?\d{3,5}[A-Z0-9-]*|"
    r"Ryzen\s+[3579]\s+(?:PRO\s+)?\d{3,5}[A-Z0-9-]*)\b", re.IGNORECASE)
_GPU = re.compile(r"\b(?:(?:NVIDIA|GeForce)\s+)*(?:RTX|GTX|MX)\s*\d{3,4}(?:\s*Ti)?(?:\s+\d+\s*GB)?\b", re.IGNORECASE)
_COLORS = re.compile(r"\b(?:Space\s+Gr[ae]y|Black/Silver|Silver/Black|Black|White|Silver|Gr[ae]y|Blue|Pink|Green|Red)\b", re.IGNORECASE)
_OS = re.compile(r"\b(?:Windows|Win)\s*(?:10|11)(?:\s+(?:Pro|Home))?\b", re.IGNORECASE)
_REVISION = re.compile(r"\b(?:v(?:er(?:sion)?)?\.?|rev(?:ision)?\.?)\s*\d+(?:[._-]\d+)*\b", re.IGNORECASE)
_PANELS = re.compile(r"\b(?:WQXGA\+?|WUXGA\+?|FHD\+?|QHD\+?|OLED|IPS|Touchscreen|Touch)\b", re.IGNORECASE)
_BRANDS = ("Western Digital", "Silicon Power", "be quiet!", "TP-LINK", "Ubiquiti", "DeepCool", "Cablexpert",
    "Gigabyte", "ASRock", "Kingston", "Samsung", "Corsair", "Crucial", "Seagate", "Thermaltake",
    "Chieftec", "Patriot", "G.SKILL", "T-FORCE", "Lenovo", "Apple", "ASUS", "Acer", "DELL", "HP", "MSI",
    "Intel", "AMD", "ORICO", "BenQ", "XIAOMI", "Mijia", "Gembird", "Sven", "Canon", "Epson", "WD")
_PREFIXES = ("Power Supply ATX", "Power Supply", "Monitor Mount", "External HDD Case", "External SSD Case", "External Case", "External HDD", "External SSD",
    "Surge Protector", "Wireless Router", "Network Camera", "Network NVR", "Flash Drive", "Liquid Cooler",
    "Additional Cooler", "Docking Station", "Notebook", "Videocard", "Memorie", "Cartridge", "Conditioner",
    "Monitor", "Adapter", "Keyboard", "Headset", "Speakers", "Mouse", "Cooler", "Cable", "Case", "CPU",
    "MB", "SSD", "HDD", "Ubiquiti", "Switch", "Router", "Printer", "MFD", "UPS", "NAS", "TV")


def _rows(value):
    if isinstance(value, dict):
        return value.get("product_catalog", value.get("products", []))
    return value or []


def _field(row, normal, native, default=None):
    return row.get(normal, row.get(native, default))


def _code(value):
    if isinstance(value, dict):
        value = _field(value, "code", "PRODUCTCODE", "")
    return str(value or "").strip()


def next_product_code(catalog_rows_or_products, reserved_codes: Iterable = (), start=PRODUCT_CODE_START) -> str:
    """Return the next standard PRO code after committed and draft codes.

    The original catalog already contains PRO0652. It therefore receives
    PRO0653, while an empty catalog starts at the requested PRO0652. Dotted
    legacy codes such as PRO.003014 belong to a separate numbering scheme.
    """
    start = int(start)
    if start < 1:
        raise ValueError("Începutul numerotării trebuie să fie pozitiv.")
    occupied = {_code(row).upper() for row in _rows(catalog_rows_or_products)}
    occupied.update(_code(row).upper() for row in (reserved_codes or ()))
    highest = start - 1
    for code in occupied:
        match = _CODE.fullmatch(code)
        if match:
            number = int(match.group(1))
            # Ignore separately padded legacy formats, but allow natural
            # continuation to PRO10000 after PRO9999.
            if code == f"PRO{number:04d}":
                highest = max(highest, number)
    number = highest + 1
    while f"PRO{number:04d}" in occupied:
        number += 1
    result = f"PRO{number:04d}"
    if len(result) > 25:
        raise ValueError("Numerotarea automată depășește limita codului TN.")
    return result


def _clean(value):
    text = str(value or "").translate(str.maketrans({"“": '"', "”": '"', "„": '"', "″": '"', "′": "'",
        "’": "'", "‘": "'", "–": "-", "—": "-", "×": "x", "®": "", "™": ""}))
    # The TN database uses WIN1251. Common Latin diacritics can be proposed
    # in their ASCII spelling; Cyrillic is already representable and retained.
    safe = []
    for character in text:
        try:
            character.encode("cp1251")
        except UnicodeEncodeError:
            if unicodedata.name(character, "").startswith("LATIN"):
                replacement = unicodedata.normalize("NFKD", character).encode("ascii", errors="ignore").decode()
                character = replacement or character
        safe.append(character)
    text = "".join(safe)
    text = re.sub(r"\s+", " ", text).strip().lstrip(". ")
    text = re.sub(r"\s*,\s*", lambda match: "," if match.group() == "," and match.start() > 0 and
        match.end() < len(text) and text[match.start() - 1].isdigit() and text[match.end()].isdigit() else ", ", text)
    return text.strip(" ,;")


def _key(value):
    return re.sub(r"[^\w]+", "", _clean(value).casefold())


def _products(catalog):
    return [row for row in _rows(catalog) if isinstance(row, dict) and not row.get("ISFOLDER") and not row.get("is_folder")
        and _field(row, "name", "NAME", "")]


def _name(row):
    return _clean(_field(row, "name", "NAME", ""))


def _brand(text):
    for brand in _BRANDS:
        if re.search(r"(?<!\w)" + re.escape(brand) + r"(?!\w)", text, re.IGNORECASE):
            return brand
    return None


def _capacities(text):
    return {(m.group(1).replace(",", ".").rstrip("0").rstrip(".") if "." in m.group(1).replace(",", ".") else m.group(1),
        m.group(2).upper()) for m in _CAPACITY.finditer(text)}


def _screen_label(match):
    number = match.group(1).replace(",", ".")
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    return number + '"'


def _revisions(text):
    return _unique(match.group() for match in _REVISION.finditer(_QUOTED.sub(" ", text)))


def _reuse_exact_style(source, products):
    """Reuse only identical names or explicitly identical quoted model IDs.

    A similarity score must never substitute TX20U for TX1U, or an 8 GB/1 TB
    variant for a 16 GB/2 TB variant. This function proposes a *name*, not a
    mapping to the catalog product.
    """
    key = _key(source)
    quoted = {_key(m.group(1)) for m in _QUOTED.finditer(source)}
    for product in products:
        candidate = _name(product)
        if "\ufffd" in candidate:
            continue
        if _key(candidate) == key:
            return candidate
        models = [m.group(1) for m in _QUOTED.finditer(candidate)]
        if "|" in candidate:
            models.append(candidate.rsplit("|", 1)[1].strip())
        strong = [model for model in models if len(_key(model)) >= 4 and any(ch.isdigit() for ch in model)]
        if not quoted or not any(_key(model) in quoted for model in strong):
            continue
        brand = _brand(candidate)
        if not brand or not re.search(r"(?<!\w)" + re.escape(brand) + r"(?!\w)", source, re.IGNORECASE):
            continue
        source_caps, candidate_caps = _capacities(source), _capacities(candidate)
        if source_caps and candidate_caps and source_caps != candidate_caps:
            continue
        if {_key(value) for value in _revisions(source)} != {_key(value) for value in _revisions(candidate)}:
            continue
        if re.search(r"\bSATA", source, re.IGNORECASE) and re.search(r"\bPCIe|\bNVMe", candidate, re.IGNORECASE):
            continue
        if re.search(r"\bPCIe|\bNVMe", source, re.IGNORECASE) and re.search(r"\bSATA", candidate, re.IGNORECASE):
            continue
        source_screen, candidate_screen = _SCREEN.search(source), _SCREEN.search(candidate)
        if source_screen and candidate_screen and _screen_label(source_screen) != _screen_label(candidate_screen):
            continue
        source_color, candidate_color = _COLORS.search(source), _COLORS.search(candidate)
        if source_color and candidate_color and _key(source_color.group()) != _key(candidate_color.group()):
            continue
        return candidate
    return None


def _prefix(name):
    for prefix in _PREFIXES:
        if re.match(re.escape(prefix) + r"(?:\s|$)", name, re.IGNORECASE):
            return prefix
    return None


def _family(source, products, parent_id):
    patterns = ((r"^(?:NB|Notebook|Laptop)\b", "Notebook"),
        (r"\b(?:SSD\s+Enclosure|Enclosure)\b", "External SSD Case" if re.search(r"\bSSD\b|M\.2", source, re.IGNORECASE) else "External HDD Case"),
        (r"^(?:Laser\s+)?Cartridge\b", "Cartridge"),
        (r"^Air\s+conditioner\b", "Conditioner"),
        (r"^Patch\s+Cord\b", "Cable"),
        (r"^(?:RAM|Memory|DDR[345])\b", "Memorie"),
        (r"^(?:Motherboard|Mainboard)\b", "MB"),
        (r"^(?:Video\s*card|VGA|Graphics\s+Card)\b", "Videocard"),
        (r"^(?:PSU|Power\s+Supply)\b", "Power Supply"),
        (r"\b(?:LAN\s+)?Adapter\b", "Adapter"))
    for pattern, family in patterns:
        if re.search(pattern, source, re.IGNORECASE):
            return family
    explicit = _prefix(source)
    if explicit:
        return explicit
    if _SCREEN.match(source):
        return "Monitor"
    if parent_id is not None:
        scoped = [p for p in products if str(_field(p, "parent_id", "PARENTCODE")) == str(parent_id)]
        counts = Counter(filter(None, (_prefix(_name(p)) for p in scoped)))
        if counts:
            family, count = counts.most_common(1)[0]
            if count >= max(1, len(scoped) * .6):
                return family
    return None


def _unique(values):
    result, keys = [], set()
    for value in values:
        value = _clean(value)
        if value and _key(value) not in keys:
            keys.add(_key(value))
            result.append(value)
    return result


def _notebook(source):
    body = re.sub(r"^(?:NB|Notebook|Laptop)\s*", "", source, flags=re.IGNORECASE)
    screen = _SCREEN.search(body)
    cpu = _CPU.search(body)
    gpu = _GPU.search(body)
    os = _OS.search(body)
    color = _COLORS.search(body)
    panels = _unique(m.group() for m in _PANELS.finditer(body))
    capacities_body = _GPU.sub(" ", body)
    capacities = _unique(m.group(1).replace(",", ".") + ("Gb" if m.group(2).upper() == "GB" else "Tb") for m in _CAPACITY.finditer(capacities_body))
    model = body
    for pattern in (_SCREEN, _CPU, _GPU, _CAPACITY, _OS, _COLORS, _PANELS):
        model = pattern.sub(" ", model)
    model = re.sub(r"\b(?:RAM|SSD|HDD)\b", " ", model, flags=re.IGNORECASE)
    model = _clean(re.sub(r"[(),;]+", " ", model))
    # A source with no recognized specifications is kept intact after the
    # category prefix; no model, brand, memory or operating system is guessed.
    parts = ["Notebook " + model]
    if screen:
        parts.append(" ".join([_screen_label(screen), *panels]))
    elif panels:
        parts.append(" ".join(panels))
    if cpu:
        value = re.sub(r"^(?:Intel|AMD)\s+", "", cpu.group(), flags=re.IGNORECASE)
        value = re.sub(r"^Core\s+", "", value, flags=re.IGNORECASE)
        parts.append(value)
    parts.extend(capacities)
    if gpu:
        parts.append(re.sub(r"^(?:(?:NVIDIA|GeForce)\s+)+", "", gpu.group(), flags=re.IGNORECASE))
    if os:
        parts.append(re.sub(r"^Windows", "Win", os.group(), flags=re.IGNORECASE))
    if color:
        parts.append(color.group().title())
    return ", ".join(_unique(parts))


def _monitor(source):
    body = re.sub(r"^Monitor\s+", "", source, flags=re.IGNORECASE)
    # Commercial monitor names in TN keep screen + brand + full model + color,
    # while refresh/contrast/port marketing remains in the source description.
    head = re.split(r"(?<!\d),|,(?!\d)", body, maxsplit=1)[0]
    color = _COLORS.search(body)
    head = _SCREEN.sub(lambda match: _screen_label(match), head)
    head = re.sub(r"^(?:LCD|LED|LCD/LED)\s+", "", head, flags=re.IGNORECASE)
    result = "Monitor " + _clean(head)
    if color and _key(color.group()) not in _key(head):
        result += ", " + color.group().title()
    return result


def _adapter(source):
    brand = _brand(source)
    models = [m.group(1).strip() for m in _QUOTED.finditer(source)]
    if brand and models:
        return ", ".join([f'Adapter {brand} "{models[0]}"', *_revisions(source)])
    return "Adapter " + _clean(re.sub(r"^.*?\bAdapter\s*", "", source, count=1, flags=re.IGNORECASE))


def _cpu(source):
    processor = _CPU.search(source)
    if not processor:
        # AMD models and new series that are not recognized retain their full
        # supplied text instead of being approximated to a nearby catalog CPU.
        return re.sub(r"^CPU\s*", "CPU ", source, flags=re.IGNORECASE)
    brand = "AMD" if re.search(r"\bRyzen\b", processor.group(), re.IGNORECASE) else "Intel"
    model = re.sub(r"^(?:Intel|AMD)\s+", "", processor.group(), flags=re.IGNORECASE)
    if brand == "Intel" and not model.casefold().startswith("core "):
        model = "Core " + model
    parts = ["CPU " + brand + " " + model]
    for package in ("Box", "Tray", "Cooler"):
        if re.search(r"\b" + package + r"\b", source, re.IGNORECASE):
            parts.append(package)
    return ", ".join(parts)


def _ssd(source):
    capacity = _CAPACITY.search(source)
    brand = _brand(source)
    if not capacity or not brand:
        return _generic(source, "SSD")
    brand_match = re.search(r"(?<!\w)" + re.escape(brand) + r"(?!\w)", source, re.IGNORECASE)
    brand_end = brand_match.end()
    if brand == "WD":
        series = re.match(r"\s+(Blue|Black|Red|Purple)\b", source[brand_end:], re.IGNORECASE)
        if series:
            brand += " " + ("BLACK" if series.group(1).casefold() == "black" else series.group(1).title())
            brand_end += series.end()
    quoted = _QUOTED.search(source[brand_end:])
    if quoted:
        model = quoted.group(1)
    else:
        tail = source[brand_end:].strip()
        model = re.split(r",|\b(?:SATA|PCIe|NVMe|M\.2|Read|Write|R/W|Internal|Solid\s+State)\b", tail,
            maxsplit=1, flags=re.IGNORECASE)[0]
        model = _clean(_CAPACITY.sub(" ", model)).strip(' "')
    # A quoted model or a model containing an actual model number is required;
    # otherwise keep the supplier description instead of manufacturing one.
    if not model or (not quoted and not any(character.isdigit() for character in model)):
        return _generic(source, "SSD")
    size = capacity.group(1).replace(",", ".") + capacity.group(2).upper()
    parts = [f'SSD {size} {brand} "{model}"', *_revisions(source)]
    if re.search(r"\bM\.2\b", source, re.IGNORECASE):
        parts.append("M.2")
    pcie = re.search(r"\bPCIe(?:\s*\d(?:\.\d)?(?:\s*x\d)?)?", source, re.IGNORECASE)
    sata = re.search(r"\bSATA(?:\s*(?:III|II|I|[123](?:\.0)?|6Gb/s))?", source, re.IGNORECASE)
    if pcie:
        parts.append(re.sub(r"^pcie", "PCIe", pcie.group(), flags=re.IGNORECASE))
    elif sata:
        parts.append(re.sub(r"^SATA\s*([123])$", r"SATA \1", sata.group(), flags=re.IGNORECASE))
    elif re.search(r"\bNVMe\b", source, re.IGNORECASE):
        parts.append("NVMe")
    return ", ".join(_unique(parts))


def _enclosure(source, family):
    body = re.sub(r"^.*?\bEnclosure\s*", "", source, count=1, flags=re.IGNORECASE)
    body = re.sub(r"^External\s+(?:HDD|SSD)\s+Case\s*", "", body, flags=re.IGNORECASE)
    head = re.split(r"\bUSB\s*\d|,", body, maxsplit=1, flags=re.IGNORECASE)[0]
    if not _brand(head):
        return _generic(source, family)
    parts = [family + " " + _clean(head)]
    if re.search(r"M\.2", source, re.IGNORECASE):
        slot = "M.2"
        if re.search(r"NVMe/SATA", source, re.IGNORECASE):
            slot += " NVMe/SATA"
        elif re.search(r"NVMe", source, re.IGNORECASE):
            slot += " NVMe"
        parts.append(slot)
    usb = re.search(r"\bUSB\s*\d(?:\.\d)?(?:\s+Gen\s*\d(?:x\d)?)?(?:[ /-]*Type[- ]?[AC])?", source, re.IGNORECASE)
    if usb:
        parts.append(usb.group())
    color = _COLORS.search(source)
    if color:
        parts.append(color.group().title())
    return ", ".join(_unique(parts))


def _surge(source):
    brand = _brand(source)
    quoted = _QUOTED.search(source)
    if not brand or not quoted:
        return _generic(source, "Surge Protector")
    parts = [f"Surge Protector {brand} {quoted.group(1)}"]
    sockets = re.search(r"\b(\d+)\s+Sockets?\b", source, re.IGNORECASE)
    length = re.search(r"\b(\d+(?:[.,]\d+)?)\s*m\b", source, re.IGNORECASE)
    if sockets:
        parts.append(sockets.group(1) + " Sockets")
    if length:
        number = length.group(1).replace(",", ".")
        if "." in number:
            number = number.rstrip("0").rstrip(".")
        parts.append(number + "m")
    return ", ".join(parts)


def _generic(source, family):
    aliases = {
        "Memorie": r"^(?:RAM|Memory)\s*",
        "MB": r"^(?:Motherboard|Mainboard)\s*",
        "Videocard": r"^(?:Video\s*card|VGA|Graphics\s+Card)\s*",
        "Conditioner": r"^Air\s+conditioner\s*",
        "Cartridge": r"^(?:Laser\s+)?Cartridge\s*(?:for\s+)?",
        "Power Supply": r"^(?:PSU|Power\s+Supply)\s*",
        "Cable": r"^(?:Patch\s+Cord|Cable)\s*",
    }
    pattern = aliases.get(family)
    if pattern and re.search(pattern, source, re.IGNORECASE):
        return family + " " + re.sub(pattern, "", source, count=1, flags=re.IGNORECASE)
    if _prefix(source) == family:
        return family + source[len(family):]
    return family + " " + source


def suggest_product_name(source_name, catalog_products, parent_id=None) -> str:
    """Propose an editable TN-style name; never choose a product ID.

    Explicit supplier model identifiers are preserved. Similar catalog names
    establish spelling/category conventions, not replacement specifications.
    Unknown categories retain the source wording with normalized whitespace.
    """
    source = _clean(source_name)
    if not source:
        return ""
    products = _products(catalog_products)
    existing = _reuse_exact_style(source, products)
    if existing:
        return existing[:250]
    family = _family(source, products, parent_id)
    if family == "Notebook":
        proposal = _notebook(source)
    elif family == "Monitor":
        proposal = _monitor(source)
    elif family == "Adapter":
        proposal = _adapter(source)
    elif family == "CPU":
        proposal = _cpu(source)
    elif family == "SSD":
        proposal = _ssd(source)
    elif family in ("External HDD Case", "External SSD Case"):
        proposal = _enclosure(source, family)
    elif family == "Surge Protector":
        proposal = _surge(source)
    elif family:
        proposal = _generic(source, family)
    else:
        proposal = source
    return _clean(proposal)[:250].rstrip(" ,;")


def _category_flag(value):
    return str(value or "").strip().casefold() in ("1", "true", "t", "yes")


def _category_folders(folders):
    """Keep only actual active groups whose complete ancestry is valid."""
    if isinstance(folders, dict):
        folders = folders.get("product_folders", folders.get("folders", []))
    nodes = {}
    for row in folders or []:
        try:
            ident = int(_field(row, "id", "CODE"))
            parent = _field(row, "parent_id", "PARENTCODE")
            parent = int(parent) if parent not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            continue
        if ident <= 0:
            continue
        nodes[ident] = {"id": ident, "parent": parent, "name": _name(row),
            "usable": bool(_name(row)) and not _category_flag(_field(row, "disabled", "DISABLED"))
                and row.get("hierarchy_valid", True) is not False}
    result = {}
    for ident, node in nodes.items():
        chain, visited, current = [], set(), ident
        while current is not None:
            ancestor = nodes.get(current)
            if current in visited or not ancestor or not ancestor["usable"]:
                break
            visited.add(current)
            chain.append(ancestor)
            current = ancestor["parent"]
        else:
            result[ident] = {**node, "path": tuple(_key(item["name"]).upper() for item in reversed(chain))}
    return result


def _category_models(name):
    """Literal model identifiers, excluding interfaces and numeric specs."""
    models = [match.group(1) for match in _QUOTED.finditer(name)]
    if "|" in name:
        models.append(name.rsplit("|", 1)[1].strip())
    models += re.findall(r"\b[A-Za-z][A-Za-z0-9./_-]*\d[A-Za-z0-9./_-]*\b", name)
    result = []
    for model in _unique(models):
        key = _key(model)
        if len(key) < 4 or not any(ch.isdigit() for ch in key) or not any(ch.isalpha() for ch in key):
            continue
        if re.fullmatch(r"(?:USB|DDR|GDDR|PCIe|SATA|WiFi|AX|AC|BE|PC4|PC5)\W*\d.*", model, re.IGNORECASE):
            continue
        if _CAPACITY.fullmatch(model) or re.fullmatch(r"\d+(?:[.,]\d+)?(?:Gbps|MHz|Hz|W|V)", model, re.IGNORECASE):
            continue
        result.append(model)
    return result


def suggest_product_category(source_name, products, folders):
    """Propose an existing group ID, leaving uncertain choices to the user.

    Folder labels alone are insufficient for duplicate leaves such as DDR4,
    H, NETWORK CAM or NAS: all decisions use the real parent chain. No group,
    product, account or document is created or changed by this function.
    """
    source = _clean(source_name)
    valid = _category_folders(folders)

    def none(reason="Categoria nu poate fi determinată sigur; alege sau creează o grupă."):
        return {"parent_id": None, "confidence": "none", "reason": reason}

    def proposal(ident, confidence, reason):
        return {"parent_id": ident, "confidence": confidence, "reason": reason}

    def choose(path, confidence="high", reason="Categoria corespunde tipului produsului."):
        wanted = tuple(_key(part).upper() for part in path)
        matches = [f for f in valid.values() if f["path"][-len(wanted):] == wanted]
        if len(matches) == 1:
            return proposal(matches[0]["id"], confidence, reason)
        return none("Există mai multe grupe potrivite; alege ramura corectă din nomenclator." if matches else
            "Nu există o grupă activă potrivită; poți alege sau crea categoria.")

    if not source or not valid:
        return none()
    valid_parents = {str(ident) for ident in valid}
    catalog = [p for p in _products(products)
        if not _category_flag(_field(p, "disabled", "DISABLED"))
        and str(_field(p, "parent_id", "PARENTCODE")) in valid_parents]
    source_family = _family(source, [], None)
    if re.search(r"\b(?:CPU\s+Cooler|Cooler\s+CPU)\b", source, re.IGNORECASE):
        source_family = "Cooler"
    elif re.search(r"^(?:Laptop|Notebook)\s+Bag\b", source, re.IGNORECASE):
        source_family = "Bag"
    # Components mentioned inside a notebook/monitor description must not
    # pull the finished product into CPU, memory or another component group.
    strict_families = {"Notebook", "Monitor", "CPU", "Memorie", "MB", "Videocard", "SSD", "HDD",
        "Monitor Mount", "External HDD Case", "External SSD Case", "Cooler", "Bag", "Adapter"}
    scoped = [p for p in catalog if source_family not in strict_families or
        _family(_name(p), [], None) == source_family]
    exact = {int(_field(p, "parent_id", "PARENTCODE")) for p in scoped if _reuse_exact_style(source, [p])}
    if len(exact) == 1:
        return proposal(exact.pop(), "high", "Același model există deja în această grupă din nomenclator.")
    if len(exact) > 1:
        return none("Același model apare în grupe diferite; alege categoria potrivită.")
    model_matches = []
    for product in scoped:
        for model in _category_models(_name(product)):
            if re.search(r"(?<!\w)" + re.escape(model) + r"(?!\w)", source, re.IGNORECASE):
                model_matches.append((len(_key(model)), int(_field(product, "parent_id", "PARENTCODE"))))
    if model_matches:
        strongest = max(length for length, _ in model_matches)
        parents = {parent for length, parent in model_matches if length == strongest}
        if len(parents) == 1:
            return proposal(parents.pop(), "high" if strongest >= 8 else "medium",
                "Modelul identificat în denumire este folosit în această grupă.")
        return none("Modelul identificat apare în mai multe ramuri ale nomenclatorului.")

    board = re.search(r"^(?:MB|BOARD|Motherboard|Mainboard|Mother\s+Board|Placa\s+de\s+baza)\b", source, re.IGNORECASE)
    if board:
        explicit = set()
        for label, pattern in (("S1700", r"\b(?:LGA\s*|S)1700\b"), ("S1851", r"\b(?:LGA\s*|S)1851\b"),
                ("S1200", r"\b(?:LGA\s*|S)1200\b"), ("AM5", r"\bAM5\b")):
            if re.search(pattern, source, re.IGNORECASE):
                explicit.add(label)
        if len(explicit) > 1:
            return none("Denumirea indică mai multe platforme de placă de bază.")
        chipset_platforms = {"H610": "S1700", "B660": "S1700", "H670": "S1700", "Z690": "S1700",
            "B760": "S1700", "H770": "S1700", "Z790": "S1700", "H810": "S1851", "B860": "S1851",
            "Z890": "S1851", "H410": "S1200", "B460": "S1200", "H470": "S1200", "Z490": "S1200",
            "H510": "S1200", "B560": "S1200", "H570": "S1200", "Z590": "S1200",
            "A620": "AM5", "B650": "AM5", "X670": "AM5", "B850": "AM5", "X870": "AM5"}
        chipset = re.search(r"\b([ABHXZ]\d{3})(?:[A-Z0-9-]*\b)", source, re.IGNORECASE)
        chipset = chipset.group(1).upper() if chipset else None
        inferred = chipset_platforms.get(chipset)
        if explicit and inferred and inferred not in explicit:
            return none("Socketul și chipsetul indică platforme diferite; verifică grupa.")
        platform = next(iter(explicit)) if explicit else inferred
        if not platform:
            if re.search(r"\b(?:AM[234]|LGA\s*\d{3,4}|S\d{4})\b", source, re.IGNORECASE):
                return none("Platforma indicată nu are o grupă identificată; poți crea o subgrupă.")
            return choose(("BOARD",), "medium", "Placă de bază; socketul nu este precizat suficient pentru o subgrupă.")
        path = ("BOARD", platform)
        if platform in ("S1700", "S1851") and chipset and chipset[0] in "HBZ":
            path += (chipset[0],)
        return choose(path, reason="Socketul și chipsetul corespund ramurii plăcii de bază.")

    # Product types with memory in their specifications take precedence over
    # the standalone memory-module detector.
    if re.search(r"^(?:NB|Notebook|Laptop)\b", source, re.IGNORECASE) and source_family != "Bag":
        return choose(("NOTEBOOK",))
    if re.search(r"^(?:CPU|Processor|Procesor)\b|^(?:Intel\s+(?:Core|Pentium|Celeron|Xeon)|AMD\s+(?:Ryzen|Athlon|EPYC))\b", source, re.IGNORECASE) and source_family != "Cooler":
        return choose(("CPU",))
    if re.search(r"^(?:VGA|Videocard|Video\s*card|Graphics\s+Card|Placa\s+video)\b", source, re.IGNORECASE):
        return choose(("GPU",))
    if re.search(r"\b(?:Memory\s+Card|Card\s+Memorie|microSD|SDHC|SDXC)\b", source, re.IGNORECASE):
        return choose(("CARD MEMORIE",))
    memory = re.search(r"^(?:\d+\s*GB\s+)?(?:RAM|Memory|Memorie|SO[- ]?DIMM|SODIMM|UDIMM|DIMM|DDR[345])\b", source, re.IGNORECASE)
    if memory and not re.search(r"^(?:Monitor|SSD|HDD|All.in.One|AIO|PC|Workstation)\b", source, re.IGNORECASE):
        if re.search(r"\b(?:RDIMM|LRDIMM)\b", source, re.IGNORECASE):
            return none("Memoria indică un format server fără grupă dedicată identificată.")
        form = "RAM SODIMM" if re.search(r"\bSO[- ]?DIMM\b|\bSODIMM\b|\b(?:for|pentru)\s+(?:Notebook|Laptop)\b", source, re.IGNORECASE) else \
            "RAM UDIMM" if re.search(r"\b(?:UDIMM|DIMM|Desktop)\b", source, re.IGNORECASE) else None
        if not form:
            return none("Alege RAM UDIMM sau RAM SODIMM; formatul memoriei nu este precizat sigur.")
        generation = re.search(r"\bDDR([345])\b", source, re.IGNORECASE)
        return choose((form, "DDR" + generation.group(1)) if generation else (form,),
            "high" if generation else "medium", "Formatul și generația memoriei corespund acestei ramuri.")

    # Specific compound product types must precede generic words such as
    # monitor, SSD, adapter, mouse and cooler.
    rules = (
        (r"\b(?:Monitor\s+(?:Mount|Arm)|Suport\s+Monitor)\b", ("MONITOR MOUNT",)),
        (r"\b(?:Mouse\s*Pad|Mousepad|Covoras\s+Mouse)\b", ("MOUSE PAD",)),
        (r"\b(?:Keyboard\s*(?:&|and|\+)\s*Mouse|Tastatura\s+(?:si|cu)\s+Mouse)\b", ("KEYBOARD & MOUSE",)),
        (r"\b(?:Enclosure|External\s+(?:SSD|HDD)\s+Case)\b", ("EXTERNAL CASE",)),
        (r"\b(?:External|Portable)\s+SSD\b|\bSSD\s+Extern\b", ("EXTERNAL SSD",)),
        (r"\b(?:External|Portable)\s+HDD\b|\bHDD\s+Extern\b", ("EXTERNAL HDD",)),
        (r"\b(?:CPU\s+Cooler|Cooler\s+CPU|Liquid\s+Cooler|Cooler\s+(?:for|pentru)\s+CPU)\b", ("COOLER CPU",)),
        (r"^(?:Additional\s+Cooler|Case\s+Fan|Ventilator\s+Carcasa)\b", ("ADDITIONAL COOLER",)),
        (r"\b(?:GPU\s+Holder|Suport\s+(?:GPU|Placa\s+Video))\b", ("GPU HOLDER",)),
        (r"^(?:Surge\s+Protector|Prelungitor)\b", ("SOURGE PROTECTOR",)),
        (r"^(?:Docking\s+Station|Dock\b)", ("DOCKING STATION",)),
        (r"^(?:Charger|Incarcator|AC\s+Adapter|Power\s+Adapter)\b", ("CHARGER",)),
        (r"^(?:All.in.One\s+(?:PC|Computer)|AIO)\b", ("AIO",)),
        (r"^(?:Workstation|Statie\s+de\s+Lucru)\b", ("WORKSTATION",)),
        (r"^(?:PC|Mini\s+PC|Desktop\s+(?:PC|Computer))\b", ("PC",)),
        (r"\b(?:Webcam|Web\s+Camera)\b", ("WEBCAM",)),
        (r"^(?:Monitor|LCD(?:/LED)?\s+Monitor)\b", ("MONITOR",)),
        (r"^(?:SSD|Solid\s+State\s+Drive)\b", ("SSD",)),
        (r"^(?:HDD|Hard\s+Disk)\b", ("HDD",)),
        (r"^(?:PSU|Power\s+Supply|Sursa\s+(?:de\s+)?Alimentare)\b", ("PSU",)),
        (r"\b(?:Wireless\s+Adapter|Wi[- ]?Fi\s+(?:USB\s+)?Adapter)\b", ("WIRELESS ADAPTER",)),
        (r"\bAdapter\b|^Adaptor\b", ("ADAPTER",)),
        (r"^(?:Cable|Patch\s+Cord|Cablu)\b", ("CABLE",)),
        (r"^(?:Connector|Conector)\b", ("CONECTOR",)),
        (r"^(?:Flash\s+Drive|USB\s+(?:Flash|Stick))\b", ("FLASH DRIVE",)),
        (r"^(?:Keyboard|Tastatura)\b", ("KEYBOARD",)),
        (r"^Mouse\b", ("MOUSE",)),
        (r"^(?:Headset|Headphones|Casti)\b", ("HEADSET",)),
        (r"^(?:Speakers|Boxe)\b", ("SPEAKERS",)),
        (r"^(?:Microphone|Microfon)\b", ("MICROPHONE",)),
        (r"^(?:Cartridge|Laser\s+Cartridge|Cartus)\b", ("CARTRIGE",)),
        (r"^MFD\b", ("MFD",)), (r"^MFP\b", ("MFP",)),
        (r"^(?:Printer|Imprimanta)\b", ("PRINTER",)),
        (r"^UPS\b", ("UPS",)), (r"^(?:TV|Television|Televizor)\b", ("TV",)),
        (r"^(?:Network\s+(?:NVR|DVR)|NVR|DVR)\b", ("SECURITY", "NWR")),
        (r"\b(?:Security|CCTV)\s+(?:Network\s+|IP\s+)?Camera\b", ("SECURITY", "NETWORK CAM")),
        (r"\b(?:Network\s+(?:Cam|Camera)|IP\s+Camera)\b", ("NETWORK CAM",)),
        (r"\b(?:Security\s+NAS)\b", ("SECURITY", "NAS")),
        (r"^NAS\b", ("NAS",)), (r"^(?:Wireless\s+)?Router\b", ("ROUTER",)),
        (r"^(?:Network\s+)?Switch\b", ("SWITCH",)),
        (r"\b(?:Access\s+Point|Wi[- ]?Fi\s+AP)\b.*\bUbiquiti\b", ("SECURITY",)),
        (r"^(?:Biometric|Fingerprint\s+Reader)\b", ("BIOMETRIC",)),
        (r"^(?:Battery|Baterie|Acumulator)\b", ("BATTERY",)),
        (r"^(?:Bag|Laptop\s+Bag|Geanta)\b", ("BAG",)),
    )
    for pattern, path in rules:
        if re.search(pattern, source, re.IGNORECASE):
            return choose(path)
    if _SCREEN.match(source):
        return choose(("MONITOR",))
    # Newly created or renamed categories can also be recognized by their
    # explicit full label, without selecting short ambiguous leaves H/B/Z.
    named = [f for f in valid.values() if len(_key(f["name"])) >= 4 and
        re.search(r"(?<!\w)" + re.escape(f["name"]) + r"(?!\w)", source, re.IGNORECASE)]
    if len(named) == 1:
        return proposal(named[0]["id"], "medium", "Denumirea conține numele acestei categorii.")
    return none()
