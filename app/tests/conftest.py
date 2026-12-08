"""Testele de integrare au nevoie de baza Firebird reala, de datele de analiza si de Windows.

Aceste resurse nu fac parte din copia publica, asa ca testele respective sunt sarite cand lipsesc,
cu motivul afisat in raportul pytest. Pe calculatorul de dezvoltare, cu resursele prezente, ruleaza toate.
"""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
HAS_DATABASE = (ROOT / "Data" / "TN.GDB").exists() and (ROOT / "analysis" / "business.json").exists()
ON_WINDOWS = sys.platform == "win32"

NEEDS_DATABASE = {
    "test_analyzer.py", "test_catalog.py", "test_catalog_management.py", "test_product_creation_backend.py",
    "test_server.py", "test_tn_adapter.py",
}
NEEDS_WINDOWS = {
    "test_failed_manual_save_keeps_previous_settings", "test_unconfigured_connection_is_reported_without_password",
    "test_tn_ini_import_accepts_legacy_encoded_service_profile_only_after_verification",
    "test_tn_ini_import_uses_active_database_only_within_configured_folder_when_unselected",
    "test_adapter_transports_credentials_only_in_stdin_and_sanitizes_errors",
    "test_alias_pointing_to_another_database_is_closed_before_business_queries",
    "test_backup_credentials_are_environment_only_and_failures_are_redacted",
    "test_legacy_local_connection_contract_is_preserved",
    "test_worker_explicit_server_descriptor_uses_service_dsn_and_read_only_transaction",
}
NEEDS_REAL_CATALOG = {"test_actual_exported_catalog_already_occupies_pro0652"}


def pytest_collection_modifyitems(config, items):
    for item in items:
        module = Path(str(item.fspath)).name
        if not HAS_DATABASE and (module in NEEDS_DATABASE or item.name in NEEDS_REAL_CATALOG):
            item.add_marker(pytest.mark.skip(reason="necesita baza Firebird si datele de analiza, excluse din copia publica"))
        elif not (ON_WINDOWS and HAS_DATABASE) and item.name in NEEDS_WINDOWS:
            item.add_marker(pytest.mark.skip(reason="necesita Windows, runtime-ul Firebird pe 32 de biti si decodorul Tn.ini, excluse din copia publica"))
