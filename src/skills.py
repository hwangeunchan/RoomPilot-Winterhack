"""Offline room-market handlers. Inputs and outputs use the v1 JSON contracts."""
from __future__ import annotations

import re
import secrets
from collections import Counter
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _utc(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _date(value: str) -> datetime:
    try:
        if value.endswith("Z"):
            return datetime.fromisoformat(value)
    except ValueError:
        pass
    raise ValueError("INVALID_DATE")


def _window(slot: dict) -> tuple[datetime, datetime]:
    start, end = _date(slot["start"]), _date(slot["end"])
    if start >= end:
        raise ValueError("INVALID_SLOT")
    return start, end


def _schedule(p: dict) -> dict:
    try:
        ZoneInfo(p["zone"])
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError("INVALID_TIMEZONE") from None
    # Merge within each calendar before counting attendees. Contiguous intervals
    # on either side of a DST change still have a well-defined duration in UTC.
    changes = Counter()
    for calendar in p["free"]:
        merged = []
        for start, end in sorted(map(_window, calendar)):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((start, end))
        for start, end in merged:
            changes[start] += 1
            changes[end] -= 1
    if p["buffer_min"] > 5_258_964_960:  # longer than the entire representable calendar
        return {"slots": [], "zone": p["zone"]}
    duration = timedelta(minutes=p["duration_min"])
    padding = timedelta(minutes=p["buffer_min"])
    active, slots = 0, []
    common_start = None
    # One earliest possible meeting per uninterrupted common window.
    for instant, delta in sorted(changes.items()):
        if not delta:
            continue
        if common_start is not None and instant - common_start >= padding + duration:
            first = common_start + padding
            slots.append({"start": _utc(first), "end": _utc(first + duration)})
            if len(slots) == 100:
                break
        active += delta
        common_start = instant if active == len(p["free"]) else None
    return {"slots": slots, "zone": p["zone"]}


_TERMS = "Free cancellation until 24 hours before start."
_ROOMS = {
    "A": dict(capacity=4, base_minor=5500, fee_minor=500, price_unit="hour"),
    "B": dict(capacity=4, base_minor=12000, fee_minor=0, price_unit="stay"),
}


def _listing(room: str) -> dict:
    return dict(provider_id="demo", resource_id=room, currency="USD",
                source=f"demo://rooms/{room}", tax_minor=0, available=True,
                cancel_terms=_TERMS, **_ROOMS[room])


def _search(p: dict) -> dict:
    area = p["area"].lower().replace(" ", "")
    query = p["query"].strip().lower()
    if area not in {"sanfrancisco", "sanfrancisco,ca", "sf", "샌프란시스코", "샌프란"}:
        return {"candidates": []}
    match = re.search(r"(?:\broom|회의실)\s+([a-z])\b|([a-z])실", query)
    if not match and not re.search(r"\b(?:rooms?|meeting|workspace|conference|space)\b|회의|공간", query):
        return {"candidates": []}
    now, seen, candidates = _now(), set(), []
    for slot in p["slots"]:
        key = _window(slot)
        if key in seen or key[0] <= now:
            continue
        seen.add(key)
        for room, data in _ROOMS.items():
            if match and (match[1] or match[2]).upper() != room:
                continue
            if p["people"] <= data["capacity"]:
                candidates.append(dict(**_listing(room), slot=slot.copy(), checked_at=_utc(now)))
                if len(candidates) == min(p["limit"], 100):
                    return {"candidates": candidates}
    return {"candidates": candidates}


def _base(c: dict) -> int:
    start, end = _window(c["slot"])
    if c["price_unit"] == "stay":
        return c["base_minor"]
    seconds = int((end - start).total_seconds())
    amount, remainder = divmod(c["base_minor"] * seconds, 3600)
    if remainder:
        raise ValueError("ROUNDING_POLICY_REQUIRED")
    return amount


def _total(c: dict, base: int) -> int:
    if c["fee_minor"] is None or c["tax_minor"] is None:
        raise ValueError("UNKNOWN_COST")
    total = base + c["fee_minor"] + c["tax_minor"]
    if total > 10**12:
        raise ValueError("AMOUNT_TOO_LARGE")
    return total


def _floor(c: dict) -> int:
    return _base({**c, "base_minor": 4750}) if c["resource_id"] == "A" else _base(c)


def accepts_demo_quote(q: dict) -> bool:
    """Reprice a create request from the demo catalog. Caller enforces expiry."""
    try:
        listing = dict(**_listing(q["resource_id"]), slot=q["slot"])
        fixed = ("provider_id", "capacity", "fee_minor", "tax_minor", "currency", "cancel_terms")
        return (
            all(q[k] == listing[k] for k in fixed)
            and q["refund_minor"] == 0
            and _floor(listing) <= q["base_minor"] <= _base(listing)
            and _total(listing, q["base_minor"]) == q["total_minor"]
        )
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def _cancellation(terms: str) -> tuple[int, int]:
    """Earlier free cancellation cutoffs are less flexible."""
    m = re.fullmatch(r"Free cancellation until (\d{1,5}) hours? before start\.?", terms, re.I)
    if m:
        return (0, int(m[1]))
    if terms.strip().lower().rstrip(".") == "free cancellation":
        return (0, 0)
    return (1, 0)


def _compare(p: dict) -> dict:
    constraints = p["conditions"]
    _window(constraints["slot"])
    ranking, excluded = [], []
    for c in p["candidates"]:
        try:
            if c["slot"] != constraints["slot"]:
                raise ValueError("SLOT_MISMATCH")
            if c["currency"] != constraints["currency"]:
                raise ValueError("CURRENCY_MISMATCH")
            if c["capacity"] < constraints["people"]:
                raise ValueError("INSUFFICIENT_CAPACITY")
            if c["available"] is not True:
                raise ValueError("UNKNOWN_AVAILABILITY" if c["available"] is None else "UNAVAILABLE")
            total = _total(c, _base(c))
        except ValueError as err:
            excluded.append(f"{c['resource_id']}:{err}")
            continue
        eligible = total <= constraints["limit_minor"]
        fields = {"total": total, "cancellation": _cancellation(c["cancel_terms"])}
        key = (not eligible, *(fields[k] for k in p["order"]), c["resource_id"])
        ranking.append((key, dict(resource_id=c["resource_id"], total_minor=total,
                                  eligible=eligible, reason="OK" if eligible else "OVER_LIMIT")))
    ranking.sort(key=lambda item: item[0])
    return {"ranking": [row for _, row in ranking], "excluded": excluded}


def _usd(minor: int) -> str:
    dollars, cents = divmod(minor, 100)
    return f"USD {dollars}" + (f".{cents:02d}" if cents else "")


def _negotiate(p: dict) -> dict:
    c = p["candidate"]
    if c["currency"] != "USD":
        raise ValueError("UNSUPPORTED_CURRENCY")
    if p["target_base_minor"] > p["max_base_minor"]:
        raise ValueError("TARGET_EXCEEDS_CEILING")
    offer = min(p["target_base_minor"], _base(c))
    start, end = _window(c["slot"])
    duration = "for the full two hours" if end - start == timedelta(hours=2) else "for the full stay"
    history = [f"{_usd(offer)} {duration}"]
    room = c["resource_id"]
    if not p["authorization_ref"] or c["provider_id"] != "demo" or room not in _ROOMS:
        return dict(outcome="DRAFT", quote=None, history=history)
    # The simulated seller uses its own price list. Never quote the client's
    # supplied listing without rechecking the advertised terms.
    if any(c[k] != v for k, v in _listing(room).items()):
        raise ValueError("LISTING_CHANGED")
    now = _now()
    if start <= now:
        raise ValueError("SLOT_IN_PAST")
    floor = _floor(c)
    if offer < floor and p["round_limit"] < 2:
        return dict(outcome="DECLINED", quote=None, history=history)
    price = max(offer, floor)
    if price != offer:
        history.append(f"{_usd(price)} {duration} plus {_usd(c['fee_minor'])} fee")
    if price > p["max_base_minor"]:
        return dict(outcome="DECLINED", quote=None, history=history)
    quote = {k: c[k] for k in ("provider_id", "resource_id", "capacity", "currency",
                               "fee_minor", "tax_minor", "cancel_terms")}
    quote.update(quote_id="Q" + secrets.token_hex(8).upper(), slot=c["slot"].copy(),
                 base_minor=price, total_minor=_total(c, price), refund_minor=0,
                 expires_at=_utc(min(now + timedelta(minutes=10), start)))
    return dict(outcome="QUOTED", quote=quote, history=history)


def _verify(p: dict) -> dict:
    expected, q, receipt = p["expected"], p["quote"], p["receipt"]
    _window(q["slot"])
    source = next((s for s in p["evidence"] if s.strip()), None)
    tests = {
        "capacity": q["capacity"] >= expected["people"],
        "slot": q["slot"] == expected["slot"],
        "total_minor": (q["total_minor"] == q["base_minor"] + q["fee_minor"] + q["tax_minor"]
                        and q["total_minor"] <= expected["limit_minor"]),
        "currency": q["currency"] == expected["currency"],
        "cancel_terms": bool(q["cancel_terms"].strip()),
        "resource_id": bool(q["resource_id"]),
        "provider_id": bool(q["provider_id"]),
        # Recovery can be delayed. A receipt must match the original deadline,
        # but an already submitted booking does not require another live quote.
        "expires_at": receipt is not None or _date(q["expires_at"]) > _now(),
    }
    if receipt is not None:
        for field in q:
            tests[field] = tests.get(field, True) and q[field] == receipt[field]
    ok = "PASS" if source else "UNKNOWN"
    checks = [dict(field=k, result=ok if passed else "MISMATCH", source=source or "missing")
              for k, passed in tests.items()]
    return {"verdict": ok if all(tests.values()) else "MISMATCH", "checks": checks}


_AMOUNT = r"(?:USD\s*|\$)[0-9][0-9,]*(?:\.[0-9]{1,2})?"
_NAME = r"[\w.:-]{1,100}"
_CANCEL_EN = r"Free cancellation until (\d+) hours? before start\.?"
_CANCEL_KO = r"(?:이용 시작 )?(\d+)시간 전까지 무료 취소\.?"
_PHRASES = {
    "ko": (
        (_CANCEL_EN, r"이용 시작 \1시간 전까지 무료 취소"),
        (r"Free cancellation\.?", "무료 취소"),
        (r"(?:Non-refundable|No refunds)\.?", "환불 불가"),
        (r"(?:Meeting )?Room (" + _NAME + r")", r"\1 회의실"),
        (r"(" + _AMOUNT + r") fee", r"수수료 \1"),
        (r"(" + _AMOUNT + r") per hour", r"시간당 \1"),
        (r"Total:?\s+(" + _AMOUNT + r")", r"총 \1"),
        (r"Confirmation(?: number)?:?\s+(" + _NAME + r")", r"확인 번호 \1"),
    ),
    "en": (
        (_CANCEL_KO, r"Free cancellation until \1 hours before start."),
        (r"무료 취소\.?", "Free cancellation"),
        (r"환불 불가\.?", "Non-refundable"),
        (r"(" + _NAME + r") 회의실", r"Room \1"),
        (r"수수료 (" + _AMOUNT + r")", r"\1 fee"),
        (r"시간당 (" + _AMOUNT + r")", r"\1 per hour"),
        (r"총 (" + _AMOUNT + r")", r"Total \1"),
        (r"확인 번호 (" + _NAME + r")", r"Confirmation number \1"),
    ),
}


def _language(value: str) -> str:
    return value.strip().lower().split("-")[0]


def _translate(p: dict) -> dict:
    original = p["text"]
    source, target = _language(p["source_lang"]), _language(p["target_lang"])
    if source == "auto":
        source = "ko" if re.search("[가-힣]", original) else "en"
    if source == target:
        return dict(translated_text=original, flags=[])
    if {source, target} != {"ko", "en"}:
        return dict(translated_text=original, flags=["UNSUPPORTED_LANGUAGE"])
    # Only translate complete recognized clauses. Substring replacement could
    # erase a negation, e.g. "No free cancellation until ...".
    parts = re.split(r"(,\s+|[+;\n·]|\.\s+)", original)
    unknown = False
    for i in range(0, len(parts), 2):
        clause = parts[i].strip()
        if not clause or clause in p["preserve"] or re.fullmatch(_AMOUNT, clause):
            continue
        for pattern, replacement in _PHRASES[target]:
            match = re.fullmatch(pattern, clause, re.I)
            if match:
                parts[i] = parts[i].replace(clause, match.expand(replacement), 1)
                break
        else:
            unknown = True
    translated = "".join(parts)
    protected = p["preserve"] + re.findall(r"(?:https?://|demo://)\S+", original)
    if len(translated) > 4000 or any(
        translated.count(t) != original.count(t) for t in protected if t in original
    ) or re.findall(r"\d+", translated) != re.findall(r"\d+", original):
        return dict(translated_text=original, flags=["PRESERVATION_REQUIRED"])
    flags = ["NO_TRANSLATION" if translated == original else "PARTIAL_TRANSLATION"] if unknown else []
    return dict(translated_text=translated, flags=flags)


_RECEIPT = re.compile(
    r"(CONF[\w.:-]{1,96}),\s*(" + _NAME + r"),\s*"
    r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}[-–]\d{2}:\d{2} [A-Z]+),\s*"
    r"(" + _AMOUNT + r")\.?\s*(" + _CANCEL_EN + r")?"
)
_FACTS = {
    "reference": r"\bCONF[\w.:-]+|(?:확인|확정|예약) 번호\s+[\w-]*\d",
    "resource": r"(?i)\broom\s+\w+|\b\w{1,100}실\b|\b\w{1,100} 회의실",
    "time": r"(?<!\d)\d{1,2}:\d{2}\b|\d{1,2}시",
    "total": _AMOUNT,
    "cancellation": r"(?i)\bcancell?ation\b|\bnon-refundable\b|취소|환불",
}


def _has_fact(text: str, fact: str) -> bool:
    return bool(re.search(_FACTS[fact], text)) if fact in _FACTS else fact.casefold() in text.casefold()


def _summarize(p: dict) -> dict:
    text = p["text"].strip()
    if not text:
        raise ValueError("EMPTY_TEXT")
    language = _language(p["language"])
    lines = p["max_lines"]
    facts = list(dict.fromkeys(p["required_facts"]))
    receipt = _RECEIPT.fullmatch(text)
    if receipt and language in {"ko", "en"}:
        ref, room, time, price, terms, hours = receipt.groups()
        if language == "ko":
            cost = f"총 {price}" + (f" · {hours}시간 전까지 무료 취소" if hours else "")
            rows = [f"{room}실 · {time}", cost, f"확정 번호 {ref}"]
        else:
            rows = [f"Room {room} · {time}", f"Total {price}" + (f" · {terms}" if terms else ""),
                    f"Confirmation {ref}"]
        if lines < 3:
            rows[lines-1:] = [" · ".join(rows[lines-1:])]
        summary = "\n".join(rows)
    else:
        # Extractive fallback. Keep original facts and order; an arbitrary
        # free-form document is never promoted to a confirmed booking.
        sentences = re.split(r"(?:\n+|(?<=[.!?])\s+)", text)
        rows = list(dict.fromkeys(s.strip() for s in sentences if s.strip()))
        remaining = set(facts)
        important = set()
        for i, row in enumerate(rows):
            found = {fact for fact in remaining if _has_fact(row, fact)}
            if found:
                important.add(i)
                remaining -= found
            if not remaining or len(important) >= lines:
                break
        order = sorted(important) + [i for i in range(len(rows)) if i not in important]
        summary = "\n".join(rows[i] for i in sorted(order[:lines]))
    if len(summary) > 4000:
        summary = summary[:3999] + "…"
    missing = [fact for fact in facts if not _has_fact(summary, fact)]
    return dict(summary=summary, sources=[p["source"]], missing=missing)


_HANDLERS = {
    "schedule": _schedule, "search": _search, "compare": _compare,
    "negotiate": _negotiate, "verify": _verify, "translate": _translate,
    "summarize": _summarize,
}


def handle(action: str, payload: dict) -> dict:
    """Run a validated skill request; operations here have no external effects."""
    if action not in _HANDLERS:
        raise ValueError("UNKNOWN_ACTION")
    return _HANDLERS[action](payload)
