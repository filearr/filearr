"""Task 11 flow-6 fixture: share prefixes on "Sample Media", a second library
"Archive" (its own share prefix) holding a duplicate, a "Size test" library
(hash_policy quick_only) with a 1024-byte file and a sparse 100 GiB file, then
rescans. Before running: copy one Sample Media file into <media2>/Old Photos/
and into Sample Media's Docs/dupes/; in <media3>:
  head -c 1024 /dev/urandom > sizetest_1KB.bin; truncate -s 100G sizetest_100GB.bin
usage: FILEARR_PASSWORD=… python seed_copies.py <apiBase> <media2 root> <media3 root>"""
import os, sys, httpx
base = sys.argv[1].rstrip("/")
c = httpx.Client(base_url=base + "/api/v1", timeout=30, headers={"Origin": base})
assert c.post("/auth/login", json={"username": "admin", "password": os.environ["FILEARR_PASSWORD"]}).status_code == 200
libs = {l["name"]: l for l in c.get("/libraries").json()}
sm = libs["Sample Media"]["id"]
print("patch", c.patch(f"/libraries/{sm}", json={"share_prefix": "smb://nas.lan/media"}).status_code)
if "Archive" not in libs:
    r = c.post("/libraries", json={"name": "Archive", "root_path": sys.argv[2], "share_prefix": "smb://backup.lan/archive"}); print("archive", r.status_code)
    arch = r.json()["id"]
else:
    arch = libs["Archive"]["id"]
if "Size test" not in libs:
    r = c.post("/libraries", json={"name": "Size test", "root_path": sys.argv[3], "hash_policy": "quick_only"}); print("size test", r.status_code)
    print("scan", c.post(f"/libraries/{r.json()['id']}/scan").status_code)
for lid in (sm, arch):
    print("scan", c.post(f"/libraries/{lid}/scan").status_code)
