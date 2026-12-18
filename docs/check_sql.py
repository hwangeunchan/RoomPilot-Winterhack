"""Offline SQLite checks. Two-writer cases use a private temporary database."""

import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path


SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
PAST = "2001-01-01T00:00:00Z"
FUTURE = "2099-01-01T00:00:00Z"


class SchemaChecks(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.db = db
        db.executescript(SCHEMA)
        self.sql = db.execute
        self.assertEqual(self.value("PRAGMA foreign_keys"), 1)
        self.sql("""INSERT INTO budgets(budget_id, owner_id, currency, limit_minor)
                    VALUES ('b','owner','USD',10000), ('other','guest','USD',10000)""")

    def tearDown(self):
        self.assertEqual(self.sql("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.value("PRAGMA integrity_check"), "ok")

    def value(self, statement):
        return self.sql(statement).fetchone()[0]

    def balance(self):
        return self.value("SELECT available_minor FROM budget_balances WHERE budget_id='b'")

    def fixture(self, key="a", amount=10000, action="create", target=None,
                owner="owner", expiry=FUTURE, currency="USD"):
        self.sql("""INSERT INTO jobs(job_id, owner_id, state, request_json)
                    VALUES (?,?,'APPROVED','{}')""", (key, owner))
        self.sql("""INSERT INTO quotes(quote_id, job_id, action, target_operation_id,
                         provider_id, currency, total_minor, terms_json, terms_hash, expires_at)
                    VALUES (?,?,?,?,'room',?,?,'{}','example',?)""",
                 (key, key, action, target, currency, amount, FUTURE))
        self.sql("""INSERT INTO approvals(approval_id, operation_id, job_id, quote_id,
                         owner_id, budget_id, expires_at) VALUES (?,?,?,?,?,?,?)""",
                 (key, key, key, key, owner, "b" if owner == "owner" else "other", expiry))

    def reserve(self, key="a", amount=10000, budget="b"):
        self.sql("""INSERT INTO holds(hold_id, budget_id, operation_id, amount_minor)
                    VALUES (?,?,?,?)""", (key, budget, key, amount))
        self.sql("UPDATE jobs SET state='HELD' WHERE job_id=?", (key,))

    def submit(self, key="a", action="create"):
        self.sql("""INSERT INTO bookings(operation_id, job_id, quote_id, action, hold_id)
                    VALUES (?,?,?,?,?)""", (key, key, key, action, key))
        self.sql("UPDATE jobs SET state='SUBMITTING' WHERE job_id=?", (key,))

    def confirm(self, key="a"):
        self.sql("UPDATE jobs SET state='VERIFYING' WHERE job_id=?", (key,))
        self.sql("""UPDATE bookings SET outcome='VERIFIED', provider_ref='R', receipt_json='{}'
                    WHERE operation_id=?""", (key,))
        self.sql("UPDATE holds SET state='COMMITTED' WHERE operation_id=?", (key,))
        self.sql("UPDATE jobs SET state='CONFIRMED' WHERE job_id=?", (key,))

    def pending(self):
        self.fixture()
        self.reserve()
        self.submit()

    def test_confirm_once(self):
        self.pending()
        self.assertIsNotNone(self.value("SELECT used_at FROM approvals"))
        self.assertEqual(self.balance(), 0)
        self.confirm()
        self.assertEqual(self.balance(), 0)
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE holds SET state='COMMITTED'")

    def test_duplicate_hold(self):
        self.fixture()
        self.reserve()
        with self.assertRaises(sqlite3.IntegrityError):
            self.reserve()

    def test_duplicate_booking(self):
        self.pending()
        with self.assertRaises(sqlite3.IntegrityError):
            self.submit()
        self.assertEqual(self.value("SELECT count(*) FROM bookings"), 1)

    def test_remaining_budget(self):
        self.fixture(amount=2500)
        self.reserve(amount=2500)
        self.fixture("second", 8000)
        with self.assertRaises(sqlite3.IntegrityError):
            self.reserve("second", 8000)
        self.assertEqual(self.balance(), 7500)

    def test_wrong_owner(self):
        self.fixture()
        with self.assertRaises(sqlite3.IntegrityError):
            self.reserve(budget="other")

    def test_wrong_budget_same_owner(self):
        self.fixture()
        self.sql("""INSERT INTO budgets(budget_id, owner_id, currency, limit_minor)
                    VALUES ('alternate','owner','USD',10000)""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.reserve(budget="alternate")

    def test_approval_cannot_be_reset(self):
        self.pending()
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE approvals SET used_at=NULL")

    def test_no_early_success(self):
        self.pending()
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE jobs SET state='CONFIRMED'")
        self.sql("UPDATE bookings SET outcome='VERIFIED', provider_ref='R', receipt_json='{}'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE jobs SET state='CONFIRMED'")

    def test_wrong_currency(self):
        self.fixture(currency="EUR")
        with self.assertRaises(sqlite3.IntegrityError):
            self.reserve()

    def test_wrong_amount(self):
        self.fixture()
        with self.assertRaises(sqlite3.IntegrityError):
            self.reserve(amount=9999)

    def test_expired_approval(self):
        self.fixture(expiry=PAST)
        with self.assertRaises(sqlite3.IntegrityError):
            self.reserve()

    def test_immutable_quote(self):
        self.fixture()
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE quotes SET total_minor=1")

    def test_invalid_values(self):
        for amount in (-1, 1.5):
            with self.subTest(amount=amount), self.assertRaises(sqlite3.IntegrityError):
                self.sql("""INSERT INTO budgets(budget_id,owner_id,currency,limit_minor)
                            VALUES ('invalid','owner','USD',?)""", (amount,))
        self.fixture()
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE jobs SET state='INVALID'")

    def test_unknown_then_recovered(self):
        self.pending()
        self.sql("UPDATE bookings SET outcome='UNKNOWN'")
        self.sql("UPDATE jobs SET state='UNKNOWN'")
        for state in ("RELEASED", "COMMITTED"):
            with self.subTest(state=state), self.assertRaises(sqlite3.IntegrityError):
                self.sql("UPDATE holds SET state=?", (state,))
        self.assertEqual(self.balance(), 0)
        self.confirm()
        self.assertEqual(self.value("SELECT count(*) FROM bookings"), 1)
        self.assertEqual(self.balance(), 0)

    def test_mismatch_retains_hold(self):
        self.pending()
        self.sql("UPDATE bookings SET outcome='MISMATCH'")
        self.sql("UPDATE jobs SET state='REVIEW_REQUIRED'")
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE holds SET state='COMMITTED'")
        self.assertEqual(self.value("SELECT state FROM holds"), "HELD")

    def test_not_applied_releases_funds(self):
        self.pending()
        self.sql("UPDATE bookings SET outcome='NOT_APPLIED'")
        self.sql("UPDATE holds SET state='RELEASED'")
        self.assertEqual(self.balance(), 10000)
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql("UPDATE bookings SET outcome='UNKNOWN'")

    def test_cancellation_cannot_repeat(self):
        self.pending()
        self.confirm()
        self.fixture("c", 0, "cancel", "a")
        self.reserve("c", 0)
        self.submit("c", "cancel")
        self.confirm("c")
        self.assertEqual(self.balance(), 0)
        self.fixture("d", 0, "cancel", "a")
        self.reserve("d", 0)
        with self.assertRaises(sqlite3.IntegrityError):
            self.submit("d", "cancel")

    def test_cross_owner_cancellation(self):
        self.pending()
        self.confirm()
        self.fixture("c", 0, "cancel", "a", owner="guest")
        self.reserve("c", 0, "other")
        with self.assertRaises(sqlite3.IntegrityError):
            self.submit("c", "cancel")

    def test_one_shot_subscription(self):
        self.sql("""INSERT INTO subscriptions(subscription_id,owner_id,channel,condition_json,
                         consent_at,expires_at) VALUES ('s','owner','chat','{}',?,?)""",
                 (PAST, FUTURE))
        delivery = "INSERT INTO deliveries(delivery_id,subscription_id,event_id) VALUES (?,'s',?)"
        self.sql(delivery, ("1", "first"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql(delivery, ("2", "second"))

    def race(self, statements, final_query):
        self.db.commit()
        start = threading.Barrier(2, timeout=5)
        with tempfile.TemporaryDirectory() as folder:
            db_path = Path(folder) / "two-writers.db"
            with closing(sqlite3.connect(db_path)) as initial:
                self.db.backup(initial)

            def writer(statement):
                with closing(sqlite3.connect(db_path, timeout=5)) as conn:
                    conn.execute("PRAGMA foreign_keys=ON")
                    start.wait()
                    try:
                        with conn:
                            conn.execute("BEGIN IMMEDIATE")
                            conn.execute(statement)
                        return "ok"
                    except sqlite3.IntegrityError:
                        return "blocked"

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertCountEqual(pool.map(writer, statements), ["ok", "blocked"])
            with closing(sqlite3.connect(db_path)) as conn:
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                return conn.execute(final_query).fetchone()

    def test_racing_budget_holds(self):
        self.fixture("a", 7500)
        self.fixture("b", 7500)
        insert = "INSERT INTO holds(hold_id,budget_id,operation_id,amount_minor) VALUES "
        remaining = self.race([insert + "('a','b','a',7500)", insert + "('b','b','b',7500)"],
                              "SELECT available_minor FROM budget_balances WHERE budget_id='b'")
        self.assertEqual(remaining, (2500,))

    def test_racing_booking_inserts(self):
        self.fixture()
        self.reserve()
        statement = """INSERT INTO bookings(operation_id,job_id,quote_id,action,hold_id)
                       VALUES ('a','a','a','create','a')"""
        count = self.race([statement, statement], "SELECT count(*) FROM bookings")
        self.assertEqual(count, (1,))

    def test_outbox_deduplication(self):
        event = """INSERT INTO outbox(event_id,sender,destination,dedupe_key,payload_json,
                        next_attempt_at) VALUES (?,'05','09','notice','{}',?)"""
        self.sql(event, ("1", PAST))
        with self.assertRaises(sqlite3.IntegrityError):
            self.sql(event, ("2", PAST))


if __name__ == "__main__":
    print("SQLite", sqlite3.sqlite_version)
    unittest.main(verbosity=2)
