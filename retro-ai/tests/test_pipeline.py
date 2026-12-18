import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import core  # noqa: E402
import research  # noqa: E402
import retrieval  # noqa: E402
from test_core import Base  # noqa: E402

PAGES = {
    "/a": "<html><head><title>صفحة أ</title></head><body><p>الأهرامات بنيت قبل حوالي 4500 سنة في الجيزة وهي من عجائب الدنيا السبع.</p></body></html>",
    "/b": "<html><head><title>صفحة ب</title></head><body><p>الأهرامات بنيت قبل حوالي 4500 سنة في الجيزة وهي من عجائب الدنيا السبع.</p></body></html>",
    "/c": "<html><head><title>صفحة ج</title></head><body><p>الطقس في القاهرة حار صيفاً ومعتدل شتاءً.</p></body></html>",
}


class Web:
    """One local server that is both a fake DuckDuckGo (/html/) and the pages it points to."""
    def __init__(self):
        self.hits = []
        self.fail_pages = False

    def start(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits.append(self.path)
                if self.path.startswith("/html/"):
                    base = f"http://127.0.0.1:{outer.srv.server_address[1]}"
                    html = ""
                    for p, snip in (("/a", "الأهرامات بنيت قبل 4500 سنة"), ("/b", "نفس الكلام عن الأهرامات"), ("/c", "الطقس في القاهرة")):
                        html += (f'<div class="result"><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg='
                                 f'{base.replace(":", "%3A").replace("/", "%2F") + "%2F" + p[1:]}&amp;rut=x">عنوان {p}</a>'
                                 f'<a class="result__snippet" href="x">{snip}</a></div>')
                    body, ct = html.encode(), "text/html; charset=utf-8"
                elif self.path in PAGES and not outer.fail_pages:
                    body, ct = PAGES[self.path].encode(), "text/html; charset=utf-8"
                else:
                    body, ct = b"nope", "text/plain"
                    self.send_response(404)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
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


class PipelineTests(Base):
    def setUp(self):
        super().setUp()
        self.web = Web()
        base = self.web.start()
        os.environ["RETRO_DDG_BASE"] = base
        os.environ["RETRO_SEARCH_PROVIDER"] = "ddg"
        os.environ["RETRO_RESEARCH_PIPELINE"] = "1"
        self.r = core.Retro()
        self._ip, self._ports = core._ip_allowed, core._FETCH_PORTS
        core._FETCH_PORTS = _AnyPort()
        core._ip_allowed = lambda ip: True       # the fake site is on loopback

    def tearDown(self):
        core._ip_allowed, core._FETCH_PORTS = self._ip, self._ports
        for k in ("RETRO_DDG_BASE", "RETRO_SEARCH_PROVIDER", "RETRO_RESEARCH_PIPELINE"):
            os.environ.pop(k, None)
        self.web.stop()
        super().tearDown()

    def ask(self, text, **kw):
        return self.r.chat_full(core.LOCAL_OWNER, text, mode="research", **kw)

    # ---- plan ----
    def test_plan_parses_json_and_limits_queries(self):
        p = research.parse_plan('بص: {"search": true, "standalone": "إزاي بتشتغل السيارات؟", "queries": ["a","b","c","d","e","f"]} تمام', "x", 3)
        self.assertEqual(p["standalone"], "إزاي بتشتغل السيارات؟")
        self.assertEqual(p["queries"], ["a", "b", "c"])
        self.assertTrue(p["planned"])

    def test_plan_garbage_falls_back_to_searching_the_question(self):
        for bad in ("", "مش JSON", "{broken", '{"search": "no", "queries": 5}', None):
            p = research.parse_plan(bad, "سؤالي", 3)
            self.assertTrue(p["search"], bad)
            self.assertTrue(p["queries"], bad)
        self.assertEqual(research.parse_plan("مش JSON", "سؤالي", 3)["queries"], ["سؤالي"])

    def test_followup_is_rewritten_and_sent_to_the_model(self):
        self.fake.plan_reply = json.dumps({"search": True, "standalone": "إزاي بنيت الأهرامات؟", "queries": ["بناء الأهرامات"]}, ensure_ascii=False)
        self.ask("إزاي بنيت الأهرامات؟")
        self.ask("وكمان هو إيه عمرها؟")
        self.assertIn("وكمان هو إيه عمرها؟", self.fake.plans[-1])
        self.assertIn("إزاي بنيت الأهرامات؟", self.fake.plans[-1])        # history is given to the planner
        self.assertIn("السؤال بعد التوضيح", self.sys_prompt())

    def test_no_search_when_planner_says_so(self):
        self.fake.plan_reply = '{"search": false, "standalone": "هاي", "queries": []}'
        before = len(self.web.hits)
        r = self.ask("هاي")
        self.assertEqual(len(self.web.hits), before)
        self.assertNotIn("غير مؤكدة", r["reply"])
        self.assertEqual(r["sources"], [])

    # ---- search + read + rank ----
    def test_multi_query_search_reads_pages_and_cites_real_sources(self):
        self.fake.plan_reply = json.dumps({"search": True, "standalone": "الأهرامات", "queries": ["الأهرامات", "pyramids giza"]}, ensure_ascii=False)
        r = self.ask("حدثني عن الأهرامات")
        self.assertIn("المصادر:", r["reply"])
        self.assertNotIn("evil.example", r["reply"])                     # invented link scrubbed
        self.assertGreaterEqual(len(r["sources"]), 1)
        self.assertTrue(any(h.startswith("/a") for h in self.web.hits))   # a page really was read
        self.assertTrue(all(s["url"].startswith("http://127.0.0.1") for s in r["sources"]))
        self.assertIn("مصادر البحث", self.sys_prompt())
        self.assertTrue(any("بحث (balanced)" in u for u in r["used"]))
        self.assertEqual(self.fake.requests[-1]["options"]["temperature"], 0.2)

    def test_two_queries_hit_the_search_engine_twice(self):
        self.fake.plan_reply = json.dumps({"search": True, "standalone": "q", "queries": ["one", "two"]})
        n = len([h for h in self.web.hits if h.startswith("/html/")])
        self.ask("سؤال")
        self.assertEqual(len([h for h in self.web.hits if h.startswith("/html/")]) - n, 2)

    def test_near_duplicate_passages_are_dropped(self):
        self.fake.plan_reply = json.dumps({"search": True, "standalone": "الأهرامات", "queries": ["الأهرامات"]}, ensure_ascii=False)
        ctx = {"sources": [], "allowed_urls": set()}
        passages, _ = research.gather(self.r, ["الأهرامات"], "الأهرامات بنيت 4500 سنة", "balanced", ctx)
        texts = [p["text"] for p in passages]
        self.assertEqual(len(texts), len(set(texts)))
        both = [p for p in passages if p["url"].endswith(("/a", "/b")) and "4500" in p["text"] and "الجيزة" in p["text"]]
        self.assertEqual(len(both), 1)                                    # /a and /b have identical text: one kept

    def test_speed_depth_does_not_open_pages(self):
        self.fake.plan_reply = json.dumps({"search": True, "standalone": "الأهرامات", "queries": ["الأهرامات"]}, ensure_ascii=False)
        before = len(self.web.hits)
        self.ask("الأهرامات", depth="speed")
        new = self.web.hits[before:]
        self.assertTrue(any(h.startswith("/html/") for h in new))
        self.assertFalse(any(h in PAGES for h in new))                    # snippets only

    def test_failed_pages_still_use_snippets(self):
        self.web.fail_pages = True
        self.fake.plan_reply = json.dumps({"search": True, "standalone": "الأهرامات", "queries": ["الأهرامات"]}, ensure_ascii=False)
        r = self.ask("الأهرامات")
        self.assertIn("المصادر:", r["reply"])
        self.assertTrue(any("ما اتفتحتش" in u for u in r["used"]))

    def test_embedding_failure_falls_back_to_bm25(self):
        self.fake.fail.add(self.r.cfg.embed_model)
        self.fake.plan_reply = json.dumps({"search": True, "standalone": "الأهرامات", "queries": ["الأهرامات"]}, ensure_ascii=False)
        r = self.ask("الأهرامات")
        self.assertIn("المصادر:", r["reply"])
        self.assertTrue(any("بالكلمات بس" in u for u in r["used"]))

    def test_no_results_is_said_plainly(self):
        os.environ["RETRO_DDG_BASE"] = "http://127.0.0.1:1"
        os.environ["RETRO_SEARCH_PROVIDER"] = "ddg"
        self.r = core.Retro()
        self.fake.plan_reply = json.dumps({"search": True, "standalone": "x", "queries": ["x"]})
        reply = self.ask("حاجة")["reply"]
        self.assertIn("ملقتش", reply)

    def test_pipeline_rate_limit(self):
        self.fake.plan_reply = json.dumps({"search": True, "standalone": "x", "queries": ["x"]})
        outs = [self.ask(f"سؤال {i}")["reply"] for i in range(research.RUNS_PER_MINUTE + 1)]
        self.assertIn("عمليات البحث كتير", outs[-1])

    def test_legacy_loop_still_available(self):
        os.environ["RETRO_RESEARCH_PIPELINE"] = "0"
        self.r = core.Retro()
        self.fake.plans.clear()
        self.r.chat_full(core.LOCAL_OWNER, "ابحث واستشهد", mode="research")
        self.assertEqual(self.fake.plans, [])

    # ---- depth command ----
    def test_depth_command(self):
        self.assertIn("balanced", self.r.run_tool(core.LOCAL_OWNER, "depth", ""))
        self.r.run_tool(core.LOCAL_OWNER, "depth", "quality")
        self.assertEqual(self.r._session("owner")["depth"], "quality")
        with self.assertRaises(core.BotError):
            self.r.run_tool(core.LOCAL_OWNER, "depth", "turbo")


class LanguageGuardTests(Base):
    def test_hebrew_reply_is_retried_in_arabic(self):
        r = core.Retro()
        out = r.chat_full(core.LOCAL_OWNER, "هيبرو سلام", mode="casual")["reply"]
        self.assertEqual(out, "أهلاً يا صاحبي")

    def test_foreign_script_detection(self):
        self.assertTrue(core.foreign_script("שלום", "سلام"))
        self.assertTrue(core.foreign_script("你好 يا صاحبي", "ازيك"))
        self.assertFalse(core.foreign_script("שלום", "שלום"))      # user wrote it, fine
        self.assertFalse(core.foreign_script("اهلا hello", "سلام"))
        self.assertEqual(core._strip_foreign("שלום اهلا"), "اهلا")

    def test_prompt_demands_egyptian_arabic(self):
        self.assertIn("ردّ دايمًا بالعربي المصري", core.COMMON)


class ProviderTests(Base):
    def test_ddg_parser_and_unwrapping(self):
        html = ('<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fx%3Fa%3D1&rut=z">  عنوان   كبير </a>'
                '<a class="result__snippet">مقتطف <b>مهم</b></a>'
                '<a class="result__a" href="javascript:alert(1)">سيء</a>')
        p = core._DDGParser()
        p.feed(html)
        self.assertEqual(p.items[0]["url"], "https://example.com/x?a=1")
        self.assertEqual(core._ddg_url("javascript:alert(1)"), "")
        self.assertEqual(core._ddg_url("//evil.com/x"), "https://evil.com/x")

    def test_provider_falls_back_to_wikipedia_when_ddg_is_down(self):
        os.environ["RETRO_DDG_BASE"] = "http://127.0.0.1:1"
        os.environ["RETRO_SEARCH_PROVIDER"] = "ddg"
        try:
            r = core.Retro()
            res = core.search_results(r, "القاهرة")
            self.assertIn("ويكيبيديا", res[0]["title"])
        finally:
            os.environ.pop("RETRO_DDG_BASE", None)
            os.environ["RETRO_SEARCH_PROVIDER"] = "wikipedia"


class RankingTests(unittest.TestCase):
    def test_bm25_prefers_the_rare_matching_term(self):
        docs = ["القطة بتحب اللبن", "محمد راح الشغل", "اللبن مفيد للعظام"]
        s = retrieval.bm25("محمد", docs)
        self.assertEqual(max(range(3), key=lambda i: s[i]), 1)

    def test_bm25_handles_arabic_prefix(self):
        s = retrieval.bm25("كتاب", ["قرأت الكتاب امبارح", "رحت السوق"])
        self.assertGreater(s[0], s[1])

    def test_rrf_ignores_lists_with_no_signal(self):
        f = retrieval.rrf([0.9, 0.1, 0.0], [0.0, 0.0, 0.0])
        self.assertGreater(f[0], f[1])
        self.assertEqual(f[2], 0.0)

    def test_select_people_small_file_is_sent_whole(self):
        t = "## أحمد\n- زميل\n\n## سارة\n- أخت\n"
        self.assertEqual(retrieval.select_people(t, "أي حاجة"), t.strip())

    def test_select_people_picks_the_named_person_and_says_what_was_left_out(self):
        people = "".join(f"## شخص{i}\n- {'معلومة طويلة ' * 30}\n\n" for i in range(30))
        people += "## كريم\n- بيشتغل في بنك\n"
        out = retrieval.select_people(people, "حصل إيه مع كريم النهارده؟", budget=1500)
        self.assertIn("## كريم", out)
        self.assertLessEqual(len(out), 1500 + 200)
        self.assertIn("أشخاص تانيين", out)


class MemoryInPromptTests(Base):
    def test_big_people_file_only_sends_relevant_part(self):
        big = "".join(f"## شخص{i}\n- {'كلام ' * 120}\n\n" for i in range(40)) + "## نادر\n- صاحبي القديم\n"
        self.r._write(self.r._people_path("owner"), big)
        self.r.chat(core.LOCAL_OWNER, "قولي حاجة عن نادر")
        sp = self.sys_prompt()
        self.assertIn("## نادر", sp)
        self.assertLess(len(sp), 7000)


if __name__ == "__main__":
    unittest.main()
