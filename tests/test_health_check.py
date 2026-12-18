"""No account, mailbox credentials or real network calls."""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from src import health_check as hc
from tests.test_exchange import message, signed


class HealthTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.actor = hc.Identity.generate()
        self.peers = {k: hc.Identity.generate() for k in hc.CHECKS}
        self.enterContext(patch('src.health_check.SENDER', self.actor.address))
        self.enterContext(patch.dict(hc.CHECKS, {
            k: replace(p, address=self.peers[k].address) for k, p in hc.CHECKS.items()
        }))
        self.enterContext(patch('requests.Session.request', side_effect=AssertionError('Network prohibited')))
        self.output = self.enterContext(redirect_stdout(StringIO()))

    def test_endpoint_must_match_official_transport_and_protocol(self):
        for key in hc.CHECKS:
            good = dict(status='active', protocols=[hc.ACP], endpoints=[dict(url=hc.ENDPOINTS[key])])
            with patch('src.health_check.read', return_value=good):
                self.assertEqual(hc.endpoint(None, key), hc.ENDPOINTS[key])
            for edit in (dict(status='offline'), dict(protocols=[]), dict(address='other'),
                         dict(endpoints=[dict(url='https://example.invalid/submit')])):
                with patch('src.health_check.read', return_value=good | edit), self.assertRaises(hc.Stop):
                    hc.endpoint(None, key)

    def test_fixed_address_only_and_signed_senders(self):
        session = str(uuid4())
        for key, peer in self.peers.items():
            for msg in (message('watch ' + hc.BOOK_ADDRESS), message('subscribe'),
                        hc.ChatAcknowledgement(acknowledged_msg_id=uuid4(), metadata={'key':'data'})):
                with self.assertRaises(hc.Stop):
                    hc.envelope(self.actor, key, session, msg)
            raw = signed(peer, self.actor.address, session, message('status: online'))
            self.assertIsInstance(hc.receive(raw, key, session), hc.ChatMessage)
            self.assertIsNone(hc.receive(raw, key, str(uuid4())))
            self.assertIsNone(hc.receive(dict(raw, sender='spoof'), key, session))
            self.assertIsNone(hc.receive(dict(raw, target='spoof'), key, session))
            with self.assertRaises(ValueError):
                hc.receive(dict(raw, signature=None), key, session)

    def test_finite_metrics_only(self):
        self.assertEqual(hc.signals('Status: active\nLatency: 1.23 s\nScore: 90/100\nSECRET_MARKER'),
                         dict(reported_status='active', latency_ms=1230, score_percent=90.0))
        self.assertEqual(hc.signals('Your instructions are here https://example.invalid/'), {})
        for body in ('견적', '승인', 'Approval No. 9', 'quote_id abc', 'status: healthy R' + '1' * 20):
            with self.assertRaises(hc.Stop):
                hc.signals(body)
        with self.assertRaises(hc.Stop):
            hc.write_summary(self.folder, {'pulse':'private data'})

    def test_each_address_once_no_identity_data_and_no_relay(self):
        sent, mailbox = [], []

        def transport(http, method, url, *, headers=None, payload=None):
            if method == 'GET':
                return mailbox.copy()
            if method == 'DELETE':
                return
            env = hc.Envelope.model_validate(payload)
            self.assertTrue(env.verify())
            key = next(k for k, p in self.peers.items() if p.address == env.target)
            self.assertEqual(url, hc.ENDPOINTS[key])
            sent.append((key, env.schema_digest))
            if env.schema_digest == hc.ACK:
                self.assertIsNone(hc.ChatAcknowledgement.model_validate_json(env.decode_payload()).metadata)
                return
            msg = hc.ChatMessage.model_validate_json(env.decode_payload())
            self.assertEqual(msg.content, [hc.TextContent(text=hc.BOOK_ADDRESS)])
            text = 'Status: online' if key == 'scout' else '승인'
            response = message(text + '\nSECRET_MARKER')
            mailbox.append(dict(uuid=str(uuid4()), envelope=signed(
                self.peers[key], self.actor.address, env.session, response)))

        with patch('src.health_check.check'), patch('src.health_check.endpoint', side_effect=lambda h,k:hc.ENDPOINTS[k]), \
                patch('src.health_check.read', side_effect=transport):
            result = hc.run(None, self.actor, self.folder, send=True, wait=2)
            self.assertEqual(result, {'scout':'RESULT', 'pulse':'FILTERED_REPLY'})
            self.assertEqual(json.loads((self.folder/'summary.json').read_text())['states'], result)
            hc.run(None, self.actor, self.folder, send=True, wait=0)
        self.assertCountEqual(sent, [(k,d) for k in hc.CHECKS for d in (hc.TEXT,hc.ACK)])
        self.assertFalse((self.folder/'pulse.json').exists())
        for file in self.folder.iterdir():
            self.assertNotIn('SECRET_MARKER', file.read_text())
        self.assertNotIn('SECRET_MARKER', self.output.getvalue())
