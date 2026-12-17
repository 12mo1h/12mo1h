#!/usr/bin/env python3
"""Local web UI for Retro AI. Listens on 127.0.0.1 only; the person at this
machine is the owner. (Remote access, e.g. from a phone, needs authentication
first and is intentionally NOT enabled here.)

Voice in  (speech -> text): optional, local, needs `pip install faster-whisper`.
Voice out (text -> speech): browser voices by default; optionally Piper (local)
or edge-tts (better quality, but the TEXT is sent to Microsoft).
"""
import argparse
import asyncio
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import core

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

retro = None
ME = core.LOCAL_OWNER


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

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _guard(self):
        """Block DNS-rebinding / cross-site requests to this local server."""
        port = self.server.server_address[1]
        ok_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in ok_hosts:
            self._send(403, {"error": "forbidden host"})
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://{h}" for h in ok_hosts}:
            self._send(403, {"error": "forbidden origin"})
            return False
        return True

    def _body(self, limit):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise core.BotError("الملف كبير أوي.")
        return self.rfile.read(n)

    def do_GET(self):
        if not self._guard():
            return
        if self.path == "/":
            self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/config":
            self._send(200, {"tts": TTS_MODE, "model": retro.cfg.models[0],
                             "modes": list(core.PROMPTS), "default_mode": core.DEFAULT_MODE})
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
            if self.path == "/v1/chat":
                r = retro.chat_full(user, j["text"], j.get("mode"))
                self._send(200, {"reply": r["reply"], "model": retro.last_model, "tools": r["used"], "sources": r["sources"]})
            elif self.path == "/v1/tool":
                self._send(200, {"result": retro.run_tool(user, j["name"], j.get("arg", ""))})
            else:
                self._send(404, {"error": "not found"})
        except core.BotError as e:
            self._send(502, {"error": str(e)})
        except (KeyError, ValueError, TypeError):
            self._send(400, {"error": "طلب غلط"})

    def do_POST(self):
        if not self._guard():
            return
        if self.path.startswith("/v1/"):
            return self._v1()
        try:
            if self.path == "/api/chat":
                j = json.loads(self._body(1_000_000))
                r = retro.chat_full(ME, j["text"], j.get("mode"))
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


def main():
    global retro
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    retro = core.Retro()
    if API_KEY and len(API_KEY) < 16:
        sys.exit("RETRO_API_KEY قصير. استخدم 16 حرف على الأقل (مثلاً: python3 -c \"import secrets;print(secrets.token_urlsafe(32))\").")
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
    print(f"افتح: http://localhost:{args.port}   (Ctrl+C للإيقاف، وبيحفظ الذاكرة)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        try:
            print("\n" + retro.new_conversation(ME))
        except core.BotError as e:
            print("\nما اتحفظتش الذاكرة:", e)


if __name__ == "__main__":
    main()
