"""Exercise real, local SDK dispatch across ten ephemeral uAgents and SQLite."""
import asyncio
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.booking_flow import Booking
from src.config import identities
from src.contracts import AGENTS, example
from src.network import Network
from src.store import Store


class FlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        # Keep any SDK-created state as well as RoomPilot state in the test directory.
        self.enterContext(chdir(self.directory))
        self.path = self.directory / "agents.db"
        self.start_services()

    def start_services(self):
        self.store = Store(self.path)
        seeds = identities({}, self.directory)
        self.net = Network(seeds, self.path, self.store)
        self.flow = Booking(self.net)
        self.net.start()

    async def asyncTearDown(self):
        await self.net.close()
        self.store.close()

    def count(self, table):
        return self.store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def decision(self, plan, choice="approve", owner="alice"):
        return self.flow.decide(plan["job_id"], owner, plan["approval_id"],
                                plan["quote"]["quote_id"], choice)

    async def test_real_messages_then_one_confirmation_and_ack(self):
        addresses = {agent.address for agent in self.net.agents.values()}
        self.assertEqual(len(addresses), 10)
        plan = await self.flow.plan("alice")
        job = plan["job_id"]
        self.assertEqual(plan["state"], "AWAITING_APPROVAL")
        self.assertEqual(len(plan["steps"]), 9)
        self.assertEqual(plan["quote"]["total_minor"], 10000)
        self.assertEqual(plan["steps"][4]["payload"]["total_minor"], 11500)
        self.assertEqual(plan["steps"][4]["payload"]["decision"], "OVER_LIMIT")
        self.assertEqual(plan["steps"][6]["payload"]["decision"], "ALLOW")
        self.assertEqual(self.count("holds"), 0)
        self.assertEqual(self.count("demo_provider"), 0)
        with self.assertRaisesRegex(ValueError, "NO_DELIVERY"):
            self.flow.ack(job, "alice")

        a, b = await asyncio.gather(self.decision(plan), self.decision(plan))
        self.assertEqual(a, b)
        self.assertEqual(a["state"], "CONFIRMED")
        self.assertEqual(a["hold_state"], "COMMITTED")
        self.assertEqual(a["available_minor"], 0)
        self.assertEqual(a["delivery_status"], "PENDING")
        self.assertIn(a["provider_ref"], a["summary"])
        self.assertIn("USD 100", a["summary"])
        self.assertEqual([s["step_id"] for s in a["steps"]], [f"S{i:02d}" for i in range(1, 19)])
        self.assertEqual(self.net.counts, dict(zip(AGENTS, [1, 1, 1, 1, 4, 1, 1, 4, 2, 2])))
        self.assertFalse(self.net.pending)

        self.flow.ack(job, "alice")
        self.flow.ack(job, "alice")
        self.assertEqual((await self.flow.recover(job, "alice"))["delivery_status"], "SENT")
        self.assertEqual((await self.decision(plan))["provider_ref"], a["provider_ref"])
        for table in ["approvals", "holds", "bookings", "demo_provider", "deliveries"]:
            self.assertEqual(self.count(table), 1, table)
        self.assertEqual(sum(self.net.counts.values()), 18)

    async def test_lost_response_recovers_after_restart_by_lookup(self):
        plan = await self.flow.plan("alice", scenario="lost")
        job = plan["job_id"]
        first = await self.decision(plan)
        self.assertEqual(first["state"], "UNKNOWN")
        self.assertIsNone(first["provider_ref"])
        self.assertEqual(first["hold_state"], "HELD")
        self.assertEqual(self.count("deliveries"), 0)
        ref = self.store.db.execute("SELECT provider_ref FROM demo_provider").fetchone()[0]
        original = {i: a.address for i, a in self.net.agents.items()}
        await self.net.close()
        self.store.close()
        self.start_services()
        self.assertEqual(original, {i: a.address for i, a in self.net.agents.items()})
        restored, replay = await asyncio.gather(*(self.flow.recover(job, "alice") for _ in range(2)))
        self.assertEqual(restored, replay)
        self.assertEqual(restored["state"], "CONFIRMED")
        self.assertEqual(restored["provider_ref"], ref)
        self.assertEqual(restored["hold_state"], "COMMITTED")
        self.assertEqual(self.count("demo_provider"), 1)
        self.assertEqual(self.count("deliveries"), 1)
        self.assertEqual(sum(self.net.counts.values()), 7)

    async def test_failure_paths_never_notify(self):
        for scenario, state, hold, balance in [
            ("mismatch", "REVIEW_REQUIRED", "HELD", 0),
            ("price_change", "FAILED", "RELEASED", 10000),
        ]:
            with self.subTest(scenario=scenario):
                plan = await self.flow.plan("alice", scenario=scenario)
                outcome = await self.decision(plan)
                self.assertEqual(outcome["state"], state)
                self.assertEqual(outcome["hold_state"], hold)
                self.assertEqual(outcome["available_minor"], balance)
                self.assertIsNone(outcome["summary"])
                self.assertEqual(await self.flow.recover(plan["job_id"], "alice"), outcome)
                self.assertEqual(self.count("deliveries"), 0)
        self.assertEqual(self.count("demo_provider"), 1)

    async def test_owner_binding_and_rejection(self):
        plan = await self.flow.plan("alice")
        job = plan["job_id"]
        with self.assertRaisesRegex(ValueError, "JOB_NOT_FOUND"):
            self.flow.view(job, "bob")
        with self.assertRaisesRegex(ValueError, "JOB_NOT_FOUND"):
            await self.flow.recover(job, "bob")
        with self.assertRaisesRegex(ValueError, "JOB_NOT_FOUND"):
            await self.decision(plan, owner="bob")
        with self.assertRaisesRegex(ValueError, "INVALID_APPROVAL"):
            await self.decision({**plan, "approval_id": "forged"})
        with self.assertRaisesRegex(ValueError, "INVALID_APPROVAL"):
            await self.decision({**plan, "quote": {"quote_id": "altered"}})
        self.assertEqual((await self.decision(plan, "reject"))["state"], "REJECTED")
        with self.assertRaisesRegex(ValueError, "ALREADY_DECIDED"):
            await self.decision(plan)
        self.assertEqual(self.count("approvals"), 0)
        self.assertEqual(self.count("demo_provider"), 0)

    async def test_expired_approval_not_sent(self):
        plan = await self.flow.plan("alice")
        with patch("src.store._now", return_value=plan["expires_at"]):
            with self.assertRaisesRegex(ValueError, "EXPIRED"):
                await self.decision(plan)
        self.assertEqual(self.count("approvals"), 0)
        self.assertEqual(self.count("demo_provider"), 0)

    async def test_parallel_independent_flows(self):
        a, b = await asyncio.gather(self.flow.plan("alice", 12500), self.flow.plan("bob"))
        self.assertNotEqual(a["quote"]["quote_id"], b["quote"]["quote_id"])
        first, second = await asyncio.gather(self.decision(a), self.decision(b, owner="bob"))
        self.assertEqual((first["available_minor"], second["available_minor"]), (2500, 0))
        self.assertNotEqual(first["provider_ref"], second["provider_ref"])
        self.assertNotIn(second["provider_ref"], first["summary"])
        self.assertEqual(self.count("demo_provider"), 2)
        self.assertEqual(self.count("deliveries"), 2)
        self.assertEqual(sum(self.net.counts.values()), 36)
        self.assertFalse(self.net.pending)

    async def test_invalid_inputs_unsupported_and_low_budgets(self):
        for limit in [True, 0, -1, 100.0, 1000001]:
            with self.assertRaisesRegex(ValueError, "INVALID_BUDGET"):
                await self.flow.plan("alice", limit)
        with self.assertRaisesRegex(ValueError, "INVALID_SCENARIO"):
            await self.flow.plan("alice", scenario="real")
        with self.assertRaisesRegex(ValueError, "FORBIDDEN_ACTION"):
            await self.flow.single("alice", "budget.commit", example("budget.commit"))
        with self.assertRaisesRegex(ValueError, "INVALID_SCHEMA"):
            await self.flow.single("alice", "negotiate", {})
        with self.assertRaisesRegex(ValueError, "FORBIDDEN"):
            await self.net.call("T", "S", "alice", "budget.hold", example("budget.hold"))
        for limit in [100, 9999]:
            failed = await self.flow.plan("alice", limit)
            self.assertEqual(failed["state"], "FAILED")
            self.assertIsNone(failed["approval_id"])
        self.assertEqual(self.count("approvals"), 0)

    async def test_independent_examples_and_rpc_idempotence(self):
        for _, action in AGENTS.values():
            result = await self.flow.single("alice", action, example(action))
            self.assertTrue(result, action)
        self.assertEqual(self.net.counts, dict.fromkeys(AGENTS, 1))
        p = example("negotiate")
        args = ("T", "S", "alice", "negotiate", p)
        initial = await self.net.call(*args)
        self.assertEqual(await self.net.call(*args), initial)
        self.assertEqual(self.net.counts["01"], 2)
        with self.assertRaisesRegex(ValueError, "STEP_CONFLICT"):
            await self.net.call("T", "S", "alice", "negotiate", p | {"target_base_minor": 8800})
        with self.assertRaisesRegex(ValueError, "STEP_CONFLICT"):
            await self.net.call("T", "S", "bob", "negotiate", p)

    async def test_simultaneous_retries_negotiate_only_once(self):
        payload = example("negotiate")
        results = await asyncio.gather(*(
            self.net.call("T", "S", "alice", "negotiate", payload) for _ in range(4)
        ))
        self.assertEqual(len({x["quote"]["quote_id"] for x in results}), 1)
        self.assertEqual(self.net.counts["01"], 1)
        self.assertEqual(self.count("rpc"), 1)


if __name__ == "__main__":
    unittest.main()
