"""05 is the only coordinator. Persist requests before sending, pause for owner approval."""
import asyncio
from contextlib import closing
from datetime import datetime
from pathlib import Path
from sqlite3 import connect
from weakref import WeakValueDictionary

from .briefing import briefing
from .contracts import AGENTS, ZONE, after, example, uid, utc

MESSAGES = {
    'AWAITING_APPROVAL': '견적과 취소 조건을 확인하고 승인해 주세요.',
    'UNKNOWN': '공급자 응답이 끊겼습니다. 다시 예약하지 않고 기존 요청의 결과를 조회할 수 있습니다.',
    'REVIEW_REQUIRED': '확인서가 승인 조건과 다릅니다. 확보한 예산은 유지하고 정산과 알림을 중단했습니다.',
    'REJECTED': '승인을 거절했습니다. 예약과 예산 확보는 이루어지지 않았습니다.',
    'CONFIRMED': '확인서가 일치해 데모 예약과 모의 정산을 마쳤습니다.',
    'FAILED': '조건이 변경되어 예약을 중단하고 확보한 예산을 해제했습니다.',
}


def slot_label(slot):
    start, end = [datetime.fromisoformat(slot[k]).astimezone(ZONE) for k in ('start', 'end')]
    return f'{start:%Y-%m-%d %H:%M}-{end:%H:%M %Z}'


class Booking:
    def __init__(self, network, exchange_dir=None):
        self.net = network
        self.store = network.store
        self.exchange_dir = exchange_dir or Path(network.path).parent / 'exchange'
        self.locks = WeakValueDictionary()
        with closing(connect(network.path)) as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS flows (
                job TEXT PRIMARY KEY, owner TEXT, scenario TEXT, amount INTEGER, budget TEXT,
                failure TEXT, notify_until TEXT);
            """)

    def _lock(self, job):
        return self.locks.setdefault(job, asyncio.Lock())

    def _meta(self, job, owner):
        with closing(connect(self.net.path)) as db:
            row = db.execute('SELECT scenario,amount,budget,failure,notify_until FROM flows '
                             'WHERE job=? AND owner=?', (job, owner)).fetchone()
        if not row:
            raise ValueError('JOB_NOT_FOUND')
        return dict(zip(('scenario', 'limit_minor', 'budget_id', 'failure', 'notify_until'), row))

    def view(self, job, owner):
        meta = self._meta(job, owner)
        steps = self.net.history(job, owner)
        info = {} if meta['failure'] else self.store.snapshot(job, owner)
        state = info.get('state', 'FAILED')
        message = meta['failure'] or MESSAGES.get(state, '진행 중입니다.')
        if state == 'AWAITING_APPROVAL' and info['expires_at'] <= utc():
            message = '승인 기한이 지났습니다. 새 견적을 요청해 주세요.'
        quote = info.get('prepare', {}).get('quote')
        return dict(job_id=job, state=state, scenario=meta['scenario'], limit_minor=meta['limit_minor'],
                    budget_id=meta['budget_id'], steps=steps, message=message,
                    quote=quote, briefing=briefing(self.exchange_dir, state, quote),
                    summary=next((s['payload']['summary'] for s in steps if s['action']=='summarize'), None),
                    **{k: info.get(k) for k in ('approval_id', 'expires_at', 'operation_id', 'provider_ref',
                                                'hold_state', 'available_minor', 'delivery_status')})

    async def single(self, owner, action, payload, *, demo_budget=10000):
        if not isinstance(action, str) or action not in {a for _, a in AGENTS.values()} | {'notify.unsubscribe'}:
            raise ValueError('FORBIDDEN_ACTION')
        if not isinstance(payload, dict):
            raise ValueError('INVALID_SCHEMA')
        job = uid('T')
        # Each standalone example has its own $100 sandbox, isolated from active flows.
        if action in ('book.prepare', 'budget.check'):
            if payload.get('budget_id') != 'B1':
                raise ValueError('BUDGET_NOT_FOUND')
            self.store.create_budget(owner, job, demo_budget)
            payload = {**payload, 'budget_id': job}
        return await self.net.call(job, 'S01', owner, action, payload)

    async def plan(self, owner, limit_minor=10000, scenario='normal'):
        if type(limit_minor) is not int or not 100 <= limit_minor <= 1000000:
            raise ValueError('INVALID_BUDGET')
        if scenario not in ('normal', 'lost', 'mismatch', 'price_change'):
            raise ValueError('INVALID_SCENARIO')
        job, budget = uid('R'), uid('B')
        self.store.create_budget(owner, budget, limit_minor)
        with closing(connect(self.net.path)) as db, db:
            db.execute('INSERT INTO flows VALUES(?,?,?,?,?,NULL,?)',
                       (job, owner, scenario, limit_minor, budget, after(1800)))

        def fail(message):
            with closing(connect(self.net.path)) as db, db:
                db.execute('UPDATE flows SET failure=? WHERE job=?', (message, job))
            return self.view(job, owner)

        async def call(step, action, **fields):
            return await self.net.call(job, step, owner, action, fields, internal=True)

        slots = (await call('S01', 'schedule', **example('schedule')))['slots']
        if not slots:
            return fail('4명의 공통 시간이 없습니다.')
        rooms = (await call('S02', 'search', query='meeting room', area='San Francisco',
                            slots=slots, people=4, limit=2))['candidates']
        if not rooms:
            return fail('조건에 맞는 회의실이 없습니다.')
        await call('S03', 'translate', text=rooms[0]['cancel_terms'], source_lang='en',
                   target_lang='ko', preserve=[])
        conditions = dict(slot=slots[0], people=4, currency='USD', limit_minor=limit_minor)
        ranking = (await call('S04', 'compare', candidates=rooms, conditions=conditions,
                              order=['total', 'cancellation']))['ranking']
        if not ranking:
            return fail('비용과 예약 조건을 확인할 수 있는 후보가 없습니다.')
        best = next(c for c in rooms if c['resource_id'] == ranking[0]['resource_id'])
        base = ranking[0]['total_minor'] - best['fee_minor'] - best['tax_minor']

        async def check(step, terms, cost):
            return await call(step, 'budget.check', budget_id=budget, currency='USD',
                              base_minor=cost, fee_minor=terms['fee_minor'], tax_minor=terms['tax_minor'])

        ceiling = (await check('S05', best, base))['max_base_minor']
        if ceiling is None:
            return fail('수수료만으로 예산을 초과합니다.')
        deal = await call('S06', 'negotiate', candidate=best, max_base_minor=ceiling,
                          target_base_minor=min(9000, ceiling), round_limit=2, authorization_ref=job)
        if deal['outcome'] != 'QUOTED':
            return fail('할인 후에도 예산이 부족합니다. 이 데모의 최저 총액은 $100입니다.')
        q = deal['quote']
        if (await check('S07', q, q['base_minor']))['decision'] != 'ALLOW':
            return fail('수수료와 세금을 합친 금액이 예산을 초과합니다.')
        report = await call('S08', 'verify', expected=conditions, quote=q, receipt=None,
                            evidence=['demo://quotes/' + q['quote_id']])
        if report['verdict'] != 'PASS' or any(q[k] != best[k] for k in
                ('provider_id', 'resource_id', 'slot', 'cancel_terms', 'capacity', 'currency')):
            return fail('공급자의 견적과 선택한 조건이 일치하지 않습니다.')
        await call('S09', 'book.prepare', intent='create', prior_ref=None, conditions=conditions,
                   quote=q, budget_id=budget)
        return self.view(job, owner)

    async def decide(self, job, owner, approval_id, quote_id, choice):
        async with self._lock(job):
            meta = self._meta(job, owner)
            snap = self.store.snapshot(job, owner)
            if approval_id != snap['approval_id'] or quote_id != snap['quote_id']:
                raise ValueError('INVALID_APPROVAL')
            if choice not in ('approve', 'reject'):
                raise ValueError('INVALID_CHOICE')
            if snap['state'] != 'AWAITING_APPROVAL':
                if (choice == 'reject') != (snap['state'] == 'REJECTED'):
                    raise ValueError('ALREADY_DECIDED')
                return self.view(job, owner)
            if choice == 'approve' and snap['expires_at'] <= utc():
                raise ValueError('EXPIRED')
            await self.net.call(job, 'S10', owner, 'book.decide',
                                dict(quote_id=quote_id, approval_id=approval_id, choice=choice), internal=True)
            if choice == 'approve':
                await self._advance(job, owner, meta)
            return self.view(job, owner)

    async def recover(self, job, owner):
        async with self._lock(job):
            meta = self._meta(job, owner)
            s = self.store.snapshot(job, owner)
            if s['state'] in ('UNKNOWN', 'SUBMITTING'):
                self.store.recover(job, owner)
            await self._advance(job, owner, meta)
            return self.view(job, owner)

    async def _advance(self, job, owner, meta):
        async def call(step, action, **fields):
            return await self.net.call(job, step, owner, action, fields, internal=True)

        s = self.store.snapshot(job, owner)
        q, op = s['prepare']['quote'], s['operation_id']
        if s['state'] == 'APPROVED':
            await call('S11', 'budget.hold', budget_id=meta['budget_id'], currency=q['currency'],
                       approval_id=s['approval_id'], quote_id=q['quote_id'], operation_id=op,
                       amount_minor=q['total_minor'])
            s = self.store.snapshot(job, owner)
        if s['state'] == 'HELD':
            self.store.submit(job, owner, meta['scenario'])
            s = self.store.snapshot(job, owner)
        if s['state'] == 'UNKNOWN':
            await call('S11a', 'book.status', operation_id=op)
            return
        if s['state'] == 'VERIFYING':
            status = await call('S12', 'book.status', operation_id=op)
            receipt = status['confirmed']
            if status['state'] != 'VERIFYING' or not receipt or not status['provider_ref']:
                self.store.verified(job, owner, False)
                return
            proof = await call('S13', 'verify', expected=s['prepare']['conditions'], quote=q,
                               receipt=receipt, evidence=['demo://receipts/' + status['provider_ref']])
            if self.store.verified(job, owner, proof['verdict']=='PASS') != 'VERIFYING':
                return
            await call('S14', 'budget.commit', operation_id=op, hold_id=s['hold_id'])
            s = self.store.snapshot(job, owner)
        if s['state'] != 'CONFIRMED' or s['delivery_id']:
            return
        status = await call('S15', 'book.status', operation_id=op)
        if status['state'] != 'CONFIRMED':
            return
        ref = status['provider_ref']
        receipt = status['confirmed']
        amount = divmod(receipt['total_minor'], 100)
        cost = str(amount[0]) + (f'.{amount[1]:02}' if amount[1] else '')
        text = (f"{ref}, {receipt['resource_id']}, {slot_label(receipt['slot'])}, "
                f"USD {cost}. {receipt['cancel_terms']}")
        brief = await call('S16', 'summarize', text=text, source='demo://receipts/' + ref,
                           language='ko', max_lines=3,
                           required_facts=['resource', 'time', 'total', 'cancellation', 'reference'])
        if brief['missing'] or ref not in brief['summary'] or meta['notify_until'] <= utc():
            return
        sub = await call('S17', 'notify.subscribe', topic='confirmed', resource_id=q['resource_id'],
                         threshold_minor=None, once_only=True, currency='USD', channel='session',
                         consent_ref=s['approval_id'], expires_at=meta['notify_until'])
        await call('S18', 'notify.deliver', subscription_id=sub['subscription_id'],
                   event_id=op + '.confirmed', body=brief['summary'])

    def ack(self, job, owner):
        s = self.store.snapshot(job, owner)
        if s['state'] != 'CONFIRMED' or not s['delivery_id']:
            raise ValueError('NO_DELIVERY')
        return self.store.mark_sent(s['delivery_id'], owner)
