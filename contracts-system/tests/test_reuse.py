"""Reusable business and storage objects can be exercised outside a running web app."""

from datetime import date, timedelta
from io import BytesIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from werkzeug.datastructures import FileStorage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import configuration
from attachment_store import PdfStore
from contract_policy import ContractPolicy
from template_core import WorkspaceProfile


class ReuseTests(unittest.TestCase):
    def test_config_uses_profile_ports_and_ignores_unrelated_environment(self):
        profile = WorkspaceProfile.load(staff_port=6211, contracts_port=6212)
        with (
            TemporaryDirectory() as temp,
            patch.dict(
                os.environ,
                {
                    "INSTANCE_PATH": "unused",
                    "SECRET_KEY": "unused",
                    "SQLALCHEMY_DATABASE_URI": "unused",
                },
                clear=True,
            ),
        ):
            instance = Path(temp).resolve() / "new"
            config = configuration({"PROFILE": profile, "INSTANCE_PATH": str(instance)})
            self.assertEqual(config["STAFF_API_URL"], "http://127.0.0.1:6211")
            self.assertEqual(config["STAFF_WORKSPACE_URL"], config["STAFF_API_URL"])
            self.assertIsNone(config["SECRET_KEY"])
            self.assertEqual(
                config["SQLALCHEMY_DATABASE_URI"],
                "sqlite:///" + (instance / "contracts.db").as_posix(),
            )
            self.assertFalse(instance.exists())

    def test_expiry_window_is_inclusive_and_independent_of_calendar(self):
        today = date(2032, 2, 29)
        policy = ContractPolicy(7, ("Service",))

        def after(days):
            return today + timedelta(days=days)

        self.assertEqual(policy.status_on(after(1), after(2), today), "Pending")
        self.assertEqual(policy.status_on(after(-2), after(-1), today), "Expired")
        self.assertEqual(policy.status_on(today, None, today), "Active")
        self.assertEqual(policy.status_on(today, today, today), "Expiring Soon")
        self.assertEqual(policy.status_on(today, after(7), today), "Expiring Soon")
        self.assertEqual(policy.status_on(today, after(8), today), "Active")

    def test_rollback_does_not_leave_attachment(self):
        with TemporaryDirectory() as temp:
            store = PdfStore(Path(temp))
            upload = FileStorage(stream=BytesIO(b"%PDF-test"), filename="../record.pdf")
            self.assertEqual(store.validate(upload), "record.pdf")
            with self.assertRaises(RuntimeError):
                with store.store(upload) as stored_name:
                    self.assertNotIn("record", stored_name)
                    self.assertTrue(store.resolve(stored_name).is_file())
                    raise RuntimeError("Simulated database failure")
            self.assertEqual(list(Path(temp).iterdir()), [])
