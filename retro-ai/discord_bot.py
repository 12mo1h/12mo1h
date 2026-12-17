#!/usr/bin/env python3
"""Discord interface for Retro AI (reference implementation, discord.py).

It does NOT hold the brain. It forwards messages to the Retro web server's
authenticated /v1 API, so there is ONE core with ONE memory shared with the
web UI. Run `python3 web.py` first, then this.

Needs:  pip install discord.py
Env:    DISCORD_TOKEN       bot token (keep it OUT of the code and the repo)
        RETRO_API_KEY       same secret the web server runs with (16+ chars)
        RETRO_OWNER_ID      your Discord user id
        RETRO_API_URL       default http://127.0.0.1:8765
        RETRO_DISCORD_PUBLIC=1   let others chat on @mention (no memory for them)
        RETRO_DISCORD_CHANNELS   comma ids; limits public replies to these channels
        RETRO_DISCORD_GUILD      your server id (makes /retro show up instantly)
In the Developer Portal enable the "Message Content Intent" and untick "Public Bot".
"""
import asyncio
import json
import os
import re
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("RETRO_API_URL", "http://127.0.0.1:8765").rstrip("/")
KEY = os.environ.get("RETRO_API_KEY", "")
OWNER = os.environ.get("RETRO_OWNER_ID", "").strip()
PUBLIC = os.environ.get("RETRO_DISCORD_PUBLIC", "0") == "1"
CHANNELS = {c.strip() for c in os.environ.get("RETRO_DISCORD_CHANNELS", "").split(",") if c.strip()}


def split_message(text, limit=1900):
    """Discord rejects messages over 2000 chars. Split on paragraph/line/space."""
    text = text.strip() or "(فاضي)"
    parts = []
    while len(text) > limit:
        cut = max(text.rfind("\n\n", 0, limit), text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    parts.append(text)
    return parts


def should_reply(author_id, is_dm, mentioned, channel_id, owner=None, public=None, channels=None):
    """Who gets an answer. The owner: DM always, server on @mention.
    Strangers' DMs are ignored. Others in a server only if PUBLIC and @mentioned."""
    owner = OWNER if owner is None else owner
    public = PUBLIC if public is None else public
    channels = CHANNELS if channels is None else channels
    if owner and str(author_id) == owner:
        return is_dm or mentioned
    if is_dm or not public or not mentioned:
        return False
    return not channels or str(channel_id) in channels


def clean_mention(content, bot_id):
    return re.sub(rf"<@!?{bot_id}>", "", content).strip()


def call(path, payload):
    """Blocking call to the Retro API. Raises RuntimeError(message) on any failure."""
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {KEY}"})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get("error", "")
        except Exception:
            msg = ""
        raise RuntimeError(msg or f"خطأ {e.code} من ريترو")
    except OSError as e:
        raise RuntimeError(f"مش قادر أوصل لريترو على {BASE}. شغّل web.py الأول. ({e})")


def build_client():
    import discord
    from discord import app_commands

    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)
    guild_id = os.environ.get("RETRO_DISCORD_GUILD", "").strip()

    @client.event
    async def on_ready():
        if guild_id.isdigit():
            g = discord.Object(id=int(guild_id))
            tree.copy_global_to(guild=g)
            await tree.sync(guild=g)
        else:
            await tree.sync()
        print("ريترو شغّال على ديسكورد:", client.user)

    @client.event
    async def on_message(m):
        if m.author.bot or client.user is None:
            return
        mentioned = client.user in m.mentions
        if not should_reply(m.author.id, m.guild is None, mentioned, m.channel.id):
            return
        text = clean_mention(m.content, client.user.id)
        if not text:
            return
        async with m.channel.typing():
            try:
                j = await asyncio.to_thread(call, "/v1/chat", {"user": str(m.author.id), "text": text})
                parts = split_message(j["reply"])
            except RuntimeError as e:
                parts = [str(e)[:1900]]
        await m.reply(parts[0], mention_author=False)
        for p in parts[1:]:
            await m.channel.send(p)

    @tree.command(name="retro", description="أوامر ريترو (help لقايمة الأوامر)")
    @app_commands.describe(name="اسم الأمر مثلاً help أو people", arg="الكلام بعد الأمر (اختياري)")
    async def retro(interaction: discord.Interaction, name: str, arg: str = ""):
        await interaction.response.defer(ephemeral=True)   # only the caller sees the answer
        try:
            j = await asyncio.to_thread(call, "/v1/tool", {"user": str(interaction.user.id), "name": name, "arg": arg})
            parts = split_message(j["result"])
        except RuntimeError as e:
            parts = [str(e)[:1900]]
        for p in parts:
            await interaction.followup.send(p, ephemeral=True)

    return client


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    token = os.environ.get("DISCORD_TOKEN", "")
    if not token or len(KEY) < 16 or not OWNER:
        sys.exit("لازم تحدد DISCORD_TOKEN و RETRO_API_KEY (16+ حرف) و RETRO_OWNER_ID.")
    build_client().run(token)


if __name__ == "__main__":
    main()
