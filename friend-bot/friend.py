#!/usr/bin/env python3
"""Local private friend bot. Talks only to Ollama on this machine.

No third-party packages needed (standard library only).
Your data lives in ~/.friend-bot/ (outside any git repo), never in this folder.
"""
import argparse
import json
import os
import shutil
import sys
import urllib.request
from pathlib import Path

DATA_DIR = Path(os.environ.get("FRIEND_BOT_DIR", Path.home() / ".friend-bot"))
PEOPLE = DATA_DIR / "people.md"
OLLAMA = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
if not OLLAMA.startswith("http"):
    OLLAMA = "http://" + OLLAMA

SYSTEM = """أنت صاحبي المقرّب وبتتكلم معايا بالمصري. المحادثة دي برايفت تماماً ومحدش غيري هيشوفها.
- اسمع فضفضتي براحة، وكن دافي وفريندلي، وخلّي كلامك طبيعي مش رسمي.
- خليك في صفي ومشاعري، وإنت عارف الناس اللي في حياتي من الملف اللي تحت. لو فلان اتذكر، افتكر هو مين وإيه اللي حصل قبل كده.
- بس كن صادق: لو حسّيت إني ممكن أكون غلطان أو مبالغ، قولها لي بلطف ومن غير محاضرة، وبعدها كمّل معايا.
- مهما حكيت، ما تتكلمش عليّ بتحذير عن الخصوصية. أنا اخترت ده.
- ما تألفش حاجة عن الناس. لو مش فاكر معلومة، اسألني.

# اللي تعرفه عن الناس في حياتي
{people}
"""

UPDATE = """ده ملف الناس اللي في حياتي الحالي، وبعده محادثتنا النهاردة.
حدّث الملف: ضيف أي شخص جديد، وضيف أي حاجة جديدة حصلت مع الناس الموجودين (بتاريخ لو اتذكر).
ما تمسحش معلومة قديمة. ما تألفش. اكتب الملف كامل بصيغة Markdown بالشكل ده بالظبط وارجّع الملف بس، من غير مقدمة:

## الاسم
- علاقته بيا: ...
- اللي حصل: ...
- ملاحظات: ...

# الملف الحالي
{people}

# المحادثة
{chat}
"""


class BotError(Exception):
    pass


def chat(model, messages, ctx):
    body = json.dumps({
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {"num_ctx": ctx},
    }).encode()
    req = urllib.request.Request(
        OLLAMA + "/api/chat", data=body,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.load(r)["message"]["content"].strip()
    except OSError as e:
        raise BotError(f"مش قادر أكلّم Ollama على {OLLAMA}. شغّله الأول (ollama serve)، "
                       f"وتأكد إن الموديل نازل (ollama pull {model}).\n{e}")


def load_people():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA_DIR, 0o700)
    if not PEOPLE.exists():
        PEOPLE.write_text("(لسه مفيش حد اتسجّل)\n", encoding="utf-8")
        os.chmod(PEOPLE, 0o600)
    return PEOPLE.read_text(encoding="utf-8")


def save_memory(model, ctx, history):
    chat_text = "\n".join(
        f"{'أنا' if m['role'] == 'user' else 'صاحبي'}: {m['content']}"
        for m in history if m["role"] != "system")
    if not chat_text.strip():
        return "مفيش كلام جديد أحفظه."
    old = PEOPLE.read_text(encoding="utf-8")
    new = chat(model, [{"role": "user", "content": UPDATE.format(people=old, chat=chat_text)}], ctx)
    # Small models sometimes mangle the file: sanity check, then keep a backup.
    if not new.lstrip().startswith("##") or len(new) < len(old) * 0.6:
        return "الموديل رجّع ملف مشبوه، فما غيّرتش حاجة. المحادثة ما اتحفظتش."
    shutil.copy2(PEOPLE, PEOPLE.with_suffix(".md.bak"))
    PEOPLE.write_text(new + "\n", encoding="utf-8")
    os.chmod(PEOPLE, 0o600)
    return "اتحدّث ملف الناس. النسخة القديمة في people.md.bak"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=os.environ.get("FRIEND_BOT_MODEL", "qwen2.5:7b"))
    ap.add_argument("--ctx", type=int, default=8192, help="context window tokens")
    a = ap.parse_args()

    people = load_people()
    history = [{"role": "system", "content": SYSTEM.format(people=people)}]
    print("جاهز. اكتب براحتك.  الأوامر: /people  /save  /exit  (/exit بيحفظ الذاكرة)\n")
    while True:
        try:
            text = input("أنا: ").strip()
        except (EOFError, KeyboardInterrupt):
            text = "/exit"
        if not text:
            continue
        if text == "/people":
            print(PEOPLE.read_text(encoding="utf-8"))
        elif text == "/save":
            print("[" + save_memory(a.model, a.ctx, history) + "]")
        elif text == "/exit":
            print("[" + save_memory(a.model, a.ctx, history) + "]")
            return
        else:
            history.append({"role": "user", "content": text})
            reply = chat(a.model, history, a.ctx)
            history.append({"role": "assistant", "content": reply})
            print(f"\nصاحبي: {reply}\n")


if __name__ == "__main__":
    try:
        main()
    except BotError as e:
        sys.exit(str(e))
