"""Hosts the Retro bot's control panel INSIDE Retro AI.

Retro AI starts the bot's own dashboard as a hidden loopback process, and shows it at /panel/
behind Retro AI's login. The bot no longer needs its own dashboard port or login.

Security model:
  * the panel listens on 127.0.0.1 only, on a port of its own;
  * it answers only requests that carry a random per-run secret header (the secret lives only
    in this process and the child's environment), so nothing else on the PC can use it;
  * Retro AI forwards a request only after its own login + Host/Origin checks passed;
  * the browser's cookies/authorization are never forwarded, and Set-Cookie is never returned;
  * the path is validated, and the target host is fixed (no SSRF).

Env: RETRO_BOT_DIR (the bot folder), RETRO_BOT_PYTHON (default: this Python), RETRO_PANEL_PORT (default 8011)
"""
import http.client
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

_SAFE_PATH = re.compile(r"^/[A-Za-z0-9._~\-/%?=&+,:@!$'()*;\[\]]*$")
MAX_BODY = 5_000_000
MAX_RESPONSE = 20_000_000


def path_ok(path):
    """Only plain absolute paths. No '..', no '//', no backslashes, no control characters."""
    if not isinstance(path, str) or len(path) > 2000 or not _SAFE_PATH.match(path):
        return False
    if path.startswith("//"):
        return False
    p = path.split("?", 1)[0]
    segs = [s.lower() for s in p.split("/")]
    return not any(s in ("..", ".", "%2e", "%2e%2e", ".%2e", "%2e.") or "%2f" in s or "%5c" in s for s in segs)


class PanelError(Exception):
    pass


class Panel:
    def __init__(self, bot_dir=None, python=None, port=None):
        bot_dir = bot_dir if bot_dir is not None else os.environ.get("RETRO_BOT_DIR", "")
        self.dir = Path(bot_dir).expanduser() if bot_dir else None
        self.python = python or os.environ.get("RETRO_BOT_PYTHON") or sys.executable
        self.port = int(port or os.environ.get("RETRO_PANEL_PORT", "8011") or 8011)
        self.secret = secrets.token_urlsafe(32)
        self.proc = None
        self.lock = threading.Lock()

    @property
    def enabled(self):
        return bool(self.dir and (self.dir / "run_dashboard.py").is_file())

    def _up(self):
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                return True
        except OSError:
            return False

    def ensure_started(self, wait=25):
        if not self.enabled:
            raise PanelError("لوحة البوت مش مفعّلة (RETRO_BOT_DIR مش مظبوط).")
        with self.lock:
            if self.proc is not None and self.proc.poll() is None and self._up():
                return
            if self._up():
                raise PanelError(f"البورت {self.port} مشغول ببرنامج تاني. غيّر RETRO_PANEL_PORT.")
            env = dict(os.environ)
            env.pop("PORT", None)  # the bot's dashboard reads PORT first; we choose the port ourselves
            env.update({
                "RETRO_PANEL_SECRET": self.secret,
                "RETRO_PANEL_BASE": "/panel",
                "RETRO_DASHBOARD_HOST": "127.0.0.1",
                "RETRO_DASHBOARD_PORT": str(self.port),
                "PYTHONIOENCODING": "utf-8",
            })
            for k in ("RETRO_API_KEY", "RETRO_WEB_PASSWORD"):
                env.pop(k, None)  # the panel never needs Retro AI's own secrets
            self.proc = subprocess.Popen(
                [self.python, "run_dashboard.py"], cwd=str(self.dir), env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.time() + wait
            while time.time() < deadline:
                if self.proc.poll() is not None:
                    raise PanelError("لوحة البوت وقعت أول ما اشتغلت. جرّب `python run_dashboard.py` في فولدر البوت وشوف الخطأ.")
                if self._up():
                    return
                time.sleep(0.25)
            raise PanelError("لوحة البوت اتأخرت في التشغيل.")

    def forward(self, method, path, body=b"", ctype=None, accept=None):
        """Returns (status, content_type, body). Raises PanelError."""
        if method not in ("GET", "POST", "PUT", "DELETE"):
            raise PanelError("method")
        if not path_ok(path):
            raise PanelError("bad path")
        if len(body) > MAX_BODY:
            raise PanelError("body too large")
        self.ensure_started()
        h = {"X-Retro-Panel": self.secret, "Host": f"127.0.0.1:{self.port}"}
        if ctype:
            h["Content-Type"] = ctype
        if accept:
            h["Accept"] = accept
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            c.request(method, path, body=body or None, headers=h)
            r = c.getresponse()
            data = r.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE:
                raise PanelError("response too large")
            return r.status, r.getheader("Content-Type", "application/octet-stream"), data
        except (OSError, http.client.HTTPException) as e:
            raise PanelError("اتصال لوحة البوت فشل.") from e
        finally:
            c.close()

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
