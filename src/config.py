"""Local secrets are generated once, never serialized into the public demo."""
import json
import os
import secrets
from pathlib import Path

from .contracts import AGENTS, ROOT


def settings():
    values = {}
    env = ROOT / '.env'
    if env.exists():
        for line in env.read_text().splitlines():
            if line.strip() and not line.lstrip().startswith('#') and '=' in line:
                key, val = line.split('=', 1)
                values[key.strip()] = val.strip().strip('"').strip("'")
    values.update(os.environ)
    if values.get('PROVIDER_MODE', 'demo') != 'demo':
        raise ValueError('Only the demo provider is supported.')
    return values


def identities(cfg, directory: Path):
    directory.mkdir(exist_ok=True, parents=True, mode=0o700)
    file = directory / 'seeds.json'
    if not file.exists():
        data = {i: secrets.token_hex(32) for i in AGENTS}
        with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
            json.dump(data, f)
    data = json.loads(file.read_text())
    seeds = {i: cfg.get('AGENT_SEED_' + i) or data[i] for i in AGENTS}
    if len(set(seeds.values())) != len(AGENTS) or any(len(s) < 32 for s in seeds.values()):
        raise ValueError('Check the ten distinct agent seeds (32+ characters).')
    return seeds
