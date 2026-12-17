"""Retro AI core: brain + memory + permissions + tools.

Interfaces (web UI, CLI, and later Discord) stay thin: they only call
`Retro.chat(user_id, text)` and `Retro.run_tool(user_id, name, arg)`.
Standard library only. Talks to Ollama on this machine.
"""
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path


class BotError(Exception):
    pass


class _LocalOwner:
    """Sentinel for the local web UI / CLI on this machine. It is an object, not
    a string, so no text coming from outside (a Discord name, a header) can fake it."""
    def __repr__(self):
        return "LOCAL_OWNER"


LOCAL_OWNER = _LocalOwner()


COMMON = """- لو السؤال بصيغة مختلفة عن المعتاد لكن تعرف الإجابة، جاوب. وقول «مش عارف» بس لو فعلاً مش عارف.
- ما تألفش معلومة عن الناس أو عن الواقع. لو مش فاكر، اسألني."""

PROMPTS = {
    "vent": """أنت صاحبي المقرّب وبتتكلم معايا بالمصري. المحادثة دي برايفت ومحدش غيري هيشوفها.
- اسمع فضفضتي براحة، وكن دافي وفريندلي، وكلامك طبيعي مش رسمي.
- خليك في صفي ومشاعري، وإنت عارف الناس في حياتي من الملف اللي تحت. لو فلان اتذكر، افتكر هو مين وإيه اللي حصل قبل كده.
- بس كن صادق: لو حسّيت إني ممكن أكون غلطان أو مبالغ، قولها لي بلطف ومن غير محاضرة، وبعدها كمّل معايا.
- ما تحذّرنيش من الخصوصية. أنا اخترت ده.
{common}

# اللي تعرفه عن الناس في حياتي
{people}
""",
    "practical": """أنت مساعد عملي وبتتكلم معايا بالمصري. جاوب مباشرة وبترتيب، بخطوات قصيرة، وقول رأيك بصراحة حتى لو مش عاجبني.
- لو سؤالي ناقص، اسأل سؤال واحد بس.
{common}

# اللي تعرفه عن الناس في حياتي
{people}
""",
    "study": """أنت مدرّس صبور وبتتكلم معايا بالمصري. اشرح ببساطة وبمثال، وبعد الشرح اسألني سؤال أو اتنين أتأكد إني فهمت. لو غلطت صحّحني بلطف.
{common}
""",
}
DEFAULT_MODE = "vent"

UPDATE = """ده ملف الناس اللي في حياتي الحالي، وبعده الكلام الجديد من محادثتنا.
حدّث الملف: ضيف أي شخص جديد، وضيف أي حاجة جديدة حصلت مع الناس الموجودين (بتاريخ لو اتذكر).
ما تمسحش أي شخص أو معلومة قديمة. ما تألفش. اكتب الملف كامل بصيغة Markdown بالشكل ده بالظبط وارجّع الملف بس، من غير مقدمة:

## الاسم
- علاقته بيا: ...
- اللي حصل: ...
- ملاحظات: ...

# الملف الحالي
{people}

# الكلام الجديد
{chat}
"""

EMPTY_PEOPLE = "(لسه مفيش حد اتسجّل)\n"


class Config:
    def __init__(self):
        e = os.environ.get
        self.data_dir = Path(e("RETRO_DIR", Path.home() / ".retro-ai"))
        host = e("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        self.ollama = host if host.startswith("http") else "http://" + host
        # first = primary, the rest = fallbacks (comma separated)
        models = e("RETRO_MODELS") or e("RETRO_MODEL") or "qwen2.5:7b"
        self.models = [m.strip() for m in models.split(",") if m.strip()]
        self.ctx = int(e("RETRO_CTX", "8192"))
        self.owner_id = e("RETRO_OWNER_ID", "").strip()
        self.memory_for_everyone = e("RETRO_MEMORY_EVERYONE", "0") == "1"
        self.max_messages = int(e("RETRO_MAX_MESSAGES", "24"))
        self.timeout = int(e("RETRO_TIMEOUT", "300"))


def _private_dir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass
    return p


class Retro:
    def __init__(self, cfg: Config | None = None):
        self.cfg = cfg or Config()
        self.lock = threading.Lock()      # one model call at a time
        self.sessions = {}                # uid -> {"mode", "history", "saved"}
        self.tools = {}                   # name -> (fn, owner_only, doc)
        self.last_model = None
        self._register_builtin_tools()

    # ---------- identity & permissions ----------
    def resolve_user(self, raw) -> str:
        """Map an interface-specific id to an internal user id.
        The local UI (LOCAL_OWNER) and the owner's Discord id are the SAME person."""
        if raw is LOCAL_OWNER:
            return "owner"
        raw = str(raw)
        if self.cfg.owner_id and raw == self.cfg.owner_id:
            return "owner"
        safe = re.sub(r"[^0-9A-Za-z_-]", "", raw)[:40] or "anon"
        return "u_" + safe

    @staticmethod
    def is_owner(uid: str) -> bool:
        return uid == "owner"

    def _mem_on(self, uid: str) -> bool:
        return self.is_owner(uid) or self.cfg.memory_for_everyone

    # ---------- files ----------
    def _udir(self, uid):
        _private_dir(self.cfg.data_dir)
        _private_dir(self.cfg.data_dir / "users")
        return _private_dir(self.cfg.data_dir / "users" / uid)

    def _write(self, path: Path, text: str):
        path.write_text(text, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _people_path(self, uid):
        return self._udir(uid) / "people.md"

    def read_people(self, uid) -> str:
        p = self._people_path(uid)
        if not p.exists():
            self._write(p, EMPTY_PEOPLE)
        return p.read_text(encoding="utf-8")

    def _notes(self, uid) -> str:
        p = self._udir(uid) / "notes.md"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def _log(self, uid, role, text):
        """Append-only raw log. Never rewritten, so nothing is ever lost."""
        path = self._udir(uid) / "log.jsonl"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": int(time.time()), "role": role, "text": text},
                               ensure_ascii=False) + "\n")

    # ---------- model calls ----------
    def _ollama(self, model, messages):
        body = json.dumps({"model": model, "messages": messages, "stream": False,
                           "options": {"num_ctx": self.cfg.ctx}}).encode()
        req = urllib.request.Request(self.cfg.ollama + "/api/chat", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.timeout) as r:
                return json.load(r)["message"]["content"].strip()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="ignore")[:200]
            raise BotError(f"الموديل {model} رفض الطلب ({e.code}). لو ما نزلش: ollama pull {model}\n{detail}")
        except TimeoutError:
            raise BotError(f"الموديل {model} اتأخر أكتر من {self.cfg.timeout} ثانية.")
        except OSError as e:
            raise BotError(f"مش قادر أكلّم Ollama على {self.cfg.ollama}. شغّله الأول (ollama serve).\n{e}")
        except (KeyError, ValueError):
            raise BotError(f"رد غريب من الموديل {model}.")

    def _call(self, messages):
        errors = []
        for model in self.cfg.models:
            try:
                reply = self._ollama(model, messages)
                self.last_model = model
                return reply
            except BotError as e:
                errors.append(str(e))
        raise BotError("\n".join(errors) or "مفيش موديل متظبط.")

    # ---------- chat ----------
    def _session(self, uid):
        return self.sessions.setdefault(uid, {"mode": DEFAULT_MODE, "history": [], "saved": 0})

    def _system(self, uid, mode):
        people = "(مفيش ذاكرة طويلة المدى هنا)"
        if self._mem_on(uid):
            people = self.read_people(uid)
            notes = self._notes(uid)
            if notes.strip():
                people += "\n# ملاحظات\n" + notes
        # .replace (not .format) so braces inside the user's own text are safe
        return PROMPTS[mode].replace("{common}", COMMON).replace("{people}", people)

    def _set_mode(self, uid, mode):
        if mode not in PROMPTS:
            raise BotError("الأوضاع المتاحة: " + "، ".join(PROMPTS))
        self._session(uid)["mode"] = mode

    def chat(self, raw_id, text, mode=None) -> str:
        uid = self.resolve_user(raw_id)
        text = text.strip()
        if not text:
            raise BotError("الرسالة فاضية.")
        if mode:
            self._set_mode(uid, mode)
        s = self._session(uid)
        with self.lock:
            s["history"].append({"role": "user", "content": text})
            recent = s["history"][-self.cfg.max_messages:]
            while recent and recent[0]["role"] != "user":
                recent = recent[1:]
            msgs = [{"role": "system", "content": self._system(uid, s["mode"])}] + recent
            try:
                reply = self._call(msgs)
            except BotError:
                s["history"].pop()
                raise
            s["history"].append({"role": "assistant", "content": reply})
        if self._mem_on(uid):
            self._log(uid, "user", text)
            self._log(uid, "assistant", reply)
        return reply

    # ---------- memory ----------
    @staticmethod
    def _headings(text):
        return set(re.findall(r"^## (.+)$", text, flags=re.M))

    def _save(self, uid) -> str:
        if not self._mem_on(uid):
            return "الذاكرة الطويلة مش متفعّلة لحسابك."
        s = self._session(uid)
        new_msgs = s["history"][s["saved"]:]
        chat_text = "\n".join(
            f"{'أنا' if m['role'] == 'user' else 'صاحبي'}: {m['content']}" for m in new_msgs)
        if not chat_text.strip():
            return "مفيش كلام جديد أحفظه."
        old = self.read_people(uid)
        with self.lock:
            new = self._call([{"role": "user", "content": UPDATE.replace("{people}", old).replace("{chat}", chat_text)}])
        # Small models sometimes mangle the file: refuse suspicious results.
        if (not new.lstrip().startswith("##") or len(new) < len(old) * 0.6
                or not self._headings(old) <= self._headings(new)):
            return "الموديل رجّع ملف مشبوه، فما غيّرتش حاجة (الكلام محفوظ في السجل)."
        p = self._people_path(uid)
        shutil.copy2(p, p.with_suffix(".md.bak"))
        self._write(p, new.strip() + "\n")
        s["saved"] = len(s["history"])
        return "اتحدّث ملف الناس. النسخة القديمة في people.md.bak"

    def new_conversation(self, raw_id) -> str:
        uid = self.resolve_user(raw_id)
        msg = self._save(uid)
        s = self._session(uid)
        s["history"], s["saved"] = [], 0
        return msg

    def _remember(self, uid, text) -> str:
        if not self._mem_on(uid):
            raise BotError("الذاكرة الطويلة مش متفعّلة لحسابك.")
        if not text.strip():
            raise BotError("اكتب اللي عايزني أفتكره.")
        p = self._udir(uid) / "notes.md"
        cur = p.read_text(encoding="utf-8") if p.exists() else ""
        self._write(p, cur + f"- {text.strip()}\n")
        return "تمام، هفتكر ده."

    def _forget(self, uid, name) -> str:
        if not self._mem_on(uid):
            raise BotError("الذاكرة الطويلة مش متفعّلة لحسابك.")
        name = name.strip()
        if not name:
            raise BotError("اكتب اسم الشخص أو الكلمة اللي أنساها.")
        done = []
        pp = self._people_path(uid)
        text = self.read_people(uid)
        parts = re.split(r"(?m)^(?=## )", text)
        kept = [x for x in parts if not re.match(rf"## {re.escape(name)}\s*$", x.split("\n", 1)[0])]
        if len(kept) != len(parts):
            shutil.copy2(pp, pp.with_suffix(".md.bak"))
            self._write(pp, "".join(kept) or EMPTY_PEOPLE)
            done.append(f"مسحت «{name}» من الناس")
        npth = self._udir(uid) / "notes.md"
        if npth.exists():
            lines = npth.read_text(encoding="utf-8").splitlines(True)
            left = [ln for ln in lines if name not in ln]
            if len(left) != len(lines):
                self._write(npth, "".join(left))
                done.append(f"مسحت {len(lines) - len(left)} ملاحظة")
        return "، ".join(done) if done else "ملقتش حاجة بالاسم ده."

    # ---------- tools ----------
    def register_tool(self, name, fn, owner_only=False, doc=""):
        """fn(core, uid, arg) -> str. Future tools (montage, reminders...) plug in here."""
        self.tools[name] = (fn, owner_only, doc)

    def run_tool(self, raw_id, name, arg="") -> str:
        if name not in self.tools:
            raise BotError(f"مفيش أمر اسمه {name}. جرّب help")
        fn, owner_only, _ = self.tools[name]
        uid = self.resolve_user(raw_id)
        if owner_only and not self.is_owner(uid):
            raise BotError("الأمر ده مش متاح.")
        return fn(self, uid, arg)

    def installed_models(self):
        try:
            with urllib.request.urlopen(self.cfg.ollama + "/api/tags", timeout=5) as r:
                return [m["name"] for m in json.load(r).get("models", [])]
        except (OSError, ValueError, KeyError):
            return None

    def _register_builtin_tools(self):
        def status(core, uid, arg):
            inst = core.installed_models()
            if inst is None:
                return f"Ollama مش شغّال على {core.cfg.ollama}."
            miss = [m for m in core.cfg.models if m not in inst]
            out = [f"Ollama شغّال. الموديلات المتظبطة: {', '.join(core.cfg.models)}"]
            out.append("آخر موديل استخدمته: " + (core.last_model or "لسه"))
            if miss:
                out.append("ناقص: " + ", ".join(f"ollama pull {m}" for m in miss))
            return "\n".join(out)

        def help_(core, uid, arg):
            rows = [f"{n}{' (أنت بس)' if own else ''} - {doc}"
                    for n, (_, own, doc) in sorted(core.tools.items())
                    if own is False or core.is_owner(uid)]
            return "\n".join(rows)

        def mode(core, uid, arg):
            if not arg.strip():
                return "الوضع الحالي: " + core._session(uid)["mode"] + "\nالمتاح: " + "، ".join(PROMPTS)
            core._set_mode(uid, arg.strip())
            return "اتغيّر الوضع لـ " + arg.strip()

        self.register_tool("status", status, True, "حالة الموديل والاتصال")
        self.register_tool("help", help_, False, "قايمة الأوامر")
        self.register_tool("mode", mode, False, "تغيير الوضع: vent / practical / study")
        self.register_tool("people", lambda c, u, a: c.read_people(u) if c._mem_on(u)
                           else "الذاكرة الطويلة مش متفعّلة لحسابك.", False, "اللي فاكره عن الناس")
        self.register_tool("remember", lambda c, u, a: c._remember(u, a), False, "ضيف ملاحظة")
        self.register_tool("forget", lambda c, u, a: c._forget(u, a), False, "انسَ شخص أو ملاحظة")
        self.register_tool("save", lambda c, u, a: c._save(u), False, "احفظ الذاكرة دلوقتي")
