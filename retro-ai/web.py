#!/usr/bin/env python3
"""Retro AI web UI (also installable as a phone app: PWA).

Default: listens on 127.0.0.1 only; the person at this machine is the owner.
Remote (phone): `--host 0.0.0.0` (or your Tailscale IP) REQUIRES
  RETRO_WEB_PASSWORD   (10+ chars)  login for every request
  RETRO_ALLOWED_HOSTS  names/IPs the browser will use, e.g. 100.64.1.2,pc.tailnet.ts.net
The server refuses to start remote without both. See README.

Voice in  (speech -> text): optional, local, needs `pip install faster-whisper`.
Voice out (text -> speech): browser voices by default; optionally Piper (local)
or edge-tts (better quality, but the TEXT is sent to Microsoft).
"""
import argparse
import asyncio
import hmac
import http.cookies
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import core
import panel as panel_mod

HERE = Path(__file__).parent
STT_LOCK = threading.Lock()
_stt = None

TTS_MODE = os.environ.get("RETRO_TTS", "browser")  # browser | piper | edge
PIPER_MODEL = os.environ.get("RETRO_PIPER_MODEL", "")
EDGE_VOICE = os.environ.get("RETRO_EDGE_VOICE", "ar-EG-SalmaNeural")
WHISPER_MODEL = os.environ.get("RETRO_WHISPER", "small")
STT_LANG = os.environ.get("RETRO_STT_LANG", "ar")
# Key for other interfaces (Discord bot...) that call /v1/*. Off unless >= 16 chars.
API_KEY = os.environ.get("RETRO_API_KEY", "")
BRIDGE = {"last": 0.0, "count": 0}   # last request from the Discord bot over /v1
PASSWORD = os.environ.get("RETRO_WEB_PASSWORD", "")
ALLOWED_HOSTS = {h.strip().lower() for h in os.environ.get("RETRO_ALLOWED_HOSTS", "").split(",") if h.strip()}
COOKIE_SECURE = os.environ.get("RETRO_COOKIE_SECURE", "0") == "1"   # set to 1 behind HTTPS (tailscale serve)
SESSION_SECONDS = 30 * 86400
COOKIE = "retro_session"

# Files served without login (nothing private in them). Whitelist = no path traversal.
STATIC = {
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
    "/fonts/plex-ar-400.woff2": ("fonts/plex-ar-400.woff2", "font/woff2"),
    "/fonts/plex-ar-500.woff2": ("fonts/plex-ar-500.woff2", "font/woff2"),
    "/fonts/plex-ar-600.woff2": ("fonts/plex-ar-600.woff2", "font/woff2"),
    "/fonts/plex-lat-400.woff2": ("fonts/plex-lat-400.woff2", "font/woff2"),
    "/fonts/plex-lat-600.woff2": ("fonts/plex-lat-600.woff2", "font/woff2"),
}
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")

retro = None
PANEL = panel_mod.Panel()
ME = core.LOCAL_OWNER


def bind_error(host, password, allowed):
    """Why this bind config is unsafe (None if fine). Remote access must never be open."""
    loopback = host in ("127.0.0.1", "localhost", "::1")
    if password and len(password) < 10:
        return "RETRO_WEB_PASSWORD قصير: 10 حروف على الأقل."
    if not loopback:
        if not password:
            return "وصول من برا الجهاز لازم كلمة سر: اضبط RETRO_WEB_PASSWORD (10 حروف أو أكتر)."
        if not allowed:
            return "حدد المواقع المسموحة في RETRO_ALLOWED_HOSTS (مثلاً 100.64.1.2,pc.tailnet.ts.net)."
    return None


class Auth:
    """Password login -> random session tokens, with brute-force lockout."""

    def __init__(self):
        self.lock = threading.Lock()
        self.sessions = {}            # token -> expiry
        self.fails = deque()          # timestamps of all recent failures
        self.peer_fails = {}          # peer -> deque of timestamps

    def _prune(self, now):
        while self.fails and now - self.fails[0] > 600:
            self.fails.popleft()
        for p in list(self.peer_fails):
            q = self.peer_fails[p]
            while q and now - q[0] > 600:
                q.popleft()
            if not q:
                del self.peer_fails[p]

    def login(self, peer, password):
        """-> (token or None, retry_after_seconds)"""
        now = time.time()
        with self.lock:
            self._prune(now)
            q = self.peer_fails.get(peer, deque())
            if len(q) >= 5 or len(self.fails) >= 20:
                oldest = q[0] if len(q) >= 5 else self.fails[0]
                return None, max(1, int(600 - (now - oldest)))
            if PASSWORD and hmac.compare_digest(password.encode(), PASSWORD.encode()):
                self.peer_fails.pop(peer, None)
                for t, exp in list(self.sessions.items()):
                    if exp < now:
                        del self.sessions[t]
                if len(self.sessions) >= 20:
                    del self.sessions[min(self.sessions, key=self.sessions.get)]
                tok = secrets.token_urlsafe(32)
                self.sessions[tok] = now + SESSION_SECONDS
                return tok, 0
            self.fails.append(now)
            self.peer_fails.setdefault(peer, deque()).append(now)
            return None, 0

    def valid(self, token):
        if not token:
            return False
        with self.lock:
            exp = self.sessions.get(token)
            if exp is None:
                return False
            if exp < time.time():
                del self.sessions[token]
                return False
            return True

    def drop(self, token):
        with self.lock:
            self.sessions.pop(token, None)


AUTH = Auth()


def transcribe(path):
    global _stt
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise core.BotError("الصوت لسه مش متفعّل. شغّل: pip install faster-whisper (مرة واحدة) وأعد تشغيل البرنامج.")
    with STT_LOCK:
        if _stt is None:
            _stt = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
        segs, _ = _stt.transcribe(path, language=STT_LANG or None, vad_filter=True)
        return " ".join(s.text.strip() for s in segs).strip()


def clean_for_speech(text):
    text = re.sub(r"[*_#`>~]+", "", text)
    return re.sub(r"\s+", " ", text).strip()[:1500]


def speak(text):
    """Return (audio_bytes, mime) from the configured server-side engine."""
    text = clean_for_speech(text)
    if TTS_MODE == "piper":
        exe = shutil.which("piper")
        if not exe or not PIPER_MODEL:
            raise core.BotError("Piper مش متظبط: نزّله وحدد RETRO_PIPER_MODEL على ملف الصوت .onnx")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "o.wav"
            p = subprocess.run([exe, "--model", PIPER_MODEL, "--output_file", str(out)],
                               input=text.encode(), capture_output=True, timeout=120)
            if p.returncode != 0 or not out.exists():
                raise core.BotError("Piper فشل: " + p.stderr.decode(errors="ignore")[-300:])
            return out.read_bytes(), "audio/wav"
    if TTS_MODE == "edge":
        try:
            import edge_tts
        except ImportError:
            raise core.BotError("محتاج: pip install edge-tts (ملحوظة: النص بيتبعت لمايكروسوفت)")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "o.mp3"
            try:
                asyncio.run(edge_tts.Communicate(text, EDGE_VOICE).save(str(out)))
            except Exception as e:  # network etc.
                raise core.BotError(f"edge-tts فشل: {e}")
            return out.read_bytes(), "audio/mpeg"
    raise core.BotError("الصوت من السيرفر مش مفعّل (المتصفح هو اللي بيتكلم).")


class H(BaseHTTPRequestHandler):
    server_version = "retro"

    def log_message(self, *a):
        pass

    # ---------- plumbing ----------
    def _send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", (headers or {}).get("Cache-Control", "no-store"))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        for k, v in (headers or {}).items():
            if k != "Cache-Control":
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, to):
        self._send(302, b"", "text/plain", {"Location": to})

    def _guard(self):
        """Host allow-list (stops DNS rebinding) + same-origin check (stops cross-site requests)."""
        host = self.headers.get("Host", "")
        try:
            u = urllib.parse.urlsplit("//" + host)
            name, port = (u.hostname or "").lower(), u.port
        except ValueError:
            name, port = "", None
        local = name in ("127.0.0.1", "localhost") and port == self.server.server_address[1]
        if not (local or name in ALLOWED_HOSTS):
            self._send(403, {"error": "forbidden host"})
            return False
        origin = self.headers.get("Origin")
        if origin:
            o = urllib.parse.urlsplit(origin)
            if o.scheme not in ("http", "https") or o.netloc.lower() != host.lower():
                self._send(403, {"error": "forbidden origin"})
                return False
        return True

    def _token(self):
        c = http.cookies.SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except http.cookies.CookieError:
            return ""
        return c[COOKIE].value if COOKIE in c else ""

    def _authed(self):
        return (not PASSWORD) or AUTH.valid(self._token())

    def _body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise core.BotError("الملف كبير أوي.")
        return self.rfile.read(n)

    def _cookie(self, value, max_age):
        return (f"{COOKIE}={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}"
                + ("; Secure" if COOKIE_SECURE else ""))

    def _panel(self, method):
        """Bot control panel, shown inside Retro AI. Caller already passed _guard and _authed."""
        path = self.path
        if path == "/panel":
            return self._redirect("/panel/")
        inner = path[len("/panel"):] or "/"
        body = b""
        if method in ("POST", "PUT"):
            body = self._body(panel_mod.MAX_BODY)
        try:
            status, ctype, data = PANEL.forward(method, inner, body, self.headers.get("Content-Type"),
                                                self.headers.get("Accept"))
        except panel_mod.PanelError as e:
            return self._send(502, {"error": str(e)})
        self._send(status, data, ctype)

    def _bot_status(self):
        """Discord-bot health for the Retro AI UI. Reads the bot's own heartbeat through the panel."""
        ago = round(time.time() - BRIDGE["last"]) if BRIDGE["last"] else None
        out = {"panel": PANEL.enabled, "bridge": {"enabled": len(API_KEY) >= 16, "last_ago": ago, "count": BRIDGE["count"]}}
        if not PANEL.enabled:
            return self._send(200, out)
        try:
            st, _, data = PANEL.forward("GET", "/api/overview")
            j = json.loads(data) if st == 200 else {}
        except (panel_mod.PanelError, ValueError) as e:
            out["error"] = str(e) if isinstance(e, panel_mod.PanelError) else "رد غير مفهوم من لوحة البوت"
            return self._send(200, out)
        if st != 200:
            out["error"] = "لوحة البوت رجّعت خطأ %d" % st
            return self._send(200, out)
        scal = lambda d: {k: v for k, v in (d or {}).items() if isinstance(v, (str, int, float, bool))}
        out["bot"] = scal(j.get("bot"))
        out["stats"] = scal(j.get("stats"))
        out["errors"] = [{k: (v[:200] if isinstance(v, str) else v) for k, v in scal(e).items()}
                         for e in (j.get("recent_errors") or [])[:5] if isinstance(e, dict)]
        self._send(200, out)

    # ---------- routes ----------
    def do_GET(self):
        if not self._guard():
            return
        path = self.path.split("?", 1)[0]
        if path in STATIC:
            f, ct = STATIC[path]
            p = HERE / "static" / f
            if not p.exists():
                return self._send(404, {"error": "not found"})
            keep = {"Cache-Control": "public, max-age=2592000, immutable"} if path.startswith("/fonts/") else None
            return self._send(200, p.read_bytes(), ct, keep)
        if path == "/login":
            if not PASSWORD:
                return self._redirect("/")
            return self._send(200, (HERE / "login.html").read_bytes(), "text/html; charset=utf-8")
        if not self._authed():
            return self._redirect("/login") if path in ("/", "/panel", "/panel/") else self._send(401, {"error": "login required"})
        if path == "/panel" or path.startswith("/panel/"):
            return self._panel("GET")
        if path == "/":
            self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/bot":
            self._bot_status()
        elif path == "/api/config":
            self._send(200, {"tts": TTS_MODE, "model": retro.cfg.models[0], "auth": bool(PASSWORD),
                             "modes": list(core.PROMPTS), "default_mode": core.DEFAULT_MODE,
                             "panel": PANEL.enabled})
        else:
            self._send(404, {"error": "not found"})

    def _v1(self):
        """Authenticated API for other interfaces. The CALLER says who the user is
        (a plain string id); only RETRO_OWNER_ID maps to the owner."""
        if len(API_KEY) < 16:
            return self._send(404, {"error": "not found"})
        auth = self.headers.get("Authorization", "")
        if not hmac.compare_digest(auth.encode(), f"Bearer {API_KEY}".encode()):
            return self._send(401, {"error": "unauthorized"})
        try:
            j = json.loads(self._body(1_000_000))
            user = str(j["user"])
            BRIDGE["last"] = time.time(); BRIDGE["count"] += 1
            if self.path == "/v1/chat":
                r = retro.chat_full(user, j["text"], j.get("mode"), j.get("depth"))
                self._send(200, {"reply": r["reply"], "model": retro.last_model, "tools": r["used"], "sources": r["sources"]})
            elif self.path == "/v1/tool":
                self._send(200, {"result": retro.run_tool(user, j["name"], j.get("arg", ""))})
            else:
                self._send(404, {"error": "not found"})
        except core.BotError as e:
            self._send(502, {"error": str(e)})
        except (KeyError, ValueError, TypeError):
            self._send(400, {"error": "طلب غلط"})

    def _login(self):
        if not PASSWORD:
            return self._send(404, {"error": "not found"})
        try:
            pw = str(json.loads(self._body(10_000)).get("password", ""))
        except (ValueError, AttributeError, core.BotError):
            return self._send(400, {"error": "طلب غلط"})
        tok, wait = AUTH.login(self.client_address[0], pw)
        if tok:
            return self._send(200, {"ok": True}, headers={"Set-Cookie": self._cookie(tok, SESSION_SECONDS)})
        if wait:
            return self._send(429, {"error": f"محاولات كتير غلط. جرّب بعد {wait // 60 + 1} دقيقة."},
                              headers={"Retry-After": str(wait)})
        self._send(401, {"error": "كلمة السر غلط."})

    def do_POST(self):
        if not self._guard():
            return
        if self.path.startswith("/v1/"):
            return self._v1()
        if self.path == "/login":
            return self._login()
        if not self._authed():
            return self._send(401, {"error": "login required"})
        if self.path.startswith("/panel/"):
            return self._panel("POST")
        try:
            if self.path == "/logout":
                AUTH.drop(self._token())
                self._send(200, {"ok": True}, headers={"Set-Cookie": self._cookie("", 0)})
            elif self.path == "/api/chat":
                j = json.loads(self._body(1_000_000))
                r = retro.chat_full(ME, j["text"], j.get("mode"), j.get("depth"))
                self._send(200, {"reply": r["reply"], "model": retro.last_model, "tools": r["used"], "sources": r["sources"]})
            elif self.path == "/api/tool":
                j = json.loads(self._body(1_000_000))
                self._send(200, {"result": retro.run_tool(ME, j["name"], j.get("arg", ""))})
            elif self.path == "/api/new":
                self._send(200, {"message": retro.new_conversation(ME)})
            elif self.path == "/api/transcribe":
                data = self._body(50_000_000)
                ctype = self.headers.get("Content-Type", "")
                suffix = ".mp4" if "mp4" in ctype else ".ogg" if "ogg" in ctype else ".webm"
                with tempfile.TemporaryDirectory() as d:
                    p = Path(d) / ("a" + suffix)
                    p.write_bytes(data)
                    text = transcribe(str(p))
                self._send(200, {"text": text})
            elif self.path == "/api/speak":
                audio, mime = speak(json.loads(self._body(1_000_000))["text"])
                self._send(200, audio, mime)
            else:
                self._send(404, {"error": "not found"})
        except core.BotError as e:
            self._send(502, {"error": str(e)})
        except (KeyError, ValueError, TypeError):
            self._send(400, {"error": "طلب غلط"})


    def _panel_only(self, method):
        if not self._guard():
            return
        if not self._authed():
            return self._send(401, {"error": "login required"})
        if self.path.startswith("/panel/"):
            return self._panel(method)
        self._send(404, {"error": "not found"})

    def do_PUT(self):
        self._panel_only("PUT")

    def do_DELETE(self):
        self._panel_only("DELETE")


def main():
    global retro
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1",
                    help="127.0.0.1 (default, this machine only). For a phone: 0.0.0.0 or your Tailscale IP.")
    args = ap.parse_args()
    err = bind_error(args.host, PASSWORD, ALLOWED_HOSTS)
    if err:
        sys.exit(err)
    if API_KEY and len(API_KEY) < 16:
        sys.exit("RETRO_API_KEY قصير. استخدم 16 حرف على الأقل (مثلاً: python3 -c \"import secrets;print(secrets.token_urlsafe(32))\").")
    retro = core.Retro()
    srv = ThreadingHTTPServer((args.host, args.port), H)
    print(f"افتح: http://localhost:{args.port}   (Ctrl+C للإيقاف، وبيحفظ الذاكرة)")
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"وصول عن بُعد شغّال على {args.host}:{args.port} بكلمة سر. استخدمه عبر Tailscale بس، ومتفتحش البورت على الإنترنت.")
    if PANEL.enabled:
        print("لوحة البوت: http://localhost:%d/panel/ (بتشتغل أول ما تفتحها)" % args.port)
    import atexit, signal
    atexit.register(PANEL.stop)  # never leave the bot panel running after Retro AI stops
    try:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    except (ValueError, OSError):
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        try:
            print("\n" + retro.new_conversation(ME))
        except core.BotError as e:
            print("\nما اتحفظتش الذاكرة:", e)


if __name__ == "__main__":
    main()
