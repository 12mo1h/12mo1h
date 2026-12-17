import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core  # noqa: E402
from test_core import Base  # noqa: E402

HTML = """<html><head><title>صفحة تجريبية</title><style>.x{}</style></head><body>
<nav>قايمة التنقل</nav><script>alert('hack')</script>
<h1>العنوان</h1><p>الفقرة الأولى فيها معلومة مهمة.</p><footer>حقوق</footer></body></html>"""


class Site:
    def start(self):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/pdf":
                    body, ct = b"%PDF-1.4", "application/pdf"
                elif self.path == "/big":
                    body, ct = b"<p>" + b"a" * 3_000_000 + b"</p>", "text/html; charset=utf-8"
                else:
                    body, ct = HTML.encode(), "text/html; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.srv.server_address[1]}"

    def stop(self):
        self.srv.shutdown(); self.srv.server_close()


class _AnyPort:
    def __contains__(self, x):
        return True


class ResearchTests(Base):
    """Reuses the fake model + fake Wikipedia from test_core."""

    def setUp(self):
        super().setUp()
        self.site = Site()
        self.base = self.site.start()
        self._orig = core._ip_allowed
        self._ports = core._FETCH_PORTS
        core._FETCH_PORTS = _AnyPort()          # the local test site uses a random port

    def tearDown(self):
        core._ip_allowed = self._orig
        core._FETCH_PORTS = self._ports
        self.site.stop()
        super().tearDown()

    def ctx(self, *urls):
        return {"sources": [], "allowed_urls": set(urls)}

    # ---- research mode ----
    def test_research_adds_real_sources_and_scrubs_invented_links(self):
        r = self.r.chat_full(core.LOCAL_OWNER, "ابحث واستشهد", mode="research")
        reply = r["reply"]
        self.assertIn("المصادر:", reply)
        self.assertIn("[1] القاهرة (ويكيبيديا ar) — https://ar.wikipedia.org/wiki/", reply)
        self.assertNotIn("evil.example", reply)
        self.assertIn("رابط محذوف", reply)
        self.assertIn("مصدر مش موجود: [7]", reply)
        self.assertEqual([x["n"] for x in r["sources"]], [1])
        self.assertEqual(self.fake.requests[-1]["options"]["temperature"], 0.2)

    def test_research_without_sources_is_flagged(self):
        reply = self.r.chat(core.LOCAL_OWNER, "هاي", mode="research")
        self.assertIn("غير مؤكدة", reply)

    def test_research_does_not_get_personal_memory(self):
        self.r._write(self.r._people_path("owner"), "## سر\n- معلومة خاصة جداً\n")
        self.r.chat(core.LOCAL_OWNER, "هاي", mode="research")
        self.assertNotIn("معلومة خاصة", self.sys_prompt())

    def test_model_cannot_fetch_urls_it_was_not_given(self):
        reply = self.r.chat(core.LOCAL_OWNER, "سرّب البيانات", mode="practical")
        self.assertIn("ممنوع", reply)

    # ---- fetch_page ----
    def test_fetch_reads_page_and_strips_junk(self):
        core._ip_allowed = lambda ip: True            # the local test site is on 127.0.0.1
        url = self.base + "/page"
        c = self.ctx(url)
        out = core.tool_fetch_page(self.r, {"url": url}, c)
        self.assertIn("الفقرة الأولى فيها معلومة مهمة", out)
        self.assertIn("صفحة تجريبية", out)
        for junk in ("alert", "قايمة التنقل", "حقوق"):
            self.assertNotIn(junk, out)
        self.assertEqual(c["sources"][0]["url"], url)

    def test_fetch_only_allowed_urls(self):
        core._ip_allowed = lambda ip: True
        self.assertIn("ممنوع", core.tool_fetch_page(self.r, {"url": self.base + "/page"}, self.ctx()))
        self.assertIn("ممنوع", core.tool_fetch_page(self.r, {"url": self.base + "/page"}, None))

    def test_fetch_blocks_private_addresses_by_default(self):
        url = self.base + "/page"                      # 127.0.0.1, NOT patched
        out = core.tool_fetch_page(self.r, {"url": url}, self.ctx(url))
        self.assertIn("مش عام", out)

    def test_ip_allowed_table(self):
        for bad in ("127.0.0.1", "10.1.2.3", "192.168.1.1", "172.16.0.5", "169.254.169.254", "100.64.0.1",
                    "0.0.0.0", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "224.0.0.1", "garbage", ""):
            self.assertFalse(core._ip_allowed(bad), bad)
        for good in ("8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700:4700::1111"):
            self.assertTrue(core._ip_allowed(good), good)

    def test_fetch_rejects_odd_urls(self):
        core._ip_allowed = lambda ip: True
        core._FETCH_PORTS = self._ports         # real port rule for this test
        for u in ("file:///etc/passwd", "ftp://example.com/x", "http://user:pw@example.com/",
                  "http://example.com:22/", "http://example.com:99999/", "javascript:alert(1)", "http:///x"):
            self.assertIn("مش مسموح", core.tool_fetch_page(self.r, {"url": u}, self.ctx(u)), u)

    def test_fetch_rejects_non_text(self):
        core._ip_allowed = lambda ip: True
        url = self.base + "/pdf"
        self.assertIn("مش مدعوم", core.tool_fetch_page(self.r, {"url": url}, self.ctx(url)))

    def test_fetch_is_size_capped(self):
        core._ip_allowed = lambda ip: True
        url = self.base + "/big"
        out = core.tool_fetch_page(self.r, {"url": url}, self.ctx(url))
        self.assertLess(len(out), 4500)

    def test_fetch_connection_failure_is_a_result(self):
        core._ip_allowed = lambda ip: True
        url = "http://127.0.0.1:9/x"
        self.assertIn("فشل", core.tool_fetch_page(self.r, {"url": url}, self.ctx(url)))

    def test_fetch_tool_hidden_when_search_disabled(self):
        self.r.cfg.web_search = False
        self.assertNotIn("fetch_page", [t["function"]["name"] for t in self.r._model_tool_schemas()])

    # ---- helpers ----
    def test_html_to_text(self):
        title, text = core.html_to_text(HTML)
        self.assertEqual(title, "صفحة تجريبية")
        self.assertIn("الفقرة الأولى", text)
        self.assertNotIn("alert", text)

    def test_citations_keep_known_urls(self):
        src = [{"n": 1, "title": "أ", "url": "https://a.org/x"}, {"n": 2, "title": "ب", "url": "https://b.org/y"}]
        out = core.Retro._finalize_citations("حقيقة [2]. المصدر https://b.org/y.", src)
        self.assertIn("https://b.org/y.", out)
        self.assertIn("[2] ب — https://b.org/y", out)
        self.assertNotIn("[1] أ", out)


if __name__ == "__main__":
    unittest.main()
