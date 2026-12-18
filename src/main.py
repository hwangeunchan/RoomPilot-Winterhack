"""RoomPilot. Run python -m src.main for a private loopback demo."""
import argparse
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import web
from uagents import Bureau
from uagents.registration import BatchAlmanacApiRegistrationPolicy

from .analysis_run import analyze
from .asi import TextModel
from .booking_flow import Booking
from .briefing import published_check
from .chat import Chat
from .config import identities, settings
from .contracts import AGENTS, ROOT, example
from .network import Network
from .partners import Partners
from .store import Store

OWNER = web.RequestKey('owner', str)
ERRORS = {
    'EXPIRED': '승인 시간이 지났습니다. 새 견적을 요청해 주세요.',
    'JOB_NOT_FOUND': '이 브라우저 세션에서 찾을 수 없는 요청입니다.',
    'ALREADY_DECIDED': '이미 처리한 요청입니다.',
    'INVALID_APPROVAL': '승인 번호와 견적을 다시 확인해 주세요.',
    'FORBIDDEN_ACTION': '단독 실행할 수 없는 작업입니다.',
    'INVALID_BUDGET': '예산은 1~10,000달러 범위로 입력해 주세요.',
    'INVALID_TIME': '날짜와 시간 범위를 확인해 주세요.',
    'INVALID_TIMEZONE': '올바른 IANA 시간대를 입력해 주세요.',
    'BUDGET_NOT_FOUND': '단독 실행에서는 예산 ID B1을 사용하세요.',
    'INVALID_SCHEMA': '입력 형식을 확인해 주세요. 금액은 센트 단위 정수입니다.',
    'OVER_LIMIT': '예산 한도를 초과했습니다.',
    'TIMEOUT': '응답 시간이 초과되었습니다.',
    'LISTING_CHANGED': '시연 공급자가 제시한 원래 가격과 조건을 사용하세요.',
}


def strict_json(raw):
    def fields(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError('INVALID_SCHEMA')
        return dict(pairs)
    def invalid(_):
        raise ValueError('INVALID_NUMBER')
    obj = json.loads(raw, object_pairs_hook=fields, parse_constant=invalid, parse_float=invalid)
    if not isinstance(obj, dict):
        raise ValueError('INVALID_SCHEMA')
    json.dumps(obj, ensure_ascii=False).encode()
    return obj


def build(cfg, *, public=False, asi=False, mailbox=False):
    data = Path(cfg.get('DATA_DIR', ROOT / 'data'))
    path = Path(cfg.get('DB_PATH', data / 'agents.db'))
    seeds = identities(cfg, data)
    model = TextModel(cfg) if asi else None
    store = Store(path)
    net = Network(seeds, path, store, public=public, model=model, mailbox=mailbox)
    flow = Booking(net, data / 'exchange')
    chat = Chat(flow)
    return flow, chat


async def create_app(cfg, *, asi=False):
    flow, chat = build(cfg, asi=asi)
    net = flow.net
    data = Path(cfg.get('DATA_DIR', ROOT / 'data'))
    partners = Partners(data / 'partners')
    # Sign a random browser identity so dashboards can recover across restarts.
    keypath = data / 'session.key'
    if not keypath.exists():
        with os.fdopen(os.open(keypath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
            f.write(secrets.token_bytes(32))
    secret = keypath.read_bytes()

    def sign(token):
        return hmac.new(secret, token.encode(), 'sha256').hexdigest()

    @web.middleware
    async def session(request, handler):
        if not re.fullmatch(r'(?:127\.0\.0\.1|localhost)(?::\d+)?', request.host):
            raise web.HTTPForbidden()
        if request.headers.get('Origin', 'http://' + request.host) != 'http://' + request.host:
            raise web.HTTPForbidden()
        if request.method == 'POST' and request.content_type != 'application/json':
            raise web.HTTPUnsupportedMediaType()
        token, _, sig = request.cookies.get('rp_session', '').partition('.')
        fresh = not (re.fullmatch('[a-f0-9]{48}', token) and re.fullmatch('[a-f0-9]{64}', sig)
                     and hmac.compare_digest(sign(token), sig))
        if fresh:
            token = secrets.token_hex(24)
        request[OWNER] = hashlib.sha256(token.encode()).hexdigest()
        try:
            response = await handler(request)
        except (ValueError, TimeoutError, RecursionError, TypeError, KeyError) as exc:
            code = str(exc) if isinstance(exc, ValueError) else 'INVALID_SCHEMA'
            if not re.fullmatch(r'[A-Z_]{1,80}', code):
                code = 'INVALID_SCHEMA'
            response = web.json_response({'error': code, 'message': ERRORS.get(code, '요청을 확인해 주세요. ' + code)},
                                         status=404 if code=='JOB_NOT_FOUND' else 400)
        if fresh:
            response.set_cookie('rp_session', token + '.' + sign(token), httponly=True, samesite='Strict',
                                max_age=86400, path='/')
        response.headers.update({
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'",
        })
        return response

    async def static(request):
        return web.FileResponse(ROOT / 'web' / (request.path[1:] or 'index.html'))

    async def agents(request):
        return web.json_response(dict(agents=[
            dict(id=i, name=name, address=net.agents[i].address, action=action, payload=example(action),
                 winterhack_check=published_check(i))
            for i, (name, action) in AGENTS.items()], mode='demo', asi=asi))

    async def job(request):
        return web.json_response(flow.view(request.match_info['job'], request[OWNER]))

    async def assets(request):
        return web.json_response(dict(assets=partners.list()))

    async def execute(request):
        body = strict_json(await request.text())
        owner, op = request[OWNER], request.path[5:]
        fields = {
            'plan': {'limit_minor', 'scenario'}, 'decide': {'job_id', 'approval_id', 'quote_id', 'choice'},
            'recover': {'job_id'}, 'ack': {'job_id'}, 'run': {'action', 'payload'},
            'chat': {'agent', 'text'}, 'partners/run': {'ids', 'limit_minor'},
        }
        if set(body) - fields[op] or ('job_id' in body and not isinstance(body['job_id'], str)):
            raise ValueError('INVALID_SCHEMA')
        match op:
            case 'plan':
                result = await flow.plan(owner, **body)
            case 'decide':
                result = await flow.decide(body['job_id'], owner, body['approval_id'], body['quote_id'], body['choice'])
            case 'recover':
                result = await flow.recover(body['job_id'], owner)
            case 'ack':
                flow.ack(body['job_id'], owner)
                result = dict(ok=True)
            case 'run':
                result = dict(result=await flow.single(owner, body['action'], body['payload']))
            case 'chat':
                result = await chat.ask(owner, body['agent'], body['text'])
            case 'partners/run':
                result = await analyze(net, partners, owner, **body)
        return web.json_response(result)

    async def lifecycle(app):
        net.start()
        try:
            yield
        finally:
            await net.close()
            net.store.close()

    app = web.Application(middlewares=[session], client_max_size=256 * 1024)
    app.cleanup_ctx.append(lifecycle)
    for path in ('/', '/style.css', '/app.js'):
        app.router.add_get(path, static)
    app.router.add_get('/api/agents', agents)
    app.router.add_get('/api/jobs/{job}', job)
    app.router.add_get('/api/partners', assets)
    for op in ('plan', 'decide', 'recover', 'ack', 'run', 'chat', 'partners/run'):
        app.router.add_post('/api/' + op, execute)
    return app


async def public_service(cfg, port, *, mailbox=False):
    endpoint = cfg.get('PUBLIC_ENDPOINT', '')
    url = urlparse(endpoint)
    if not mailbox and (url.scheme != 'https' or not url.hostname or url.path != '/submit'
                        or url.username or url.query or url.fragment):
        sys.exit('PUBLIC_ENDPOINT must be an HTTPS URL ending in /submit')
    if mailbox:
        # Mailbox transport needs outbound connections only. Never publish the web console.
        import uagents.asgi
        uagents.asgi.HOST = '127.0.0.1'
        endpoint = None
    cfg = dict(cfg, DB_PATH=Path(cfg.get('DATA_DIR', ROOT / 'data'))/'public.db')
    flow, _ = build(cfg, public=True, mailbox=mailbox)
    allowed = cfg.get('MAILBOX_AGENTS', ','.join(AGENTS)).split(',') if mailbox else list(AGENTS)
    if not set(allowed).issubset(AGENTS):
        raise ValueError('Check MAILBOX_AGENTS numbers')
    published = []
    for i, member in flow.net.agents.items():
        if i in allowed:
            published.append(member)
        else:
            member.start_message_receivers()
    print('RoomPilot', 'Mailbox' if mailbox else 'HTTPS', len(published), 'published / 10 running', flush=True)
    bureau = Bureau(agents=published, endpoint=endpoint, port=port, network='mainnet',
                    registration_policy=BatchAlmanacApiRegistrationPolicy())
    try:
        await bureau.run_async()
    finally:
        flow.store.close()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description='RoomPilot • 10 Fetch.ai agents')
    parser.add_argument('--port', type=int, help='local web 8765, public Bureau 8000')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--mailbox', action='store_true', help='serve registered Agentverse Mailbox agents')
    modes.add_argument('--public', action='store_true', help='publish ACP manifest and register HTTPS endpoint')
    modes.add_argument('--asi', action='store_true', help='enable ASI:One for standalone translation and summary')
    args = parser.parse_args()
    cfg = settings()
    if args.public or args.mailbox:
        asyncio.run(public_service(cfg, args.port or 8000, mailbox=args.mailbox))
    else:
        web.run_app(create_app(cfg, asi=args.asi), host='127.0.0.1', port=args.port or 8765, access_log=None)


if __name__ == '__main__':
    main()
