"""Read-only imports from participant-provided files. No downloads or purchases."""
from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft202012Validator

from .contracts import SCHEMA


_LIMIT = 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_VALIDATORS = {
    kind: Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": f"#/$defs/{schema}"})
    for kind, schema in (
        ("rooms", "search_output"),
        ("calendar", "schedule_input"),
        ("document", "summarize_input"),
    )
}


def _reject_number(value):
    # Costs, capacities and durations all use strict integers.
    raise ValueError("INVALID_PARTNER")


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("INVALID_PARTNER")
    return result


def _stamp(value: str) -> datetime:
    # The v1 schema enforces the UTC wire shape. Also reject nonexistent dates.
    if not value.endswith("Z"):
        raise ValueError("INVALID_PARTNER")
    return datetime.fromisoformat(value)


def _window(slot: dict) -> datetime:
    start = _stamp(slot["start"])
    if start >= _stamp(slot["end"]):
        raise ValueError("INVALID_PARTNER")
    return start


def _source(value: str):
    # Sources are displayed as citations only. Never use as a path or fetch URL.
    if not value.strip() or re.search(r"[\x00-\x1f<>]", value):
        raise ValueError("INVALID_PARTNER")
    if re.match(r"(?i)^\s*(?:javascript|data|vbscript|file)\s*:", value):
        raise ValueError("INVALID_PARTNER")


def _decode(data: bytes) -> dict:
    raw = json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                     parse_float=_reject_number, parse_constant=_reject_number)
    if type(raw) is not dict or set(raw) != {"kind", "creator", "asset_id", "payload"}:
        raise ValueError("INVALID_PARTNER")
    for metadata in (raw["creator"], raw["asset_id"]):
        if (not isinstance(metadata, str) or not 1 <= len(metadata) <= 160
                or metadata != metadata.strip()
                or re.search(r"[\x00-\x1f\x7f-\x9f<>\u202a-\u202e\u2066-\u2069]", metadata)):
            raise ValueError("INVALID_PARTNER")
    kind, payload = raw["kind"], raw["payload"]
    if kind not in _VALIDATORS or not _VALIDATORS[kind].is_valid(payload):
        raise ValueError("INVALID_PARTNER")
    # Reject escaped unmatched surrogates before metadata crosses a UTF-8 boundary.
    json.dumps(raw, ensure_ascii=False).encode("utf-8")
    if kind == "rooms":
        for c in payload["candidates"]:
            _source(c["source"])
            if _stamp(c["checked_at"]) > _window(c["slot"]):
                raise ValueError("INVALID_PARTNER")
    elif kind == "calendar":
        ZoneInfo(payload["zone"])
        for calendar in payload["free"]:
            for slot in calendar:
                _window(slot)
    else:
        _source(payload["source"])
        if not payload["text"].strip():
            raise ValueError("INVALID_PARTNER")
    return raw


class Partners:
    """Read valid JSON assets directly under a trusted local directory on POSIX."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)

    def get(self, id: str) -> dict:
        if not isinstance(id, str) or not _ID.fullmatch(id):
            raise ValueError("INVALID_PARTNER")
        try:
            root = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                # Open relative to the pinned directory. Do not follow links or wait on pipes.
                fd = os.open(id + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
                with os.fdopen(fd, "rb") as stream:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _LIMIT:
                        raise ValueError("INVALID_PARTNER")
                    data = stream.read(_LIMIT + 1)
            finally:
                os.close(root)
            if len(data) > _LIMIT:
                raise ValueError("INVALID_PARTNER")
            return {"id": id, **_decode(data)}
        except FileNotFoundError:
            raise ValueError("PARTNER_NOT_FOUND") from None
        except (OSError, TypeError, ValueError, RecursionError, ZoneInfoNotFoundError):
            raise ValueError("INVALID_PARTNER") from None

    def list(self) -> list[dict]:
        result = []
        try:
            root = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                names = sorted(os.listdir(root))
            finally:
                os.close(root)
        except OSError:
            return []
        for name in names:
            if name.endswith(".json"):
                try:
                    asset = self.get(name[:-5])
                except ValueError:
                    continue
                result.append({k: asset[k] for k in ("id", "kind", "creator", "asset_id")})
        return result
