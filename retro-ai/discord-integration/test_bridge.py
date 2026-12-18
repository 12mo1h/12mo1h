import asyncio, json, os, sys, threading, http.server
from types import SimpleNamespace as NS
sys.path.insert(0, sys.argv[1]); os.chdir(sys.argv[1])
seen = []
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        seen.append((self.path, self.headers.get("Authorization"), body))
        if self.headers.get("Authorization") != "Bearer " + "k" * 20:
            self.send_response(401); self.end_headers(); return
        out = json.dumps({"reply": "رد @everyone من الذكاء", "model": "x", "tools": [], "sources": []}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(out)
srv = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ["RETRO_AI_URL"] = f"http://127.0.0.1:{srv.server_port}"
from core.discord import retro_chat, retro_ai_client as c
def msg(uid, owner=False):
    return NS(author=NS(id=uid, display_name="سيد", name="s"), channel=NS(id=5),
              guild=NS(id=9, owner_id=uid if owner else 1, me=NS(id=77)), content="")
Q = "اشرحلي نظرية النسبية بشكل مبسط"
def run(m, q=Q): return asyncio.run(retro_chat._compose_reply(m, q))
res = {}
os.environ.pop("RETRO_AI_KEY", None)
res["off"] = run(msg(1, True)); assert not seen, "must not call API when key unset"
os.environ["RETRO_AI_KEY"] = "k" * 20
r = run(msg(1, True)); res["owner"] = r
assert seen and seen[-1][0] == "/v1/chat" and seen[-1][2]["user"] == "1" and seen[-1][2]["text"] == Q
assert "@everyone" not in r.replace("@\u200beveryone", ""), r   # mentions neutralised
n = len(seen); r2 = run(msg(2)); assert len(seen) == n, "stranger must not reach AI by default"
os.environ["RETRO_AI_FOR"] = "everyone"; run(msg(2)); assert seen[-1][2]["user"] == "2"
os.environ["RETRO_AI_FOR"] = "owner"
os.environ["RETRO_AI_KEY"] = "w" * 20; fb = run(msg(1, True)); assert "الذكاء" not in fb, fb  # 401 -> old fallback
os.environ["RETRO_AI_KEY"] = "k" * 20; os.environ["RETRO_AI_URL"] = "http://127.0.0.1:1"; os.environ["RETRO_AI_TIMEOUT"] = "3"
fb2 = run(msg(1, True)); assert "الذكاء" not in fb2, fb2  # down -> old fallback
os.environ["RETRO_AI_URL"] = f"http://127.0.0.1:{srv.server_port}"
n=len(seen); run(msg(1, True), "ازيك يا ريترو"); assert len(seen)==n, "rule-based small talk must stay local"
print("OK", res["off"][:30], "|", r)
