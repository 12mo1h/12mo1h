import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from collections import deque
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core  # noqa: E402
import web  # noqa: E402
from test_core import Fake  # noqa: E402

PW = "correct-horse-1"
KEY = "k" * 32


class RemoteTests(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        host = self.fake.start()
        self.tmp = tempfile.TemporaryDirectory()
        self._env = {k: os.environ.get(k) for k in ("RETRO_DIR", "OLLAMA_HOST", "RETRO_MODELS", "RETRO_OWNER_ID")}
        os.environ.update(RETRO_DIR=self.tmp.name, OLLAMA_HOST=host, RETRO_MODELS="good", RETRO_OWNER_ID="111")
        self._saved = (web.PASSWORD, web.ALLOWED_HOSTS, web.AUTH, web.API_KEY, web.COOKIE_SECURE, web.retro)
        web.retro = core.Retro()
        web.PASSWORD, web.ALLOWED_HOSTS, web.AUTH = PW, {"pc.tailnet.ts.net", "100.64.1.2"}, web.Auth()
        web.API_KEY, web.COOKIE_SECURE = KEY, False
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), web.H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close(); self.fake.stop(); self.tmp.cleanup()
        web.PASSWORD, web.ALLOWED_HOSTS, web.AUTH, web.API_KEY, web.COOKIE_SECURE, web.retro = self._saved
        for k, v in self._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def req(self, method, path, body=None, headers=None, host=None, raw=None, omit_host=False):
        h = {} if omit_host else {"Host": host if host is not None else f"127.0.0.1:{self.port}"}
        h.update(headers or {})
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            c.putheader(k, v)
        c.putheader("Content-Length", str(len(data or b"")))
        c.endheaders(data)
        r = c.getresponse()
        out = r.read()
        hdrs = {k.lower(): v for k, v in r.getheaders()}
        c.close()
        return r.status, hdrs, out

    def login(self, pw=PW, **kw):
        return self.req("POST", "/login", {"password": pw}, **kw)

    def cookie(self):
        st, h, _ = self.login()
        self.assertEqual(st, 200)
        return h["set-cookie"].split(";")[0]

    # ---- everything is behind the login ----
    def test_everything_requires_login(self):
        st, h, _ = self.req("GET", "/")
        self.assertEqual((st, h["location"]), (302, "/login"))
        for m, p in (("GET", "/api/config"), ("POST", "/api/chat"), ("POST", "/api/tool"), ("POST", "/api/new"),
                     ("POST", "/api/transcribe"), ("POST", "/api/speak"), ("GET", "/anything")):
            st, _, _ = self.req(m, p, {} if m == "POST" else None)
            self.assertEqual(st, 401, p)

    def test_public_files_need_no_login_and_are_valid(self):
        st, _, body = self.req("GET", "/login")
        self.assertEqual(st, 200)
        self.assertIn(b"password", body)
        st, h, body = self.req("GET", "/manifest.webmanifest")
        m = json.loads(body)
        self.assertEqual((st, m["display"], m["dir"]), (200, "standalone", "rtl"))
        self.assertEqual({i["sizes"] for i in m["icons"]}, {"192x192", "512x512"})
        for i in m["icons"]:
            st, h, png = self.req("GET", i["src"])
            self.assertEqual((st, h["content-type"], png[:4]), (200, "image/png", b"\x89PNG"))
        st, h, _ = self.req("GET", "/sw.js")
        self.assertEqual((st, h["content-type"].split(";")[0]), (200, "text/javascript"))
        self.assertEqual(self.req("GET", "/icon.svg")[0], 200)
        self.assertEqual(self.req("GET", "/apple-touch-icon.png")[0], 200)

    def test_static_whitelist_blocks_traversal(self):
        ck = {"Cookie": self.cookie()}
        for p in ("/static/../core.py", "/..%2fcore.py", "/core.py", "/../core.py", "/static/sw.js", "/login.html",
                  "/index.html", "/tests/test_core.py", "/%2e%2e/core.py"):
            st, _, body = self.req("GET", p, headers=ck)
            self.assertEqual(st, 404, p)
            self.assertNotIn(b"import", body)

    # ---- login ----
    def test_login_flow_and_cookie_flags(self):
        self.assertEqual(self.login("wrong")[0], 401)
        st, h, _ = self.login()
        self.assertEqual(st, 200)
        c = h["set-cookie"]
        for flag in ("HttpOnly", "SameSite=Strict", "Path=/", "Max-Age=2592000"):
            self.assertIn(flag, c)
        self.assertNotIn("Secure", c)                 # plain http by default
        token = c.split(";")[0].split("=", 1)[1]
        self.assertGreaterEqual(len(token), 40)
        ck = {"Cookie": c.split(";")[0]}
        self.assertEqual(self.req("GET", "/", headers=ck)[0], 200)
        st, _, body = self.req("POST", "/api/chat", {"text": "هاي"}, headers=ck)
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["reply"], "رد تجريبي")

    def test_secure_flag_behind_https(self):
        web.COOKIE_SECURE = True
        self.assertIn("; Secure", self.login()[1]["set-cookie"])

    def test_each_login_gets_a_new_token(self):
        self.assertNotEqual(self.cookie(), self.cookie())

    def test_lockout_after_failures_then_recovers(self):
        for _ in range(5):
            self.assertEqual(self.login("nope")[0], 401)
        st, h, body = self.login(PW)                  # even the RIGHT password is refused now
        self.assertEqual(st, 429)
        self.assertIn("retry-after", h)
        self.assertIn("محاولات كتير", json.loads(body)["error"])
        web.AUTH.peer_fails = {p: deque(t - 700 for t in q) for p, q in web.AUTH.peer_fails.items()}   # 11 min later
        web.AUTH.fails = deque(t - 700 for t in web.AUTH.fails)
        self.assertEqual(self.login(PW)[0], 200)

    def test_global_lockout(self):
        now = time.time()
        web.AUTH.fails = deque([now] * 20)
        self.assertEqual(self.login(PW)[0], 429)

    def test_lockout_does_not_log_out_existing_sessions(self):
        ck = {"Cookie": self.cookie()}
        for _ in range(5):
            self.login("nope")
        self.assertEqual(self.req("GET", "/api/config", headers=ck)[0], 200)

    def test_bad_login_bodies(self):
        self.assertEqual(self.req("POST", "/login", raw=b"not json")[0], 400)
        self.assertEqual(self.req("POST", "/login", raw=b"[1,2]")[0], 400)
        self.assertEqual(self.req("POST", "/login", raw=b"x" * 20000)[0], 400)
        self.assertEqual(self.req("POST", "/login", {"password": 12345})[0], 401)
        self.assertEqual(self.req("POST", "/login", {})[0], 401)
        self.assertEqual(self.req("POST", "/login", {"password": ""})[0], 401)

    # ---- cookies ----
    def test_forged_expired_and_malformed_cookies(self):
        for ck in ("retro_session=forged", "retro_session=", "garbage", "retro_session=a; retro_session=b",
                   "\x00bad", "retro_session=" + "A" * 5000):
            st, _, _ = self.req("GET", "/api/config", headers={"Cookie": ck})
            self.assertEqual(st, 401, ck)
        tok = self.cookie().split("=", 1)[1]
        web.AUTH.sessions[tok] = time.time() - 1
        self.assertEqual(self.req("GET", "/api/config", headers={"Cookie": "retro_session=" + tok})[0], 401)
        self.assertNotIn(tok, web.AUTH.sessions)

    def test_logout_kills_the_session(self):
        ck = {"Cookie": self.cookie()}
        st, h, _ = self.req("POST", "/logout", {}, headers=ck)
        self.assertEqual(st, 200)
        self.assertIn("Max-Age=0", h["set-cookie"])
        self.assertEqual(self.req("GET", "/api/config", headers=ck)[0], 401)

    def test_session_count_is_capped(self):
        for _ in range(25):
            web.AUTH.login("p", PW)
        self.assertLessEqual(len(web.AUTH.sessions), 20)

    # ---- host / origin ----
    def test_host_allowlist(self):
        ck = {"Cookie": self.cookie()}
        for bad in ("evil.com", "evil.com:8765", "localhost:1", "127.0.0.1:1", "100.64.1.3", "", "pc.tailnet.ts.net.evil.com",
                    "[::1]:80"):
            self.assertEqual(self.req("GET", "/api/config", headers=ck, host=bad)[0], 403, bad)
        for good in ("pc.tailnet.ts.net", "PC.TAILNET.TS.NET:8765", "100.64.1.2", "100.64.1.2:8765",
                     f"localhost:{self.port}"):
            self.assertEqual(self.req("GET", "/api/config", headers=ck, host=good)[0], 200, good)

    def test_missing_host_header_is_refused(self):
        ck = {"Cookie": self.cookie()}
        self.assertEqual(self.req("GET", "/api/config", headers=ck, omit_host=True)[0], 403)
        self.assertEqual(self.req("GET", "/login", omit_host=True)[0], 403)

    def test_host_checked_even_for_login_and_public_files(self):
        self.assertEqual(self.req("GET", "/login", host="evil.com")[0], 403)
        self.assertEqual(self.req("GET", "/manifest.webmanifest", host="evil.com")[0], 403)
        self.assertEqual(self.login(host="evil.com")[0], 403)

    def test_origin_must_match_host(self):
        ck = {"Cookie": self.cookie()}
        h = f"127.0.0.1:{self.port}"
        for bad in ("http://evil.com", "null", "https://127.0.0.1:1", "http://pc.tailnet.ts.net", "file://", "ftp://" + h):
            st, _, _ = self.req("POST", "/api/tool", {"name": "help"}, headers={**ck, "Origin": bad})
            self.assertEqual(st, 403, bad)
        self.assertEqual(self.req("POST", "/api/tool", {"name": "help"}, headers={**ck, "Origin": "http://" + h})[0], 200)
        # via the tailnet name over https
        st, _, _ = self.req("POST", "/api/tool", {"name": "help"}, host="pc.tailnet.ts.net",
                            headers={**ck, "Origin": "https://pc.tailnet.ts.net"})
        self.assertEqual(st, 200)
        # cross-site login attempts are refused too
        self.assertEqual(self.req("POST", "/login", {"password": PW}, headers={"Origin": "http://evil.com"})[0], 403)

    # ---- API key route is independent of the cookie ----
    def test_v1_uses_bearer_not_cookie(self):
        st, _, _ = self.req("POST", "/v1/chat", {"user": "111", "text": "x"})
        self.assertEqual(st, 401)
        st, _, body = self.req("POST", "/v1/chat", {"user": "111", "text": "x"}, headers={"Authorization": "Bearer " + KEY})
        self.assertEqual(st, 200)
        self.assertEqual(self.req("POST", "/v1/chat", {"user": "1", "text": "x"}, headers={"Authorization": "Bearer " + KEY},
                                  host="evil.com")[0], 403)

    # ---- hardening ----
    def test_security_headers(self):
        for path in ("/login", "/api/config", "/manifest.webmanifest"):
            _, h, _ = self.req("GET", path, headers={"Cookie": self.cookie()})
            self.assertEqual(h["x-content-type-options"], "nosniff")
            self.assertEqual(h["x-frame-options"], "DENY")
            self.assertIn("frame-ancestors 'none'", h["content-security-policy"])
            self.assertIn("default-src 'self'", h["content-security-policy"])
            self.assertEqual(h["cache-control"], "no-store")

    def test_app_page_registers_pwa_pieces(self):
        _, _, body = self.req("GET", "/", headers={"Cookie": self.cookie()})
        for needle in (b'rel="manifest"', b"apple-touch-icon", b"serviceWorker", b"theme-color", b"lockB"):
            self.assertIn(needle, body)

    def test_fonts_are_bundled_and_cached_but_only_whitelisted(self):
        st, h, body = self.req("GET", "/fonts/plex-ar-400.woff2")
        self.assertEqual(st, 200)
        self.assertEqual(h["content-type"], "font/woff2")
        self.assertIn("immutable", h["cache-control"])
        self.assertTrue(body[:4] == b"wOF2")
        for p in ("/fonts/other.woff2", "/fonts/../core.py", "/fonts/", "/fonts/OFL-IBMPlexSansArabic.txt"):
            self.assertEqual(self.req("GET", p, headers={"Cookie": self.cookie()})[0], 404, p)

    def test_pages_make_no_outside_requests(self):
        import re
        for name in ("index.html", "login.html"):
            html = (Path(web.__file__).parent / name).read_text(encoding="utf8")
            urls = re.findall(r"""(?:src|href)=["'](https?://[^"']+)""", html)
            self.assertEqual(urls, [], name)
            self.assertNotIn("fonts.googleapis", html)

    # ---- no password = old local behaviour ----
    def test_without_password_nothing_changes_locally(self):
        web.PASSWORD = ""
        self.assertEqual(self.req("GET", "/")[0], 200)
        st, h, _ = self.req("GET", "/login")
        self.assertEqual((st, h["location"]), (302, "/"))
        self.assertEqual(self.req("POST", "/login", {"password": "x"})[0], 404)
        st, _, body = self.req("GET", "/api/config")
        self.assertFalse(json.loads(body)["auth"])
        self.assertEqual(self.req("GET", "/api/config", host="evil.com")[0], 403)     # host guard still on

    def test_with_password_config_says_auth_on(self):
        st, _, body = self.req("GET", "/api/config", headers={"Cookie": self.cookie()})
        self.assertTrue(json.loads(body)["auth"])

    # ---- start-up safety ----
    def test_bind_error_table(self):
        be = web.bind_error
        self.assertIsNone(be("127.0.0.1", "", set()))
        self.assertIsNone(be("localhost", "", set()))
        self.assertIsNone(be("127.0.0.1", "long-enough-pw", set()))
        self.assertIsNotNone(be("127.0.0.1", "short", set()))
        self.assertIsNotNone(be("0.0.0.0", "", {"x"}))                    # remote needs a password
        self.assertIsNotNone(be("0.0.0.0", "short", {"x"}))               # ...a strong one
        self.assertIsNotNone(be("0.0.0.0", "long-enough-pw", set()))      # ...and explicit hosts
        self.assertIsNotNone(be("100.64.1.2", "", {"x"}))
        self.assertIsNone(be("0.0.0.0", "long-enough-pw", {"pc.ts.net"}))
        self.assertIsNone(be("100.64.1.2", "long-enough-pw", {"100.64.1.2"}))


if __name__ == "__main__":
    unittest.main()
