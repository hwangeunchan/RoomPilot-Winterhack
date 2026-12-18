"""Local advisory information only. Never pass remote text to the booking agents."""
from datetime import datetime, timedelta
from pathlib import Path
import re

from .contracts import ZONE
from .exchange import PILOTS, Stop, cached
from .health_check import CHECKS


# Public project record from the official SUBLET form. Update this date and the
# relevant (status, confirmed credits) entry only after a seller accepts.
SUBLET_AS_OF_KST = '2026-12-19'
SUBLET_STATUS = {
    'redactor': ('acquired', 5),
    'weather': ('pending', None),
    'deadline': ('pending', None),
    'scout': ('acquired', 0),
    'pulse': ('pending', None),
}

# Manually transcribed from the purchased Scout's public standings on Dec 18.
# These measurements refer only to the original Winterhack listings.
BOARD_URL = 'https://kingmaker-209671788628.us-central1.run.app/'
BOARD_READ_AT = '2026-12-18T22:34:00Z'
SCORES = {'05': (4230, 70), '01': (8610, 62), '08': (6280, 61)}


def published_check(number):
    if number not in SCORES:
        return None
    latency, score = SCORES[number]
    return dict(source=BOARD_URL, observed=BOARD_READ_AT, latency_ms=latency,
                score=score, slow=latency > 5000)


def scout_summary(number, *, english=False):
    card = published_check(number)
    if not card:
        return ''
    seconds = card['latency_ms'] / 1000
    day = card['observed'][:10]
    if english:
        return (f"Kingmaker Scout · Winterhack listing on {day} · {seconds:.2f}s · "
                f"{card['score']}/100. This is a recorded reply, not live uptime.")
    return (f"Kingmaker Scout · 대회 출품본 {day} 기록 · "
            f"응답 {seconds:.2f}초 · 평가 {card['score']}/100")


# Trial inputs were fixed. Only reuse date-sensitive advice for that exact slot.
_START = datetime(2026, 12, 25, 14, tzinfo=ZONE)
_END = _START + timedelta(hours=2)


def _same_meeting(quote):
    slot = quote['slot']
    return (datetime.fromisoformat(slot['start']) == _START
            and datetime.fromisoformat(slot['end']) == _END)


def _memo(body, quote):
    # Extract only the sanitized schedule. Discard any explanation or other fields.
    memo = re.search(
        r'\bRoom (A),\s*San Francisco,\s*Dec(?:ember)? (25),? (2026),\s*'
        r'(2)\s*[-–]\s*(4) pm[. ]+Contact:\s*\[EMAIL REMOVED\]', body, re.I)
    if not memo or re.search(r'casey|example\.com', body, re.I):
        return None
    room, day, year, start, end = memo.groups()
    exact = quote['resource_id'] == room.upper() and _same_meeting(quote)
    title = '공유용 일정' if exact else '공유용 일정 예시'
    return title, (f'샌프란시스코 회의실 {room.upper()} · {year}-12-{day} '
                   f'{int(start)+12}:00–{int(end)+12}:00 PST · 이메일 삭제')


def _weather(body, stamp):
    # Never mistake wind bearing or dew point for the observed air temperature.
    temperatures = re.findall(r'\btemperature\s*:?\s*(-?\d{1,2}(?:\.\d)?)\s*°?\s*C\b', body, re.I)
    if len(temperatures) != 1 or not -40 <= float(temperatures[0]) <= 55:
        return None
    sky = ', 구름 많음' if re.search(r'\bbroken clouds\b', body, re.I) else ''
    location = ('샌프란시스코 인근 오클랜드(KOAK)' if re.search(r'\bKOAK\b', body, re.I)
                else '샌프란시스코 일대')
    received = datetime.fromisoformat(stamp)
    return '날씨 기록', (f'{received:%Y-%m-%d %H:%M} UTC 수신 · {location} '
                         f'{temperatures[0]}°C{sky}. 방문 전에 예보를 다시 확인하세요.')


def _deadline(body, quote):
    if (not _same_meeting(quote)
            or quote['cancel_terms'] != 'Free cancellation until 24 hours before start.'):
        return None
    # Only accept an unambiguous, explicitly zoned deadline matching the trial
    # date and quote. A generic "24 hours" in an unrelated task is insufficient.
    candidates = [line.strip(' \t*-') for line in body.splitlines() if 'cancel' in line.lower()]
    if len(candidates) != 1 or not re.fullmatch(
            r'(?:(?:free )?cancellation deadline:|cancel by)\s*'
            r'Dec(?:ember)? 24,? 2026,? (?:at )?(?:2(?::00)? pm|14:00) '
            r'(?:PST|San Francisco time)\.?', candidates[0], re.I):
        return None
    deadline = _START - timedelta(hours=24)
    return '무료 취소 마감', f'{deadline:%Y-%m-%d %H:%M %Z} · 회의 시작 24시간 전'


def briefing(folder: Path, state: str, quote: dict | None):
    """Return display-safe fields for consent and confirmation, with no network I/O."""
    if state not in ('AWAITING_APPROVAL', 'CONFIRMED') or not quote or quote['provider_id'] != 'demo':
        return None
    result = dict(mode='trial', as_of_kst=SUBLET_AS_OF_KST, acquisition={}, items=[], pending=[])
    for key, pilot in (PILOTS | CHECKS).items():
        # A trial reply does not establish ownership. A purchase does not establish
        # successful delivery either. Show both records independently.
        status, credits = SUBLET_STATUS[key]
        result['acquisition'][key] = dict(name=pilot.name, creator=pilot.creator, address=pilot.address,
                                          status=status, credits=credits)
        if key in CHECKS:
            if key == 'scout':
                result['acquisition'][key]['board'] = published_check('05')
            continue
        try:
            record = cached(folder, key)
        except Stop:
            record = None
        item = None
        if record:
            body = record['reply']
            if key == 'redactor':
                item = _memo(body, quote)
            elif key == 'weather':
                item = _weather(body, record['received_at'])
            elif key == 'deadline':
                item = _deadline(body, quote)
        if item:
            result['items'].append(dict(
                id=key, name=pilot.name, creator=pilot.creator, address=pilot.address,
                received_at=record['received_at'], title=item[0], text=item[1],
            ))
        else:
            result['pending'].append(key)
    return result
