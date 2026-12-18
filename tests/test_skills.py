"""Offline behavior of the seven read-only agents, using the contract fixture clock."""
import json
import unittest
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from src.skills import accepts_demo_quote, handle


SAMPLE = json.loads((Path(__file__).resolve().parents[1] / "docs/sample-run.json").read_text())
TRACE = SAMPLE["trace"]


def request(step):
    return deepcopy(TRACE[step-1]["request"]["payload"])


def result(step):
    return deepcopy(TRACE[step-1]["result"]["payload"])


def run_step(step, **overrides):
    payload = dict(request(step), **overrides)
    before = deepcopy(payload)
    reply = handle(TRACE[step-1]["request"]["action"], payload)
    if payload != before:
        raise AssertionError("A read-only task mutated its input")
    return reply


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("src.skills._now", return_value=datetime.fromisoformat(SAMPLE["clock"])))

    def test_fixture_sequence(self):
        slots = run_step(1)["slots"]
        found = run_step(2, slots=slots)["candidates"]
        self.assertEqual(slots, result(1)["slots"])
        self.assertEqual(found, result(2)["candidates"])
        self.assertEqual(run_step(3, text=found[0]["cancel_terms"]), result(3))
        self.assertEqual(run_step(4, candidates=found), result(4))
        offer = run_step(6, candidate=found[0])
        quote = offer["quote"]
        self.assertNotEqual(quote["quote_id"], run_step(6)["quote"]["quote_id"])
        self.assertEqual(dict(quote, quote_id="Q2"), result(6)["quote"])
        self.assertEqual(offer["history"], result(6)["history"])
        self.assertEqual(run_step(8, quote=quote, evidence=["demo://quotes/" + quote["quote_id"]])["verdict"], "PASS")
        self.assertEqual(run_step(13, quote=quote, receipt=deepcopy(quote))["verdict"], "PASS")
        self.assertEqual(run_step(16), result(16))

    def test_schedule_buffer_after_merge(self):
        def slot(start, end):
            return dict(start=f"2027-02-22T{start}:00:00Z", end=f"2027-02-22T{end}:00:00Z")
        free = [[slot(11, 12), slot(10, 11), slot(15, 18), slot(16, 17)],
                [slot(10, 12), slot(14, 17)]]
        actual = run_step(1, free=free, duration_min=90, buffer_min=30)
        self.assertEqual(actual["slots"], [
            dict(start="2027-02-22T10:30:00Z", end="2027-02-22T12:00:00Z"),
            dict(start="2027-02-22T15:30:00Z", end="2027-02-22T17:00:00Z")])
        self.assertFalse(run_step(1, free=free, duration_min=90, buffer_min=31)["slots"])
        self.assertFalse(run_step(1, free=[[slot(10, 12)], [slot(12, 16)]])["slots"])

    def test_schedule_validation(self):
        with self.assertRaisesRegex(ValueError, "INVALID_TIMEZONE"):
            run_step(1, zone="Unknown/Zone")
        with self.assertRaisesRegex(ValueError, "INVALID_SLOT"):
            run_step(1, free=[[dict(start="2027-02-22T09:00:00Z", end="2027-02-22T08:00:00Z")]])

    def test_search_filters(self):
        windows = request(2)["slots"]
        self.assertEqual(run_step(2, slots=windows * 3, limit=6), result(2))
        self.assertEqual(run_step(2, query="회의실 B", area="샌프란시스코")["candidates"][0]["resource_id"], "B")
        for args in [dict(people=5), dict(query="coffee"), dict(area="Atlanta")]:
            self.assertFalse(run_step(2, **args)["candidates"])
        self.clock.return_value = datetime.fromisoformat(windows[0]["start"])
        self.assertFalse(run_step(2)["candidates"])

    def test_compare_exclusions(self):
        a, b = request(4)["candidates"]
        for key, bad in (("fee_minor", None), ("tax_minor", None), ("capacity", 3),
                         ("available", False), ("available", None), ("currency", "KRW")):
            with self.subTest(key=key, bad=bad):
                reply = run_step(4, candidates=[dict(a, **{key: bad}), b])
                self.assertEqual([row["resource_id"] for row in reply["ranking"]], ["B"])
                self.assertTrue(reply["excluded"][0].startswith("A:"))
        odd_slot = dict(a["slot"], end="2027-01-08T22:01:00Z")
        reply = run_step(4, candidates=[dict(a, slot=odd_slot)],
                         conditions=dict(request(4)["conditions"], slot=odd_slot))
        self.assertEqual(reply["excluded"], ["A:ROUNDING_POLICY_REQUIRED"])

    def test_compare_tiebreak(self):
        a, b = request(4)["candidates"]
        b.update(base_minor=11500, cancel_terms="Free cancellation until 6 hours before start.")
        rows = run_step(4, candidates=[a, b], conditions=dict(request(4)["conditions"], limit_minor=11500))["ranking"]
        self.assertTrue(all(row["eligible"] for row in rows))
        self.assertEqual([row["resource_id"] for row in rows], ["B", "A"])

    def test_negotiation_limits_and_drafts(self):
        for options in [dict(authorization_ref=None), dict(candidate=dict(request(6)["candidate"], provider_id="external"))]:
            draft = run_step(6, **options)
            self.assertEqual(draft["outcome"], "DRAFT")
            self.assertIsNone(draft["quote"])
            self.assertNotIn("95", draft["history"][0])
        for options in [dict(max_base_minor=9499), dict(round_limit=1)]:
            declined = run_step(6, **options)
            self.assertEqual(declined["outcome"], "DECLINED")
            self.assertIsNone(declined["quote"])
        with self.assertRaisesRegex(ValueError, "TARGET_EXCEEDS_CEILING"):
            run_step(6, max_base_minor=8000)
        with self.assertRaisesRegex(ValueError, "LISTING_CHANGED"):
            run_step(6, candidate=dict(request(6)["candidate"], fee_minor=0))
        self.assertEqual(run_step(6, target_base_minor=9500, round_limit=1)["outcome"], "QUOTED")

    def test_verification_requires_evidence_and_bounded_price(self):
        self.assertEqual(run_step(8, evidence=[])["verdict"], "UNKNOWN")
        for changed in [dict(capacity=3), dict(total_minor=1), dict(base_minor=9600, total_minor=10100),
                        dict(currency="EUR"), dict(expires_at=SAMPLE["clock"])]:
            self.assertEqual(run_step(8, quote=dict(request(8)["quote"], **changed))["verdict"], "MISMATCH")

    def test_repricing_checks_catalog_at_submit(self):
        q = run_step(6)["quote"]
        self.assertTrue(accepts_demo_quote(q))
        self.assertTrue(accepts_demo_quote(dict(q, base_minor=11000, total_minor=11500)))
        for patch in [dict(base_minor=9499, total_minor=9999), dict(base_minor=11001, total_minor=11501),
                      dict(total_minor=1), dict(fee_minor=0, total_minor=9500), dict(currency="EUR"),
                      dict(provider_id="external"), dict(resource_id="C"), dict(cancel_terms="Other"),
                      dict(refund_minor=100), dict(capacity=5), dict(tax_minor=1)]:
            with self.subTest(patch=patch):
                self.assertFalse(accepts_demo_quote(dict(q, **patch)))
        q_b = run_step(6, candidate=result(2)["candidates"][1], max_base_minor=12000)["quote"]
        self.assertTrue(accepts_demo_quote(q_b))

    def test_verify_receipt_covers_every_approved_field(self):
        for field, value in request(13)["receipt"].items():
            with self.subTest(field=field):
                replacement = "different" if isinstance(value, str) else 42
                receipt = dict(request(13)["receipt"], **{field: replacement})
                verdict = run_step(13, receipt=receipt)
                self.assertEqual(verdict["verdict"], "MISMATCH")
                self.assertIn(field, [c["field"] for c in verdict["checks"] if c["result"] == "MISMATCH"])
        self.clock.return_value = datetime.fromisoformat("2027-01-06T20:00:00Z")
        self.assertEqual(run_step(8)["verdict"], "MISMATCH")
        self.assertEqual(run_step(13)["verdict"], "PASS")

    def test_translate_prices_identifiers_and_negation(self):
        english = "Room A, USD 95 + USD 5.50 fee, Confirmation number CONF-11"
        korean = "A 회의실, USD 95 + 수수료 USD 5.50, 확인 번호 CONF-11"
        self.assertEqual(run_step(3, text=english, preserve=["CONF-11", "USD 95"])["translated_text"], korean)
        self.assertEqual(run_step(3, text=korean, source_lang="auto", target_lang="en-US")["translated_text"], english)
        self.assertIn("Room A", run_step(3, text=english, preserve=["Room A"])["translated_text"])
        unsupported = "No Free cancellation until 24 hours before start."
        reply = run_step(3, text=unsupported)
        self.assertEqual(reply["translated_text"], unsupported)
        self.assertTrue(reply["flags"])
        self.assertEqual(run_step(3, target_lang="fr")["flags"], ["UNSUPPORTED_LANGUAGE"])

    def test_summarize_dynamic_receipt(self):
        text = "CONF-x43, B, 2027-05-22 14:00-16:00 PDT, USD 98.75."
        result = run_step(16, text=text, max_lines=1)
        self.assertEqual(result["missing"], ["cancellation"])
        self.assertNotIn("\n", result["summary"])
        for fact in ("CONF-x43", "B실", "14:00-16:00 PDT", "USD 98.75"):
            self.assertIn(fact, result["summary"])
        self.assertIn("Room B", run_step(16, text=text, language="en")["summary"])

    def test_summarize_without_confirmation(self):
        text = "Welcome.\nWelcome.\nPlease read.\nRoom A at 14:00 costs USD 100."
        reply = run_step(16, text=text, max_lines=1)
        self.assertEqual(reply["summary"], "Room A at 14:00 costs USD 100.")
        self.assertEqual(reply["missing"], ["cancellation", "reference"])
        self.assertNotIn("확정", reply["summary"])
        self.assertLessEqual(len(run_step(16, text="a" * 64000)["summary"]), 4000)


if __name__ == "__main__":
    unittest.main()
