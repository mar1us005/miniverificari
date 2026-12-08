"""Product proposals: real TN styles, safe numbering and distinct variants."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from product_defaults import next_product_code, suggest_product_name


class ProductCodeProposals(unittest.TestCase):
    def test_empty_catalog_starts_at_requested_floor_then_pending_codes_advance(self):
        self.assertEqual(next_product_code([]), "PRO0652")
        self.assertEqual(next_product_code([], ["PRO0652"]), "PRO0653")
        self.assertEqual(next_product_code([], ["PRO0652", "PRO0653"]), "PRO0654")

    def test_committed_codes_include_native_normalized_disabled_and_folders(self):
        rows = [{"PRODUCTCODE": " PRO0652 ", "DISABLED": 1},
            {"code": "pro0655", "is_folder": True}, {"PRODUCTCODE": "PRO.003014"}]
        self.assertEqual(next_product_code(rows, [{"code": "PRO0656"}]), "PRO0657")
        self.assertEqual(next_product_code({"products": rows}), "PRO0656")

    def test_dotted_and_separately_padded_legacy_codes_do_not_shift_sequence(self):
        self.assertEqual(next_product_code([{"PRODUCTCODE": "PRO.009999"},
            {"PRODUCTCODE": "PRO000005"}, {"PRODUCTCODE": "PRO0001"}]), "PRO0652")

    def test_rollover_remains_sequential_and_floor_is_not_reused(self):
        self.assertEqual(next_product_code([{"code": "PRO9999"}]), "PRO10000")
        self.assertEqual(next_product_code([{"code": "PRO10000"}]), "PRO10001")
        self.assertEqual(next_product_code([{"code": "PRO0700"}]), "PRO0701")

    def test_actual_exported_catalog_already_occupies_pro0652(self):
        source = json.loads((APP.parent / "analysis" / "business.json").read_text(encoding="utf-8"))
        existing = next(p for p in source["product_catalog"] if p.get("PRODUCTCODE") == "PRO0652")
        self.assertEqual(existing["NAME"], "Cable VGA to VGA 3m Cablexpert, CC-PPVGA-10-B")
        self.assertEqual(next_product_code(source["product_catalog"]), "PRO0653")


class ProductNameProposals(unittest.TestCase):
    def setUp(self):
        self.catalog = [
            {"id": 1, "code": "PRO0163", "name": 'Notebook HP EliteBook 650 G10, 15.6", i5-1335U, 8Gb, 256Gb', "parent_id": 258},
            {"id": 2, "code": "PRO0503", "name": 'Adapter TP-LINK "Archer TX20U Nano"', "parent_id": 570},
            {"id": 3, "code": "PRO0021", "name": 'SSD 1TB Kingston "NV3", M.2, PCIe', "parent_id": 25},
            {"id": 4, "code": "PRO0630", "name": 'Ubiquiti UniFi U7 Pro Wall | U7-Pro-Wall', "parent_id": 400},
        ]

    def test_real_hp_source_reorders_into_existing_notebook_style(self):
        source = 'NB HP 16.0" EliteBook 8 G1i 16 Silver (Core Ultra 5 228V 32Gb 512Gb)'
        self.assertEqual(suggest_product_name(source, self.catalog, 258),
            'Notebook HP EliteBook 8 G1i 16, 16", Ultra 5 228V, 32Gb, 512Gb, Silver')

    def test_source_model_and_memory_variants_are_never_replaced_by_neighbors(self):
        source = 'NB HP 16.0" EliteBook 8 G1i 16 Silver (Core Ultra 5 228V 64Gb 1Tb)'
        name = suggest_product_name(source, self.catalog, 258)
        self.assertIn("228V", name)
        self.assertIn("64Gb", name)
        self.assertIn("1Tb", name)
        self.assertNotIn("650 G10", name)
        self.assertNotIn("8Gb", name)
        self.assertNotIn("256Gb", name)
        self.assertEqual(suggest_product_name('SSD 2TB Kingston "NV3", M.2, PCIe', self.catalog),
            'SSD 2TB Kingston "NV3", M.2, PCIe')

    def test_exact_quoted_model_reuses_our_short_adapter_name(self):
        source = 'USB2.0 Nano Wi-Fi 6 Dual Band LAN Adapter TP-LINK "Archer TX20U Nano", AX1800'
        self.assertEqual(suggest_product_name(source, self.catalog), 'Adapter TP-LINK "Archer TX20U Nano"')
        other = source.replace("TX20U Nano", "TX20U Nano Plus")
        self.assertEqual(suggest_product_name(other, self.catalog), 'Adapter TP-LINK "Archer TX20U Nano Plus"')

    def test_explicit_revisions_outside_quotes_are_not_lost(self):
        source = 'USB Adapter TP-LINK "Archer TX20U Nano", v2'
        self.assertEqual(suggest_product_name(source, self.catalog), 'Adapter TP-LINK "Archer TX20U Nano", v2')
        revised = self.catalog + [{"id": 20, "name": 'Adapter TP-LINK "Archer TX20U Nano", rev 1'}]
        self.assertEqual(suggest_product_name(source.replace("v2", "rev 2"), revised),
            'Adapter TP-LINK "Archer TX20U Nano", rev 2')

    def test_same_quoted_family_with_conflicting_capacity_or_brand_is_not_reused(self):
        name = suggest_product_name('SSD 2TB Kingston "NV3", M.2', self.catalog)
        self.assertIn("2TB", name)
        self.assertNotIn("1TB", name)
        name = suggest_product_name('USB LAN Adapter OTHERBRAND "Archer TX20U Nano"', self.catalog)
        self.assertIn("OTHERBRAND", name)
        self.assertNotIn("TP-LINK", name)

    def test_real_monitor_source_keeps_full_model_and_color(self):
        source = '32" SAMSUNG ViewFinity S7 S32D700, Black,VA,3840x2160,60Hz,5ms,350cd,HDR10,MegaDCR,HDMI+DP,Pivot'
        self.assertEqual(suggest_product_name(source, self.catalog), 'Monitor 32" SAMSUNG ViewFinity S7 S32D700, Black')
        self.assertEqual(suggest_product_name('15,6" ASUS MB16AC, Black, IPS', []), 'Monitor 15.6" ASUS MB16AC, Black')

    def test_real_ubiquiti_model_reuses_catalog_pipe_style(self):
        source = 'Wi-Fi 7 Tri-Band Access Point Ubiquiti "U7-Pro-Wall" 10.7Gbps, 2.5G Port, MLO, BW320, PoE+'
        self.assertEqual(suggest_product_name(source, self.catalog), 'Ubiquiti UniFi U7 Pro Wall | U7-Pro-Wall')

    def test_scoped_category_supplies_prefix_for_unprefixed_source(self):
        source = 'HP EliteBook 6 G1a, 16" WUXGA IPS, Ryzen 7 250, 16GB, 512GB'
        self.assertEqual(suggest_product_name(source, self.catalog, 258),
            'Notebook HP EliteBook 6 G1a, 16" WUXGA IPS, Ryzen 7 250, 16Gb, 512Gb')

    def test_cpu_name_follows_model_and_package_pattern(self):
        source = 'CPU Intel Core Ultra 5 225F, 3.3GHz-4.9GHz, Socket 1851, 10C, Box, Cooler'
        self.assertEqual(suggest_product_name(source, self.catalog), 'CPU Intel Core Ultra 5 225F, Box, Cooler')

    def test_ssd_capacity_brand_model_interfaces_follow_catalog_order(self):
        self.assertEqual(suggest_product_name('SSD M.2 2280 2TB Kingston "NV3", PCIe 4.0 x4, NVMe', self.catalog),
            'SSD 2TB Kingston "NV3", M.2, PCIe 4.0 x4')
        self.assertEqual(suggest_product_name('SSD M.2 500GB WD Blue "SN5100", PCIe', self.catalog),
            'SSD 500GB WD Blue "SN5100", M.2, PCIe')
        self.assertEqual(suggest_product_name('SSD 2.5" 1TB Samsung 870 EVO (MZ-77E1T0BW), SATA 3', self.catalog),
            'SSD 1TB Samsung "870 EVO (MZ-77E1T0BW)", SATA 3')
        self.assertEqual(suggest_product_name('SSD M.2 custom controller unknown', self.catalog),
            'SSD M.2 custom controller unknown')

    def test_real_enclosure_and_surge_follow_observed_catalog_prefixes(self):
        source = '..M.2 NVMe/SATA SSD Enclosure ASUS TUF Gaming A2 USB3.2 Type-C, 20Gbps, Aliminium Durable Black, USB-C to C Cable, MIL-STD-810H, IP68'
        self.assertEqual(suggest_product_name(source, self.catalog),
            'External SSD Case ASUS TUF Gaming A2, M.2 NVMe/SATA, USB3.2 Type-C, Black')
        source = 'Surge Protector 8 Sockets, 3.0m, Sven "SF-08E-16", Black, flame-retardant material, 16A'
        self.assertEqual(suggest_product_name(source, self.catalog), 'Surge Protector Sven SF-08E-16, 8 Sockets, 3m')

    def test_native_rows_ignore_folders_and_unknown_text_is_not_invented(self):
        rows = [{"CODE": 1, "NAME": "Notebook", "ISFOLDER": 1},
            {"CODE": 2, "PRODUCTCODE": "PRO0001", "NAME": 'Adapter TP-LINK "Archer TX20U Nano"', "ISFOLDER": None}]
        self.assertEqual(suggest_product_name('Adapter TP-LINK "Archer TX20U Nano"', rows), rows[1]["NAME"])
        self.assertEqual(suggest_product_name("  ACME   Z7/2A   special  ", rows), "ACME Z7/2A special")
        self.assertEqual(suggest_product_name(None, rows), "")

    def test_common_typography_and_romanian_diacritics_fit_win1251(self):
        result = suggest_product_name('Cablu „Model–42” pentru rețea și întreținere', [])
        self.assertEqual(result, 'Cablu "Model-42" pentru retea si intretinere')
        result.encode("cp1251")
        self.assertEqual(suggest_product_name("Кабель Модель-42", []), "Кабель Модель-42")

    def test_generated_name_limit_and_stable_whitespace(self):
        self.assertLessEqual(len(suggest_product_name("ACME " + "long " * 100, [])), 250)
        self.assertEqual(suggest_product_name('SSD 2TB Kingston "NV3",   M.2,   PCIe', []),
            'SSD 2TB Kingston "NV3", M.2, PCIe')


if __name__ == "__main__":
    unittest.main(verbosity=2)
