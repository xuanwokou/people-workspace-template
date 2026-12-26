"""Run the same staff module against a different organization in a temporary folder."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import create_app
from bulk_import import build_plan
from db import get_db, references
from manage import seed_demo
from staff_repository import StaffPolicy, StaffRepository
from template_core import DEFAULTS, WorkspaceProfile


class CustomWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.config_file = self.home / 'sample.json'
        self.profile = WorkspaceProfile.load(
            DEFAULTS, name='示例团队 & 研发', accent='#165A74', staff_port=16101, contracts_port=16102,
            references={'departments': {'lab': '研发部'}, 'positions': {'dev': '工程师'},
                        'locations': {'hub': '总部'}})
        self.profile.save(self.config_file)
        environment = patch.dict(os.environ, {
            'WORKSPACE_CONFIG': str(self.config_file),
            'STAFF_DATABASE': str(self.home / 'data' / 'directory.sqlite3'),
            'STAFF_SECRET_KEY': '', 'STAFF_DOCUMENT_HOSTS': '',
        })
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('STAFF_CONTRACT_WORKSPACE_URL', None)
        self.app = create_app({'TESTING': True})

    def test_setup_and_theme_reflect_profile_without_login(self):
        client = self.app.test_client()
        setup = client.get('/setup')
        self.assertEqual(setup.status_code, 200)
        self.assertIn('示例团队 &amp; 研发', setup.get_data(as_text=True))
        theme = client.get('/theme.css')
        self.assertEqual(theme.mimetype, 'text/css')
        self.assertIn('--accent:#165A74', theme.get_data(as_text=True))
        self.assertEqual(self.app.config['CONTRACT_WORKSPACE_URL'], 'http://127.0.0.1:16102')
        self.assertTrue((self.home / 'data' / 'session-secret').is_file())
        self.assertEqual(self.app.config['DOCUMENT_HOSTS'], ())

    def test_new_instance_seeds_only_configured_labels_and_never_overwrites_edits(self):
        with self.app.app_context():
            conn = get_db()
            self.assertEqual(conn.execute('SELECT count(*) FROM staff').fetchone()[0], 0)
            self.assertEqual(conn.execute('SELECT count(*) FROM users').fetchone()[0], 0)
            for group, expected in self.profile.references.items():
                self.assertEqual([(row['code'], row['label']) for row in references()[group]], list(expected))
            with conn:
                conn.execute("UPDATE reference_values SET label='新部门' WHERE group_name='departments'")
        restarted = create_app({'TESTING': True, 'PROFILE': WorkspaceProfile.load(DEFAULTS)})
        with restarted.app_context():
            self.assertEqual([row['label'] for row in references()['departments']], ['新部门'])

    def test_demo_uses_existing_labels_and_only_public_fields_leave_repository(self):
        with self.app.app_context():
            conn = get_db()
            self.assertEqual(seed_demo(conn), 16)
            repository = StaffRepository(conn)
            rows, count, *_ = repository.page({}, public=True)
            self.assertEqual(count, 16)
            self.assertEqual({row['department'] for row in rows}, {'研发部'})
            self.assertEqual({row['position'] for row in rows}, {'工程师'})
            self.assertEqual({row['location'] for row in rows}, {'总部'})
            self.assertEqual(rows[0], repository.get(rows[0]['id'], public=True))
            self.assertEqual(set(rows[0]), set(StaffPolicy.public_fields))
            self.assertTrue({'email', 'phone', 'work_email', 'personal_email'}.isdisjoint(rows[0]))
            with self.assertRaises(ValueError):
                seed_demo(conn)

    def test_custom_labels_are_accepted_in_bulk_preview_without_writing(self):
        with self.app.app_context():
            source = ('Staff ID,Full name,Department,Position,Staff status,Employment start date,Work email\n'
                      'TEST-001,测试员工,研发部,工程师,Active,2024-01-01,member@example.test\n')
            plan, report = build_plan(source.encode('utf-8'), '.csv')
            self.assertTrue(report['ok'], report['issues'])
            self.assertEqual(plan[0]['profile']['work_email'], 'member@example.test')
            self.assertEqual(get_db().execute('SELECT count(*) FROM staff').fetchone()[0], 0)
