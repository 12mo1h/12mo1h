import json, os, subprocess, sys, time, urllib.request, urllib.error, http.cookiejar
bot = sys.argv[1]
env = dict(os.environ, RETRO_BOT_DIR=bot, RETRO_WEB_PASSWORD="correct-horse-battery", RETRO_PANEL_PORT="8123",
           RETRO_DIR="/tmp/claude-0/s/724456470407/scratchpad/t/retrohome", RETRO_OWNER_ID="1")
p = subprocess.Popen([sys.executable, "web.py", "--port", "8766"], env=env, cwd="/home/user/12mo1h/retro-ai",
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
def req(url, method="GET", data=None, headers=None, jar=None, follow=True):
    h = dict(headers or {})
    op = urllib.request.build_opener()
    if jar: h["Cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
    if not follow:
        class NoRedir(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k): return None
        op = urllib.request.build_opener(NoRedir)
    r = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        x = op.open(r, timeout=60)
        for sc in x.headers.get_all("Set-Cookie") or []:
            k, v = sc.split(";")[0].split("=", 1); jar[k] = v
        return x.status, x.read(), x.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers
B = "http://127.0.0.1:8766"
try:
    for _ in range(40):
        try: req(B + "/login"); break
        except Exception: time.sleep(0.3)
    ok = lambda c, m: print(("PASS " if c else "FAIL ") + m) or (c or sys.exit(1))
    s, _, _ = req(B + "/panel/", follow=False); ok(s == 302, f"/panel/ without login redirects to login ({s})")
    s, _, _ = req(B + "/panel/api/overview"); ok(s == 401, f"panel API without login = 401 ({s})")
    jar = {}
    s, _, h = req(B + "/login", "POST", json.dumps({"password": "correct-horse-battery"}).encode(), {"Content-Type": "application/json"}, jar); ok(s == 200, "login ok")
    s, b, _ = req(B + "/api/config", jar=jar); ok(json.loads(b).get("panel") is True, "config advertises panel")
    s, b, h = req(B + "/panel/", jar=jar); t = b.decode()
    ok(s == 200 and "/panel/static/app.js" in t and "window.PANEL_BASE='/panel'" in t, f"panel page served with prefix ({s})")
    s, b, _ = req(B + "/panel/static/app.js", jar=jar); ok(s == 200 and b"PANEL_BASE" in b, "panel js served through gateway")
    s, b, _ = req(B + "/panel/api/auth/me", jar=jar); j = json.loads(b); ok(j.get("logged_in") is True, "panel considers owner logged in")
    s, b, _ = req(B + "/panel/api/overview", jar=jar); ok(s == 200, f"overview ok ({s})")
    s, b, _ = req(B + "/panel/api/settings", jar=jar); ok(s == 200, "settings readable")
    s, b, _ = req(B + "/panel/api/auth/login", "POST", b"{}", {"Content-Type": "application/json"}, jar); ok(s == 404, "panel's own login disabled")
    s, b, _ = req("http://127.0.0.1:8123/api/overview"); ok(s == 403, f"direct hit on panel port without secret = 403 ({s})")
    s, b, _ = req("http://127.0.0.1:8123/api/overview", headers={"X-Retro-Panel": "x" * 40}); ok(s == 403, "wrong secret = 403")
    s, b, _ = req(B + "/panel/%2e%2e/etc/passwd", jar=jar); ok(s in (400, 404, 502), f"traversal rejected ({s})")
    s, b, _ = req(B + "/panel//evil.com/x", jar=jar); ok(s in (400, 404, 502), f"// path rejected ({s})")
    s, b, h = req(B + "/panel/api/settings", "POST", json.dumps({}).encode(), {"Content-Type": "application/json", "Origin": "http://evil.example"}, jar); ok(s == 403, f"cross-origin POST blocked ({s})")
    ok("Set-Cookie" not in h or "retro_session" not in (h.get("Set-Cookie") or ""), "no panel cookie leaks")
    print("ALL PASS")
finally:
    p.terminate()
    try: p.wait(8)
    except Exception: p.kill()
    time.sleep(1)
    out = subprocess.run(["pgrep", "-f", "run_dashboard.py"], capture_output=True, text=True).stdout.strip()
    print("leftover run_dashboard processes:", out or "none")
