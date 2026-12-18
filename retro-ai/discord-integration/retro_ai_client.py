"""Bridge from the Discord bot to the local Retro AI (the private brain on your PC).

The bot keeps all its rule-based answers. Only when those have nothing to say does it
ask Retro AI, through the authenticated /v1 API. Retro AI decides who is the owner
(its RETRO_OWNER_ID = your Discord id); everyone else is a plain user without personal memory.

Env (all optional; unset RETRO_AI_KEY = the bridge is off and nothing changes):
  RETRO_AI_KEY      same secret Retro AI runs with as RETRO_API_KEY (16+ chars). Keep it out of git.
  RETRO_AI_URL      default http://127.0.0.1:8765  (the bot must run on the same PC, or reach it via Tailscale)
  RETRO_AI_FOR      "owner" (default: only the server owner gets AI answers) or "everyone"
  RETRO_AI_TIMEOUT  seconds, default 90 (a local model can be slow)
  RETRO_AI_FIRST    1 (default) = Retro AI answers first and understands what you mean; the old rules keep only
                    what the AI cannot know (live server facts, how-to, QR, teaching). 0 = old rules first.
"""
import logging
import os
from typing import Any, Optional

import aiohttp

logger = logging.getLogger("retro.discord.ai")
MAX_REPLY = 1800


def _cfg():
    return {
        "key": os.environ.get("RETRO_AI_KEY", "").strip(),
        "url": os.environ.get("RETRO_AI_URL", "http://127.0.0.1:8765").strip().rstrip("/"),
        "who": os.environ.get("RETRO_AI_FOR", "owner").strip().lower(),
        "timeout": float(os.environ.get("RETRO_AI_TIMEOUT", "90") or 90),
    }


def enabled() -> bool:
    return len(_cfg()["key"]) >= 16


def allowed_for(message: Any) -> bool:
    """Who may be answered by the AI. The server owner always; others only if RETRO_AI_FOR=everyone."""
    if not enabled():
        return False
    if _cfg()["who"] == "everyone":
        return True
    guild, author = getattr(message, "guild", None), message.author
    return bool(guild is not None and author.id == getattr(guild, "owner_id", None))


def first_for(message: Any) -> bool:
    """Should Retro AI see this message BEFORE the old canned rules?"""
    return allowed_for(message) and os.environ.get("RETRO_AI_FIRST", "1").strip() != "0"


async def ask(user_id: int, text: str) -> Optional[str]:
    """Returns Retro AI's reply, or None on ANY problem (the bot then falls back to its old answers)."""
    c = _cfg()
    if not enabled():
        return None
    try:
        timeout = aiohttp.ClientTimeout(total=c["timeout"])
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.post(
                c["url"] + "/v1/chat",
                json={"user": str(user_id), "text": text},
                headers={"Authorization": "Bearer " + c["key"]},
            ) as r:
                if r.status != 200:
                    logger.warning("Retro AI answered HTTP %s", r.status)  # never log the key or the body
                    return None
                data = await r.json()
    except Exception as e:  # network down, model busy, bad json...
        logger.warning("Retro AI unreachable: %s", type(e).__name__)
        return None
    reply = str(data.get("reply", "")).strip()
    if not reply:
        return None
    return reply[:MAX_REPLY]
