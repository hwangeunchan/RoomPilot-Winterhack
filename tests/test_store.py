"""Independent checks for booking ownership, durable recovery, spending and delivery."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, UTC
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.store import Store


def future(seconds):
    return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def sample(action):
    path = Path(__file__).resolve().parents[1] / "docs" / "sample-run.json"
    row = next(x for x in json.loads(path.read_text())["trace"] if x["request"]["action"] == action)
    return row["request"]["payload"]


class StoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.db"
        self.s = self.open()
        self.s.create_budget("user", "B1", 10000)
        self.p = sample("book.prepare")
        slot = dict(start=future(86400), end=future(93600))
        self.p["conditions"]["slot"] = slot
        self.p["quote"].update(slot=slot, expires_at=future(600))

    def open(self):
        s = Store(self.path)
        self.addCleanup(s.close)
        return s

    def run_action(self, action, p, *, owner="user", job="R", internal=True, store=None):
        return (store or self.s).handle(action, p, owner_id=owner, job_id=job, internal=internal)

    def snap(self):
        return self.s.snapshot("R", "user")

    def pending(self):
        a = self.run_action("book.prepare", self.p)
        return dict(approval_id=a["approval_id"], quote_id=a["quote_id"], choice="approve")

    def approve(self):
        approval = self.pending()
        op = self.run_action("book.decide", approval)["operation_id"]
        return dict(operation_id=op, budget_id="B1", currency="USD", amount_minor=10000,
                    approval_id=approval["approval_id"], quote_id=approval["quote_id"])

    def held(self):
        p = self.approve()
        result = self.run_action("budget.hold", p)
        return dict(operation_id=p["operation_id"], hold_id=result["hold_id"])

    def test_budget_creation_cannot_reset_balance(self):
        self.held()
        self.s.create_budget("user", "B1", 10000)
        with self.assertRaises(ValueError):
            self.s.create_budget("user", "B1", 20000)
        x = self.run_action("budget.check", sample("budget.check"))
        self.assertEqual(x, dict(decision="OVER_LIMIT", available_minor=0, total_minor=11500,
                                 max_base_minor=None))
        with self.assertRaises(ValueError):
            self.run_action("budget.check", sample("budget.check"), owner="intruder")

    def test_invalid_quote(self):
        self.p["quote"]["total_minor"] -= 1
        with self.assertRaisesRegex(ValueError, "TOTAL_MISMATCH"):
            self.pending()
        self.p["quote"]["total_minor"] += 1
        self.p["quote"]["expires_at"] = future(-2)
        with self.assertRaisesRegex(ValueError, "EXPIRED"):
            self.pending()

    def test_guard_owner_and_quote_and_expiry(self):
        p = self.pending()
        self.assertEqual(p, self.pending())
        with self.assertRaisesRegex(ValueError, "JOB_NOT_FOUND"):
            self.run_action("book.decide", p, owner="intruder")
        for key in ["approval_id", "quote_id"]:
            with self.assertRaisesRegex(ValueError, "INVALID_APPROVAL"):
                self.run_action("book.decide", {**p, key: "other"})
        with patch("src.store._now", return_value=future(601)):
            with self.assertRaisesRegex(ValueError, "EXPIRED"):
                self.run_action("book.decide", p)
        with self.assertRaises(ValueError):
            self.s.submit("R", "user")
        self.assertEqual(self.snap()["state"], "AWAITING_APPROVAL")
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM approvals").fetchone()[0], 0)

    def test_rejection_terminal(self):
        p = self.pending() | {"choice": "reject"}
        for _ in range(2):
            self.assertEqual(self.run_action("book.decide", p), dict(state="REJECTED", operation_id=None))
        with self.assertRaisesRegex(ValueError, "ALREADY_DECIDED"):
            self.run_action("book.decide", p | {"choice": "approve"})

    def test_racing_approvals_single_provider_receipt(self):
        p = self.pending()
        stores = [self.s, self.open()]

        def book(store):
            op = self.run_action("book.decide", p, store=store)["operation_id"]
            hold = dict(operation_id=op, budget_id="B1", currency="USD", amount_minor=10000,
                        approval_id=p["approval_id"], quote_id=p["quote_id"])
            h = self.run_action("budget.hold", hold, store=store)
            store.submit("R", "user")
            return op, h["hold_id"]

        with ThreadPoolExecutor(max_workers=2) as ex:
            result = list(ex.map(book, stores))
        self.assertEqual(result[0], result[1])
        for table in ("holds", "bookings", "approvals", "demo_provider", "outbox"):
            self.assertEqual(self.s.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 1)
        self.assertEqual(self.snap()["state"], "VERIFYING")

    def test_internal_only_and_binding(self):
        p = self.approve()
        for action in ("budget.hold", "budget.release", "budget.commit", "notify.deliver"):
            with self.assertRaisesRegex(ValueError, "FORBIDDEN"):
                self.run_action(action, p, internal=False)
        for k, v in (("amount_minor", 99), ("budget_id", "B2"), ("approval_id", "X"), ("currency", "KRW")):
            with self.assertRaises(ValueError):
                self.run_action("budget.hold", p | {k: v})
        self.assertEqual(self.snap()["available_minor"], 10000)

    def test_lost_response_restart_and_commit(self):
        p = self.held()
        self.assertEqual(self.s.submit("R", "user", "lost"), "UNKNOWN")
        self.assertEqual(self.snap()["hold_state"], "HELD")
        self.assertIsNone(self.snap()["confirmed"])
        for action in ("budget.commit", "budget.release"):
            with self.assertRaises(ValueError):
                self.run_action(action, p)
        self.s.close()
        self.s = self.open()
        self.assertEqual(self.s.recover("R", "user"), "VERIFYING")
        self.assertEqual(self.s.recover("R", "user"), "VERIFYING")
        ref = self.snap()["provider_ref"]
        with self.assertRaisesRegex(ValueError, "NOT_VERIFIED"):
            self.run_action("budget.commit", p)
        self.s.verified("R", "user", True)
        for _ in range(2):
            self.run_action("budget.commit", p)
        self.assertEqual(self.snap()["available_minor"], 0)
        self.assertEqual(self.snap()["state"], "CONFIRMED")
        self.assertEqual(self.snap()["provider_ref"], ref)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM demo_provider").fetchone()[0], 1)

    def test_crash_before_dispatch(self):
        self.held()
        with patch.object(self.s, "_dispatch", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                self.s.submit("R", "user")
        self.assertEqual(self.snap()["state"], "SUBMITTING")
        self.assertEqual(self.open().recover("R", "user"), "VERIFYING")

    def test_unsafe_commit_denied_on_mismatch(self):
        p = self.held()
        self.s.submit("R", "user", "mismatch")
        self.assertEqual(self.s.verified("R", "user", True), "REVIEW_REQUIRED")
        for action in ("budget.commit", "budget.release"):
            with self.assertRaises(ValueError):
                self.run_action(action, p)
        self.assertEqual(self.snap()["hold_state"], "HELD")
        self.assertIsNone(self.snap()["delivery_id"])

    def test_price_change_releases_hold(self):
        p = self.held()
        self.assertEqual(self.s.submit("R", "user", "price_change"), "FAILED")
        self.assertEqual(self.run_action("budget.release", p)["state"], "RELEASED")
        self.assertEqual(self.snap()["available_minor"], 10000)
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM demo_provider").fetchone()[0], 0)

    def test_confirmation_requires_verified_settlement_and_ack(self):
        p = self.held()
        sub = sample("notify.subscribe") | {"expires_at": future(1800)}
        identity = self.run_action("notify.subscribe", sub)
        self.assertEqual(self.run_action("notify.subscribe", sub), identity)
        event = dict(**identity, event_id=p["operation_id"] + ".confirmed", body="confirmed")
        with self.assertRaises(ValueError):
            self.run_action("notify.deliver", event)
        self.s.submit("R", "user")
        self.s.verified("R", "user", True)
        self.run_action("budget.commit", p)
        delivery = self.run_action("notify.deliver", event)
        self.assertEqual(delivery["delivery_status"], "QUEUED")
        self.assertEqual(self.run_action("notify.deliver", event)["delivery_status"], "DUPLICATE")
        key = delivery["delivery_id"]
        with self.assertRaises(ValueError):
            self.s.mark_sent(key, "intruder")
        self.s.mark_sent(key, "user")
        self.assertEqual(self.snap()["delivery_id"], key)
        self.assertEqual(self.snap()["delivery_status"], "SENT")
        self.assertEqual(self.run_action("notify.deliver", event)["delivery_status"], "SENT")
        self.assertEqual(self.s.db.execute("SELECT count(*) FROM deliveries").fetchone()[0], 1)
        with self.assertRaises(ValueError):
            self.run_action("notify.unsubscribe", identity, owner="intruder")
        self.assertFalse(self.run_action("notify.unsubscribe", identity)["active"])


if __name__ == "__main__":
    unittest.main()
