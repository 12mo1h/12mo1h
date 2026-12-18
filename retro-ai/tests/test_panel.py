import unittest
import panel


class PathRules(unittest.TestCase):
    def test_good_paths(self):
        for p in ("/", "/static/app.js", "/api/overview", "/api/knowledge/search?q=%D8%B3&n=2", "/api/auto-responses/12/toggle"):
            self.assertTrue(panel.path_ok(p), p)

    def test_bad_paths(self):
        for p in ("", "api", "//evil.com/x", "/../etc/passwd", "/a/../b", "/%2e%2e/x", "/a/%2E%2E/b", "/a%2fb", "/a%5cb",
                  "/a\\b", "/a\r\nHost: x", "/a b", "/" + "a" * 2100, None, 5, "http://evil.com/"):
            self.assertFalse(panel.path_ok(p), repr(p))

    def test_disabled_without_bot_dir(self):
        p = panel.Panel(bot_dir="")
        self.assertFalse(p.enabled)
        with self.assertRaises(panel.PanelError):
            p.forward("GET", "/")

    def test_disabled_when_folder_is_not_the_bot(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(panel.Panel(bot_dir=d).enabled)

    def test_rejects_bad_method_and_path_before_starting_anything(self):
        import tempfile, pathlib
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "run_dashboard.py").write_text("raise SystemExit(1)")
            p = panel.Panel(bot_dir=d, port=8199)
            with self.assertRaises(panel.PanelError):
                p.forward("PATCH", "/")
            with self.assertRaises(panel.PanelError):
                p.forward("GET", "/../x")
            self.assertIsNone(p.proc)  # nothing was launched for invalid requests


if __name__ == "__main__":
    unittest.main()
