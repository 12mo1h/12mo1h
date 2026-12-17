#!/usr/bin/env python3
"""Command-line interface for Retro AI (runs on this machine, so it is the owner)."""
import sys

import core


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    r = core.Retro()
    print("جاهز. اكتب براحتك.  /help للأوامر  /exit بيحفظ الذاكرة ويقفل\n")
    me = core.LOCAL_OWNER
    while True:
        try:
            text = input("أنا: ").strip()
        except (EOFError, KeyboardInterrupt):
            text = "/exit"
        if not text:
            continue
        try:
            if text == "/exit":
                try:
                    print("[" + r.new_conversation(me) + "]")
                except core.BotError as e:
                    print("[ما اتحفظتش الذاكرة]", e)
                return
            if text.startswith("/"):
                name, _, arg = text[1:].partition(" ")
                print(r.run_tool(me, name, arg))
            else:
                print(f"\nصاحبي: {r.chat(me, text)}\n")
        except core.BotError as e:
            print("[خطأ]", e)


if __name__ == "__main__":
    main()
