"""Task 11 flow-2 fixture: config group + two agents through the enrollment API.
Admin creates group "Fleet A" (log_level info) and mints an enrollment token for
it over HTTP; each token is consumed by agentsync.register_agent (the function
behind POST /agents/register, which needs a step-ca this stack lacks); alpha is
then activated (cert fingerprint bound, last_seen_at now) in SQL.
usage (backend venv, env from the stack): FILEARR_PASSWORD=… python seed_agents.py <apiBase>"""
import asyncio, os, sys, httpx
from sqlalchemy import text
B = sys.argv[1].rstrip("/") + "/api/v1"
H = {"Origin": sys.argv[1].rstrip("/")}
c = httpx.Client(base_url=B, timeout=30, headers=H)
assert c.post("/auth/login", json={"username": "admin", "password": os.environ["FILEARR_PASSWORD"]}).status_code == 200
r = c.post("/agents/config-groups", json={"name": "Fleet A", "settings": {"log_level": "info"}, "priority": 100})
print("group", r.status_code)
toks = []
for _ in range(2):
    r = c.post("/agents/enrollment-tokens", json={"config_group_names": ["Fleet A"]})
    print("token", r.status_code); toks.append(r.json()["token"])

async def main():
    from filearr import agentsync
    from filearr.db import SessionLocal, engine
    ids = {}
    for name, tok in zip(("alpha", "beta"), toks):
        async with SessionLocal() as s:
            agent, _secret, warn = await agentsync.register_agent(s, raw_token=tok, hostname=f"{name}.lan", platform="linux", name=name, agent_version="1.6.0")
            await s.commit(); ids[name] = str(agent.id); print("registered", name, agent.id, warn)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE agents SET cert_fingerprint='fp-alpha-t11', last_seen_at=now() WHERE id=:i"), {"i": ids["alpha"]})
    print(ids)
asyncio.run(main())
