"""Capture a fresh, isolated set of real local uAgents traces for RoomPilot's film."""
import asyncio
import json
import sys
import tempfile
from datetime import datetime, UTC
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.booking_flow import Booking
from src.chat import Chat
from src.contracts import AGENTS, example
from src.network import Network
from src.store import Store


async def capture(path):
    # Fixed, throwaway test identities in a private SDK dispatcher. These keys
    # are never used for public agents. Do not read any user configuration.
    network = Network({i:'RoomPilot test-only local film replay '+i for i in AGENTS}, path, Store(path))
    booking = Booking(network)
    chat = Chat(booking)
    network.start()
    output = dict(utc=datetime.now(UTC).isoformat(), calendar=example('schedule'))
    owner = 'demo'
    try:
        prompt = 'Book a San Francisco meeting room for 4 people for 2 hours. Budget $100.'
        message = await chat.ask(owner, '05', prompt)
        assert message['ack'] and message['job']['state'] == 'AWAITING_APPROVAL'
        output['prompt'] = prompt
        job = message['job']
        assert not job['hold_state'] and len(job['steps']) == 9
        output['before'] = job['state']
        choice = next(line for line in message['text'].splitlines() if line.startswith('승인 '))
        completed = await chat.ask(owner,'05',choice)
        assert completed['ack'] and completed['job']['state'] == 'CONFIRMED'
        for _ in range(25):
            await asyncio.sleep(0)
            job = booking.view(job['job_id'],owner)
            if job['delivery_status'] == 'SENT':
                break
        assert len(job['steps']) == 18 and job['delivery_status'] == 'SENT'
        assert len(set(x['agent'] for x in job['steps'])) == 10
        assert job['quote']['total_minor']==10000
        # Only persist the results needed for rendering, never store the raw approval command.
        output['steps'] = [{k:v for k,v in s.items() if k!='payload'} for s in job['steps']]
        output['details'] = {s['step_id']:s['payload'] for s in job['steps'] if s['step_id'] in
                            ('S01','S02','S03','S04','S05','S06','S07','S08','S13','S14')}
        output['receipt'] = {k:job[k] for k in ('provider_ref','state','hold_state','delivery_status','summary')}
        assert output['details']['S04']['ranking'][0]['total_minor']==11500
        for scenario in ('lost','mismatch','price_change'):
            offer = await booking.plan(owner, scenario=scenario)
            jid = offer['job_id']
            approval = (jid, owner, offer['approval_id'], offer['quote']['quote_id'], 'approve')
            count = lambda: network.store.db.execute('SELECT COUNT(*) FROM demo_provider').fetchone()[0]
            first = count()
            current, replay = await asyncio.gather(booking.decide(*approval), booking.decide(*approval))
            assert current == replay
            data = {k:current[k] for k in ('state','hold_state','delivery_status')}
            if scenario == 'lost':
                assert current['state'] == 'UNKNOWN'
                restored = await booking.recover(jid,owner)
                assert restored['state'] == 'CONFIRMED'
                assert restored['operation_id'] == current['operation_id']
                data.update(ref=restored['provider_ref'], after=restored['state'])
            elif scenario == 'mismatch':
                assert current['state'] == 'REVIEW_REQUIRED' and not current['summary']
                data['amount'] = next(s['payload']['confirmed']['total_minor'] for s in current['steps']
                                      if s['action']=='book.status')
                data['fields'] = [c['field'] for s in current['steps'] if s['step_id']=='S13'
                                 for c in s['payload']['checks'] if c['result']=='MISMATCH']
            else:
                assert current['state']=='FAILED' and current['hold_state']=='RELEASED'
            data.update(provider_count=count()-first)
            assert data['provider_count'] == (0 if scenario=='price_change' else 1)
            output[scenario] = data
        output['lab']=[]
        for agent,prompt in [('08','Budget $120, total $115'),('06','Translate Non-refundable'),('10','Verify a $105 quote')]:
            ans = await chat.ask(owner,agent,prompt)
            assert ans['ack']
            output['lab'].append(dict(agent=agent,prompt=prompt,response=ans['text'].splitlines()[-1]))
        return output
    finally:
        await network.close()
        network.store.close()


if __name__=='__main__':
    folder=ROOT/'data/video'
    folder.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(dir=folder) as td:
        run = asyncio.run(capture(Path(td)/'film.db'))
    (folder/'run.json').write_text(json.dumps(run,ensure_ascii=False,indent=2))
    print('Verified 18 local steps and three failure scenarios.')
