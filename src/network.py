"""Local uAgents transport. Only an in-flight request from 05 grants tool access."""
import asyncio
import hashlib
import json
import logging
import re
from contextlib import closing
from sqlite3 import connect
from weakref import WeakValueDictionary

from uagents import Agent, Protocol
from uagents.dispatch import dispatcher

from .contracts import ROOT, AGENTS, ROUTES, TaskRequest, TaskResult, after, utc, validate


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class Network:
    def __init__(self, seeds, path, store, *, public=False, model=None, mailbox=False):
        self.store = store
        self.path = path
        self.model = model
        self.step_locks = WeakValueDictionary()
        self.pending = {}
        self.tasks = set()
        self.agents = {}
        self.counts = dict.fromkeys(AGENTS, 0)
        self.public = public
        with closing(connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS rpc (
                    job TEXT, step TEXT, owner TEXT, action TEXT, digest TEXT,
                    destination TEXT, deadline TEXT, result TEXT,
                    PRIMARY KEY(job, step)
                );
            """)
        for i, (_, action) in AGENTS.items():
            profile = ROOT / 'profiles' / f'{i}.md'
            agent = Agent(name='RoomPilot-' + action.split('.')[0], seed=seeds[i],
                          mailbox=mailbox, enable_agent_inspector=False, log_level=logging.ERROR,
                          readme_path=str(profile), description=profile.read_text().split('\n\n')[1])
            self.agents[i] = agent
            self._include(agent, i)
        if len({a.address for a in self.agents.values()}) != 10:
            raise ValueError('DUPLICATE_ADDRESS')

    def start(self):
        # Only start local dispatch. Agent.setup() also contacts the public registry.
        for agent in self.agents.values():
            agent.start_message_receivers()

    def spawn(self, awaitable):
        task = asyncio.create_task(awaitable)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def close(self):
        tasks = [*self.tasks]
        for agent in self.agents.values():
            if agent._message_queue_task:
                tasks.append(agent._message_queue_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for agent in self.agents.values():
            dispatcher.unregister(agent.address, agent)

    def _include(self, agent, number):
        protocol = Protocol(name='RoomPilotTask', version='1.0.0')

        @protocol.on_message(model=TaskRequest, replies=TaskResult)
        async def process(ctx, sender, msg):
            slot = self.pending.get(ctx.session)
            if sender != self.agents['05'].address or slot is None:
                return
            owner, internal, expected = slot
            raw = json.loads(msg.model_dump_json())
            if raw != expected or ROUTES.get(msg.action) != number:
                return
            self.counts[number] += 1
            header = {k: raw[k] for k in ('version', 'job_id', 'step_id', 'action')}
            try:
                validate(raw)
                if number in ('05', '08', '09'):
                    out = self.store.handle(msg.action, msg.payload, job_id=msg.job_id,
                                            owner_id=owner, internal=internal)
                else:
                    from .skills import handle
                    out = handle(msg.action, msg.payload)
                    if self.model and not internal and number in ('06', '07'):
                        out = await self.model.enrich(msg.action, msg.payload, out)
                response = validate(dict(**header, status='DONE', payload=out))
            except Exception as exc:
                code = str(exc) if isinstance(exc, ValueError) else ''
                if not re.fullmatch(r'[A-Z0-9_]{1,100}', code):
                    logging.error('Error in %s (%s)', msg.action, type(exc).__name__)
                    code = 'AGENT_ERROR'
                response = dict(**header, status='FAILED', payload={
                    'code': code, 'message': '요청을 처리할 수 없습니다.', 'retryable': False})
            await ctx.send(sender, TaskResult(**response))

        agent.include(protocol)

    async def call(self, job, step, owner, action, payload, *, internal=False):
        async with self.step_locks.setdefault((job, step), asyncio.Lock()):
            return await self._call(job, step, owner, action, payload, internal=internal)

    async def _call(self, job, step, owner, action, payload, *, internal):
        """Each call gets a fresh SDK session so parallel jobs cannot share a reply."""
        if action not in ROUTES:
            raise ValueError('INVALID_ACTION')
        dst = self.agents[ROUTES[action]].address
        timeout = 18 if self.model and not internal and action in ('translate', 'summarize') else 5
        header = dict(version='v1', job_id=job, step_id=step, action=action)
        req = validate(dict(**header, deadline=after(timeout+1), payload=payload))
        key = fingerprint([action, payload, internal])
        with closing(connect(self.path)) as db, db:
            db.execute('INSERT OR IGNORE INTO rpc VALUES (?,?,?,?,?,?,?,NULL)',
                       (job, step, owner, action, key, dst, req['deadline']))
            record = db.execute('SELECT owner,digest,destination,result FROM rpc WHERE job=? AND step=?',
                                (job, step)).fetchone()
            if record[:3] != (owner, key, dst):
                raise ValueError('STEP_CONFLICT')
            if record[3]:
                return json.loads(record[3])
            db.execute('UPDATE rpc SET deadline=? WHERE job=? AND step=?', (req['deadline'], job, step))
        # v0.25.5 uses this factory for startup/interval handlers. send_and_receive
        # resolves via the dispatcher's (sender, destination, session, schema) filter.
        ctx = self.agents['05']._build_context()
        self.pending[ctx.session] = (owner, internal, req)
        try:
            answer, _ = await ctx.send_and_receive(dst, TaskRequest(**req), TaskResult, timeout=timeout)
            if not answer or req['deadline'] <= utc():
                raise ValueError('TIMEOUT')
            result = validate(json.loads(answer.model_dump_json()))
            if any(result[k] != val for k, val in header.items()):
                raise ValueError('UNEXPECTED_REPLY')
            if result['status'] != 'DONE':
                raise ValueError(result['payload']['code'])
            with closing(connect(self.path)) as db, db:
                db.execute('UPDATE rpc SET result=? WHERE job=? AND step=?',
                           (json.dumps(result['payload'], ensure_ascii=False), job, step))
            return result['payload']
        finally:
            self.pending.pop(ctx.session, None)

    def history(self, job, owner):
        with closing(connect(self.path)) as db:
            rows = db.execute('SELECT step,action,result FROM rpc WHERE job=? AND owner=? '
                              'AND result IS NOT NULL ORDER BY step', (job, owner))
            return [dict(step_id=s, agent=ROUTES[a], action=a, status='DONE', payload=json.loads(r))
                    for s, a, r in rows]
