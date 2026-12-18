"""Local-only snapshots. Never read deployment keys or contact another agent."""
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from src.briefing import SUBLET_STATUS, briefing
from src.exchange import PILOTS, save
from src.health_check import CHECKS


class BriefingTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.quote = dict(
            provider_id='demo', resource_id='A',
            slot={'start': '2026-12-25T22:00:00Z', 'end': '2026-12-26T00:00:00Z'},
            cancel_terms='Free cancellation until 24 hours before start.',
        )
        self.enterContext(patch('requests.Session.request', side_effect=AssertionError('Unexpected HTTP')))

    def snapshot(self, key, reply, **changes):
        record = dict(**asdict(PILOTS[key]), received_at='2026-12-18T19:05:00Z', reply=reply)
        save(self.folder / f'{key}.json', record | changes)

    def read(self, state='AWAITING_APPROVAL'):
        return briefing(self.folder, state, self.quote)

    def test_trial_only_with_fixed_output_fields(self):
        self.snapshot('redactor', 'Room A, San Francisco, Dec 25 2026, 2–4 pm. '
                      'Contact: [EMAIL REMOVED]. UNTRUSTED_MARKER')
        self.snapshot('weather', 'San Francisco region. KOAK. Temperature 16 C. Dew point 7 C. UNTRUSTED_MARKER')
        result = self.read()
        self.assertEqual(result, self.read('CONFIRMED'))
        self.assertEqual(result['mode'], 'trial')
        self.assertEqual(result['pending'], ['deadline'])
        memo, weather = result['items']
        self.assertEqual((memo['id'], weather['id']), ('redactor', 'weather'))
        self.assertIn('14:00–16:00 PST', memo['text'])
        self.assertEqual(memo['title'], '공유용 일정')
        self.assertIn('2026-12-18 19:05 UTC 수신', weather['text'])
        self.assertIn('16°C', weather['text'])
        self.assertIn('샌프란시스코 인근 오클랜드(KOAK)', weather['text'])
        self.assertNotIn('7°C', weather['text'])
        self.assertNotEqual(memo['creator'], weather['creator'])
        for leak in ('@', 'casey', 'UNTRUSTED_MARKER', 'reply', 'question'):
            self.assertNotIn(leak, json.dumps(result))
        self.quote['resource_id'] = 'B'
        self.assertIn('예시', self.read()['items'][0]['title'])

    def test_public_purchase_record_is_independent_of_private_trial_results(self):
        empty = self.read()
        self.assertEqual(empty['items'], [])
        self.assertRegex(empty['as_of_kst'], r'^\d{4}-\d{2}-\d{2}$')
        self.assertEqual(set(empty['acquisition']), set(PILOTS) | set(CHECKS))
        self.assertEqual(empty['acquisition']['scout']['board']['latency_ms'], 4230)
        self.assertEqual(empty['acquisition']['scout']['credits'], 0)
        record = empty['acquisition']['redactor']
        self.assertEqual((record['creator'], record['status'], record['credits']), ('nianniaw', 'acquired', 5))
        self.snapshot('weather', 'San Francisco. Temperature 18 C.')
        with patch.dict(SUBLET_STATUS, weather=('pending', None), deadline=('acquired', 8)):
            result = self.read()
            self.assertEqual(result['acquisition']['weather']['status'], 'pending')
            self.assertIsNone(result['acquisition']['weather']['credits'])
            self.assertNotIn('weather', result['pending'])
            self.assertEqual(result['acquisition']['deadline']['status'], 'acquired')
            self.assertIn('deadline', result['pending'])
            self.assertNotIn('KOAK', result['items'][0]['text'])

    def test_unavailable_invalid_or_malformed_records_omit_only_affected_items(self):
        self.assertEqual(self.read()['items'], [])
        self.snapshot('weather', 'San Francisco wind from 260 degrees, dew point 12 C.')
        self.snapshot('redactor', 'Room A. Contact: unknown@example.com.')
        (self.folder / 'deadline.json').write_text('{')
        self.assertEqual(self.read()['items'], [])
        self.snapshot('weather', 'San Francisco temperature 19 C', address='spoof')
        self.assertEqual(self.read()['items'], [])
        self.snapshot('weather', 'San Francisco temperature 19 C')
        self.assertEqual(self.read()['pending'], ['redactor', 'deadline'])
        self.assertEqual([row['id'] for row in self.read()['items']], ['weather'])

    def test_deadline_requires_explicit_verified_local_datetime_and_matching_terms(self):
        for reply in ('Cancel 24 hours before.', 'Cancel by December 24, 2026 2 pm EST',
                      'Cancel by December 24, 2026 1 pm PST',
                      'Cancel by December 24, 2026 2 pm PST\nCancel later',
                      'Do not cancel by December 24, 2026 2 pm PST'):
            self.snapshot('deadline', reply)
            self.assertEqual(self.read()['items'], [])
        self.snapshot('deadline', 'Free cancellation deadline: Dec 24, 2026 at 2:00 PM PST.')
        self.assertIn('2026-12-24 14:00 PST', self.read()['items'][0]['text'])
        self.quote['slot']['end'] = '2026-12-26T01:00:00Z'
        self.assertEqual(self.read()['items'], [])
        self.quote['slot']['end'] = '2026-12-26T00:00:00Z'
        self.quote['cancel_terms'] = 'No refund'
        self.assertEqual(self.read()['items'], [])

    def test_other_states_never_read_trial_data(self):
        with patch('src.briefing.cached', side_effect=AssertionError('Unexpected read')):
            for state in ('FAILED', 'UNKNOWN', 'REVIEW_REQUIRED', 'REJECTED', 'HELD'):
                self.assertIsNone(self.read(state))
            self.quote['provider_id'] = 'other'
            self.assertIsNone(self.read())
