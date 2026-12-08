"""Server connection tests use only isolated files and mocked database/COM calls."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import server_connections as settings_module
from server_connections import ConnectionSettings, ConnectionError, discover_one_c, discover_tn
import tn_adapter
import tn_worker


class ServerConnectionsTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="minitn-connections-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.tn = self.root / "TN Data"
        self.tn.mkdir()
        self.database = self.tn / "Actual-COMPANY.GDB"
        self.database.write_bytes(b"isolated fake database")
        self.one_c = self.root / "1C 2026"
        self.one_c.mkdir()
        (self.one_c / "1Cv7.MD").write_bytes(b"configuration metadata")
        (self.one_c / "SC1.DBF").write_bytes(b"data")
        self.client = self.root / "fbclient.dll"
        self.client.write_bytes(b"fake DLL, never loaded")
        self.store = ConnectionSettings(self.root / "private" / "connections.json", APP)

    def configured(self):
        return self.store.update({"tn": {"folder": str(self.tn), "username": "read-tn", "password": "tn-secret", "client_library": str(self.client)},
                                  "one_c": {"folder": str(self.one_c), "username": "read-1c", "password": "1c-secret"}})

    def test_defaults_seed_user_folders_without_opening_any_database_or_creating_file(self):
        with mock.patch("tn_adapter.probe_server_connection", side_effect=AssertionError("no automatic connection")):
            public = self.store.public_settings()
        self.assertEqual(public["tn"]["folder"], settings_module.DEFAULT_TN_FOLDER)
        self.assertEqual(public["one_c"]["folder"], settings_module.DEFAULT_ONE_C_FOLDER)
        self.assertFalse(public["tn"]["password_set"])
        self.assertFalse(self.store.path.exists())

    def test_discovery_never_invents_database_and_requires_choice_on_ambiguity(self):
        self.assertEqual(discover_tn(self.tn)["selected"], str(self.database.resolve()))
        other = self.tn / "Other.FDB"
        other.write_bytes(b"second isolated file")
        self.assertEqual(discover_tn(self.tn)["status"], "ambiguous")
        self.assertIsNone(discover_tn(self.tn)["selected"])
        self.assertEqual(discover_tn(self.tn, str(other))["selected"], str(other.resolve()))
        self.assertEqual(discover_tn(self.tn, str(self.root / "outside.GDB"))["status"], "invalid_selection")
        self.assertEqual(discover_tn(self.root / "missing")["status"], "missing_folder")
        empty = self.root / "empty"
        empty.mkdir()
        self.assertEqual(discover_tn(empty)["status"], "no_database")

    def test_one_c_discovery_requires_metadata_and_recognizes_dbf_and_sql(self):
        self.assertEqual(discover_one_c(self.one_c), {"status": "ready", "metadata_exists": True, "storage": "dbf"})
        (self.one_c / "1Cv7.DBA").write_bytes(b"SQL configuration, not read")
        self.assertEqual(discover_one_c(self.one_c)["storage"], "sql")
        (self.one_c / "1Cv7.MD").unlink()
        self.assertEqual(discover_one_c(self.one_c)["status"], "incomplete_base")

    def test_private_atomic_persistence_redacts_passwords_and_blank_password_preserves(self):
        public = self.configured()
        text = json.dumps(public)
        self.assertNotIn("tn-secret", text)
        self.assertNotIn("1c-secret", text)
        self.assertTrue(public["tn"]["password_set"])
        self.assertTrue(public["one_c"]["password_set"])
        self.assertEqual(public["tn"]["database_path"], str(self.database.resolve()))
        self.store.update({"tn": {"password": "", "host": "localhost"}})
        self.assertEqual(self.store.tn_target()["password"], "tn-secret")
        self.assertEqual(self.store.tn_target()["host"], "localhost")
        self.assertEqual(list(self.store.path.parent.glob('.connections-*')), [])
        self.assertEqual(ConnectionSettings(self.store.path, APP).public_settings(), self.store.public_settings())
        self.store.update({"tn": {"clear_password": True}})
        self.assertFalse(self.store.public_settings()["tn"]["password_set"])

    def test_invalid_target_fields_fail_before_persistence_and_do_not_destroy_settings(self):
        self.configured()
        before = self.store.path.read_bytes()
        invalid = [{"tn": {"port": 0}}, {"tn": {"host": "http://server"}}, {"tn": {"database": "host:alias"}},
                   {"tn": {"database_path": str(self.root / "outside.GDB")}}, {"tn": {"folder": r"\\server\share"}},
                   {"one_c": {"prog_id": "Arbitrary.ComObject"}}, {"one_c": {"password": 'unsafe"value'}}, {"one_c": {"folder": "relative"}}]
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(ConnectionError):
                self.store.update(payload)
            self.assertEqual(self.store.path.read_bytes(), before)

    def test_tn_probe_is_explicit_read_only_and_never_persists_test_overrides(self):
        self.configured()
        before = self.store.path.read_bytes()
        with mock.patch("tn_adapter.probe_server_connection", return_value={"access": "read_only"}) as probe:
            result = self.store.probe("tn", {"database": "test_alias", "password": "temporary-secret"})
        self.assertTrue(result["ok"])
        self.assertEqual(probe.call_args.args[0]["database"], "test_alias")
        self.assertEqual(probe.call_args.args[0]["password"], "temporary-secret")
        self.assertNotIn("temporary-secret", json.dumps(result))
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_tn_probe_missing_credentials_never_falls_back_to_embedded(self):
        self.store.update({"tn": {"folder": str(self.tn), "client_library": str(self.client)}})
        with mock.patch("tn_adapter.probe_server_connection", side_effect=AssertionError("must not connect")):
            result = self.store.probe("tn")
        self.assertFalse(result["ok"])
        self.assertIn("utilizatorul", result["message"])

    def test_one_c_probe_requires_registered_connector_and_credentials_without_login_dialog(self):
        self.store.update({"one_c": {"folder": str(self.one_c)}})
        with mock.patch.object(settings_module, "registered_one_c_prog_ids", return_value=[]), mock.patch.object(self.store, "_probe_one_c") as actual:
            self.assertEqual(self.store.probe("one_c")["status"], "connector_missing")
            actual.assert_not_called()
        with mock.patch.object(settings_module, "registered_one_c_prog_ids", return_value=["V77.Application"]), mock.patch.object(self.store, "_probe_one_c") as actual:
            self.assertEqual(self.store.probe("one_c")["status"], "credentials_required")
            actual.assert_not_called()

    def test_one_c_probe_does_not_claim_invoice_extraction_and_redacts_failures(self):
        self.configured()
        with mock.patch.object(settings_module, "registered_one_c_prog_ids", return_value=["V77.Application"]), mock.patch.object(self.store, "_probe_one_c", return_value={"connected": True, "configuration_name": "Actual configuration"}):
            result = self.store.probe("one_c")
        self.assertTrue(result["ok"])
        self.assertFalse(result["details"]["invoice_extraction_ready"])
        with mock.patch.object(settings_module, "registered_one_c_prog_ids", return_value=["V77.Application"]), mock.patch.object(self.store, "_probe_one_c", side_effect=RuntimeError("failed with 1c-secret")):
            result = self.store.probe("one_c")
        self.assertFalse(result["ok"])
        self.assertNotIn("1c-secret", json.dumps(result))
        self.assertIn("[redactat]", result["message"])

    def test_one_c_probe_uses_native_bundled_python_without_shell_and_credentials_only_on_stdin(self):
        executable = self.root / "runtime" / "python32" / "python.exe"
        executable.parent.mkdir(parents=True)
        executable.write_bytes(b"mocked process, never executed")
        (self.root / "one_c_probe.py").write_text("# isolated helper fixture", encoding="utf-8")
        store = ConnectionSettings(self.root / "unused.json", self.root)
        settings = {"folder": str(self.one_c), "username": "reader", "password": "private-password", "prog_id": "V77.Application"}
        result = subprocess.CompletedProcess([], 0, stdout=b'{"connected":true,"invoice_extraction_ready":false}', stderr=b"")
        with mock.patch.object(settings_module.subprocess, "run", return_value=result) as run:
            self.assertTrue(store._probe_one_c(settings)["connected"])
        args, kwargs = run.call_args
        self.assertEqual(args[0], [str(executable), "-I", str(self.root / "one_c_probe.py")])
        self.assertNotIn("private-password", str(args))
        self.assertEqual(json.loads(kwargs["input"]), settings)
        self.assertEqual(kwargs["timeout"], 30)
        self.assertNotIn("shell", kwargs)

    def test_one_c_probe_missing_native_runtime_never_uses_powershell_or_system_python(self):
        store = ConnectionSettings(self.root / "unused.json", self.root)
        with mock.patch.object(settings_module.subprocess, "run") as run, self.assertRaisesRegex(ConnectionError, "Python 32-bit"):
            store._probe_one_c({})
        run.assert_not_called()

    def write_tn_ini(self, *, username="ini-work-user", password="ini-private-password", active=None, extra="", encoding="utf-8", bootstrap=False):
        source = self.root / "Tn.ini"
        source.write_text("[Database]\nServerPath=" + str(active or self.database) + "\n"
                          + ("[Settings]\ndbUserName=DBPASS\ndbUserPasswd=bootstrap-private-password\n" if bootstrap else "") +
                          "[ServSettings]\nServerPath=srv:C:\\Old\\Other.GDB\n"
                          "dbUserName=" + username + "\ndbUserPasswd=" + password + "\n" + extra,
                          encoding=encoding)
        return source

    def test_tn_ini_import_verifies_and_saves_service_credentials_without_exposing_secrets(self):
        self.configured()
        source = self.write_tn_ini(password="literal%password;with#symbols")
        before_ini = source.read_bytes()
        before_database = self.database.read_bytes()
        with mock.patch("tn_adapter.probe_server_connection", return_value={"connected": True, "access": "read_only"}) as probe:
            result = self.store.import_tn_ini()
        descriptor = probe.call_args.args[0]
        self.assertEqual(descriptor["user"], "ini-work-user")
        self.assertEqual(descriptor["password"], "literal%password;with#symbols")
        self.assertEqual(descriptor["database_path"], str(self.database.resolve()))
        self.assertTrue(result["result"]["ok"])
        self.assertEqual(result["result"]["source_path"], str(source.resolve()))
        self.assertEqual(result["result"]["profile"], "ServSettings")
        self.assertTrue(result["connections"]["tn"]["password_set"])
        self.assertEqual(result["connections"]["tn"]["ini_path"], str(source.resolve()))
        for secret in ("literal%password;with#symbols", "bootstrap-private-password", "tn-secret", "1c-secret"):
            self.assertNotIn(secret, json.dumps(result))
        self.assertEqual(self.store.tn_target()["password"], "literal%password;with#symbols")
        self.assertEqual(self.store._read()["one_c"]["password"], "1c-secret")
        self.assertEqual(source.read_bytes(), before_ini)
        self.assertEqual(self.database.read_bytes(), before_database)

    def test_tn_ini_import_accepts_legacy_encoded_service_profile_only_after_verification(self):
        self.configured()
        plain = "Test1234"
        raw = plain.encode("cp1251")
        boundary = len(raw) - 5
        encoded = bytes((value + (14 if index < boundary else 10)) & 255
                        for index, value in enumerate(raw)).decode("cp1251")
        source = self.write_tn_ini(password=encoded)
        with mock.patch("tn_adapter.probe_server_connection", side_effect=[RuntimeError("335544472"), {"connected": True, "access": "read_only"}]) as probe:
            result = self.store.import_tn_ini(str(source))
        self.assertTrue(result["result"]["ok"])
        self.assertEqual(result["result"]["profile"], "ServSettings (TN)")
        self.assertEqual([call.args[0]["password"] for call in probe.call_args_list], [encoded, plain])
        self.assertEqual(self.store.tn_target()["password"], plain)
        self.assertNotIn(encoded, json.dumps(result))
        self.assertNotIn(plain, json.dumps(result))

    def test_tn_ini_import_uses_initial_login_and_current_database_identity_before_stale_service_profile(self):
        self.configured()
        self.store.update({"tn": {"database_path": str(self.database), "host": "chosen-host", "port": 3051,
                                  "database": "chosen_alias"}})
        source = self.write_tn_ini(password="stale-service-password", bootstrap=True)
        before_ini, before_database = source.read_bytes(), self.database.read_bytes()
        def resolve(descriptor):
            self.assertEqual(descriptor["user"], "DBPASS")
            self.assertEqual(descriptor["password"], "bootstrap-private-password")
            return {**descriptor, "user": "current-work-user", "password": "current-work-password"}
        with mock.patch("tn_adapter.resolve_server_connection", side_effect=resolve) as resolver, \
                mock.patch("tn_adapter.probe_server_connection", side_effect=AssertionError("stale service profile must not be used")):
            result = self.store.import_tn_ini()
        self.assertTrue(result["result"]["ok"])
        self.assertEqual(result["result"]["profile"], "Settings → GET_DBPASSWORD")
        selected = self.store.tn_target()
        self.assertEqual(selected["user"], "current-work-user")
        self.assertEqual(selected["password"], "current-work-password")
        for field, expected in (("database_path", str(self.database.resolve())), ("host", "chosen-host"),
                                ("port", 3051), ("database", "chosen_alias"), ("client_library", str(self.client.resolve()))):
            self.assertEqual(selected[field], expected)
        resolver.assert_called_once()
        for secret in ("bootstrap-private-password", "stale-service-password", "current-work-password", "tn-secret", "1c-secret"):
            self.assertNotIn(secret, json.dumps(result))
        self.assertEqual(self.store._read()["one_c"]["password"], "1c-secret")
        self.assertEqual(source.read_bytes(), before_ini)
        self.assertEqual(self.database.read_bytes(), before_database)

    def test_tn_ini_import_uses_verified_service_profile_if_initial_login_fails(self):
        self.configured()
        self.write_tn_ini(bootstrap=True)
        with mock.patch("tn_adapter.resolve_server_connection", side_effect=RuntimeError("335544472 bootstrap-private-password")) as resolver, \
                mock.patch("tn_adapter.probe_server_connection", return_value={"connected": True}) as probe:
            result = self.store.import_tn_ini()
        self.assertTrue(result["result"]["ok"])
        self.assertEqual(result["result"]["profile"], "ServSettings")
        self.assertEqual(self.store.tn_target()["user"], "ini-work-user")
        self.assertEqual(self.store.tn_target()["password"], "ini-private-password")
        resolver.assert_called_once()
        probe.assert_called_once()
        self.assertNotIn("bootstrap-private-password", json.dumps(result))

    def test_tn_ini_import_keeps_previous_settings_if_both_existing_identities_fail(self):
        self.configured()
        self.write_tn_ini(bootstrap=True)
        before = self.store.path.read_bytes()
        initial_error = RuntimeError("('SQLCODE: -902 Your user name and password are not defined',335544472,'bootstrap-private-password')")
        service_error = RuntimeError("335544472 ini-private-password; tn-secret; 1c-secret")
        with mock.patch("tn_adapter.resolve_server_connection", side_effect=initial_error) as resolver, \
                mock.patch("tn_adapter.probe_server_connection", side_effect=service_error) as probe:
            result = self.store.import_tn_ini()
        self.assertFalse(result["result"]["ok"])
        self.assertIn("autentificarea", result["result"]["message"])
        for raw in ("SQLCODE", "335544472", "bootstrap-private-password", "ini-private-password", "tn-secret", "1c-secret"):
            self.assertNotIn(raw, json.dumps(result))
        resolver.assert_called_once()
        probe.assert_called_once()
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_tn_ini_import_does_not_require_stale_service_section_when_initial_login_resolves_current_account(self):
        self.configured()
        source = self.root / "Tn.ini"
        source.write_text("[Settings]\ndbUserName=DBPASS\ndbUserPasswd=initial-private-password\n", encoding="utf-8")
        with mock.patch("tn_adapter.resolve_server_connection", side_effect=lambda descriptor: {**descriptor, "user": "resolved-work-user", "password": "resolved-private-password"}), \
                mock.patch("tn_adapter.probe_server_connection") as probe:
            result = self.store.import_tn_ini()
        self.assertTrue(result["result"]["ok"])
        self.assertEqual(self.store.tn_target()["user"], "resolved-work-user")
        self.assertNotIn("initial-private-password", json.dumps(result))
        self.assertNotIn("resolved-private-password", json.dumps(result))
        probe.assert_not_called()

    def test_tn_ini_import_rejects_malformed_or_retargeted_resolved_credentials_without_persistence(self):
        self.configured()
        source = self.root / "Tn.ini"
        source.write_text("[Settings]\ndbUserName=DBPASS\ndbUserPasswd=initial-private-password\n", encoding="utf-8")
        before = self.store.path.read_bytes()
        for alteration in (None, {}, {"user": "DBPASS", "password": "derived-private-password"},
                           {"host": "other-server", "user": "work", "password": "derived-private-password"},
                           {"database_path": str(self.root / "outside.GDB"), "user": "work", "password": "derived-private-password"},
                           {"user": "work", "password": []}, {"user": "work", "password": ""}):
            def resolved(descriptor):
                return None if alteration is None else {**descriptor, **alteration}
            with self.subTest(alteration=alteration), mock.patch("tn_adapter.resolve_server_connection", side_effect=resolved), \
                    mock.patch("tn_adapter.probe_server_connection") as probe:
                result = self.store.import_tn_ini()
            self.assertFalse(result["result"]["ok"])
            self.assertNotIn("derived-private-password", json.dumps(result))
            self.assertEqual(self.store.path.read_bytes(), before)
            probe.assert_not_called()

    def test_tn_ini_import_uses_service_profile_when_initial_identity_contains_invalid_characters(self):
        self.configured()
        self.write_tn_ini(bootstrap=True, extra='\n[Settings]\ndbUserName=bad"name\ndbUserPasswd=initial-secret\n')
        with mock.patch("tn_adapter.resolve_server_connection") as resolver, \
                mock.patch("tn_adapter.probe_server_connection", return_value={"connected": True}):
            result = self.store.import_tn_ini()
        self.assertTrue(result["result"]["ok"])
        self.assertEqual(result["result"]["profile"], "ServSettings")
        resolver.assert_not_called()

    def test_tn_ini_import_preserves_explicit_target_and_ignores_stale_service_path(self):
        self.configured()
        other = self.tn / "Other.GDB"
        other.write_bytes(b"another fake database")
        self.store.update({"tn": {"database_path": str(self.database), "host": "configured-host", "port": 3051,
                                  "database": "company_alias"}})
        self.write_tn_ini(active=other)
        with mock.patch("tn_adapter.probe_server_connection", return_value={"connected": True}) as probe:
            result = self.store.import_tn_ini()
        self.assertTrue(result["result"]["ok"])
        descriptor = probe.call_args.args[0]
        for field, expected in (("database_path", str(self.database.resolve())), ("host", "configured-host"),
                                ("port", 3051), ("database", "company_alias"), ("client_library", str(self.client.resolve()))):
            self.assertEqual(descriptor[field], expected)

    def test_tn_ini_import_uses_active_database_only_within_configured_folder_when_unselected(self):
        self.configured()
        other = self.tn / "Other.GDB"
        other.write_bytes(b"another fake database")
        self.write_tn_ini(active="127.0.0.1/3050:" + str(other))
        with mock.patch("tn_adapter.probe_server_connection", return_value={"connected": True}) as probe:
            result = self.store.import_tn_ini()
        self.assertTrue(result["result"]["ok"])
        self.assertEqual(probe.call_args.args[0]["database_path"], str(other.resolve()))
        self.assertEqual(self.store.tn_target()["database_path"], str(other.resolve()))

    def test_tn_ini_import_never_chooses_an_active_path_outside_configured_folder(self):
        self.configured()
        (self.tn / "Other.GDB").write_bytes(b"ambiguous fake database")
        outside = self.root / "Outside.GDB"
        outside.write_bytes(b"outside fake database")
        self.write_tn_ini(active=outside)
        before = self.store.path.read_bytes()
        with mock.patch("tn_adapter.probe_server_connection") as probe:
            result = self.store.import_tn_ini()
        self.assertFalse(result["result"]["ok"])
        self.assertIn("mai multe", result["result"]["message"])
        probe.assert_not_called()
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_tn_ini_import_accepts_only_target_overrides_and_keeps_existing_one_c(self):
        self.configured()
        self.write_tn_ini()
        with mock.patch("tn_adapter.probe_server_connection", return_value={"connected": True}) as probe:
            result = self.store.import_tn_ini(settings_override={"folder": str(self.tn), "database_path": str(self.database),
                    "host": "localhost", "port": 3052, "database": "new_alias", "client_library": str(self.client)})
        self.assertTrue(result["result"]["ok"])
        self.assertEqual(probe.call_args.args[0]["port"], 3052)
        self.assertEqual(probe.call_args.args[0]["database"], "new_alias")
        self.assertEqual(self.store._read()["one_c"]["password"], "1c-secret")
        before = self.store.path.read_bytes()
        for bad in ({"username": "client-user"}, {"password": "client-secret"}, {"clear_password": True}, []):
            with self.subTest(bad=bad), mock.patch("tn_adapter.probe_server_connection") as probe:
                result = self.store.import_tn_ini(settings_override=bad)
            self.assertFalse(result["result"]["ok"])
            probe.assert_not_called()
            self.assertEqual(self.store.path.read_bytes(), before)

    def test_tn_ini_import_failure_preserves_configuration_and_redacts_driver_errors(self):
        self.configured()
        self.write_tn_ini()
        before = self.store.path.read_bytes()
        error = RuntimeError("ini-private-password rejected; bootstrap-private-password; tn-secret; 1c-secret")
        with mock.patch("tn_adapter.probe_server_connection", side_effect=error):
            result = self.store.import_tn_ini()
        self.assertFalse(result["result"]["ok"])
        for secret in ("ini-private-password", "bootstrap-private-password", "tn-secret", "1c-secret"):
            self.assertNotIn(secret, json.dumps(result))
        self.assertIn("Setările existente au fost păstrate", result["result"]["message"])
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(list(self.store.path.parent.glob(".connections-*")), [])

    def test_tn_ini_import_requires_an_explicit_connected_probe_result_before_saving(self):
        self.configured()
        self.write_tn_ini()
        before = self.store.path.read_bytes()
        for returned in (None, {}, {"connected": False}, {"connected": "true"}):
            with self.subTest(returned=returned), mock.patch("tn_adapter.probe_server_connection", return_value=returned):
                result = self.store.import_tn_ini()
            self.assertFalse(result["result"]["ok"])
            self.assertEqual(self.store.path.read_bytes(), before)

    def test_tn_ini_import_never_uses_dbpass_as_worker_or_inherited_default_credentials(self):
        self.configured()
        before = self.store.path.read_bytes()
        source = self.root / "Tn.ini"
        for contents in ("[ServSettings]\ndbUserName=DBPASS\ndbUserPasswd=bootstrap-secret\n",
                         "[DEFAULT]\ndbUserName=default-user\ndbUserPasswd=bootstrap-secret\n[ServSettings]\n",
                         "[ServSettings]\ndbUserName=work-user\ndbUserPasswd=\n"):
            source.write_text(contents, encoding="utf-8")
            with mock.patch("tn_adapter.probe_server_connection") as probe:
                result = self.store.import_tn_ini()
            self.assertFalse(result["result"]["ok"])
            self.assertEqual(result["result"]["status"], "credentials_missing")
            self.assertNotIn("bootstrap-secret", json.dumps(result))
            probe.assert_not_called()
            self.assertEqual(self.store.path.read_bytes(), before)

    def test_tn_ini_import_parsing_errors_never_return_raw_password_lines(self):
        self.configured()
        before = self.store.path.read_bytes()
        self.write_tn_ini(extra="private-line-that-would-appear-in-configparser-error\n")
        with mock.patch("tn_adapter.probe_server_connection") as probe:
            result = self.store.import_tn_ini()
        self.assertFalse(result["result"]["ok"])
        self.assertIn("format valid", result["result"]["message"])
        self.assertNotIn("private-line", json.dumps(result))
        self.assertNotIn("ini-private-password", json.dumps(result))
        probe.assert_not_called()
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_tn_ini_import_supports_windows_encodings_and_literal_password_characters(self):
        self.configured()
        for encoding in ("utf-8-sig", "utf-16", "cp1251"):
            with self.subTest(encoding=encoding):
                self.write_tn_ini(username="Оператор", password="пароль%literal", encoding=encoding)
                with mock.patch("tn_adapter.probe_server_connection", return_value={"connected": True}) as probe:
                    result = self.store.import_tn_ini()
                self.assertTrue(result["result"]["ok"])
                self.assertEqual(probe.call_args.args[0]["user"], "Оператор")
                self.assertEqual(probe.call_args.args[0]["password"], "пароль%literal")
                self.assertNotIn("пароль%literal", json.dumps(result, ensure_ascii=False))

    def test_tn_ini_import_rejects_wrong_names_unc_relative_and_oversized_files(self):
        self.configured()
        before = self.store.path.read_bytes()
        wrong = self.root / "Other.ini"
        wrong.write_text("[ServSettings]\ndbUserName=fake\ndbUserPasswd=fake\n", encoding="utf-8")
        source = self.root / "Tn.ini"
        source.write_bytes(b"x" * (settings_module.MAX_TN_INI_BYTES + 1))
        for path in (str(wrong), "relative/Tn.ini", r"\\untrusted-server\share\Tn.ini", str(source), 123):
            with self.subTest(path=path), mock.patch("tn_adapter.probe_server_connection") as probe:
                result = self.store.import_tn_ini(path)
            self.assertFalse(result["result"]["ok"])
            probe.assert_not_called()
            self.assertEqual(self.store.path.read_bytes(), before)

    def test_tn_ini_import_does_not_create_private_store_when_source_is_missing(self):
        with mock.patch("tn_adapter.probe_server_connection") as probe:
            result = self.store.import_tn_ini(str(self.root / "Missing" / "Tn.ini"))
        self.assertFalse(result["result"]["ok"])
        self.assertIn("nu a fost găsit", result["result"]["message"])
        self.assertFalse(self.store.path.exists())
        probe.assert_not_called()

    def test_tn_ini_import_atomic_write_failure_keeps_previous_credentials(self):
        self.configured()
        self.write_tn_ini()
        before = self.store.path.read_bytes()
        with mock.patch("tn_adapter.probe_server_connection", return_value={"connected": True}), \
             mock.patch.object(settings_module.os, "replace", side_effect=PermissionError("private error")):
            result = self.store.import_tn_ini()
        self.assertFalse(result["result"]["ok"])
        self.assertEqual(result["result"]["status"], "save_failed")
        self.assertNotIn("private error", json.dumps(result))
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(list(self.store.path.parent.glob(".connections-*")), [])

    def test_tn_ini_import_serializes_concurrent_settings_changes_without_losing_them(self):
        self.configured()
        self.write_tn_ini()
        entered, completed = threading.Event(), threading.Event()
        failure = []
        def update_one_c():
            entered.set()
            try:
                self.store.update({"one_c": {"username": "concurrent-reader"}})
            except BaseException as exc:
                failure.append(exc)
            finally:
                completed.set()
        worker = threading.Thread(target=update_one_c)
        def check_connection(descriptor):
            worker.start()
            self.assertTrue(entered.wait(2))
            self.assertFalse(completed.wait(.05))
            return {"connected": True}
        try:
            with mock.patch("tn_adapter.probe_server_connection", side_effect=check_connection):
                result = self.store.import_tn_ini()
        finally:
            worker.join(2)
        self.assertTrue(result["result"]["ok"])
        self.assertTrue(completed.is_set())
        self.assertEqual(failure, [])
        self.assertEqual(self.store._read()["tn"]["password"], "ini-private-password")
        self.assertEqual(self.store._read()["one_c"]["username"], "concurrent-reader")
        self.assertEqual(self.store._read()["one_c"]["password"], "1c-secret")


class TNServiceTransportTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="minitn-transport-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "Database.GDB"
        self.database.write_bytes(b"not a real database")
        self.client = self.root / "client.dll"
        self.client.write_bytes(b"not a real DLL")
        self.descriptor = {"mode": "server", "database_path": str(self.database), "host": "localhost", "port": 3051,
                           "database": "company_alias", "user": "operator", "password": "not-in-argv", "client_library": str(self.client)}
        self.addCleanup(tn_adapter.configure_server_connection)

    def test_adapter_transports_credentials_only_in_stdin_and_sanitizes_errors(self):
        tn_adapter.configure_server_connection(self.descriptor)
        response = subprocess.CompletedProcess([], 1, stdout=json.dumps({"ok": False, "error": "not-in-argv rejected"}).encode(), stderr=b"")
        with mock.patch.object(tn_adapter.subprocess, "run", return_value=response) as run, self.assertRaisesRegex(tn_adapter.TNError, "redactat"):
            tn_adapter.snapshot(self.database)
        args, kwargs = run.call_args
        self.assertNotIn("not-in-argv", str(args[0]))
        request = json.loads(kwargs["input"])
        self.assertEqual(request["server_connection"]["password"], "not-in-argv")
        self.assertEqual(request["database_path"], str(self.database.resolve()))

    def test_adapter_rejects_another_database_when_central_target_is_bound(self):
        tn_adapter.configure_server_connection(self.descriptor)
        with mock.patch.object(tn_adapter.subprocess, "run") as run, self.assertRaisesRegex(tn_adapter.TNError, "diferă"):
            tn_adapter.snapshot(self.root / "Other.GDB")
        run.assert_not_called()

    def test_worker_explicit_server_descriptor_uses_service_dsn_and_read_only_transaction(self):
        connection = mock.Mock(database_name=str(self.database.resolve()))
        with mock.patch.object(tn_worker.os, "add_dll_directory"), mock.patch.object(tn_worker.fdb, "load_api") as load, mock.patch.object(tn_worker.fdb, "connect", return_value=connection) as connect:
            result = tn_worker.connect(self.database, readonly=True, server_connection=self.descriptor)
        self.assertIs(result, connection)
        load.assert_called_once_with(str(self.client))
        self.assertEqual(connect.call_args.kwargs["dsn"], "localhost/3051:company_alias")
        self.assertNotIn("database", connect.call_args.kwargs)
        self.assertEqual(connection.default_tpb[0], tn_worker.fdb.isc_tpb_read)

    def test_alias_pointing_to_another_database_is_closed_before_business_queries(self):
        connection = mock.Mock(database_name=str(self.root / "Wrong.GDB"))
        with mock.patch.object(tn_worker.os, "add_dll_directory"), mock.patch.object(tn_worker.fdb, "load_api"), mock.patch.object(tn_worker.fdb, "connect", return_value=connection), self.assertRaisesRegex(tn_worker.ValidationError, "Aliasul"):
            tn_worker.connect(self.database, readonly=False, server_connection=self.descriptor)
        connection.close.assert_called_once()
        connection.cursor.assert_not_called()

    def test_invalid_service_descriptor_never_loads_embedded_engine(self):
        for bad in ({}, dict(self.descriptor, host="http://server"), dict(self.descriptor, password=""), dict(self.descriptor, database_path=str(self.root / "other.GDB"))):
            with self.subTest(bad=bad), mock.patch.object(tn_worker.fdb, "load_api") as load, self.assertRaises(tn_worker.ValidationError):
                tn_worker.connect(self.database, readonly=True, server_connection=bad)
            load.assert_not_called()

    def test_legacy_local_connection_contract_is_preserved(self):
        with mock.patch.object(tn_worker.os, "add_dll_directory"), mock.patch.object(tn_worker.fdb, "load_api") as load, mock.patch.object(tn_worker.fdb, "connect", return_value=mock.Mock()) as connect:
            tn_worker.connect(self.database, readonly=True)
        self.assertEqual(Path(load.call_args.args[0]).name, "fbembed.dll")
        self.assertEqual(connect.call_args.kwargs["database"], str(self.database.resolve()))
        self.assertNotIn("dsn", connect.call_args.kwargs)

    def test_backup_credentials_are_environment_only_and_failures_are_redacted(self):
        tn_adapter.configure_server_connection(self.descriptor)
        output = self.root / "new.fbk"
        response = subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"not-in-argv invalid")
        with mock.patch.object(tn_adapter.subprocess, "run", return_value=response) as run, self.assertRaisesRegex(tn_adapter.TNError, "redactat"):
            tn_adapter.backup_server_database(self.database, output)
        args, kwargs = run.call_args
        self.assertNotIn("not-in-argv", str(args[0]))
        self.assertEqual(kwargs["env"]["ISC_PASSWORD"], "not-in-argv")
        self.assertIn("localhost/3051:company_alias", args[0])


if __name__ == "__main__":
    unittest.main()
