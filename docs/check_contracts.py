"""Offline design checks. No agents, credentials, network calls, or real bookings."""
import json
import sys
import unittest
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from jsonschema import Draft202012Validator
from uagents import Model
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement, ChatMessage, TextContent, chat_protocol_spec,
)

HERE = Path(__file__).resolve().parent
SCHEMA = json.loads((HERE / 'contracts.schema.json').read_text(encoding='utf-8'))
SAMPLE = json.loads((HERE / 'sample-run.json').read_text(encoding='utf-8'))
TRACE = SAMPLE['trace']
V = Draft202012Validator(SCHEMA)


sys.path.insert(0, str(HERE.parent))
from src.contracts import TaskRequest, TaskResult


class ContractChecks(unittest.TestCase):
    def test_schema_and_coverage(self):
        Draft202012Validator.check_schema(SCHEMA)
        actions = SCHEMA['$defs']['TaskRequest']['properties']['action']['enum']
        self.assertEqual(set(actions), {item['request']['action'] for item in TRACE})
        self.assertEqual(len(actions), 17)
        agents = {v['title'][:2] for k, v in SCHEMA['$defs'].items() if k.endswith('_input')}
        self.assertEqual(agents, {f'{j:02d}' for j in range(1, 11)})

    def test_protocol_and_ack(self):
        self.assertEqual(chat_protocol_spec.version, '0.3.0')
        msg = ChatMessage(content=[TextContent(type='text', text='견적 Q2 확인')])
        ack = ChatAcknowledgement(acknowledged_msg_id=msg.msg_id)
        self.assertEqual(ack.acknowledged_msg_id, msg.msg_id)

    def test_models(self):
        for model, digest in (
            (TaskRequest, '6f835d64f7c7ad29b20bb68cbfc30c7046351492f4951dd03aab7060cdb73edc'),
            (TaskResult, 'cc114da49b3772d06eb07c12decf714e76dcc8cc5345fd23afcb70d90753fdbf'),
        ):
            self.assertEqual(Model.build_schema_digest(model), 'model:' + digest)

    def test_trace(self):
        seen = set()
        for item in TRACE:
            req, res = item['request'], item['result']
            key = req['job_id'], req['step_id']
            self.assertNotIn(key, seen)
            seen.add(key)
            self.assertGreater(datetime.fromisoformat(req['deadline']), datetime.fromisoformat(SAMPLE['clock']))
            for field in ('job_id', 'step_id', 'version', 'action'):
                self.assertEqual(req[field], res[field])
            for data, model in ((req, TaskRequest), (res, TaskResult)):
                with self.subTest(key=key, model=model.__name__):
                    V.validate(data)
                    wire = model(**data).model_dump_json()
                    decoded = json.loads(model.model_validate_json(wire).model_dump_json())
                    self.assertEqual(decoded, data)
                    V.validate(decoded)

    def test_non_success_shape(self):
        for st in ('PENDING', 'NEEDS_INPUT', 'APPROVAL_REQUIRED', 'FAILED'):
            V.validate({**TRACE[0]['result'], 'status':st, 'payload':{
                'code':'DEMO', 'message':'검증 예시', 'retryable':False}})

    def test_reject_bad_shapes(self):
        for index, side, path, bad in [
            (0, 'request', 'deadline', '2027-01-08'),
            (0, 'request', 'payload.duration_min', 0),
            (1, 'request', 'payload.people', -1),
            (2, 'request', 'payload.secret', 'not-allowed'),
            (5, 'result', 'payload.quote', None),
            (6, 'request', 'payload.base_minor', 95.5),
            (6, 'request', 'payload.currency', 'usd'),
            (6, 'request', 'payload.limit_minor', 999999),
            (8, 'request', 'payload.intent', 'cancel'),
            (9, 'request', 'payload.choice', 'maybe'),
            (14, 'result', 'payload.provider_ref', None),
            (16, 'request', 'payload.topic', 'price_lte'),
            (17, 'result', 'action', 'budget.check'),
        ]:
            data = deepcopy(TRACE[index][side])
            parent = data
            for field in path.split('.')[:-1]:
                parent = parent[field]
            parent[path.split('.')[-1]] = bad
            with self.subTest(step=index+1, path=path):
                self.assertFalse(V.is_valid(data))

    def test_calendar(self):
        req = TRACE[0]['request']['payload']
        slot = TRACE[0]['result']['payload']['slots'][0]
        start = max(w[0]['start'] for w in req['free'])
        end = min(w[0]['end'] for w in req['free'])
        self.assertEqual(slot, dict(start=start, end=end))
        zone = ZoneInfo(req['zone'])
        a,b = [datetime.fromisoformat(x).astimezone(zone) for x in (start,end)]
        self.assertEqual((a.weekday(), a.hour, b.hour), (4,14,16))
        self.assertEqual((b-a).total_seconds(), 60*req['duration_min'])
        self.assertEqual(slot, TRACE[8]['request']['payload']['quote']['slot'])

    def test_quote_and_approval_chain(self):
        inputs = [t['request']['payload'] for t in TRACE]
        outputs = [t['result']['payload'] for t in TRACE]
        self.assertEqual(outputs[1]['candidates'], inputs[3]['candidates'])
        for c,rank in zip(inputs[3]['candidates'], outputs[3]['ranking'], strict=True):
            amount = c['base_minor'] * (2 if c['price_unit']=='hour' else 1)
            self.assertEqual(amount+c['fee_minor']+c['tax_minor'], rank['total_minor'])
            self.assertFalse(rank['eligible'])
        q = outputs[5]['quote']
        self.assertEqual(q['total_minor'], sum(q[k] for k in ('base_minor','fee_minor','tax_minor')))
        self.assertEqual(q['total_minor'], 10000)
        self.assertEqual(q['total_minor'], inputs[10]['amount_minor'])
        self.assertEqual(q['base_minor'], outputs[4]['max_base_minor'])
        self.assertEqual(q['base_minor'], inputs[5]['max_base_minor'])
        self.assertEqual(outputs[6]['decision'], 'ALLOW')
        for i in [7,8,12]:
            self.assertEqual(inputs[i]['quote'], q)
        self.assertEqual(inputs[12]['receipt'], q)
        self.assertEqual(outputs[12]['verdict'],'PASS')
        self.assertLessEqual(outputs[8]['expires_at'], q['expires_at'])
        for i in [9,10]:
            self.assertEqual(inputs[i]['approval_id'], outputs[8]['approval_id'])
            self.assertEqual(inputs[i]['quote_id'], q['quote_id'])
        for i in [10,11,13,14]:
            self.assertEqual(inputs[i]['operation_id'], outputs[9]['operation_id'])
        self.assertEqual(inputs[13]['hold_id'], outputs[10]['hold_id'])
        self.assertEqual(outputs[13]['state'], 'COMMITTED')
        self.assertEqual(outputs[14]['state'], 'CONFIRMED')
        self.assertEqual(outputs[14]['confirmed'], q)
        self.assertEqual(inputs[17]['body'], outputs[15]['summary'])
        self.assertEqual(inputs[17]['subscription_id'], outputs[16]['subscription_id'])
        self.assertIn(outputs[14]['provider_ref'], inputs[17]['body'])


if __name__ == '__main__':
    print('Checking', len(TRACE), 'pairs of messages with the installed uAgents models')
    unittest.main(verbosity=2)
