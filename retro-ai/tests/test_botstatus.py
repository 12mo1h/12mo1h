import json, os, sys, tempfile, threading, unittest, urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import core, web  # noqa: E402


class BotStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["RETRO_DIR"] = self.tmp.name
        web.retro = core.Retro()
        web.PASSWORD = ""
        self.old = (web.PANEL, web.API_KEY)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), web.H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        web.PANEL, web.API_KEY = self.old
        self.srv.shutdown(); self.srv.server_close(); self.tmp.cleanup()

    def get(self):
        with urllib.request.urlopen(self.base + "/api/bot") as r:
            return json.load(r)

    def test_no_panel(self):
        web.PANEL = type("P", (), {"enabled": False})()
        j = self.get()
        self.assertFalse(j["panel"]); self.assertNotIn("bot", j)

    def test_overview_trimmed(self):
        ov = {"bot": {"is_online": True, "status_text": "Online", "nested": {"x": 1}},
              "stats": {"active_rules_count": 3}, "recent_errors": [{"message": "x" * 500, "obj": {}}]}
        class P:
            enabled = True
            def forward(self, m, path, *a, **k):
                assert path == "/api/overview"
                return 200, "application/json", json.dumps(ov).encode()
        web.PANEL = P()
        j = self.get()
        self.assertTrue(j["bot"]["is_online"]); self.assertNotIn("nested", j["bot"])
        self.assertEqual(len(j["errors"][0]["message"]), 200)

    def test_panel_failure_reported(self):
        import panel
        class P:
            enabled = True
            def forward(self, *a, **k):
                raise panel.PanelError("down")
        web.PANEL = P()
        self.assertEqual(self.get()["error"], "down")


if __name__ == "__main__":
    unittest.main()
