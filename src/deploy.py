"""Owner-authorized, one-time Agentverse Mailbox registration and public status checks."""
import argparse
import asyncio
import logging
import os
from pathlib import Path

import requests
from uagents_core.config import AgentverseConfig
from uagents_core.identity import Identity
from uagents_core.utils.registration import (
    AgentverseRegistrationRequest, RegistrationRequestCredentials, register_agent,
)
from .config import identities, settings
from .contracts import ROOT, AGENTS
from .main import build


def query(address, key=None):
    url = AgentverseConfig().agents_api + '/' + address
    if key:
        r = requests.get(url, headers={'Authorization':'Bearer ' + key}, timeout=12)
        meta = r.json() if r.ok else {}
        print('owner', r.status_code, meta.get('name'), 'type',meta.get('agent_type'),
              'public',meta.get('metadata',{}).get('is_public') if meta.get('metadata') else None, flush=True)
    r = requests.get(AgentverseConfig().almanac_api + '/agents/' + address, timeout=12)
    data = r.json() if r.ok else {}
    print('registry',r.status_code,data.get('status'), 'endpoints', [e.get('url') for e in data.get('endpoints',[])],
          'protocols', len(data.get('protocols',[])), flush=True)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['register','check','addresses'])
    parser.add_argument('numbers', nargs='*')
    args = parser.parse_args()
    cfg = settings()
    data = Path(cfg.get('DATA_DIR', ROOT / 'data'))
    seeds = identities(cfg, data)
    key = cfg.get('AGENTVERSE_API_KEY')
    if args.action=='register' and not key:
        key = (data / 'agentverse.tmp').read_text().strip()
    service = AgentverseConfig()
    flow, _ = build({**cfg,'DB_PATH': data/'registration.db'})
    ok = True
    try:
        for i in args.numbers or AGENTS:
            agent = flow.net.agents[i]
            print(i,agent.name,agent.address,flush=True)
            if args.action=='addresses':
                continue
            try:
                if args.action=='register':
                    readme=(ROOT/'profiles'/(i+'.md')).read_text()
                    spec = AgentverseRegistrationRequest(
                        name=agent.name, endpoint=service.mailbox_endpoint,
                        protocols=agent.info.protocols, description=readme.split('\n\n')[1],
                        readme=readme, starter_prompts=['demo'],
                        metadata={'is_public':'True'}, track_interactions=False, active=True)
                    if Identity.from_seed(seeds[i],0).address != agent.address:
                        raise RuntimeError('Seed mismatch')
                    register_agent(spec, service, RegistrationRequestCredentials(
                        agent_seed_phrase=seeds[i], agentverse_api_key=key))
                    print('registered',i,flush=True)
                query(agent.address, key)
            except Exception as exc:
                origin = getattr(exc,'from_exc',exc)
                response = getattr(origin,'response',None)
                print('error',type(origin).__name__,getattr(response,'status_code',None),flush=True)
                if response is not None:
                    print('endpoint',response.url.split('?')[0],flush=True)
                    try:
                        problem=response.json()
                        detail=problem.get('detail','')
                        if isinstance(detail,str) and len(detail)<256 and (not key or key not in detail):
                            print('server',detail,flush=True)
                    except ValueError:
                        pass
                ok=False
                if response is not None and response.status_code in (401,403): break
    finally:
        await flow.net.close()
        flow.store.close()
    return ok


if __name__=='__main__':
    os.umask(0o077)
    logging.disable(logging.INFO)
    raise SystemExit(0 if asyncio.run(main()) else 1)
