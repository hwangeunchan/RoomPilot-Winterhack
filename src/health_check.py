"""One ACP health check per approved provider. Pause RoomPilot 10's normal receiver first.

Only the public RoomPilot-book address is sent. No arbitrary prompts, recurring
monitoring, subscription, payment, forwarding or storage of provider prose.
"""
import argparse
import json
import os
from pathlib import Path
import re
import time
from uuid import UUID, uuid4

import requests
from uagents.mailbox import MailboxClient
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement, ChatMessage, EndSessionContent, StartSessionContent, TextContent,
)
from uagents_core.envelope import Envelope
from uagents_core.identity import Identity
from uagents_core.models import Model

from .contracts import ROOT, utc
from .exchange import ACK, ACP, AV, TEXT, Pilot, Stop, check, read, save


BOOK_ADDRESS = 'agent1q034wllseu8mr0zkcz898n5078c38hsvp3t5gstlhu8rx3adcawlwsvg888'
SENDER = 'agent1qvtms06f70qvpk4y4gry9h7syza602tdxmt7khc8w2y88tng8aus5cxz2ys'
CHECKS = {
    'scout': Pilot('Kingmaker Scout', 'jermainedizzle',
                   'agent1q0rwsymt92s4dtppes5a3rjt6hdxv3ymcsu64ppst307lnrp5an5g8tp5xd', BOOK_ADDRESS),
    'pulse': Pilot('Pulse', 'dkonai',
                   'agent1q0cmt4sdejy0l5hdgp8q6k6xnl5fr7n6gzrqgztjalz76edda4uj53288xf', BOOK_ADDRESS),
}
ENDPOINTS = {'scout': AV.proxy_endpoint, 'pulse': AV.mailbox_endpoint}


def endpoint(http, key):
    """Resolve only through the Agentverse Almanac and pin official HTTPS transports."""
    address = CHECKS[key].address
    info = read(http, 'GET', AV.almanac_api + '/agents/' + address)
    protocols = {v.removeprefix('proto:') for v in info['protocols']}
    urls = {e['url'] for e in info['endpoints']}
    if (info.get('status') == 'active' and info.get('address', address) == address
            and ACP.removeprefix('proto:') in protocols and ENDPOINTS[key] in urls):
        return ENDPOINTS[key]
    raise Stop('CHECK_REGISTRATION')


def envelope(identity, key, session, msg):
    if identity.address != SENDER:
        raise Stop('WRONG_SENDER')
    if type(msg) is ChatMessage:
        if msg.content != [TextContent(text=BOOK_ADDRESS)]:
            raise Stop('ADDRESS_ONLY')
    elif type(msg) is not ChatAcknowledgement or msg.metadata is not None:
        raise Stop('DISALLOWED_MESSAGE')
    env = Envelope(version=1, sender=SENDER, target=CHECKS[key].address, session=UUID(session),
                   protocol_digest=ACP, schema_digest=Model.build_schema_digest(msg),
                   expires=int(time.time()) + 180)
    env.encode_payload(msg.model_dump_json())
    env.sign(identity)
    return env.model_dump(mode='json')


def receive(raw, key, session):
    if (raw.get('sender') != CHECKS[key].address or raw.get('target') != SENDER
            or raw.get('session') != session):
        return None
    env = Envelope.model_validate(raw)
    if (env.version != 1 or len(env.payload or '') > 100000 or not env.verify()
            or env.expires is not None and env.expires < time.time()):
        raise Stop('INVALID_ENVELOPE')
    if env.schema_digest == ACK:
        return ChatAcknowledgement.model_validate_json(env.decode_payload())
    if env.schema_digest != TEXT:
        raise Stop('UNSUPPORTED_MESSAGE')
    msg = ChatMessage.model_validate_json(env.decode_payload())
    if any(type(c) not in (StartSessionContent, TextContent, EndSessionContent) for c in msg.content):
        raise Stop('UNSUPPORTED_CONTENT')
    return msg


def signals(body):
    """Return fixed labels and bounded numbers only. Never expose returned message text."""
    if len(body) > 16000 or not body.strip():
        raise Stop('INVALID_LENGTH')
    if re.search(r'(?i)\b(?:checkout|wallet|seed phrase|api[_ -]?key|private key|payment required|'
                 r'approval|approve|quote|approval_id|quote_id|bearer|password|AP[a-f0-9]{20}|'
                 r'[QRB][a-f0-9]{20})\b|승인|견적', body):
        raise Stop('RESTRICTED_REPLY')
    result = {}
    if BOOK_ADDRESS in body:
        result['target_echoed'] = True
    lines = [re.sub(r'[*_`#]', '', line).strip() for line in body.lower().splitlines()]
    statuses = set()
    for line in lines:
        status = re.search(r'\b(?:status|health|agent|state|verdict|result)\s*[:=–-]?\s*'
                           r'[^a-z0-9]{0,6}(online|offline|active|inactive|healthy|unhealthy|'
                           r'responsive|unresponsive|reachable|unreachable|degraded|up|down)\b', line)
        if status:
            statuses.add(status[1])
        metric = re.search(r'\b(?:latency|response time|rtt|round trip)\s*[:=–-]?\s*'
                           r'(\d{1,5}(?:\.\d{1,3})?)\s*(ms|s|seconds?)\b', line)
        if metric:
            ms = round(float(metric[1]) * (1 if metric[2] == 'ms' else 1000))
            if 0 <= ms <= 180000:
                result['latency_ms'] = ms
        score = re.search(r'\b(?:score|rating|health|uptime|reliability)\s*[:=–-]?\s*'
                          r'(\d{1,3}(?:\.\d{1,2})?)\s*(?:/\s*100\b|%)', line)
        if score and float(score[1]) <= 100:
            result['uptime_percent' if 'uptime' in score[0] else 'score_percent'] = float(score[1])
        for label in ('registered', 'verified', 'online', 'reachable', 'active'):
            flag = re.search(r'\b' + label + r'\s*[:=]\s*(true|yes|false|no)\b', line)
            if flag:
                result[label] = flag[1] in ('true', 'yes')
    if len(statuses) == 1:
        result['reported_status'] = statuses.pop()
    return result


def write_summary(folder, states):
    """Persist only bounded trial states, never responses or chat identifiers."""
    allowed = {'ACKNOWLEDGED', 'ALREADY_RECEIVED', 'AWAITING', 'DELIVERY_UNKNOWN',
               'FILTERED_REPLY', 'REPLY_ONLY', 'RESULT', 'SUBMITTED'}
    if set(states) - set(CHECKS) or set(states.values()) - allowed:
        raise Stop('BAD_STATUS')
    save(folder / 'summary.json', dict(recorded_at=utc(), target=BOOK_ADDRESS, states=states))


def run(http, identity, folder, *, send=False, wait=55):
    if identity.address != SENDER:
        raise Stop('WRONG_SENDER')
    folder.mkdir(mode=0o700, exist_ok=True, parents=True)
    inbox = f'{AV.agents_api}/{SENDER}/mailbox'
    check(http, SENDER, AV.mailbox_endpoint)
    check(http, BOOK_ADDRESS, AV.mailbox_endpoint)
    urls = {key: endpoint(http, key) for key in CHECKS}
    print('Registrations verified', {k: 'proxy' if v == AV.proxy_endpoint else 'mailbox' for k,v in urls.items()},
          flush=True)
    auth = {'Authorization': 'Agent ' + MailboxClient(identity, AV).attestation}
    read(http, 'GET', inbox, headers=auth)
    active, states, handled = {}, {}, set()
    for key, peer in CHECKS.items():
        journal = folder / f'.{key}-session'
        if (folder / f'{key}.json').exists():
            states[key] = 'ALREADY_RECEIVED'
            continue
        if journal.exists():
            info = json.loads(journal.read_text())
            if info['peer'] != peer.address or info['target'] != BOOK_ADDRESS or info['sender'] != SENDER:
                raise Stop('JOURNAL_MISMATCH')
            states[key] = 'AWAITING'
        elif send:
            msg = ChatMessage(content=[TextContent(text=BOOK_ADDRESS)])
            info = dict(session=str(uuid4()), message=str(msg.msg_id), sender=SENDER,
                        peer=peer.address, target=BOOK_ADDRESS)
            payload = envelope(identity, key, info['session'], msg)
            with journal.open('x') as handle:
                json.dump(info, handle)
            try:
                read(http, 'POST', urls[key], payload=payload)
                states[key] = 'SUBMITTED'
            except (Stop, requests.RequestException) as exc:
                print(key, str(exc) if isinstance(exc, Stop) else 'NETWORK_ERROR', flush=True)
                states[key] = 'DELIVERY_UNKNOWN'
            print(key, states[key], flush=True)
        else:
            continue
        active[key] = info
    until = time.monotonic() + wait
    while active and time.monotonic() < until:
        for record in read(http, 'GET', inbox, headers=auth):
            raw = record['envelope']
            key = next((k for k, v in active.items() if v['peer'] == raw.get('sender')
                        and v['session'] == raw.get('session')), None)
            if not key:
                continue
            info = active[key]
            try:
                uid = str(UUID(record['uuid']))
                if uid in handled:
                    continue
                handled.add(uid)
                reply = receive(raw, key, info['session'])
                if isinstance(reply, ChatAcknowledgement):
                    if str(reply.acknowledged_msg_id) != info['message']:
                        continue
                    states[key] = 'ACKNOWLEDGED'
                elif isinstance(reply, ChatMessage):
                    ack = ChatAcknowledgement(acknowledged_msg_id=reply.msg_id)
                    read(http, 'POST', urls[key], payload=envelope(identity, key, info['session'], ack))
                    if reply.text().strip():
                        try:
                            safe = signals(reply.text())
                        except Stop:
                            states[key] = 'FILTERED_REPLY'
                            print(key, states[key], flush=True)
                            active.pop(key)
                            read(http, 'DELETE', inbox + '/' + uid, headers=auth)
                            continue
                        peer = CHECKS[key]
                        status = 'RESULT' if set(safe) - {'target_echoed'} else 'REPLY_ONLY'
                        save(folder / f'{key}.json', dict(name=peer.name, creator=peer.creator,
                             address=peer.address, target=BOOK_ADDRESS, received_at=utc(),
                             status=status, signals=safe))
                        states[key] = status
                        print(key, status, safe, flush=True)
                        active.pop(key)
                else:
                    continue
                read(http, 'DELETE', inbox + '/' + uid, headers=auth)
            except Stop as exc:
                print(key, str(exc), flush=True)
            except Exception as exc:
                print(key, type(exc).__name__, flush=True)
        if active:
            time.sleep(1.2)
    write_summary(folder, states)
    return states


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--send', action='store_true')
    mode.add_argument('--collect', action='store_true')
    parser.add_argument('--wait', type=int, default=55)
    args = parser.parse_args()
    os.umask(0o077)
    from .config import identities, settings
    cfg = settings()
    data = Path(cfg.get('DATA_DIR', ROOT / 'data'))
    if not (data / 'seeds.json').is_file():
        raise Stop('EXISTING_IDENTITY_REQUIRED')
    identity = Identity.from_seed(identities(cfg, data)['10'], 0)
    with requests.Session() as http:
        http.trust_env = False
        states = run(http, identity, data / 'health', send=args.send, wait=max(1, min(args.wait, 90)))
    print('Checks', states)
    return 0 if len(states) == 2 and all(v in ('RESULT', 'ALREADY_RECEIVED') for v in states.values()) else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Stop as exc:
        print('Checks paused', str(exc))
        raise SystemExit(1)
    except Exception as exc:
        print('Checks failed', type(exc).__name__)
        raise SystemExit(1)
