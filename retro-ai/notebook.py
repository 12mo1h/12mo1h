"""NotebookLM-style notebooks for Retro AI.

Drop files (.txt .md .pdf) in your docs folder, add them to a notebook, then ask:
answers come ONLY from your files, with numbered sources (file + page/part).
Everything stays on this machine (embeddings come from your local Ollama).

Safety: files are read only from ONE configured folder (no free paths, symlinks
that point outside are rejected); notebook commands are owner-only.
"""
import json
import math
import os
import random
import re
from pathlib import Path

import core as _core

BotError = _core.BotError
SUPPORTED = {".txt", ".md", ".pdf"}
MAX_FILE = 30 * 1024 * 1024
MAX_CHUNKS = 20000

_DIAC = re.compile(r"[\u064B-\u0652\u0670\u0640]")
_MAP = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"})


def norm(t: str) -> str:
    return _DIAC.sub("", t.lower()).translate(_MAP)


def tokens(t: str):
    return {w for w in re.findall(r"\w+", norm(t)) if len(w) > 1}


def chunk_text(text, target=900, hard=1400, tail=150):
    """Split into ~target-char chunks on paragraph boundaries (small overlap). Nothing is dropped."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text.replace("\r\n", "\n")) if p.strip()]
    pieces = []
    for p in paras:
        while len(p) > hard:
            cut = max(p.rfind(". ", 0, hard), p.rfind("؟ ", 0, hard), p.rfind("\n", 0, hard), p.rfind(" ", 0, hard))
            if cut < hard // 2:
                cut = hard - 1
            pieces.append(p[:cut + 1].strip())
            p = p[cut + 1:].strip()
        if p:
            pieces.append(p)
    chunks, cur = [], ""
    for p in pieces:
        if cur and len(cur) + len(p) + 2 > target:
            chunks.append(cur)
            cur = (cur[-tail:] + "\n" + p) if tail else p
        else:
            cur = (cur + "\n\n" + p) if cur else p
    if cur.strip():
        chunks.append(cur)
    return chunks


def read_file(path: Path):
    """-> [(location, text)]"""
    ext = path.suffix.lower()
    if ext in (".txt", ".md"):
        return [("", path.read_text(encoding="utf-8", errors="replace"))]
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise BotError("لقراءة PDF محتاج: pip install pypdf (مرة واحدة).")
        try:
            return [(f"ص {i + 1}", p.extract_text() or "") for i, p in enumerate(PdfReader(str(path)).pages)]
        except Exception:
            raise BotError("مقدرتش أقرا ملف الـPDF ده (مقفول بباسورد أو تالف؟).")
    raise BotError("نوع الملف مش مدعوم. المدعوم: txt و md و pdf.")


def cosine(a, b, nb):
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


class Notebooks:
    def __init__(self, core):
        self.core = core

    # ---------- storage ----------
    @staticmethod
    def _slug(name):
        name = (name or "").strip()
        if not re.fullmatch(r"[\w\-]{1,40}", name):
            raise BotError("اسم المفكرة: حروف وأرقام وشرطة بس (من غير مسافات)، لحد 40 حرف.")
        return name

    def _root(self, uid):
        return _core._private_dir(self.core._udir(uid) / "notebooks")

    def _dir(self, uid, name):
        return self._root(uid) / self._slug(name)

    def _load(self, uid, name):
        p = self._dir(uid, name) / "data.json"
        if not p.exists():
            raise BotError(f"مفيش مفكرة اسمها «{name}». اعملها بـ /nb new {name}")
        return json.loads(p.read_text(encoding="utf-8"))

    def _store(self, uid, name, data):
        d = _core._private_dir(self._dir(uid, name))
        tmp = d / "data.json.tmp"
        self.core._write(tmp, json.dumps(data, ensure_ascii=False))
        os.replace(tmp, d / "data.json")

    def names(self, uid):
        r = self._root(uid)
        return sorted(p.name for p in r.iterdir() if (p / "data.json").exists()) if r.exists() else []

    # ---------- docs folder (the ONLY place files are read from) ----------
    def _doc_path(self, fname):
        docs = self.core.cfg.docs_dir
        if not docs.is_dir():
            raise BotError(f"فولدر الملفات مش موجود: {docs}\nاعمله وحط فيه ملفاتك.")
        p = (docs / fname).resolve()
        if not p.is_relative_to(docs.resolve()) or not p.is_file():
            raise BotError(f"الملف «{fname}» مش موجود في فولدر الملفات.")
        if p.suffix.lower() not in SUPPORTED:
            raise BotError("نوع الملف مش مدعوم. المدعوم: txt و md و pdf.")
        if p.stat().st_size > MAX_FILE:
            raise BotError("الملف كبير أوي (الحد 30 ميجا).")
        return p

    def available_files(self):
        docs = self.core.cfg.docs_dir
        if not docs.is_dir():
            return []
        return sorted(f.name for f in docs.iterdir() if f.is_file() and f.suffix.lower() in SUPPORTED)

    # ---------- operations ----------
    def new(self, uid, name):
        if (self._dir(uid, name) / "data.json").exists():
            raise BotError("المفكرة دي موجودة.")
        self._store(uid, name, {"embed_model": self.core.cfg.embed_model, "files": {}, "chunks": [], "vecs": []})
        return f"اتعملت مفكرة «{name}». ضيف ملفات: /nb add {name} اسم_الملف"

    def add(self, uid, name, fname):
        data = self._load(uid, name)
        if data["embed_model"] != self.core.cfg.embed_model:
            raise BotError(f"المفكرة دي اتفهرست بموديل {data['embed_model']} مش {self.core.cfg.embed_model}. امسحها وابدأ من جديد.")
        names = self.available_files() if fname.strip() == "*" else [fname.strip()]
        if not names or names == [""]:
            raise BotError("اكتب اسم الملف، أو * لكل الملفات.")
        added = []
        for f in names:
            path = self._doc_path(f)
            if f in data["files"]:
                continue
            new_chunks = []
            for loc, text in read_file(path):
                for i, c in enumerate(chunk_text(text)):
                    new_chunks.append({"file": path.name, "loc": loc or f"جزء {len(new_chunks) + 1}", "text": c})
            if not new_chunks:
                raise BotError(f"ملقتش نص في «{f}» (ممكن يكون صور ممسوحة، أنا بقرا النص بس).")
            if len(data["chunks"]) + len(new_chunks) > MAX_CHUNKS:
                raise BotError("المفكرة وصلت للحد الأقصى.")
            vecs = self.core._embed([c["text"] for c in new_chunks])
            data["chunks"] += new_chunks
            data["vecs"] += [[round(x, 5) for x in v] for v in vecs]
            data["files"][path.name] = len(new_chunks)
            added.append(f"{path.name} ({len(new_chunks)} جزء)")
        self._store(uid, name, data)
        return ("اتضاف: " + "، ".join(added)) if added else "الملفات دي متضافة قبل كده."

    def remove(self, uid, name, fname):
        data = self._load(uid, name)
        fname = fname.strip()
        if fname not in data["files"]:
            raise BotError("الملف ده مش في المفكرة. شوف /nb info " + name)
        keep = [i for i, c in enumerate(data["chunks"]) if c["file"] != fname]
        data["chunks"] = [data["chunks"][i] for i in keep]
        data["vecs"] = [data["vecs"][i] for i in keep]
        del data["files"][fname]
        self._store(uid, name, data)
        return f"اتشال «{fname}» من «{name}»."

    def delete(self, uid, name):
        d = self._dir(uid, name)
        if not (d / "data.json").exists():
            raise BotError("المفكرة دي مش موجودة.")
        for f in d.iterdir():
            f.unlink()
        d.rmdir()
        return f"اتمسحت مفكرة «{name}» (ملفاتك الأصلية ما اتمسحتش)."

    def info(self, uid, name):
        data = self._load(uid, name)
        files = "\n".join(f"- {f}: {n} جزء" for f, n in data["files"].items()) or "(لسه من غير ملفات)"
        return f"مفكرة «{name}» — {len(data['chunks'])} جزء، موديل الفهرسة {data['embed_model']}\n{files}"

    def search(self, uid, name, query, k=6):
        """Hybrid ranking: embedding cosine + a small keyword-overlap boost (good for names/terms)."""
        data = self._load(uid, name)
        if not data["chunks"]:
            return []
        if data["embed_model"] != self.core.cfg.embed_model:
            raise BotError(f"المفكرة اتفهرست بموديل {data['embed_model']} مش {self.core.cfg.embed_model}. امسحها وأضف الملفات تاني.")
        qv = self.core._embed([query])[0]
        qn = math.sqrt(sum(x * x for x in qv)) or 1.0
        qt = tokens(query)
        scored = []
        for c, v in zip(data["chunks"], data["vecs"]):
            sim = sum(x * y for x, y in zip(qv, v)) / (qn * (math.sqrt(sum(x * x for x in v)) or 1.0))
            lex = len(qt & tokens(c["text"])) / (len(qt) or 1)
            scored.append((sim + 0.15 * lex, c))
        scored.sort(key=lambda t: -t[0])
        return [{"n": i + 1, "title": c["file"], "url": c["loc"], "text": c["text"]}
                for i, (_, c) in enumerate(scored[:k])]

    def summary(self, uid, name):
        data = self._load(uid, name)
        if not data["chunks"]:
            raise BotError("المفكرة فاضية.")
        out = []
        for f in list(data["files"])[:8]:
            cs = [c["text"] for c in data["chunks"] if c["file"] == f]
            pick = [cs[int(i * len(cs) / 8)] for i in range(min(8, len(cs)))] if len(cs) > 8 else cs
            prompt = (f"ده مقتطفات من ملف «{f}». لخّصها بالمصري في 4 إلى 6 نقاط قصيرة، من الكلام اللي قدامك بس وما تألفش:\n\n"
                      + "\n\n---\n".join(pick))
            with self.core.lock:
                out.append(f"📄 {f}\n" + self.core._call([{"role": "user", "content": prompt}]))
        return "\n\n".join(out)

    def quiz(self, uid, name, n=3):
        data = self._load(uid, name)
        if not data["chunks"]:
            raise BotError("المفكرة فاضية.")
        n = max(1, min(int(n), 5))
        idx = random.sample(range(len(data["chunks"])), min(n, len(data["chunks"])))
        src = [{"n": i + 1, "title": data["chunks"][j]["file"], "url": data["chunks"][j]["loc"]} for i, j in enumerate(idx)]
        body = "\n\n".join(f"[{i + 1}]\n{data['chunks'][j]['text']}" for i, j in enumerate(idx))
        prompt = ("من المقتطفات دي اعمل لي سؤال امتحان واحد لكل مقتطف، وبعد كل سؤال الإجابة الصح بالمصري، "
                  "ومن المقتطف بس. حط رقم المقتطف جنب كل إجابة زي [1]. ما تألفش.\n\n" + body)
        with self.core.lock:
            reply = self.core._call([{"role": "user", "content": prompt}])
        return self.core._finalize_citations(reply, src)

    # ---------- the /nb command ----------
    def command(self, uid, arg):
        parts = arg.strip().split(None, 2)
        sub = parts[0].lower() if parts else "help"
        rest = parts[1:] + [""] * (2 - len(parts[1:]))
        s = self.core._session(uid)
        if sub == "new":
            return self.new(uid, rest[0])
        if sub == "list":
            ns = self.names(uid)
            return "المفكرات: " + "، ".join(ns) if ns else "مفيش مفكرات. اعمل واحدة: /nb new اسم"
        if sub == "files":
            fs = self.available_files()
            return ("الملفات في " + str(self.core.cfg.docs_dir) + ":\n" + "\n".join(f"- {f}" for f in fs)) if fs \
                else f"مفيش ملفات في {self.core.cfg.docs_dir}"
        if sub == "add":
            return self.add(uid, rest[0], rest[1])
        if sub == "remove":
            return self.remove(uid, rest[0], rest[1])
        if sub == "delete":
            msg = self.delete(uid, rest[0])
            if s.get("notebook") == rest[0]:
                s["notebook"] = None
                s["mode"] = _core.DEFAULT_MODE
            return msg
        if sub == "info":
            return self.info(uid, rest[0] or s.get("notebook") or "")
        if sub == "use":
            self._load(uid, rest[0])
            s["notebook"], s["mode"] = rest[0], "notebook"
            return f"شغّال على مفكرة «{rest[0]}». اسأل براحتك، وهجاوب من ملفاتك بس. (/mode casual للخروج)"
        if sub in ("summary", "quiz"):
            name = s.get("notebook") if sub == "summary" and not rest[0] else (s.get("notebook") if sub == "quiz" else rest[0])
            if sub == "summary":
                name = rest[0] or s.get("notebook")
            if not name:
                raise BotError("اختار مفكرة الأول: /nb use اسم")
            return self.summary(uid, name) if sub == "summary" else self.quiz(uid, name, rest[0] if rest[0].isdigit() else 3)
        return ("/nb new اسم · /nb files · /nb add اسم ملف (أو *) · /nb use اسم · /nb list · /nb info [اسم]\n"
                "/nb summary [اسم] · /nb quiz [عدد] · /nb remove اسم ملف · /nb delete اسم")
