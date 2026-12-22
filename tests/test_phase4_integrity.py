import os
import tempfile
import unittest

from mintora.db import get_db, init_db, seed_canonical_data


class Phase4IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "phase4.sqlite")
        init_db(self.path)
        db = get_db(self.path)
        seed_canonical_data(db)
        db.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_canonical_offices_and_agents_are_preserved(self):
        db = get_db(self.path)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM offices").fetchone()[0], 14)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM agents").fetchone()[0], 98)
        db.close()

    def test_phase_tables_exist_after_fresh_migration(self):
        db = get_db(self.path)
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        expected = {
            "package_trials", "conversion_events", "task_action_approvals",
            "whatsapp_requests", "whatsapp_approvals", "post_sale_followups",
            "evaluation_events", "institutional_lessons", "security_audit_events",
        }
        self.assertTrue(expected.issubset(tables), sorted(expected - tables))
        db.close()

    def test_quality_score_constraints_reject_out_of_range(self):
        db = get_db(self.path)
        db.execute(
            "INSERT INTO tasks(id,title,description,status,created_at,updated_at) "
            "VALUES('phase4-task','title','description','done','now','now')"
        )
        with self.assertRaises(Exception):
            db.execute(
                "INSERT INTO quality_reviews(task_id,score,passed,created_at) "
                "VALUES('phase4-task',101,0,'now')"
            )
        db.close()


if __name__ == "__main__":
    unittest.main()
