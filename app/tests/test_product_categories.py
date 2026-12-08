"""Category proposals preserve real hierarchy and abstain on ambiguous data."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from product_defaults import suggest_product_category
from catalog import build_catalog


def folder(ident, name, parent=None, **options):
    return {"id": ident, "name": name, "parent_id": parent, "hierarchy_valid": True, **options}


class ProductCategoryProposals(unittest.TestCase):
    def setUp(self):
        self.folders = [folder(24, "CPU"), folder(36, "GPU"), folder(45, "SSD"),
            folder(83, "RAM UDIMM"), folder(495, "DDR5", 83), folder(496, "DDR4", 83), folder(523, "DDR3", 83),
            folder(463, "RAM SODIMM"), folder(497, "DDR5", 463), folder(498, "DDR4", 463),
            folder(119, "BOARD"), folder(491, "S1700", 119), folder(611, "H", 491), folder(612, "B", 491), folder(613, "Z", 491),
            folder(492, "S1851", 119), folder(614, "H", 492), folder(615, "B", 492), folder(616, "Z", 492),
            folder(493, "S1200", 119), folder(494, "AM5", 119), folder(258, "NOTEBOOK"),
            folder(284, "MONITOR"), folder(326, "WIRELESS ADAPTER"), folder(570, "ADAPTER"),
            folder(219, "CABLE"), folder(355, "SECURITY"), folder(307, "NETWORK CAM"), folder(357, "NETWORK CAM", 355),
            folder(366, "NAS", 355), folder(404, "NAS"), folder(383, "ROUTER", 355), folder(371, "NWR", 355),
            folder(154, "COOLER CPU"), folder(294, "MONITOR MOUNT"), folder(444, "MOUNT"),
            folder(328, "EXTERNAL CASE"), folder(602, "EXTERNAL SSD"), folder(351, "BAG"),
            folder(277, "KEYBOARD & MOUSE"), folder(266, "MOUSE"), folder(274, "KEYBOARD"),
            folder(680, "MOUSE PAD"), folder(635, "WEBCAM"), folder(358, "CARD MEMORIE", 355)]
        self.products = [
            {"id": 1, "name": 'Notebook HP EliteBook 650 G10, 15.6", i5-1335U, 8Gb, 256Gb', "parent_id": 258},
            {"id": 2, "name": 'Adapter TP-LINK "Archer TX20U Nano"', "parent_id": 570},
            {"id": 3, "name": 'Wireless Adapter USB TP-LINK "TL-WN725N"', "parent_id": 326},
            {"id": 4, "name": 'Memorie 16GB DDR4 Kingston "KVR32N22D8/16"', "parent_id": 496},
            {"id": 5, "name": 'Network Cam UNV IPC3618LR3-DPF28-F', "parent_id": 307},
            {"id": 6, "name": 'Monitor Mount Gembird MA-DA2-02, arm for 2 monitors', "parent_id": 294},
            {"id": 7, "name": 'Mount Gembird "MA-DA2-02" Black', "parent_id": 444},
            {"id": 8, "name": 'NAS Synology DS223', "parent_id": 404},
        ]

    def category(self, name):
        return suggest_product_category(name, self.products, self.folders)

    def test_notebook_monitor_cpu_ssd_and_cable_are_proposed(self):
        for source, ident in (
            ('NB HP 16.0" EliteBook 8 G1i 16 Silver (Core Ultra 5 228V 32Gb DDR5 512Gb)', 258),
            ('32" SAMSUNG ViewFinity S7 S32D700, Black, VA, HDMI+DP', 284),
            ('CPU Intel Core i5-14400, Box', 24), ('SSD 2TB Kingston "NV3", M.2, PCIe', 45),
            ('Cable HDMI to HDMI, 2m', 219)):
            with self.subTest(source=source):
                self.assertEqual(self.category(source)["parent_id"], ident)

    def test_memory_form_factor_selects_the_correct_duplicate_ddr_leaf(self):
        for source, ident in (("RAM UDIMM DDR4 16GB Kingston", 496),
                ("Memory SO-DIMM DDR4 16GB Kingston", 498),
                ("DDR5 SODIMM 32GB Kingston", 497), ("RAM DDR5 UDIMM 32GB Kingston", 495)):
            with self.subTest(source=source):
                self.assertEqual(self.category(source)["parent_id"], ident)
        self.assertIsNone(self.category("Memory DDR4 16GB brand-new model")["parent_id"])
        self.assertIsNone(self.category("RAM RDIMM DDR5 32GB server module")["parent_id"])

    def test_literal_existing_memory_sku_can_resolve_missing_form_factor(self):
        result = self.category('Memory DDR4 16GB Kingston KVR32N22D8/16')
        self.assertEqual(result["parent_id"], 496)
        self.assertEqual(result["confidence"], "high")

    def test_intel_chipsets_and_explicit_socket_select_different_h_branches(self):
        for source, ident in (("MB ASUS PRIME H610M-K D4, LGA1700", 611),
                ("Motherboard ASUS PRIME H810M-K, LGA1851", 614),
                ("MB MSI PRO B760M-A WIFI DDR5", 612), ("MB ASUS PRIME B860-PLUS", 615),
                ("MB ASUS TUF X870-P, DDR5", 494)):
            with self.subTest(source=source):
                self.assertEqual(self.category(source)["parent_id"], ident)
        self.assertIsNone(self.category("MB ASUS H810M LGA1700")["parent_id"])
        self.assertIsNone(self.category("Motherboard ASUS B550, AM4")["parent_id"])

    def test_unspecified_board_keeps_broad_folder_not_an_arbitrary_leaf(self):
        self.assertEqual(self.category("Motherboard brand new model")["parent_id"], 119)
        self.assertEqual(self.category("MB Intel LGA1700 unknown chipset")["parent_id"], 491)

    def test_exact_local_model_wins_over_generic_wireless_wording(self):
        source = 'USB2.0 Nano Wi-Fi 6 Dual Band LAN Adapter TP-LINK "Archer TX20U Nano", AX1800'
        result = self.category(source)
        self.assertEqual(result["parent_id"], 570)
        self.assertEqual(result["confidence"], "high")
        self.assertEqual(self.category('Wireless Adapter USB new model')["parent_id"], 326)
        self.assertEqual(self.category('Adapter USB Type C, 6 in 1 Multiport, new model')["parent_id"], 570)

    def test_compound_categories_do_not_become_the_generic_component(self):
        for source, ident in (("CPU Cooler Noctua newmodel for Intel i5-14400", 154),
                ("Monitor Mount Gembird MA-DA2-02, arm for 2 monitors", 294),
                ("SSD Enclosure ORICO M.2 NVMe USB3.2", 328),
                ("External SSD Kingston 2TB USB", 602), ("Laptop Bag 15.6 inch", 351),
                ("Keyboard & Mouse wireless kit", 277), ("Mouse Pad new model", 680),
                ("Memory Card microSD 128GB", 358)):
            with self.subTest(source=source):
                self.assertEqual(self.category(source)["parent_id"], ident)

    def test_ambiguous_duplicate_network_camera_or_nas_requires_manual_choice(self):
        self.assertIsNone(self.category("Network Camera NEWBRAND newmodel")["parent_id"])
        self.assertIsNone(self.category("NAS NEWBRAND newmodel")["parent_id"])
        self.assertEqual(self.category("Security IP Camera NEWBRAND newmodel")["parent_id"], 357)
        self.assertEqual(self.category("Network Camera UNV IPC3618LR3-DPF28-F")["parent_id"], 307)
        self.assertEqual(self.category("NAS Synology DS223")["parent_id"], 404)

    def test_disabled_invalid_missing_or_cyclic_ancestors_are_excluded(self):
        for invalid in ({"disabled": True}, {"hierarchy_valid": False},
                {"parent_id": 99999}, {"parent_id": 326}):
            folders = copy.deepcopy(self.folders)
            adapter = next(row for row in folders if row["id"] == 326)
            adapter.update(invalid)
            result = suggest_product_category("Wireless Adapter USB newmodel", self.products, folders)
            self.assertIsNone(result["parent_id"])
        folders = copy.deepcopy(self.folders)
        next(row for row in folders if row["id"] == 355)["disabled"] = True
        self.assertIsNone(suggest_product_category("Security Camera newmodel", self.products, folders)["parent_id"])

    def test_device_compatibility_model_cannot_reclassify_its_adapter(self):
        products = self.products + [{"id": 15, "name": "Notebook ASUS A3402, 16Gb", "parent_id": 258}]
        self.assertEqual(suggest_product_category("Adapter USB HDMI for ASUS A3402", products,
            self.folders)["parent_id"], 570)

    def test_same_catalog_model_in_two_valid_categories_requires_a_choice(self):
        duplicate = self.products + [{"id": 16, "name": 'Adapter TP-LINK "Archer TX20U Nano"', "parent_id": 326}]
        result = suggest_product_category('USB Adapter TP-LINK "Archer TX20U Nano"', duplicate, self.folders)
        self.assertEqual(result["confidence"], "none")
        self.assertIsNone(result["parent_id"])

    def test_new_category_label_can_be_proposed_but_duplicate_labels_are_ambiguous(self):
        folders = self.folders + [folder(900, "Scanner")]
        result = suggest_product_category("Scanner EPSON DS-530II", self.products, folders)
        self.assertEqual(result["parent_id"], 900)
        self.assertEqual(result["confidence"], "medium")
        self.assertIsNone(suggest_product_category("Scanner EPSON DS-530II", self.products,
            folders + [folder(901, "Scanner", 355)])["parent_id"])
        self.assertEqual(self.category("Completely unknown new product")["confidence"], "none")

    def test_native_folder_and_product_rows_are_supported_without_mutation(self):
        folders = [{"CODE": 258, "NAME": "NOTEBOOK", "ISFOLDER": 1, "DISABLED": "0"}]
        products = [{"CODE": 700, "NAME": "Notebook HP model-X", "PARENTCODE": 258, "ISFOLDER": None}]
        before = copy.deepcopy((products, folders))
        self.assertEqual(suggest_product_category("Notebook HP model-X", products, folders)["parent_id"], 258)
        self.assertEqual((products, folders), before)

    def test_actual_hierarchy_selects_ids_not_duplicate_leaf_names(self):
        metadata = APP / "data" / "GUI-TEST-20261026-d6915a0a" / "before-gui.json"
        if not metadata.exists():
            self.skipTest("Retained original-catalog metadata not present")
        rows = json.loads(metadata.read_text(encoding="utf-8"))["nomenclature_structure"]
        projection = build_catalog({"product_catalog": rows})
        for source, ident in (("RAM DDR4 SO-DIMM 16GB Kingston", 498),
                ("MB ASUS PRIME H810M-K, LGA1851", 614),
                ('USB2.0 Nano Wi-Fi 6 LAN Adapter TP-LINK "Archer TX20U Nano", AX1800', 570)):
            self.assertEqual(suggest_product_category(source, projection["products"],
                projection["product_folders"])["parent_id"], ident)


if __name__ == "__main__":
    unittest.main(verbosity=2)
