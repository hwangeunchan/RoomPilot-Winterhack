"""Transactional booking, budget and session-notification agents for the local demo.

The caller authenticates owner_id and the internal sender before dispatching an
action. All money is integer USD cents. No operation contacts a real supplier.
"""
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import secrets
import sqlite3
import threading

from .skills import accepts_demo_quote


_SCHEMA = Path(__file__).resolve().parents[1] / "docs" / "schema.sql"
_EXTRA = """
CREATE TABLE IF NOT EXISTS booking_audit (
    job_id TEXT NOT NULL REFERENCES jobs(job_id), version INTEGER NOT NULL,
    state TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (job_id, version)
) STRICT;
CREATE TABLE IF NOT EXISTS demo_provider (
    operation_id TEXT PRIMARY KEY REFERENCES bookings(operation_id),
    provider_ref TEXT NOT NULL UNIQUE, receipt_json TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS subscription_keys (
    owner_id TEXT NOT NULL, job_id TEXT NOT NULL, consent_ref TEXT NOT NULL,
    subscription_id TEXT NOT NULL UNIQUE REFERENCES subscriptions(subscription_id),
    PRIMARY KEY (owner_id, job_id, consent_ref)
) STRICT;
CREATE TABLE IF NOT EXISTS subscription_claims (
    subscription_id TEXT PRIMARY KEY REFERENCES subscriptions(subscription_id),
    job_id TEXT UNIQUE NOT NULL REFERENCES jobs(job_id)
) STRICT;
"""


def _id(prefix):
    return prefix + secrets.token_hex(16).upper()


def _now(seconds=0):
    return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _timestamp(value):
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        raise ValueError("INVALID_DATE") from None


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _require(condition, code="INVALID_STATE"):
    if not condition:
        raise ValueError(code)


def _money(value):
    _require(type(value) is int and 0 <= value <= 10**12, "INVALID_AMOUNT")
    return value


def _total(p):
    return _money(sum(_money(p[key]) for key in ("base_minor", "fee_minor", "tax_minor")))


def _current(s):
    request = s["prepare"]
    return s["expires_at"] > _now() and (
        request["intent"] != "create" or accepts_demo_quote(request["quote"])
    )


class Store:
    def __init__(self, dbpath):
        self.path = str(dbpath)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='jobs'").fetchone():
            try:
                self.db.executescript(_SCHEMA.read_text(encoding="utf-8"))
            except sqlite3.OperationalError as exc:
                self.db.rollback()
                # Another process may have initialized the DB since the check.
                if str(exc) != "table jobs already exists":
                    raise
        self.db.executescript(_EXTRA)

    def close(self):
        with self._lock:
            self.db.close()

    @contextmanager
    def _transaction(self):
        with self._lock:
            try:
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    yield self.db
            except sqlite3.IntegrityError:
                raise ValueError("CONFLICT") from None

    def create_budget(self, owner_id, budget_id, limit_minor):
        _require(owner_id and budget_id, "INVALID_ID")
        with self._transaction() as db:
            db.execute("INSERT INTO budgets VALUES (?,?,'USD',?) ON CONFLICT DO NOTHING",
                       (budget_id, owner_id, _money(limit_minor)))
            b = self._balance(owner_id, budget_id)
            _require(b["limit_minor"] == limit_minor, "BUDGET_CONFLICT")

    def _balance(self, owner, budget):
        row = self.db.execute("SELECT * FROM budget_balances WHERE owner_id=? AND budget_id=?",
                              (owner, budget)).fetchone()
        _require(row, "BUDGET_NOT_FOUND")
        return row

    def _job(self, job, owner):
        row = self.db.execute("""
            SELECT j.job_id,j.state,j.version,j.request_json,q.terms_hash,q.quote_id,
                   a.operation_id,h.hold_id,h.state AS hold_state,b.outcome,
                   b.provider_ref,b.receipt_json,d.delivery_id,d.state AS delivery_status
              FROM jobs j JOIN quotes q USING(job_id)
              LEFT JOIN approvals a USING(job_id,quote_id)
              LEFT JOIN holds h USING(operation_id)
              LEFT JOIN bookings b USING(operation_id)
              LEFT JOIN deliveries d ON d.event_id=a.operation_id || '.confirmed'
                AND d.subscription_id IN (SELECT subscription_id FROM subscriptions WHERE owner_id=j.owner_id)
             WHERE j.job_id=? AND j.owner_id=? ORDER BY d.rowid DESC LIMIT 1
            """, (job, owner)).fetchone()
        _require(row, "JOB_NOT_FOUND")
        s = dict(row)
        s.update(json.loads(s.pop("request_json")))
        _require(s.pop("terms_hash") == _digest(s["prepare"]), "TERMS_CHANGED")
        s["confirmed"] = json.loads(s.pop("receipt_json") or "null")
        s["available_minor"] = self._balance(owner, s["prepare"]["budget_id"])["available_minor"]
        return s

    def snapshot(self, job_id, owner_id):
        with self._transaction():
            return self._job(job_id, owner_id)

    def _advance(self, s, target):
        cur = self.db.execute("""
            UPDATE jobs SET state=?,version=version+1
            WHERE job_id=? AND state=? AND version=?""",
            (target, s["job_id"], s["state"], s["version"]))
        _require(cur.rowcount == 1, "STALE_JOB")
        s["version"] += 1
        s["state"] = target
        self.db.execute("INSERT INTO booking_audit VALUES (?,?,?,?)",
                        (s["job_id"], s["version"], target, _now()))
        return target

    def handle(self, action: str, payload: dict, *, job_id: str, owner_id: str,
               internal: bool = False) -> dict:
        _require(owner_id and job_id, "INVALID_ID")
        if action in {"budget.hold", "budget.commit", "budget.release", "notify.deliver"}:
            _require(internal is True, "FORBIDDEN")
        with self._transaction():
            p = payload
            if action == "budget.check":
                b = self._balance(owner_id, p["budget_id"])
                _require(p["currency"] == b["currency"], "CURRENCY_MISMATCH")
                total = _total(p)
                available = b["available_minor"]
                ceiling = available - p["fee_minor"] - p["tax_minor"]
                return dict(decision="ALLOW" if total <= available else "OVER_LIMIT",
                            available_minor=available, total_minor=total,
                            max_base_minor=ceiling if ceiling >= 0 else None)
            if action.startswith("notify."):
                return self._notify(action, p, job_id, owner_id, internal)
            if action == "book.prepare":
                return self._prepare(p, job_id, owner_id)
            s = self._job(job_id, owner_id)
            if action == "book.decide":
                return self._decide(s, p, owner_id)
            if action not in {"book.status", "budget.hold", "budget.release", "budget.commit"}:
                raise ValueError("UNKNOWN_ACTION")
            _require(s["operation_id"] and s["operation_id"] == p["operation_id"], "OPERATION_NOT_FOUND")
            if action == "book.status":
                return {k: s[k] for k in ("state", "provider_ref", "confirmed")}
            if action == "budget.hold":
                return self._hold(s, p)
            _require(s["hold_id"] and s["hold_id"] == p["hold_id"], "HOLD_NOT_FOUND")
            return self._settle(s, commit=action == "budget.commit")

    def _prepare(self, p, job, owner):
        if self.db.execute("SELECT 1 FROM jobs WHERE job_id=?", (job,)).fetchone():
            s = self._job(job, owner)
            _require(_json(s["prepare"]) == _json(p), "JOB_CONFLICT")
            return dict(state="AWAITING_APPROVAL", quote_id=s["quote_id"],
                        approval_id=s["approval_id"], expires_at=s["expires_at"])
        q, c = p["quote"], p["conditions"]
        b = self._balance(owner, p["budget_id"])
        _require(q["provider_id"] == "demo", "DEMO_ONLY")
        _require(q["currency"] == c["currency"] == b["currency"], "CURRENCY_MISMATCH")
        _require(_total(q) == _money(q["total_minor"]), "TOTAL_MISMATCH")
        _require(q["total_minor"] <= min(_money(c["limit_minor"]), b["available_minor"]), "OVER_LIMIT")
        _require(q["slot"] == c["slot"] and 0 < c["people"] <= q["capacity"]
                 and q["cancel_terms"].strip(), "TERMS_MISMATCH")
        slot = q["slot"]
        _require(_timestamp(slot["start"]) < _timestamp(slot["end"]), "INVALID_SLOT")
        _timestamp(q["expires_at"])
        expires = min(q["expires_at"], slot["start"], _now(300))
        _require(expires > _now(), "EXPIRED")
        if p["intent"] == "create":
            _require(p["prior_ref"] is None and _money(q["refund_minor"]) == 0, "INVALID_PRIOR")
        else:
            _require(p["intent"] in {"change", "cancel"}, "INVALID_INTENT")
            prior = self.db.execute("""
                SELECT 1 FROM bookings b JOIN jobs j USING(job_id) JOIN quotes q USING(quote_id)
                 WHERE b.operation_id=? AND j.owner_id=? AND j.state='CONFIRMED'
                   AND b.action<>'cancel' AND q.provider_id=? AND q.currency=?
                   AND NOT EXISTS (SELECT 1 FROM bookings child JOIN quotes cq USING(quote_id)
                       WHERE cq.target_operation_id=b.operation_id AND child.outcome<>'NOT_APPLIED')
                """, (p["prior_ref"], owner, q["provider_id"], q["currency"])).fetchone()
            _require(prior, "INVALID_PRIOR")
        request = dict(prepare=p, approval_id=_id("AP"), expires_at=expires)
        self.db.execute("INSERT INTO jobs(job_id,owner_id,request_json) VALUES(?,?,?)",
                        (job, owner, _json(request)))
        self.db.execute("INSERT INTO quotes VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (q["quote_id"], job, p["intent"], p["prior_ref"], q["provider_id"],
                         q["currency"], q["total_minor"], _money(q["refund_minor"]),
                         _json(p), _digest(p), q["expires_at"]))
        s = dict(job_id=job, version=0, state="DRAFT")
        self._advance(s, "QUOTED")
        self._advance(s, "AWAITING_APPROVAL")
        return dict(state=s["state"], quote_id=q["quote_id"],
                    approval_id=request["approval_id"], expires_at=expires)

    def _decide(self, s, p, owner):
        _require(p["choice"] in {"approve", "reject"}, "INVALID_CHOICE")
        _require(p["quote_id"] == s["quote_id"] and p["approval_id"] == s["approval_id"],
                 "INVALID_APPROVAL")
        approve = p["choice"] == "approve"
        target = "APPROVED" if approve else "REJECTED"
        op = s["operation_id"]
        if s["state"] != "AWAITING_APPROVAL":
            _require((approve and op) or (not approve and s["state"] == target), "ALREADY_DECIDED")
            return dict(state=target, operation_id=op)
        if approve:
            _require(s["expires_at"] > _now(), "EXPIRED")
            op = _id("OP")
            self.db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,NULL)",
                            (s["approval_id"], op, s["job_id"], s["quote_id"], owner,
                             s["prepare"]["budget_id"], s["expires_at"]))
        return dict(state=self._advance(s, target), operation_id=op)

    def _hold(self, s, p):
        q = s["prepare"]["quote"]
        _require(p["quote_id"] == s["quote_id"] and p["approval_id"] == s["approval_id"]
                 and p["budget_id"] == s["prepare"]["budget_id"] and q["currency"] == p["currency"]
                 and _money(p["amount_minor"]) == q["total_minor"], "HOLD_MISMATCH")
        hold = s["hold_id"]
        if not hold:
            _require(s["state"] == "APPROVED")
            _require(s["expires_at"] > _now(), "EXPIRED")
            _require(s["available_minor"] >= q["total_minor"], "OVER_LIMIT")
            hold = _id("H")
            self.db.execute("INSERT INTO holds VALUES(?,?,?,?,'HELD')",
                            (hold, p["budget_id"], s["operation_id"], q["total_minor"]))
            self._advance(s, "HELD")
        return dict(hold_id=hold, amount_minor=q["total_minor"], state="HELD")

    def _settle(self, s, *, commit):
        target = "COMMITTED" if commit else "RELEASED"
        if s["hold_state"] != target:
            _require(s["hold_state"] == "HELD")
            if commit:
                _require(s["outcome"] == "VERIFIED" and s["state"] == "VERIFYING", "NOT_VERIFIED")
            else:
                _require(s["state"] == "HELD" or s["outcome"] == "NOT_APPLIED", "UNSAFE_RELEASE")
            self.db.execute("UPDATE holds SET state=? WHERE hold_id=?", (target, s["hold_id"]))
            self._advance(s, "CONFIRMED" if commit else "FAILED")
        return dict(hold_id=s["hold_id"], state=target)

    def _enqueue(self, sender, destination, key, payload):
        self.db.execute("""
            INSERT INTO outbox(event_id,sender,destination,dedupe_key,payload_json,next_attempt_at)
            VALUES (?,?,?,?,?,?)""", (_id("EV"), sender, destination, key, _json(payload), _now()))

    def _sent(self, sender, key):
        self.db.execute("""UPDATE outbox SET attempts=attempts+1,sent_at=?
            WHERE sender=? AND dedupe_key=? AND sent_at IS NULL""", (_now(), sender, key))

    def submit(self, job_id, owner_id, scenario="normal"):
        """Persist intent before the provider call. Only the demo provider supports a forced fault."""
        _require(scenario in {"normal", "lost", "mismatch", "price_change"}, "INVALID_SCENARIO")
        with self._transaction() as db:
            s = self._job(job_id, owner_id)
            if s["state"] != "HELD":
                _require(s["outcome"] or s["state"] == "FAILED", "HOLD_REQUIRED")
                return s["state"]
            if not _current(s) or scenario == "price_change":
                self._settle(s, commit=False)
                return s["state"]
            op = s["operation_id"]
            try:
                db.execute("INSERT INTO bookings(operation_id,job_id,quote_id,action,hold_id) VALUES(?,?,?,?,?)",
                           (op, job_id, s["quote_id"], s["prepare"]["intent"], s["hold_id"]))
            except sqlite3.IntegrityError:
                # A concurrent amendment may already have consumed the previous booking.
                self._settle(s, commit=False)
                return s["state"]
            self._advance(s, "SUBMITTING")
            self._enqueue("05", "demo", op, dict(operation_id=op, request=s["prepare"], scenario=scenario))
        return self._dispatch(job_id, owner_id, recovering=False)

    def recover(self, job_id, owner_id):
        return self._dispatch(job_id, owner_id, recovering=True)

    def _dispatch(self, job, owner, recovering):
        with self._transaction() as db:
            s = self._job(job, owner)
            if s["state"] != "SUBMITTING" and not (recovering and s["state"] == "UNKNOWN"):
                return s["state"]
            op = s["operation_id"]
            # This table models the supplier's durable, operation-keyed ledger.
            record = db.execute("SELECT * FROM demo_provider WHERE operation_id=?", (op,)).fetchone()
            if not record:
                event = db.execute("SELECT * FROM outbox WHERE sender='05' AND dedupe_key=?", (op,)).fetchone()
                if not event or event["attempts"] or s["state"] == "UNKNOWN":
                    return self._advance(s, "REVIEW_REQUIRED")
                intent = json.loads(event["payload_json"])
                if intent["request"] != s["prepare"] or not _current(s):
                    db.execute("UPDATE bookings SET outcome='NOT_APPLIED' WHERE operation_id=?", (op,))
                    db.execute("DELETE FROM outbox WHERE event_id=?", (event["event_id"],))
                    self._settle(s, commit=False)
                    return s["state"]
                receipt = dict(s["prepare"]["quote"])
                if intent["scenario"] == "mismatch":
                    receipt["total_minor"] += 500
                    receipt["base_minor"] += 500
                db.execute("INSERT INTO demo_provider VALUES(?,?,?)", (op, _id("CONF")[:16], _json(receipt)))
                self._sent("05", op)
                if intent["scenario"] == "lost":
                    db.execute("UPDATE bookings SET outcome='UNKNOWN' WHERE operation_id=?", (op,))
                    return self._advance(s, "UNKNOWN")
                record = db.execute("SELECT * FROM demo_provider WHERE operation_id=?", (op,)).fetchone()
            db.execute("""UPDATE bookings SET provider_ref=?,receipt_json=?,outcome='PENDING'
                          WHERE operation_id=?""", (record["provider_ref"], record["receipt_json"], op))
            return self._advance(s, "VERIFYING")

    def verified(self, job_id, owner_id, passed: bool):
        with self._transaction() as db:
            s = self._job(job_id, owner_id)
            if s["outcome"] in {"VERIFIED", "MISMATCH"}:
                return s["state"]
            _require(s["state"] == "VERIFYING" and s["provider_ref"])
            match = passed is True and _json(s["confirmed"]) == _json(s["prepare"]["quote"])
            db.execute("UPDATE bookings SET outcome=? WHERE operation_id=?",
                       ("VERIFIED" if match else "MISMATCH", s["operation_id"]))
            return s["state"] if match else self._advance(s, "REVIEW_REQUIRED")

    def _notify(self, action, p, job, owner, internal):
        db = self.db
        if action == "notify.subscribe":
            original = db.execute("""SELECT subscription_id,condition_json FROM subscriptions
                JOIN subscription_keys USING(subscription_id,owner_id)
                WHERE owner_id=? AND job_id=? AND consent_ref=?""",
                (owner, job, p["consent_ref"])).fetchone()
            if original:
                _require(original["condition_json"] == _json(p), "CONSENT_CONFLICT")
                return dict(subscription_id=original["subscription_id"])
            # A pre-existing opt-in from the chat lab can satisfy S17. Only one
            # matching delivery goes to this owner even if they opted in earlier.
            if (internal and p["topic"] == "confirmed" and p["channel"] == "session"
                    and p["consent_ref"].startswith("AP")):
                approval = self._job(job, owner)
                _require(approval["state"] == "CONFIRMED" and
                         approval["approval_id"] == p["consent_ref"], "INVALID_CONSENT")
                claimed = db.execute("SELECT subscription_id FROM subscription_claims WHERE job_id=?",
                                     (job,)).fetchone()
                if claimed:
                    return dict(subscription_id=claimed[0])
                prior = db.execute("""
                    SELECT s.subscription_id,s.once_only FROM subscriptions s
                    JOIN subscription_keys k USING(subscription_id, owner_id)
                    WHERE s.owner_id=? AND k.job_id LIKE 'T%' AND s.channel='session'
                      AND s.revoked_at IS NULL AND s.expires_at > ?
                      AND json_extract(s.condition_json, '$.topic')='confirmed'
                      AND json_extract(s.condition_json, '$.resource_id')=?
                      AND json_extract(s.condition_json, '$.currency')=?
                      AND s.subscription_id NOT IN (SELECT subscription_id FROM subscription_claims)
                      AND (s.once_only=0 OR NOT EXISTS (
                          SELECT 1 FROM deliveries d WHERE d.subscription_id=s.subscription_id))
                    ORDER BY s.rowid LIMIT 1
                """, (owner, _now(5), p["resource_id"], p["currency"])).fetchone()
                if prior:
                    if prior["once_only"]:
                        db.execute("INSERT INTO subscription_claims VALUES (?,?)", (prior[0], job))
                    return dict(subscription_id=prior[0])
            _require(p["channel"] in ("test", "session") and p["consent_ref"], "INVALID_CONSENT")
            _timestamp(p["expires_at"])
            now = _now()
            _require(p["expires_at"] > now, "EXPIRED")
            sub = _id("SUB")
            db.execute("INSERT INTO subscriptions VALUES(?,?,?,?,?,?,NULL,?)",
                       (sub, owner, p["channel"], _json(p), now, p["expires_at"], p["once_only"]))
            db.execute("INSERT INTO subscription_keys VALUES(?,?,?,?)", (owner, job, p["consent_ref"], sub))
            return dict(subscription_id=sub)
        _require(action in {"notify.deliver", "notify.unsubscribe"}, "UNKNOWN_ACTION")
        sub = p["subscription_id"]
        row = db.execute("SELECT * FROM subscriptions WHERE subscription_id=? AND owner_id=?",
                         (sub, owner)).fetchone()
        _require(row, "SUBSCRIPTION_NOT_FOUND")
        if action == "notify.unsubscribe":
            db.execute("UPDATE subscriptions SET revoked_at=COALESCE(revoked_at,?) WHERE subscription_id=?",
                       (_now(), sub))
            return dict(active=False)
        condition = json.loads(row["condition_json"])
        s = self._job(job, owner)
        q = s["prepare"]["quote"]
        _require(q["resource_id"] == condition["resource_id"] and q["currency"] == condition["currency"],
                 "EVENT_MISMATCH")
        if condition["topic"] == "confirmed":
            _require(s["state"] == "CONFIRMED" and p["event_id"] == s["operation_id"] + ".confirmed",
                     "NOT_CONFIRMED")
        else:
            _require(condition["topic"] == "price_lte" and q["total_minor"] <= condition["threshold_minor"]
                     and s["expires_at"] > _now(), "EVENT_MISMATCH")
        existing = db.execute("SELECT * FROM deliveries WHERE subscription_id=? AND event_id=?",
                              (sub, p["event_id"])).fetchone()
        if existing:
            key = existing["delivery_id"]
            old = db.execute("SELECT payload_json FROM outbox WHERE sender='09' AND dedupe_key=?", (key,)).fetchone()
            _require(old and old[0] == _json(p), "EVENT_CONFLICT")
            return dict(delivery_id=key, delivery_status="SENT" if existing["state"] == "SENT" else "DUPLICATE")
        _require(not row["revoked_at"] and row["expires_at"] > _now(), "INACTIVE_SUBSCRIPTION")
        key = _id("D")
        db.execute("INSERT INTO deliveries(delivery_id,subscription_id,event_id) VALUES(?,?,?)",
                   (key, sub, p["event_id"]))
        self._enqueue("09", owner, key, p)
        return dict(delivery_id=key, delivery_status="QUEUED")

    def mark_sent(self, delivery_id, owner_id):
        with self._transaction() as db:
            row = db.execute("""SELECT d.state FROM deliveries d JOIN subscriptions USING(subscription_id)
                WHERE delivery_id=? AND owner_id=?""", (delivery_id, owner_id)).fetchone()
            _require(row, "DELIVERY_NOT_FOUND")
            if row["state"] != "SENT":
                db.execute("UPDATE deliveries SET state='SENT',sent_at=? WHERE delivery_id=?",
                           (_now(), delivery_id))
                self._sent("09", delivery_id)
            return "SENT"
