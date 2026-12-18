"""Compose licensed third-party exports with local agents. Read-only, no supplier calls."""
from .contracts import uid


async def analyze(net, partners, owner, ids, limit_minor=10000):
    if not isinstance(ids, list) or not 1 <= len(ids) <= 3:
        raise ValueError('INVALID_PARTNER')
    if type(limit_minor) is not int or not 100 <= limit_minor <= 1000000:
        raise ValueError('INVALID_BUDGET')
    assets = [partners.get(item) for item in ids]
    payloads = {item['kind']: item['payload'] for item in assets}
    if len(payloads) != len(ids):
        raise ValueError('DUPLICATE_KIND')
    job = uid('P')

    async def call(step, action, **payload):
        return await net.call(job, step, owner, action, payload, internal=True)

    calendar = payloads.get('calendar')
    rooms = payloads.get('rooms')
    slots = (await call('P01', 'schedule', **calendar))['slots'] if calendar else []
    people = len(calendar['free']) if calendar else 4
    if rooms is None and slots:
        rooms = await call('P02', 'search', query='meeting room', area='San Francisco',
                           slots=slots, people=people, limit=10)
    candidates = rooms['candidates'] if rooms else []
    if candidates and not calendar:
        slots = [candidates[0]['slot']]
    # Choose the earliest common, quoted window. Missing amounts never count as zero.
    if candidates and slots:
        slot = next((s for s in slots if any(c['slot'] == s for c in candidates)), slots[0])
        conditions = dict(slot=slot, people=people, currency='USD', limit_minor=limit_minor)
        comparison = await call('P03', 'compare', candidates=candidates,
                                conditions=conditions, order=['total', 'cancellation'])
        if comparison['ranking']:
            total = comparison['ranking'][0]['total_minor']
            net.store.create_budget(owner, job, limit_minor)
            await call('P04', 'budget.check', budget_id=job, currency='USD', base_minor=total,
                       fee_minor=0, tax_minor=0)
    if 'document' in payloads:
        await call('P05', 'summarize', **payloads['document'])
    return dict(state='ANALYZED', job_id=job, steps=net.history(job, owner),
                assets=[{k: v for k, v in a.items() if k != 'payload'} for a in assets],
                creator_count=len({a['creator'].casefold() for a in assets}))
