# Task 11 live-stack seed: media tree, users (admin via bootstrap, editor = global role user, viewer),
# library "Sample Media", scan. Generates random passwords into <dir>/creds.json (mode 600, never
# committed). usage: python seed_live.py <dir>   (API on 127.0.0.1:8000, auth enabled, zero users)
import os, sys, json, secrets, struct, zlib, wave, pathlib, httpx, time
T = pathlib.Path(sys.argv[1]); M = T / "media"
def png(path, w, h, rgb):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    def ch(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b""))
for d in ["Photos/2024/Summer", "Photos/2025", "Docs/Reports", "Família & Amigos", "日本語フォルダ", "Audio", "deep/a/b/c"]:
    (M / d).mkdir(parents=True, exist_ok=True)
for i, c in enumerate([(200, 30, 30), (30, 160, 60), (40, 60, 200), (220, 180, 20), (120, 40, 160), (20, 150, 160)]):
    png(M / ("Photos/2024/Summer" if i < 3 else "Photos/2025") / f"photo_{i:02d}.png", 320, 240, c)
png(M / "Família & Amigos/retrato.png", 200, 300, (90, 90, 90))
for n, t in [("Docs/Reports/Q3 résumé – final.md", "# Q3\nrevenue up\n"), ("Docs/Reports/notes.txt", "meeting notes about budget\n"),
             ("Docs/Reports/data.csv", "a,b\n1,2\n"), ("Docs/config.json", '{"k": 1}'), ("日本語フォルダ/メモ.txt", "こんにちは"),
             ("100% done #1 & more.txt", "done"), ("empty.txt", ""), ("README", "no extension"), (".hidden", "dot"),
             ("deep/a/b/c/nested.md", "# nested"), ("Docs/subs.srt", "1\n00:00:01,000 --> 00:00:02,000\nhi\n"),
             ("Docs/" + "very_long_file_name_" * 9 + ".txt", "long")]:
    (M / n).write_text(t, encoding="utf-8")
(M / "blob.bin").write_bytes(os.urandom(2_000_000))
for k in range(2):
    with wave.open(str(M / f"Audio/tone_{k}.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\x00\x01" * 8000)
creds = {u: secrets.token_urlsafe(12) for u in ("admin", "editor", "viewer")}
(T / "creds.json").write_text(json.dumps(creds)); os.chmod(T / "creds.json", 0o600)
B = "http://127.0.0.1:8000/api/v1"
c = httpx.Client(base_url=B, timeout=30)
r = c.post("/auth/bootstrap", json={"username": "admin", "password": creds["admin"]}); print("bootstrap", r.status_code)
r = c.post("/auth/login", json={"username": "admin", "password": creds["admin"]}); print("login", r.status_code)
for u, role in (("editor", "user"), ("viewer", "viewer")):
    print(u, c.post("/auth/users", json={"username": u, "password": creds[u], "global_role": role}, headers={"Origin": "http://127.0.0.1:8000"}).status_code)
H = {"Origin": "http://127.0.0.1:8000"}
r = c.post("/libraries", json={"name": "Sample Media", "root_path": str(M)}, headers=H); print("lib", r.status_code, r.text[:200])
lid = r.json()["id"]; (T / "library_id").write_text(lid)
print("scan", c.post(f"/libraries/{lid}/scan", headers=H).status_code)
