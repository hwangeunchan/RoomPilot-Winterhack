"""Real ACP routing tests, no Internet access or API credits required."""
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from uagents.dispatch import dispatcher
from uagents_core.contrib.protocols.chat import ChatMessage, ChatAcknowledgement, EndSessionContent, TextContent

from src.analysis_run import analyze
from src.asi import TextModel
from src.chat import LocalReader
from src.contracts import AGENTS, example
from src.main import build, strict_json
from src.partners import Partners


class ChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.flow, self.chat = build({'DATA_DIR': self.data})
        self.net = self.flow.net
        self.net.start()

    async def asyncTearDown(self):
        await self.net.close()
        self.net.store.close()

    async def test_ten_chat_protocol_addresses(self):
        answers = await asyncio.gather(*(self.chat.ask('one', n, 'demo') for n in AGENTS))
        for response in answers:
            self.assertTrue(response['ack'])
            self.assertIn('데모', response['text'])
        self.assertIn('$100', answers[0]['text'])
        self.assertIn('AWAITING_APPROVAL', answers[4]['text'])
        self.assertIn('무료 취소', answers[5]['text'])
        self.assertIn('PASS', answers[9]['text'])

    async def test_duplicate_ack_is_not_a_second_booking_and_final_ack_marks_sent(self):
        reader = LocalReader('unused', self.net.agents['05'].address)
        dispatcher.register(reader.address, reader)
        self.addCleanup(dispatcher.unregister, reader.address, reader)
        async def read():
            return await asyncio.wait_for(reader.inbox.get(), timeout=3)
        msg = ChatMessage(content=[TextContent(text='샌프란시스코 4인 회의실 $100 예약')])
        await reader.send(msg)
        ack, quote = await read(), await read()
        self.assertIsInstance(ack, ChatAcknowledgement)
        self.assertEqual(ack.acknowledged_msg_id, msg.msg_id)
        self.assertIsInstance(quote, ChatMessage)
        self.assertFalse(any(isinstance(c, EndSessionContent) for c in quote.content))
        await reader.send(msg)
        self.assertIsInstance(await read(), ChatAcknowledgement)
        approve = next(x for x in quote.text().splitlines() if x.startswith('승인 '))
        await reader.send(ChatMessage(content=[TextContent(text=approve)]))
        self.assertIsInstance(await read(), ChatAcknowledgement)
        result = await read()
        self.assertIn('CONFIRMED', result.text())
        self.assertTrue(any(isinstance(c, EndSessionContent) for c in result.content))
        await reader.send(ChatAcknowledgement(acknowledged_msg_id=result.msg_id))
        # A later request on the same queue proves the ACK handler finished.
        await reader.send(msg)
        self.assertIsInstance(await read(), ChatAcknowledgement)
        self.assertTrue(reader.inbox.empty())
        with closing(sqlite3.connect(self.net.path)) as db:
            self.assertEqual(db.execute('SELECT state FROM deliveries').fetchall(), [('SENT',)])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 1)

    async def test_owner_guard_no_implicit_approval(self):
        ans = await self.chat.ask('alice', '05', '회의실 $100 예약')
        job = ans['job']
        self.assertIsNone((await self.chat.ask('alice','05','승인'))['job'])
        approve = f"승인 {job['job_id']} {job['approval_id']}"
        self.assertIsNone((await self.chat.ask('bob', '05', approve))['job'])
        self.assertEqual(self.flow.view(job['job_id'], 'alice')['state'], 'AWAITING_APPROVAL')
        reply = await self.chat.ask('alice', '05', approve)
        self.assertEqual(reply['job']['state'], 'CONFIRMED')

    async def test_custom_limits_and_guards(self):
        for number, text, expected in [
            ('01', '회의실 총 $80에 협상', '중단'),
            ('02', '샌프란시스코 8명 회의실', '없습니다'),
            ('03', '예산 $150 비교', '예산 내'),
            ('04', '일정 300분', '부족'),
            ('05', '회의실 $99 예약', 'FAILED'),
            ('06', '번역 Non-refundable', '환불 불가'),
            ('07', '요약 First. Next. Third. Last.', 'Third.'),
            ('08', '예산 $120으로 총 $115 가능해?', '$5 남음'),
            ('09', '알림 해제 방법', '신청'),
            ('10', '총 $105 검증', 'MISMATCH'),
        ]:
            with self.subTest(agent=number):
                self.assertIn(expected, (await self.chat.ask('viewer', number, text))['text'])

    async def test_prebooked_alert_can_only_be_claimed_once(self):
        existing = await self.flow.single('alice', 'notify.subscribe', example('notify.subscribe'))
        plans = await asyncio.gather(self.flow.plan('alice'), self.flow.plan('alice'))
        replies = await asyncio.gather(*(self.flow.decide(
            j['job_id'], 'alice', j['approval_id'], j['quote']['quote_id'], 'approve') for j in plans))
        subscriptions = [x['steps'][16]['payload']['subscription_id'] for x in replies]
        self.assertEqual(len(set(subscriptions)), 2)
        self.assertIn(existing['subscription_id'], subscriptions)
        self.assertTrue(all(x['delivery_status'] == 'PENDING' for x in replies))

    async def test_negotiation_uses_total_and_keeps_drafts_local(self):
        ans = await self.chat.ask('alice', '01', '총액은 $100까지야. 수수료가 $5면 대관료를 $95 이하로 협상해 줘.')
        self.assertIn('총 $100', ans['text'])
        draft = await self.chat.ask('alice', '01', '노트북 $1,200에서 $980로 협상 초안')
        self.assertIn('초안', draft['text'])
        self.assertIn('$980', draft['text'])
        self.assertIsNone(draft['job'])
        unsuitable = await self.chat.ask('alice', '05', '회의실 4명 3시간 $90 예약')
        self.assertIsNone(unsuitable['job'])

    async def test_model_is_optional_and_cannot_overwrite_numbers(self):
        model = TextModel({'ASI1_API_KEY': 'test-only'})
        self.net.model = model
        with patch.object(model, 'complete', new=AsyncMock(return_value='새로운 가격 $99')) as mocked:
            payload = example('translate') | {'text': 'New rate $75'}
            result = await self.flow.single('alice', 'translate', payload)
            self.assertIn('75', result['translated_text'])
            await self.flow.plan('alice')
            mocked.assert_awaited_once()

    async def test_three_assets_choose_available_slots_without_purchases(self):
        partner = Partners(self.data)
        exports = [('rooms', {'candidates':example('compare')['candidates']}),
                   ('calendar', example('schedule')),
                   ('document', example('summarize') | {'required_facts': []})]
        for i, (kind, payload) in enumerate(exports):
            (self.data / f'{kind}.json').write_text(json.dumps(dict(
                creator=f'fixture{i}', kind=kind, asset_id=f'test-{i}', payload=payload)))
        self.net.model = AsyncMock()
        result = await analyze(self.net, partner, 'alice', ['calendar', 'document', 'rooms'])
        self.assertEqual(result['creator_count'], 3)
        self.assertEqual([s['action'] for s in result['steps']],
                         ['schedule', 'compare', 'budget.check', 'summarize'])
        self.assertEqual(result['steps'][2]['payload']['decision'], 'OVER_LIMIT')
        self.net.model.enrich.assert_not_called()
        with self.assertRaisesRegex(ValueError, 'DUPLICATE_KIND'):
            await analyze(self.net, partner, 'alice', ['rooms', 'rooms'])
        self.assertEqual(self.net.store.db.execute('SELECT COUNT(*) FROM bookings').fetchone()[0], 0)

    async def test_scout_history_and_capabilities_do_not_make_bookings(self):
        for number, seconds in [('01','8.61s'), ('05','4.23s'), ('08','6.28s')]:
            result = await self.chat.ask('alice', number, 'health')
            self.assertIn(seconds, result['text'])
            self.assertIn('Kingmaker Scout', result['text'])
            intro = await self.chat.ask('alice', number, 'Describe your capabilities and give an example.')
            self.assertIn('For example', intro['text'])
            self.assertIsNone(intro['job'])
        self.assertEqual(self.net.store.db.execute('SELECT COUNT(*) FROM bookings').fetchone()[0], 0)

    def test_ambiguous_json_is_rejected(self):
        for s in ['{"amount":1.0}', '{"x":NaN}', '{"x":1,"x":2}', '[]']:
            with self.assertRaises(ValueError):
                strict_json(s)
