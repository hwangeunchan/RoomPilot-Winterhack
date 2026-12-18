"""Agent Chat Protocol bindings, Korean demo commands and a loopback chat client."""
import asyncio
import hashlib
import json
import re
from contextlib import closing
from decimal import Decimal
from sqlite3 import connect
from uuid import uuid4

from uagents import Model, Protocol
from uagents.dispatch import Sink, dispatcher
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement, ChatMessage, EndSessionContent, TextContent, chat_protocol_spec,
)
from uagents_core.identity import Identity

from .booking_flow import slot_label
from .contracts import AGENTS, example
from .exchange import PILOTS
from .health_check import CHECKS
from .briefing import scout_summary

TRIAL_SENDERS = frozenset(p.address for p in (PILOTS | CHECKS).values())

INTRO = {
    '01': ('I negotiate a simulated meeting-room price after subtracting mandatory fees from your cap. '
           'For example, with a $100 cap I offer $90 and accept a $95 counteroffer plus a $5 fee. '
           'Send “Negotiate Room A for a total of $100” to see the exchange.'),
    '05': ('I coordinate ten Fetch.ai agents to compare rooms, negotiate a quote and verify the receipt after approval. '
           'For example, a two-hour San Francisco room for four drops from $115 to $95 plus a $5 fee. '
           'Send “demo” to review a $100 quote before approving a simulated booking.'),
    '08': ('I check whether the full meeting cost fits an available budget. '
           'For example, a $115 total exceeds a $100 cap by $15, so it cannot proceed. '
           'Send “budget $100 total $95” to try a different amount.'),
    '10': ('I verify a simulated quote against the requested room, time, capacity and budget. '
           'For example, a $105 total on a $100 quote triggers a mismatch. Send “demo” for a matching case.'),
}


def usd(amount):
    return f"${amount // 100:,}" + (f".{amount % 100:02d}" if amount % 100 else "")


def amounts(text):
    num = r'(?:\d{1,3}(?:,\d{3}){1,2}|\d{1,7})(?:\.\d{1,2})?'
    terms = re.findall(rf'(?:\$|USD)\s*({num})(?!\d|[.,]\d)|(?<![\d.,])({num})\s*달러', text, re.I)
    return [int(Decimal((a or b).replace(',', '')) * 100) for a, b in terms]


def total_limit(text, fallback):
    match = re.search(r'(?:총액?|예산|한도|budget|total)[^\d$]{0,9}((?:\$|USD)?\s*[\d,.]+\s*(?:달러)?)', text, re.I)
    return (amounts(match[1]) if match else []) or fallback


def render(job):
    label = f"데모 · {job['state']} · {job['job_id']}"
    items = (job.get('briefing') or {}).get('items', [])
    note = ''
    if items:
        note = '\n외부 에이전트 시험 기록\n' + '\n'.join(
            f"{item['name']} · {item['title']} · {item['text']}" for item in items)
    if job['state'] != 'AWAITING_APPROVAL':
        return label + '\n' + (job.get('summary') or job['message']) + note
    q = job['quote']
    return (f"{label}\n샌프란시스코 · demo 공급자 · {q['resource_id']}실 · 4명\n"
            f"{slot_label(q['slot'])}\n신규 예약 · {usd(q['base_minor'])} + 수수료 {usd(q['fee_minor'])} "
            f"+ 세금 {usd(q['tax_minor'])} = 총 {usd(q['total_minor'])} USD\n"
            f"시작 24시간 전까지 무료 취소 · 환불 예정액 {usd(q['refund_minor'])}\n"
            f"예산 {job['budget_id']} · 한도 {usd(job['limit_minor'])} · 견적 {q['quote_id']}\n"
            f"{job['expires_at']}까지 승인하면 모의 예약 후 이 대화로 결과를 알려드립니다.\n"
            f"승인 {job['job_id']} {job['approval_id']}\n거절 {job['job_id']} {job['approval_id']}" + note)


async def book_text(flow, owner, text):
    decision = re.fullmatch(r'(승인|거절|approve|reject)\s+(R\w+)\s+(AP\w+)', text, re.I)
    lookup = re.fullmatch(r'(조회|복구|status|recover)\s+(R\w+)', text, re.I)
    if decision:
        verb, job, approval = decision.groups()
        current = flow.view(job, owner)
        choice = 'approve' if verb.lower() in ('승인', 'approve') else 'reject'
        return await flow.decide(job, owner, approval, current['quote']['quote_id'], choice)
    if lookup:
        verb, job = lookup.groups()
        return await flow.recover(job, owner) if verb.lower() in ('복구', 'recover') else flow.view(job, owner)
    if re.match(r'승인|거절|취소|변경|approve|reject|cancel|복구|조회', text, re.I):
        return None
    if not re.search(r'예약|견적|회의실|demo|book|meeting room|시연', text, re.I):
        return None
    count = re.search(r'(\d+)\s*(?:명|인|people)', text, re.I)
    duration = re.search(r'(\d+)\s*(시간|분|hours?|minutes?)', text, re.I)
    if count and int(count[1]) != 4:
        return None
    if duration and int(duration[1]) != (2 if duration[2].lower().startswith(('시간','hour')) else 120):
        return None
    if re.search(r'서울|부산|NYC|원화|유로|엔화|€|₩|\d+\s*원|예약\s*(?:취소|변경)|하지\s*마', text, re.I):
        return None
    values = total_limit(text, amounts(text))
    if not values and re.search(r'\$|USD|달러', text, re.I):
        return None
    return await flow.plan(owner, (values or [10000])[0])


async def reply(flow, owner, number, text):
    text = text.strip()
    if not text or len(text) > 4000:
        raise ValueError('INVALID_TEXT')
    if number in INTRO and not text.startswith('{'):
        if number in ('01', '05', '08') and text.lower() in ('health', 'status', '응답 기록'):
            return scout_summary(number, english=text.isascii()), None
        if re.search(r'what (?:can|do) you do|describe (?:your|what)|your capabilities|'
                     r'give (?:me )?(?:a |an )?(?:short |quick )?example|^help$|^소개$|^도움말$', text, re.I):
            return INTRO[number], None
    if number == '05':
        job = await book_text(flow, owner, text)
        if job:
            return render(job), job
        return ('샌프란시스코 금요일 4인 회의실 2시간 데모입니다. “회의실 $100 예약”으로 견적을 요청하세요. '
                '승인과 거절은 견적에 표시된 명령 전체를 입력해야 합니다. 조회는 “조회 작업ID”로 요청하세요.'), None

    name, action = AGENTS[number]
    if text.startswith('{'):
        data = json.loads(text)
        result = await flow.single(owner, action, data)
        return json.dumps(result, ensure_ascii=False), None
    p = example(action)
    demo = text.lower() in ('demo', '시연', '예시')
    values = amounts(text)
    if number == '01' and values:
        if not re.search(r'회의실|대관|수수료|room|[AB]실', text, re.I):
            price = usd(min(values))
            return (f'협상 초안 · 전송 전\n안녕하세요. 제시하신 조건을 검토했습니다. '
                    f'추가 비용을 포함한 총액을 {price}로 조정할 수 있을까요? '
                    '가능하시다면 포함 항목과 변경된 견적을 알려주세요.'), None
        if re.search(r'회의실\s*B|B실|room\s*B', text, re.I):
            p['candidate'] = example('compare')['candidates'][1]
        limit = total_limit(text, [values[-1]])[0]
        p['max_base_minor'] = max(0, limit - p['candidate']['fee_minor'])
        p['target_base_minor'] = min(9000, p['max_base_minor'])
        if re.search(r'초안|draft|연락하지|보내지', text, re.I):
            p['authorization_ref'] = None
    if number == '02':
        count = re.search(r'(\d+)\s*(?:명|인|people)', text)
        if count:
            p['people'] = int(count[1])
        if re.search(r'서울|부산|뉴욕|london|seoul|tokyo', text, re.I):
            return '데모 검색 지역은 샌프란시스코입니다.', None
    if number == '03' and values:
        p['conditions']['limit_minor'] = values[0]
    if number == '04':
        duration = re.search(r'(\d+)\s*(분|시간|min|hour)', text)
        if duration:
            p['duration_min'] = int(duration[1]) * (60 if duration[2] in ('시간', 'hour') else 1)
    if number == '06' and not demo:
        body = re.sub(r'^(?:번역|translate)\s*[:：]?\s*', '', text, flags=re.I)
        p.update(text=body, source_lang='auto', target_lang='en' if re.search('[가-힣]', body) else 'ko')
    if number == '07' and not demo:
        body = re.sub(r'^(?:요약|summarize)\s*[:：]?\s*', '', text, flags=re.I)
        p.update(text=body, source='chat://message', required_facts=[])
    if number == '08' and values:
        limit = values[0] if len(values) > 1 else 10000
        p.update(base_minor=values[-1], fee_minor=0, tax_minor=0)
    else:
        limit = 10000
    if number == '09' and not demo:
        unsub = re.fullmatch(r'(?:해제|unsubscribe)\s+(\w+)', text, re.I)
        if unsub:
            await flow.single(owner, 'notify.unsubscribe', {'subscription_id': unsub[1]})
            return '구독을 해제했습니다.', None
        if not re.search(r'신청|구독|subscribe', text, re.I) or re.search('해제|취소|안 해', text):
            return '30분간의 데모 구독은 “예약 확정 알림 신청”으로 시작하세요.', None
    if number == '10' and values:
        p['quote']['total_minor'] = values[-1]
    result = await flow.single(owner, action, p, demo_budget=limit)
    if number == '01':
        q = result['quote']
        output = ' → '.join(result['history'])
        if result['outcome'] == 'DRAFT':
            return '협상 초안 · 전송 전\n' + output, None
        output += '\n' + ('수수료 포함 총 ' + usd(q['total_minor']) if q else '예산 초과로 협상을 중단했습니다.')
    elif number == '02':
        output = '\n'.join(f"{c['resource_id']}실 · {c['capacity']}명 · {usd(c['base_minor'])}"
                           + ('/시간' if c['price_unit']=='hour' else '/전체')
                           + f" · 수수료 {usd(c['fee_minor'])}" for c in result['candidates']) or '해당 인원의 방이 없습니다.'
    elif number == '03':
        output = '\n'.join(f"{i}. {r['resource_id']}실 {usd(r['total_minor'])} · "
                           + ('예산 내' if r['eligible'] else '예산 초과')
                           for i, r in enumerate(result['ranking'], 1))
    elif number == '04':
        output = '\n'.join(slot_label(s) for s in result['slots'][:5]) or '4명의 공통 시간이 부족합니다.'
    elif number == '06':
        output = result['translated_text']
        if result['flags'] and 'ASI1' not in result['flags']:
            output += '\n일부 표현은 오프라인 사전에 없어 원문을 유지했습니다.'
    elif number == '07':
        output = result['summary']
    elif number == '08':
        diff = result['available_minor'] - result['total_minor']
        output = f"예산 {usd(limit)} · 비용 {usd(result['total_minor'])} · {usd(abs(diff))} " + ('남음' if diff >= 0 else '초과')
    elif number == '09':
        output = f"데모 구독을 저장했습니다. 해제하려면 “해제 {result['subscription_id']}”를 입력하세요."
    else:
        output = result['verdict'] + ' · ' + ', '.join(c['field'] for c in result['checks'] if c['result'] != 'PASS')
        if result['verdict'] == 'PASS':
            output += f"{len(result['checks'])}개 항목 일치"
    return f"데모 · {name}\n{output}", None


class Chat:
    def __init__(self, flow):
        self.flow = flow
        self.net = flow.net
        self.clients = {}
        with closing(connect(self.net.path)) as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS chat_seen (
                agent TEXT, sender TEXT, message TEXT, PRIMARY KEY(agent, sender, message));
              CREATE TABLE IF NOT EXISTS chat_receipts (
                message TEXT PRIMARY KEY, sender TEXT, session TEXT, job TEXT, owner TEXT);
            """)
        for number, agent in self.net.agents.items():
            self.bind(number, agent)

    def bind(self, number, agent):
        protocol = Protocol(spec=chat_protocol_spec)

        @protocol.on_message(model=ChatMessage)
        async def message(ctx, sender, msg):
            await ctx.send(sender, ChatAcknowledgement(acknowledged_msg_id=msg.msg_id))
            # A late reply to a trial must never trigger a new conversation.
            if (number == '10' and sender in TRIAL_SENDERS) or not msg.text().strip():
                return
            with closing(connect(self.net.path)) as db, db:
                added = db.execute('INSERT OR IGNORE INTO chat_seen VALUES(?,?,?)',
                                   (number, sender, str(msg.msg_id))).rowcount
            if not added:
                return
            client = self.clients.get((sender, ctx.session))
            owner = client.owner if client else hashlib.sha256(f'acp:{sender}:{ctx.session}'.encode()).hexdigest()
            # Release the receiver before 05 starts sending tasks, including to itself.
            self.net.spawn(self.answer(ctx, sender, number, owner, msg.text(), client))

        @protocol.on_message(model=ChatAcknowledgement)
        async def acknowledge(ctx, sender, msg):
            if number != '05':
                return
            with closing(connect(self.net.path)) as db:
                row = db.execute('SELECT job,owner FROM chat_receipts WHERE message=? AND sender=? AND session=?',
                                 (str(msg.acknowledged_msg_id), sender, str(ctx.session))).fetchone()
            if row:
                self.flow.ack(*row)

        agent.include(protocol, publish_manifest=self.net.public)

    async def answer(self, ctx, sender, number, owner, text, client):
        job = None
        try:
            body, job = await reply(self.flow, owner, number, text)
        except (ValueError, TypeError, KeyError, RecursionError):
            body = '입력이나 승인 정보를 확인해 주세요. “demo”를 보내면 예시를 실행합니다.'
        content = [TextContent(text=body)]
        if not (job and job['state'] == 'AWAITING_APPROVAL') and not (number == '09' and 'SUB' in body):
            content.append(EndSessionContent())
        answer = ChatMessage(content=content)
        if job and job['delivery_status'] == 'PENDING':
            with closing(connect(self.net.path)) as db, db:
                db.execute('INSERT INTO chat_receipts VALUES(?,?,?,?,?)',
                           (str(answer.msg_id), sender, str(ctx.session), job['job_id'], owner))
        if client:
            client.job = job
            if (sender, ctx.session) not in self.clients:
                return
        await ctx.send(sender, answer)

    async def ask(self, owner, number, text):
        if not isinstance(number, str) or number not in AGENTS or not isinstance(text, str) or not 0 < len(text) <= 4000:
            raise ValueError('INVALID_TEXT')
        client = LocalReader(owner, self.net.agents[number].address)
        key = client.address, client.session
        self.clients[key] = client
        dispatcher.register(client.address, client)
        try:
            msg = ChatMessage(content=[TextContent(text=text)])
            await client.send(msg)
            async with asyncio.timeout(25):
                ack = await client.inbox.get()
                answer = await client.inbox.get()
            if not isinstance(ack, ChatAcknowledgement) or ack.acknowledged_msg_id != msg.msg_id or not isinstance(answer, ChatMessage):
                raise ValueError('BAD_ACK')
            await client.send(ChatAcknowledgement(acknowledged_msg_id=answer.msg_id))
            return dict(text=answer.text(), ack=True, job=client.job)
        finally:
            self.clients.pop(key)
            dispatcher.unregister(client.address, client)


class LocalReader(Sink):
    """One ephemeral ACP client, not an eleventh service agent."""
    def __init__(self, owner, destination):
        self.owner, self.destination = owner, destination
        self.address, self.session = Identity.generate().address, uuid4()
        self.inbox = asyncio.Queue()
        self.job = None

    async def send(self, content):
        await dispatcher.dispatch_msg(self.address, self.destination, Model.build_schema_digest(content),
                                      content.model_dump_json(), self.session)

    async def handle_message(self, sender, schema_digest, message, session):
        if sender != self.destination or session != self.session:
            return
        for cls in (ChatAcknowledgement, ChatMessage):
            if Model.build_schema_digest(cls) == schema_digest:
                self.inbox.put_nowait(cls.model_validate_json(message))

    async def handle_rest(self, method, endpoint, message):
        return None
