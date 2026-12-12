"""Read-only live checks; opt in explicitly. No production mutations."""
import os
import unittest
from whale_tracking.neon_store import connect_verified

@unittest.skipUnless(os.environ.get("WHALE_TEST_POSTGRES")=="1","Postgres integration not enabled")
class PostgresTests(unittest.TestCase):
    def test_roles_and_protection(self):
        for env,role in (("WHALE_DATABASE_URL","whale_importer"),("WHALE_ANALYTICS_DATABASE_URL","whale_analytics")):
            with connect_verified(os.environ[env]) as db:
                self.assertEqual(db.execute("SELECT current_user").fetchone()[0],role)
                self.assertFalse(db.execute("SELECT has_table_privilege(current_user,'whale.fills','DELETE')").fetchone()[0])
                self.assertFalse(db.execute("SELECT has_function_privilege(current_user,'whale.purge_expired_fills(bigint,boolean)','EXECUTE')").fetchone()[0])
                self.assertEqual(db.execute("SELECT count(*) FROM whale.active_wallets WHERE protected").fetchone()[0],3)
    def test_migration(self):
        with connect_verified(os.environ["WHALE_DATABASE_URL"]) as db:
            self.assertTrue(db.execute("SELECT EXISTS(SELECT 1 FROM whale.schema_migrations WHERE version='008_publish_top100')").fetchone()[0])
