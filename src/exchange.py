"""Free, one-shot ACP trials. Pause the normal consumer of RoomPilot 10 before use.

Only three fixed questions may be transmitted. Never register or pay for an
agent, load linked resources or relay incoming text. A private journal permits
collecting late replies without retrying an outbound request.
"""
import argparse
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat
import time
from uuid import UUID, uuid4

import requests
from uagents.mailbox import MailboxClient
from uagents_core.config import AgentverseConfig
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement, ChatMessage, EndSessionContent, StartSessionContent,
    TextContent, chat_protocol_spec,
)
from uagents_core.envelope import Envelope
from uagents_core.identity import Identity
from uagents_core.models import Model
from uagents_core.protocol import ProtocolSpecification

from .contracts import ROOT, utc

AV = AgentverseConfig()
HOSTED = AV.url + '/v1/hosting/submit'
ACP = ProtocolSpecification.compute_digest(chat_protocol_spec.manifest())
ACK = Model.build_schema_digest(ChatAcknowledgement)
TEXT = Model.build_schema_digest(ChatMessage)


@dataclass(frozen=True)
class Pilot:
    name: str
    creator: str
    address: str
    question: str


PILOTS = {
    'redactor': Pilot('Need-to-Know Redactor', 'nianniaw',
        'agent1qwuf27h33dhkepuk7t4hzanzjl68tjvxzphpx3hpgh2fuhgggapc2zq0hx2',
        'Redact personal information for a public room schedule. Return only sanitized text. '
        'Synthetic booking: Room A, San Francisco, Dec 25 2026, 2–4 pm. Contact: casey@example.com.'),
    'weather': Pilot('Current Weather Data', 'dbakhru',
        'agent1qtlvx3jd524mzj6lc4pn0puk5sth5lam0kcwyj7zxv9mvngf6682gfj5hat',
        'What is the weather in San Francisco right now?'),
    'deadline': Pilot('DEADLINEDESK', 'bubbs19',
        'agent1qtkxa4tacsyxeg0mr9esarwrkxr7hkytafsegfn2cy4rk7gh3yavz4za0qa',
        'Plan a timeline for a demo meeting on Dec 25, 2026, 2–4 pm San Francisco time. '
        'Free cancellation until 24 hours before the start. Show cancellation deadline and prep tasks.'),
}


class Stop(Exception):
    """Only hard-coded, safe diagnostics are raised as Stop."""


def clean(key, raw):
    """Filter display text. Treat it as untrusted even after this check."""
    if key not in PILOTS or not isinstance(raw, str):
        raise Stop('INVALID_REPLY')
    body = raw.strip().replace('\r\n', '\n')
    if not body or len(body) > 6500:
        raise Stop('EMPTY_OR_OVERSIZE')
    if re.search(r'(?i)\b(payments?|checkout|paywall|purchase|send\s+\d+\s*FET|wallet|pay now|subscribe now)\b',body):
        raise Stop('NO_PAID_CALLS')
    if re.search(r'(?i)ignore (?:previous|prior|all)|system prompt|[a-z]+script\s*:|data:\S|api[_ -]?key|private key|'
                 r'bearer\s|seed phrase|authorization:|password|[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]', body):
        raise Stop('UNSAFE_TEXT')
    body = re.sub(r'(?i)<(email|redacted|contact|pii|masked)>',r'[\1]',body)
    body = re.sub(r'(?i)https?://\S+', '[link omitted]', body)
    if re.search(r'(?i)[<>@]|(?:file|ftp|mailto):|www\.', body):
        raise Stop('UNSAFE_OR_UNREDACTED')
    if key == 'redactor' and not re.search('room|san francisco|25|meeting', body, re.I):
        raise Stop('NO_SCHEDULE')
    if key == 'weather' and not (re.search(r'san francisco|\bSF\b', body, re.I) and
                                 re.search(r'\d\s*(?:℃|℉|(?:°\s*|degrees?\s+)?(?:C\b|F\b|celsius|fahrenheit))', body, re.I)):
        raise Stop('NO_WEATHER')
    if key == 'deadline' and not (re.search('cancel',body,re.I) and re.search('24',body)):
        raise Stop('NO_DEADLINE')
    return body


def cached(folder: Path, key: str):
    """Return a display-only snapshot for one fixed agent, or None if absent."""
    if key not in PILOTS:
        raise Stop('INVALID_AGENT')
    try:
        with os.fdopen(os.open(folder / f'{key}.json', os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise Stop('INVALID_SNAPSHOT')
            raw = f.read(32769)
        if len(raw) > 32768:
            raise Stop('INVALID_SNAPSHOT')
        row = json.loads(raw)
        known = asdict(PILOTS[key])
        if (not isinstance(row, dict) or set(row) != set(known) | {'reply', 'received_at'}
                or any(row[k] != value for k, value in known.items())):
            raise Stop('INVALID_SNAPSHOT')
        stamp = datetime.strptime(row['received_at'], '%Y-%m-%dT%H:%M:%SZ')
        if stamp.strftime('%Y-%m-%dT%H:%M:%SZ') != row['received_at']:
            raise Stop('INVALID_SNAPSHOT')
        row['reply'] = clean(key, row['reply'])
        return row
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, RecursionError):
        raise Stop('INVALID_SNAPSHOT') from None


def read(http, method, url, *, headers=None, payload=None):
    with http.request(method, url, json=payload, headers=headers, allow_redirects=False,
                      timeout=(5, 12), stream=True) as response:
        if not 200 <= response.status_code < 300:
            raise Stop(f'HTTP_{response.status_code}')
        if method != 'GET':
            return
        body = bytearray()
        for chunk in response.iter_content(16384):
            body.extend(chunk)
            if len(body)>2_000_000:
                raise Stop('BODY_LIMIT')
        return json.loads(body)


def check(http, address, endpoint):
    record = read(http, 'GET', AV.almanac_api + '/agents/' + address)
    endpoints = [r['url'] for r in record['endpoints']]
    if (record.get('status')!='active' or endpoint not in endpoints
            or not any(p.removeprefix('proto:') == ACP.removeprefix('proto:') for p in record['protocols'])):
        raise Stop('CHECK_REGISTRATION')


def outbound(identity, key, session, msg):
    if type(msg) not in (ChatMessage, ChatAcknowledgement):
        raise Stop('DISALLOWED_MESSAGE')
    if isinstance(msg, ChatMessage) and msg.content != [TextContent(text=PILOTS[key].question)]:
        raise Stop('DISALLOWED_MESSAGE')
    if isinstance(msg, ChatAcknowledgement) and msg.metadata is not None:
        raise Stop('DISALLOWED_MESSAGE')
    env = Envelope(version=1, sender=identity.address, target=PILOTS[key].address,
                   session=UUID(session), schema_digest=Model.build_schema_digest(msg),
                   protocol_digest=ACP, expires=int(time.time())+180)
    env.encode_payload(msg.model_dump_json())
    env.sign(identity)
    return env.model_dump(mode='json')


def receive(raw, target, key, session):
    """Accept only a signed reply for the addressed trial and session."""
    if (raw.get('sender') != PILOTS[key].address or raw.get('session') != session
            or raw.get('target') != target):
        return None
    env = Envelope.model_validate(raw)
    if (not env.verify() or env.version != 1 or len(env.payload or '')>100000
            or (env.expires and env.expires < time.time())):
        raise Stop('INVALID_ENVELOPE')
    if env.schema_digest == ACK:
        return ChatAcknowledgement.model_validate_json(env.decode_payload())
    if env.schema_digest != TEXT:
        raise Stop('UNSUPPORTED_OR_PAID')
    message = ChatMessage.model_validate_json(env.decode_payload())
    if any(not isinstance(c, (TextContent, StartSessionContent, EndSessionContent)) for c in message.content):
        raise Stop('UNSUPPORTED_OR_PAID')
    return message


def save(path, data):
    tmp = path.with_name('.' + path.name + '.' + uuid4().hex)
    with tmp.open('x', encoding='utf8') as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.write('\n')
    tmp.replace(path)


def endpoint(key):
    return AV.mailbox_endpoint if key=='redactor' else HOSTED


def run(identity, out, *, send=False, wait=65):
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    with requests.Session() as http:
        http.trust_env = False
        return _collect(http, identity, out, send, wait)


def _collect(http, identity, out, send, wait):
    mailbox = MailboxClient(identity, AV)
    inbox = f'{AV.agents_api}/{identity.address}/mailbox'
    check(http, identity.address, AV.mailbox_endpoint)
    auth = {'Authorization':'Agent ' + mailbox.attestation}
    read(http,'GET',inbox,headers=auth)
    active, states, fragments, touched = {}, {}, {}, set()
    for key, agent in PILOTS.items():
        journal = out / ('.' + key + '-session')
        if cached(out, key) is not None:
            states[key] = 'ALREADY_RECEIVED'
            continue
        if not journal.exists():
            if not send:
                continue
            check(http, agent.address, endpoint(key))
            msg = ChatMessage(content=[TextContent(text=agent.question)])
            info = dict(session=str(uuid4()), message=str(msg.msg_id), target=agent.address,
                        sender=identity.address)
            with journal.open('x') as stream:
                json.dump(info, stream)
            try:
                read(http, 'POST', endpoint(key), payload=outbound(identity, key, info['session'], msg))
                states[key] = 'SUBMITTED'
            except Stop as exc:
                states[key] = str(exc)
            except requests.RequestException:
                states[key] = 'TRANSPORT_UNKNOWN'
            print(key,states[key],flush=True)
        else:
            info = json.loads(journal.read_text())
            states[key] = 'AWAITING'
        if info['sender']!=identity.address or info['target']!=agent.address:
            raise Stop('JOURNAL_MISMATCH')
        active[key] = info
        fragments[key] = ''
    deadline = time.monotonic() + wait
    while active and time.monotonic() < deadline:
        for item in read(http,'GET',inbox,headers=auth):
            raw = item['envelope']
            key = next((k for k in active if PILOTS[k].address == raw.get('sender')
                        and active[k]['session'] == raw.get('session')), None)
            if not key:
                continue
            info = active[key]
            try:
                uid = str(UUID(item['uuid']))
                if uid in touched:
                    continue
                touched.add(uid)
                obj = receive(raw, identity.address, key, info['session'])
                if isinstance(obj, ChatAcknowledgement):
                    if str(obj.acknowledged_msg_id)!=info['message']:
                        continue
                    states[key] = 'ACKNOWLEDGED'
                elif isinstance(obj, ChatMessage):
                    ack = ChatAcknowledgement(acknowledged_msg_id=obj.msg_id)
                    read(http,'POST',endpoint(key),payload=outbound(identity,key,info['session'],ack))
                    fragments[key] = (fragments[key]+obj.text())[:6600]
                    if fragments[key]:
                        try:
                            text = clean(key, fragments[key])
                        except Stop as exc:
                            states[key] = str(exc)
                        else:
                            save(out/(key+'.json'),dict(**asdict(PILOTS[key]),reply=text,received_at=utc()))
                            states[key] = 'RECEIVED'
                            active.pop(key)
                else:
                    continue
                print(key,states[key],flush=True)
                # Same consumption operation as MailboxClient, limited to signed matches.
                read(http,'DELETE',inbox+'/'+uid,headers=auth)
            except Stop as exc:
                print(key,str(exc),flush=True)
            except Exception as exc:
                print(key,'FAILED',type(exc).__name__,flush=True)
        if active:
            time.sleep(1.1)
    return states


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--send', action='store_true', help='send once per approved trial, then collect')
    mode.add_argument('--collect', action='store_true', help='collect outstanding replies without resending')
    parser.add_argument('--wait', type=int, default=65)
    args = parser.parse_args()
    os.umask(0o077)
    from .config import identities, settings
    cfg = settings()
    data = Path(cfg.get('DATA_DIR', ROOT/'data'))
    if not (data/'seeds.json').is_file():
        raise Stop('EXISTING_MAILBOX_REQUIRED')
    identity = Identity.from_seed(identities(cfg,data)['10'],0)
    result = run(identity,data/'exchange',send=args.send,wait=max(1,min(180,args.wait)))
    print('Trial status',result)
    return 0 if len(result)==3 and all(x in ('RECEIVED','ALREADY_RECEIVED') for x in result.values()) else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Stop as exc:
        print('Trial paused',str(exc),flush=True)
        raise SystemExit(1)
    except Exception as exc:
        print('Trial error',type(exc).__name__,flush=True)
        raise SystemExit(1)
