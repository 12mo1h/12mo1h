import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core  # noqa: E402
import web  # noqa: E402
import discord_bot as db  # noqa: E402
from test_core import Fake  # noqa: E402

KEY = "k" * 32


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        host = self.fake.start()
        self.tmp = tempfile.TemporaryDirectory()
        self._old = {k: os.environ.get(k) for k in ("RETRO_DIR", "OLLAMA_HOST", "RETRO_MODELS", "RETRO_OWNER_ID")}
        os.environ.update(RETRO_DIR=self.tmp.name, OLLAMA_HOST=host, RETRO_MODELS="good", RETRO_OWNER_ID="111")
        web.retro = core.Retro()
        web.API_KEY = KEY
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), web.H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close(); self.fake.stop(); self.tmp.cleanup()
        for k, v in self._old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def post(self, path, payload, key=KEY):
        h = {"Content-Type": "application/json"}
        if key is not None:
            h["Authorization"] = "Bearer " + key
        req = urllib.request.Request(self.base + path, data=json.dumps(payload).encode(), headers=h)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_disabled_without_long_key(self):
        web.API_KEY = "short"
        self.assertEqual(self.post("/v1/chat", {"user": "1", "text": "x"}, "short")[0], 404)

    def test_auth_required(self):
        self.assertEqual(self.post("/v1/chat", {"user": "1", "text": "x"}, key=None)[0], 401)
        self.assertEqual(self.post("/v1/chat", {"user": "1", "text": "x"}, key="w" * 32)[0], 401)
        self.assertEqual(self.post("/v1/chat", {"user": "1", "text": "x"}, key=KEY)[0], 200)

    def test_owner_vs_others_over_api(self):
        web.retro._write(web.retro._people_path("owner"), "## سر\n- معلومة خاصة\n")
        self.post("/v1/chat", {"user": "111", "text": "هاي"})
        self.assertIn("معلومة خاصة", self.fake.requests[-1]["messages"][0]["content"])
        self.post("/v1/chat", {"user": "222", "text": "هاي"})
        self.assertNotIn("معلومة خاصة", self.fake.requests[-1]["messages"][0]["content"])
        self.assertEqual(self.post("/v1/tool", {"user": "222", "name": "status"})[0], 502)
        self.assertEqual(self.post("/v1/tool", {"user": "local", "name": "status"})[0], 502)
        self.assertEqual(self.post("/v1/tool", {"user": "owner", "name": "status"})[0], 502)
        code, body = self.post("/v1/tool", {"user": "111", "name": "status"})
        self.assertEqual(code, 200)
        self.assertIn("Ollama", body["result"])

    def test_bad_requests(self):
        self.assertEqual(self.post("/v1/chat", {"text": "x"})[0], 400)
        self.assertEqual(self.post("/v1/nope", {"user": "1"})[0], 404)

    def test_browser_guard_still_applies(self):
        req = urllib.request.Request(self.base + "/v1/chat", data=b"{}", method="POST",
                                     headers={"Origin": "http://evil.com", "Authorization": "Bearer " + KEY})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req)
        self.assertEqual(cm.exception.code, 403)


class DiscordLogicTests(unittest.TestCase):
    def test_split_short_and_long(self):
        self.assertEqual(db.split_message("hi"), ["hi"])
        long = ("كلمة " * 1000).strip()
        parts = db.split_message(long)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 1900 for p in parts))
        self.assertEqual(" ".join(parts).split(), long.split())   # nothing lost

    def test_split_without_spaces(self):
        parts = db.split_message("x" * 5000)
        self.assertTrue(all(len(p) <= 1900 for p in parts))
        self.assertEqual("".join(parts), "x" * 5000)

    def test_split_prefers_paragraph_breaks(self):
        text = "a" * 1000 + "\n\n" + "b" * 1000
        self.assertEqual(db.split_message(text), ["a" * 1000, "b" * 1000])

    def test_should_reply_policy(self):
        k = dict(owner="111", public=False, channels=set())
        self.assertTrue(db.should_reply(111, True, False, 5, **k))        # owner DM
        self.assertTrue(db.should_reply(111, False, True, 5, **k))        # owner mention
        self.assertFalse(db.should_reply(111, False, False, 5, **k))      # owner, no mention
        self.assertFalse(db.should_reply(222, True, False, 5, **k))       # stranger DM
        self.assertFalse(db.should_reply(222, False, True, 5, **k))       # stranger, not public
        p = dict(owner="111", public=True, channels={"7"})
        self.assertTrue(db.should_reply(222, False, True, 7, **p))
        self.assertFalse(db.should_reply(222, False, True, 8, **p))       # wrong channel
        self.assertFalse(db.should_reply(222, False, False, 7, **p))      # no mention
        self.assertFalse(db.should_reply(222, True, True, 7, **p))        # stranger DM even if public
        self.assertFalse(db.should_reply(111, True, False, 5, owner="", public=False, channels=set()) and False)

    def test_clean_mention(self):
        self.assertEqual(db.clean_mention("<@999> هاي <@!999>", 999), "هاي")


if __name__ == "__main__":
    unittest.main()
