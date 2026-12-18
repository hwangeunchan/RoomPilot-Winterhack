-- SQLite 3.37+ · 빈 DB에서 한 번 실행. 연결마다 foreign_keys를 켠다.
-- 시각은 UTC 초 단위 YYYY-MM-DDTHH:MM:SSZ, 금액은 통화의 최소 단위다.
-- 상태 변경과 해당 outbox 기록은 BEGIN IMMEDIATE 한 트랜잭션으로 처리한다.
-- 요청자 인증, 작업 권한, 상태 전이, 메시지 서명 검사는 각 담당 에이전트가 수행한다.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

-- 05 예약. 변경과 취소는 원본과 별도 작업으로 기록한다.
CREATE TABLE jobs (
    job_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'DRAFT' CHECK (state IN (
        'DRAFT','QUOTED','AWAITING_APPROVAL','APPROVED','HELD','SUBMITTING',
        'UNKNOWN','VERIFYING','CONFIRMED','REVIEW_REQUIRED','REJECTED','FAILED'
    )),
    version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
    request_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    UNIQUE (job_id, owner_id)
) STRICT;

CREATE TABLE steps (
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    step_id TEXT NOT NULL,
    action TEXT NOT NULL,
    expect_sender TEXT NOT NULL,
    deadline_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'PENDING',
    result_json TEXT,
    PRIMARY KEY (job_id, step_id)
) STRICT;

-- terms_json은 원본 이용 조건과 비용 명세다. 변경·취소의 total_minor는 추가 청구액이다.
CREATE TABLE quotes (
    quote_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    action TEXT NOT NULL CHECK (action IN ('create','change','cancel')),
    target_operation_id TEXT REFERENCES bookings(operation_id),
    provider_id TEXT NOT NULL,
    currency TEXT NOT NULL CHECK (currency GLOB '[A-Z][A-Z][A-Z]'),
    total_minor INTEGER NOT NULL CHECK (total_minor >= 0),
    refund_minor INTEGER NOT NULL DEFAULT 0 CHECK (refund_minor >= 0),
    terms_json TEXT NOT NULL,
    terms_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL CHECK (strftime('%Y-%m-%dT%H:%M:%SZ',expires_at) IS expires_at),
    CHECK ((action = 'create') = (target_operation_id IS NULL)),
    UNIQUE (job_id, quote_id)
) STRICT;

CREATE TRIGGER immutable_quote BEFORE UPDATE ON quotes BEGIN
    SELECT RAISE(ABORT,'new quote_id required');
END;

CREATE TABLE approvals (
    approval_id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    job_id TEXT NOT NULL,
    quote_id TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    budget_id TEXT NOT NULL,
    expires_at TEXT NOT NULL CHECK (strftime('%Y-%m-%dT%H:%M:%SZ',expires_at) IS expires_at),
    used_at TEXT,
    FOREIGN KEY (job_id, owner_id) REFERENCES jobs(job_id, owner_id),
    FOREIGN KEY (budget_id, owner_id) REFERENCES budgets(budget_id, owner_id),
    FOREIGN KEY (job_id, quote_id) REFERENCES quotes(job_id, quote_id),
    UNIQUE (job_id, quote_id),
    UNIQUE (job_id, quote_id, operation_id)
) STRICT;

-- 08 예산. 잔액은 원장으로 계산하며 COMMITTED를 별도 누계에 다시 더하지 않는다.
CREATE TABLE budgets (
    budget_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    currency TEXT NOT NULL CHECK (currency GLOB '[A-Z][A-Z][A-Z]'),
    limit_minor INTEGER NOT NULL CHECK (limit_minor >= 0),
    UNIQUE (budget_id, owner_id)
) STRICT;

CREATE TABLE holds (
    hold_id TEXT PRIMARY KEY,
    budget_id TEXT NOT NULL REFERENCES budgets(budget_id),
    operation_id TEXT NOT NULL UNIQUE REFERENCES approvals(operation_id),
    amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0),
    state TEXT NOT NULL DEFAULT 'HELD' CHECK (state IN ('HELD','COMMITTED','RELEASED')),
    UNIQUE (hold_id, operation_id)
) STRICT;
CREATE INDEX holds_by_budget ON holds(budget_id, state);

CREATE VIEW budget_balances AS
SELECT b.budget_id, b.owner_id, b.currency, b.limit_minor,
       b.limit_minor - COALESCE(SUM(h.amount_minor),0) AS available_minor
FROM budgets b LEFT JOIN holds h
  ON h.budget_id = b.budget_id AND h.state IN ('HELD','COMMITTED')
GROUP BY b.budget_id;

CREATE TRIGGER hold_guard BEFORE INSERT ON holds BEGIN
    SELECT RAISE(ABORT,'invalid hold or insufficient funds')
    WHERE NEW.state <> 'HELD' OR NOT EXISTS (
        SELECT 1 FROM approvals a JOIN jobs j USING(job_id)
        JOIN quotes q USING(job_id, quote_id)
        JOIN budget_balances b ON b.budget_id = NEW.budget_id
        WHERE a.operation_id = NEW.operation_id AND a.owner_id = b.owner_id AND a.budget_id = b.budget_id
          AND j.state = 'APPROVED' AND a.used_at IS NULL
          AND min(a.expires_at,q.expires_at) > strftime('%Y-%m-%dT%H:%M:%SZ','now')
          AND b.currency = q.currency AND q.total_minor = NEW.amount_minor
          AND NEW.amount_minor <= b.available_minor
          AND NOT EXISTS (
              SELECT 1 FROM approvals prev JOIN holds h USING(operation_id)
              WHERE prev.job_id = a.job_id AND h.state <> 'RELEASED'
          )
    );
END;

-- 05 예약. operation_id는 재시도와 공급자 조회에도 같은 값을 쓴다.
CREATE TABLE bookings (
    operation_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL UNIQUE,
    quote_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('create','change','cancel')),
    hold_id TEXT NOT NULL UNIQUE,
    provider_ref TEXT,
    receipt_json TEXT,
    outcome TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (outcome IN ('PENDING','UNKNOWN','NOT_APPLIED','VERIFIED','MISMATCH')),
    CHECK (outcome <> 'VERIFIED' OR (provider_ref IS NOT NULL AND receipt_json IS NOT NULL)),
    FOREIGN KEY (job_id, quote_id, operation_id) REFERENCES approvals(job_id, quote_id, operation_id),
    FOREIGN KEY (hold_id, operation_id) REFERENCES holds(hold_id, operation_id)
) STRICT;

CREATE TRIGGER booking_guard BEFORE INSERT ON bookings BEGIN
    SELECT RAISE(ABORT,'booking not authorized')
    WHERE NEW.outcome <> 'PENDING' OR NOT EXISTS (
        SELECT 1 FROM approvals a JOIN jobs j USING(job_id)
        JOIN quotes q USING(job_id, quote_id) JOIN holds h USING(operation_id)
        WHERE a.operation_id = NEW.operation_id AND q.action = NEW.action
          AND j.state = 'HELD' AND h.state = 'HELD' AND a.used_at IS NULL
          AND min(a.expires_at,q.expires_at) > strftime('%Y-%m-%dT%H:%M:%SZ','now')
          AND (q.action = 'create' OR EXISTS (
              SELECT 1 FROM bookings prior JOIN jobs p USING(job_id) JOIN quotes oldq USING(job_id,quote_id)
              WHERE prior.operation_id = q.target_operation_id AND p.owner_id = a.owner_id
                AND prior.outcome = 'VERIFIED' AND prior.action <> 'cancel' AND p.state = 'CONFIRMED'
                AND oldq.provider_id = q.provider_id AND oldq.currency = q.currency
                AND NOT EXISTS (
                    SELECT 1 FROM bookings child JOIN quotes cq USING(quote_id)
                    WHERE cq.target_operation_id = prior.operation_id AND child.outcome <> 'NOT_APPLIED'
                )
          ))
    );
END;

CREATE TRIGGER consume_approval AFTER INSERT ON bookings BEGIN
    UPDATE approvals SET used_at = strftime('%Y-%m-%dT%H:%M:%SZ','now')
    WHERE operation_id = NEW.operation_id;
END;

-- 승인 서명에 해당하는 값은 바꿀 수 없다. 예약 생성 트리거의 최초 소진만 허용한다.
CREATE TRIGGER protect_approval BEFORE UPDATE ON approvals
WHEN NEW.operation_id <> OLD.operation_id OR NEW.approval_id <> OLD.approval_id
  OR NEW.job_id <> OLD.job_id OR NEW.quote_id <> OLD.quote_id OR NEW.owner_id <> OLD.owner_id
  OR NEW.budget_id <> OLD.budget_id OR NEW.expires_at <> OLD.expires_at
  OR OLD.used_at IS NOT NULL OR NEW.used_at IS NULL
  OR NOT EXISTS (SELECT 1 FROM bookings WHERE operation_id = OLD.operation_id)
BEGIN
    SELECT RAISE(ABORT,'immutable approval');
END;

CREATE TRIGGER confirmed_guard BEFORE UPDATE OF state ON jobs
WHEN NEW.state = 'CONFIRMED' AND NOT EXISTS (
    SELECT 1 FROM bookings b JOIN holds h USING(operation_id)
    WHERE b.job_id = NEW.job_id AND b.outcome = 'VERIFIED' AND h.state = 'COMMITTED'
)
BEGIN
    SELECT RAISE(ABORT,'verification and settlement required');
END;

CREATE TRIGGER protect_booking BEFORE UPDATE ON bookings
WHEN OLD.outcome IN ('NOT_APPLIED','VERIFIED') OR OLD.action <> NEW.action
  OR OLD.operation_id <> NEW.operation_id OR OLD.quote_id <> NEW.quote_id
  OR OLD.job_id <> NEW.job_id OR OLD.hold_id <> NEW.hold_id
BEGIN
    SELECT RAISE(ABORT,'immutable operation or terminal outcome');
END;

-- 공급자 요청 전 중단 또는 공급자가 미반영을 확인한 경우만 해제한다.
CREATE TRIGGER settle_hold BEFORE UPDATE ON holds BEGIN
    SELECT RAISE(ABORT,'invalid hold settlement')
    WHERE OLD.state <> 'HELD' OR NEW.state = 'HELD'
       OR OLD.hold_id <> NEW.hold_id OR OLD.operation_id <> NEW.operation_id
       OR OLD.budget_id <> NEW.budget_id OR OLD.amount_minor <> NEW.amount_minor
       OR (NEW.state = 'COMMITTED' AND NOT EXISTS (
           SELECT 1 FROM bookings WHERE operation_id = OLD.operation_id AND outcome = 'VERIFIED'
       ))
       OR (NEW.state = 'RELEASED' AND EXISTS (
           SELECT 1 FROM bookings WHERE operation_id = OLD.operation_id AND outcome <> 'NOT_APPLIED'
       ));
END;

-- 09 알림. 발송 실패 시 기존 delivery_id로 재시도한다.
CREATE TABLE subscriptions (
    subscription_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    condition_json TEXT NOT NULL,
    consent_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    once_only INTEGER NOT NULL DEFAULT 1 CHECK (once_only IN (0,1)),
    CHECK (expires_at > consent_at)
) STRICT;

CREATE TABLE deliveries (
    delivery_id TEXT PRIMARY KEY,
    subscription_id TEXT NOT NULL REFERENCES subscriptions(subscription_id),
    event_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'PENDING' CHECK (state IN ('PENDING','SENT','FAILED','UNKNOWN')),
    sent_at TEXT,
    UNIQUE (subscription_id, event_id)
) STRICT;

CREATE TRIGGER delivery_guard BEFORE INSERT ON deliveries BEGIN
    SELECT RAISE(ABORT,'no active subscription') WHERE NOT EXISTS (
        SELECT 1 FROM subscriptions s WHERE s.subscription_id = NEW.subscription_id
          AND revoked_at IS NULL AND strftime('%Y-%m-%dT%H:%M:%SZ','now') >= consent_at
          AND strftime('%Y-%m-%dT%H:%M:%SZ','now') < expires_at
          AND (once_only = 0 OR NOT EXISTS (
              SELECT 1 FROM deliveries d WHERE d.subscription_id = s.subscription_id
          ))
    );
END;

-- 공통 발신 대기열. 수신 측도 dedupe_key로 재전송을 구분한다.
CREATE TABLE outbox (
    event_id TEXT PRIMARY KEY,
    sender TEXT NOT NULL,
    destination TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TEXT NOT NULL,
    sent_at TEXT,
    UNIQUE (sender, destination, dedupe_key)
) STRICT;
CREATE INDEX pending_outbox ON outbox(next_attempt_at) WHERE sent_at IS NULL;
COMMIT;
