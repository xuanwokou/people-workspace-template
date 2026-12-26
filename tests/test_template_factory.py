"""Replication, configuration validation and runtime isolation."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from new_project import ProjectTemplate
from template_core import DEFAULTS, WorkspaceProfile
from workspace import Workspace


class ProfileTests(unittest.TestCase):
    def test_profile_round_trip_with_non_latin_labels(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "profile.json"
            profile = WorkspaceProfile.load(DEFAULTS, name="示例工作室", expiry_days=0,
                references={"departments": {"lab": "研发部"}, "positions": {"eng": "工程师"},
                            "locations": {"hq": "总部"}})
            profile.save(output)
            self.assertEqual(profile, WorkspaceProfile.load(output))
            self.assertEqual(profile.initials, "示例")
            with self.assertRaises(FileExistsError):
                profile.save(output)
            with self.assertRaises(TypeError):
                profile.references["departments"] = ()

    def test_invalid_and_ambiguous_settings(self):
        for overrides in (dict(contracts_port=5055), dict(staff_port=-1), dict(name="\n"),
                          dict(expiry_days=True), dict(expiry_days=1.1), dict(accent="var(--x)"),
                          dict(document_types=["Offer", "OFFER"]), dict(contract_types=[]),
                          dict(references={}), dict(wrong_field="x")):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                WorkspaceProfile.load(DEFAULTS, **overrides)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "repeated.json"
            path.write_text('{"name":"One", "name":"Two"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                WorkspaceProfile.load(path)

    def test_runtime_does_not_reuse_another_copys_settings(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "STAFF_API_TOKEN": "unrelated", "STAFF_DATABASE": "unrelated",
            "CONTRACTS_DATABASE_URI": "unrelated", "CONTRACTS_SECRET_KEY": "unrelated"
        }):
            first = Workspace(DEFAULTS, Path(directory) / "one").environment()
            second = Workspace(DEFAULTS, Path(directory) / "two").environment()
            for key in ("STAFF_DATABASE", "STAFF_API_TOKEN_FILE", "STAFF_SESSION_COOKIE_NAME",
                        "CONTRACTS_SESSION_COOKIE_NAME", "CONTRACTS_INSTANCE_PATH"):
                self.assertNotEqual(first[key], second[key])
            for key in ("STAFF_API_TOKEN", "CONTRACTS_DATABASE_URI", "CONTRACTS_SECRET_KEY"):
                self.assertNotIn(key, first)
            self.assertFalse(list(Path(directory).iterdir()))


class ReplicationTests(unittest.TestCase):
    def test_copy_from_used_project_is_blank_by_default(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            initial = ProjectTemplate().create(home / "one", name="DO-NOT-COPY-ME", staff_port=17101)
            marker = os.urandom(24).hex()
            for name in ("private/staff/staff.sqlite3", "private/contracts/staff-api-token",
                         "private/contracts/uploads/doc.pdf", "staff-system/instance/session-secret",
                         ".env", "my-notes.md", "staff-system/tests/local.py"):
                path = initial / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_text(marker, encoding="utf-8")
            original = initial / "workspace.json"
            with patch.dict(os.environ, {"WORKSPACE_CONFIG": str(original)}):
                copy = ProjectTemplate(initial).create(home / "two")
                archive = ProjectTemplate(copy).create(home / "three.zip")
            self.assertEqual(WorkspaceProfile.load(copy / "workspace.json"), WorkspaceProfile.load(DEFAULTS))
            self.assertEqual(WorkspaceProfile.load(original).name, "DO-NOT-COPY-ME")
            self.assertFalse((copy / "private").exists())
            self.assertFalse((copy / ".venv").exists())
            self.assertEqual((copy / "LICENSE").read_bytes(), (ROOT / "LICENSE").read_bytes())
            with ZipFile(archive) as bundle:
                self.assertIsNone(bundle.testzip())
                self.assertEqual(bundle.read("people-template/LICENSE"), (ROOT / "LICENSE").read_bytes())
                entries = set((copy / "template-files.txt").read_text(encoding="utf-8").splitlines())
                entries.update({"workspace.json", ".gitignore"})
                self.assertEqual(set(bundle.namelist()), {"people-template/" + n for n in entries})
                for name in bundle.namelist():
                    self.assertNotIn(marker.encode(), bundle.read(name))
            with self.assertRaises(FileExistsError):
                ProjectTemplate().create(initial)
            with self.assertRaises(FileExistsError):
                ProjectTemplate().create(archive)

    def test_explicit_config_and_overrides(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            profile = home / "mine.json"
            WorkspaceProfile.load(DEFAULTS, name="选择的配置", expiry_days=7).save(profile)
            archive = ProjectTemplate().create(home / "new.zip", config=profile, expiry_days=15)
            with ZipFile(archive) as bundle:
                data = json.loads(bundle.read("people-template/workspace.json"))
                self.assertEqual((data["name"], data["expiry_days"]), ("选择的配置", 15))

    def test_invalid_manifest_never_creates_destination(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            source = ProjectTemplate().create(home / "base")
            manifest = source / "template-files.txt"
            original = manifest.read_text(encoding="utf-8")
            for name in ("../x.py", ".env", "private/data.sql", "workspace.json", "logs.txt",
                         "/x.py", "C:/x.py", "staff-system/app.py", "extra/missing.py"):
                with self.subTest(name=name):
                    manifest.write_text(original.rstrip() + "\n" + name + "\n", encoding="utf-8")
                    with self.assertRaises(ValueError):
                        ProjectTemplate(source).create(home / "new")
                    self.assertFalse((home / "new").exists())
