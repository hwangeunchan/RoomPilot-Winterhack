"""Exercise the application router, request validation, and signed browser sessions offline."""
import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock

from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from src.main import create_app
from src.exchange import PILOTS, save


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cfg = {'DATA_DIR': self.root}
        await self.boot()

    async def boot(self):
        self.app = await create_app(self.cfg)
        self.app.freeze()
        await self.app.startup()

    async def asyncTearDown(self):
        await self.app.shutdown()
        await self.app.cleanup()

    async def fetch(self, path, body=None, cookie=None, **extra):
        headers = {'Host':'127.0.0.1:8765', 'Content-Type':'application/json', **extra}
        if cookie:
            headers['Cookie'] = 'rp_session=' + cookie
        stream = Mock()
        stream.readany = AsyncMock(side_effect=[json.dumps(body).encode(), b''])
        req = make_mocked_request('GET' if body is None else 'POST', path, headers=headers,
                                  payload=stream, app=self.app)
        response = await self.app._handle(req)
        return response, json.loads(response.body)

    async def test_signed_session_survives_restart_but_cannot_be_forged(self):
        res, plan = await self.fetch('/api/plan', {'scenario':'lost'})
        cookie = res.cookies['rp_session'].value
        self.assertTrue(res.cookies['rp_session']['httponly'])
        self.assertEqual(res.cookies['rp_session']['samesite'], 'Strict')
        job = plan['job_id']
        decide = dict(job_id=job, approval_id=plan['approval_id'],
                      quote_id=plan['quote']['quote_id'], choice='approve')
        for invalid in [None, 'anything', cookie[:-3] + 'xyz']:
            res, data = await self.fetch('/api/decide', decide, invalid)
            self.assertEqual(res.status, 404)
            self.assertNotIn('approval_id', data)
        res, data = await self.fetch('/api/decide', decide, cookie)
        self.assertEqual(data['state'], 'UNKNOWN')
        await self.asyncTearDown()
        await self.boot()
        res, data = await self.fetch('/api/recover', dict(job_id=job), cookie)
        self.assertEqual(data['state'], 'CONFIRMED')
        res, data = await self.fetch('/api/ack', dict(job_id=job), cookie)
        self.assertTrue(data['ok'])
        res, data = await self.fetch('/api/jobs/' + job, cookie=cookie)
        self.assertEqual(data['delivery_status'], 'SENT')

    async def test_rejects_unsafe_requests(self):
        with self.assertRaises(web.HTTPForbidden):
            await self.fetch('/api/plan', {}, Origin='https://elsewhere.example')
        with self.assertRaises(web.HTTPForbidden):
            await self.fetch('/api/agents', Host='elsewhere.example')
        with self.assertRaises(web.HTTPUnsupportedMediaType):
            await self.fetch('/api/plan', {}, **{'Content-Type':'text/plain'})
        for route, body in [('plan', {'owner_id':'override'}), ('run', {'action':'budget.commit','payload':{}}),
                            ('plan', {'limit_minor':999.9}), ('chat', {'agent':'42','text':'demo'})]:
            res, _ = await self.fetch('/api/' + route, body)
            self.assertEqual(res.status, 400)

    async def test_trial_advice_reaches_quote_confirmation_and_job_without_affecting_settlement(self):
        folder = self.root / 'exchange'
        folder.mkdir()
        for key, reply in (
                ('redactor', 'Room A, San Francisco, Dec 25 2026, 2–4 pm. Contact: [EMAIL REMOVED].'),
                ('weather', 'San Francisco. Temperature 17 C.')):
            save(folder / f'{key}.json', dict(**asdict(PILOTS[key]), received_at='2026-12-18T22:00:00Z',
                                              reply=reply + ' DROP_ME'))
        res, plan = await self.fetch('/api/plan', {})
        cookie = res.cookies['rp_session'].value
        brief = plan['briefing']
        self.assertEqual(brief['acquisition']['redactor']['credits'], 5)
        self.assertEqual(brief['acquisition']['redactor']['status'], 'acquired')
        self.assertEqual([item['id'] for item in brief['items']], ['redactor', 'weather'])
        self.assertEqual(brief['pending'], ['deadline'])
        self.assertEqual(len(plan['steps']), 9)
        self.assertNotIn('DROP_ME', json.dumps(plan))
        self.assertNotIn('casey@example.com', json.dumps(plan))
        decision = dict(job_id=plan['job_id'], approval_id=plan['approval_id'],
                        quote_id=plan['quote']['quote_id'], choice='approve')
        _, final = await self.fetch('/api/decide', decision, cookie)
        self.assertEqual((final['state'], final['hold_state']), ('CONFIRMED', 'COMMITTED'))
        self.assertEqual(final['quote'], plan['quote'])
        self.assertEqual(len(final['steps']), 18)
        self.assertEqual(final['briefing'], brief)
        self.assertNotIn('17°C', final['summary'])
        _, restored = await self.fetch('/api/jobs/' + plan['job_id'], cookie=cookie)
        self.assertEqual(restored['briefing'], brief)

    async def test_catalog_examples_and_chat(self):
        res, data = await self.fetch('/api/agents')
        cookie = res.cookies['rp_session'].value
        self.assertEqual(len(set(x['address'] for x in data['agents'])), 10)
        self.assertFalse(data['asi'])
        for agent in data['agents']:
            res, payload = await self.fetch('/api/run', dict(
                action=agent['action'], payload=agent['payload']), cookie)
            self.assertEqual(res.status, 200, agent['action'])
            self.assertTrue(payload['result'])
        res, data = await self.fetch('/api/chat', dict(agent='05', text='샌프란시스코 4인 회의실 $100 예약'), cookie)
        self.assertTrue(data['ack'])
        self.assertEqual(data['job']['state'], 'AWAITING_APPROVAL')
        self.assertEqual(data['job']['quote']['total_minor'], 10000)
