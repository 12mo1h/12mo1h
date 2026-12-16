#!/usr/bin/env python3
"""Local web UI for the friend bot. Listens on 127.0.0.1 only.

Voice in  (speech -> text): optional, local, needs `pip install faster-whisper`.
Voice out (text -> speech): browser voices by default; optionally Piper (local)
or edge-tts (better quality, but the TEXT is sent to Microsoft).
"""
import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import friend

HERE = Path(__file__).parent
LOCK = threading.Lock()
STT_LOCK = threading.Lock()
_stt = None

TTS_MODE = os.environ.get("FRIEND_BOT_TTS", "browser")  # browser | piper | edge
PIPER_MODEL = os.environ.get("FRIEND_BOT_PIPER_MODEL", "")
EDGE_VOICE = os.environ.get("FRIEND_BOT_EDGE_VOICE", "ar-EG-SalmaNeural")
WHISPER_MODEL = os.environ.get("FRIEND_BOT_WHISPER", "small")
STT_LANG = os.environ.get("FRIEND_BOT_STT_LANG", "ar")

history = []
args = None


def new_history():
    return [{"role": "system", "content": friend.SYSTEM.format(people=friend.load_people())}]


def transcribe(path):
    global _stt
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise friend.BotError("الصوت لسه مش متفعّل. شغّل: pip install faster-whisper (مرة واحدة) وأعد تشغيل البرنامج.")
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
            raise friend.BotError("Piper مش متظبط: نزّله وحدد FRIEND_BOT_PIPER_MODEL على ملف الصوت .onnx")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "o.wav"
            p = subprocess.run([exe, "--model", PIPER_MODEL, "--output_file", str(out)],
                               input=text.encode(), capture_output=True, timeout=120)
            if p.returncode != 0 or not out.exists():
                raise friend.BotError("Piper فشل: " + p.stderr.decode(errors="ignore")[-300:])
            return out.read_bytes(), "audio/wav"
    if TTS_MODE == "edge":
        try:
            import edge_tts
        except ImportError:
            raise friend.BotError("محتاج: pip install edge-tts (ملحوظة: النص بيتبعت لمايكروسوفت)")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "o.mp3"
            try:
                asyncio.run(edge_tts.Communicate(text, EDGE_VOICE).save(str(out)))
            except Exception as e:  # network etc.
                raise friend.BotError(f"edge-tts فشل: {e}")
            return out.read_bytes(), "audio/mpeg"
    raise friend.BotError("الصوت من السيرفر مش مفعّل (المتصفح هو اللي بيتكلم).")


class H(BaseHTTPRequestHandler):
    server_version = "friend"

    def log_message(self, *a):
        pass

    # --- helpers ---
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
            raise friend.BotError("الملف كبير أوي.")
        return self.rfile.read(n)

    # --- routes ---
    def do_GET(self):
        if not self._guard():
            return
        if self.path == "/":
            self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/config":
            self._send(200, {"tts": TTS_MODE, "model": args.model})
        elif self.path == "/api/people":
            self._send(200, {"people": friend.load_people()})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._guard():
            return
        try:
            if self.path == "/api/chat":
                text = json.loads(self._body(1_000_000))["text"].strip()
                if not text:
                    return self._send(400, {"error": "فاضي"})
                with LOCK:
                    history.append({"role": "user", "content": text})
                    try:
                        reply = friend.chat(args.model, history, args.ctx)
                    except friend.BotError:
                        history.pop()
                        raise
                    history.append({"role": "assistant", "content": reply})
                self._send(200, {"reply": reply})
            elif self.path == "/api/save":
                with LOCK:
                    msg = friend.save_memory(args.model, args.ctx, history)
                self._send(200, {"message": msg, "people": friend.load_people()})
            elif self.path == "/api/new":
                with LOCK:
                    msg = friend.save_memory(args.model, args.ctx, history)
                    history[:] = new_history()
                self._send(200, {"message": msg})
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
                text = json.loads(self._body(1_000_000))["text"]
                audio, mime = speak(text)
                self._send(200, audio, mime)
            else:
                self._send(404, {"error": "not found"})
        except friend.BotError as e:
            self._send(502, {"error": str(e)})
        except (KeyError, ValueError):
            self._send(400, {"error": "طلب غلط"})


def main():
    global args
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=os.environ.get("FRIEND_BOT_MODEL", "qwen2.5:7b"))
    ap.add_argument("--ctx", type=int, default=8192)
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    history[:] = new_history()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
    print(f"افتح: http://localhost:{args.port}   (Ctrl+C للإيقاف، وبيحفظ الذاكرة)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n" + friend.save_memory(args.model, args.ctx, history))


if __name__ == "__main__":
    main()
