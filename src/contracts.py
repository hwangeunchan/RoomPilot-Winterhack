"""The wire protocol shared by all RoomPilot uAgents."""
import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from jsonschema import Draft202012Validator
from uagents import Model

ROOT = Path(__file__).resolve().parents[1]
ZONE = ZoneInfo('America/Los_Angeles')
SCHEMA = json.loads((ROOT / 'docs/contracts.schema.json').read_text())
VALIDATOR = Draft202012Validator(SCHEMA)
AGENTS = {
    '01': ('협상', 'negotiate'), '02': ('검색', 'search'),
    '03': ('비교', 'compare'), '04': ('일정', 'schedule'),
    '05': ('예약', 'book.prepare'), '06': ('번역', 'translate'),
    '07': ('요약', 'summarize'), '08': ('예산', 'budget.check'),
    '09': ('알림', 'notify.subscribe'), '10': ('검증', 'verify'),
}
ROUTES = {a: SCHEMA['$defs'][a.replace('.', '_') + '_input']['title'][:2]
          for a in SCHEMA['$defs']['TaskRequest']['properties']['action']['enum']}
SAMPLES = json.loads((ROOT / 'docs/sample-run.json').read_text())


class TaskRequest(Model):
    version: str
    job_id: str
    step_id: str
    action: str
    deadline: str
    payload: dict


class TaskResult(Model):
    version: str
    job_id: str
    step_id: str
    action: str
    status: str
    payload: dict


def uid(prefix):
    return prefix + secrets.token_hex(10)


def utc(dt=None):
    return (dt or datetime.now(UTC)).astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def after(seconds):
    return utc(datetime.now(UTC) + timedelta(seconds=seconds))


def _check(obj):
    # JSON Schema accepts integral floats. Currency and duration here require raw ints.
    if isinstance(obj, float):
        raise ValueError('INVALID_NUMBER')
    if isinstance(obj, list):
        for v in obj:
            _check(v)
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ('start', 'end', 'expires_at', 'checked_at', 'deadline'):
                try:
                    datetime.fromisoformat(v)
                except (TypeError, ValueError):
                    raise ValueError('INVALID_TIME') from None
            _check(v)
        if 'start' in obj and 'end' in obj and obj['start'] >= obj['end']:
            raise ValueError('INVALID_TIME')


def validate(data):
    if not VALIDATOR.is_valid(data):
        raise ValueError('INVALID_SCHEMA')
    _check(data)
    if 'deadline' in data and data['deadline'] <= utc():
        raise ValueError('EXPIRED')
    return data


def example(action):
    """Roll the example calendar forward in Pacific time, including DST boundaries."""
    now = datetime.now(ZONE)
    friday = now + timedelta(days=(4 - now.weekday()) % 7 or 7)
    reference = datetime(2027, 1, 8, 14, tzinfo=ZONE)
    start = friday.replace(hour=14, minute=0, second=0, microsecond=0)
    anchor = datetime.fromisoformat(SAMPLES['clock'])
    payload = next(row['request']['payload'] for row in SAMPLES['trace']
                   if row['request']['action'] == action)

    def shift(value, key=None):
        if isinstance(value, dict):
            return {k: shift(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [shift(v) for v in value]
        if key in ('start', 'end'):
            return utc(start + (datetime.fromisoformat(value).astimezone(ZONE) - reference))
        if key in ('checked_at', 'expires_at'):
            return utc(now + (datetime.fromisoformat(value) - anchor))
        if key == 'text':
            return value.replace('2027-01-08', start.date().isoformat()).replace(' PST', ' ' + start.tzname())
        return value

    result = shift(payload)
    if action in ('book.prepare', 'verify'):
        result['quote']['quote_id'] = uid('Q')
    if action == 'verify':
        result['evidence'] = ['demo://quotes/' + result['quote']['quote_id']]
    return result
