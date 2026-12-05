"""Sends messages to your Telegram chat. Token and chat id come from environment variables."""
from __future__ import annotations

import os

import requests


_chat_cache: str | None = None


def _discover_chat(token: str) -> str | None:
    """No TELEGRAM_CHAT_ID set: use the private chat of whoever sent /start to the bot."""
    global _chat_cache
    if _chat_cache:
        return _chat_cache
    from pathlib import Path
    saved = Path("data/telegram_chat.txt")
    if saved.exists() and saved.read_text().strip():
        _chat_cache = saved.read_text().strip()
        return _chat_cache
    try:
        r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=30).json()
        if not r.get("ok"):
            print(f"[telegram] getUpdates feilet: {r.get('error_code')} {r.get('description')}")
        else:
            print(f"[telegram] getUpdates ok, {len(r.get('result') or [])} meldinger til boten")
        for u in reversed(r.get("result") or []):
            c = ((u.get("message") or {}).get("chat") or {})
            if c.get("type") == "private" and c.get("id"):
                _chat_cache = str(c["id"])
                saved.parent.mkdir(exist_ok=True)
                saved.write_text(_chat_cache)          # Telegram forgets /start after 24 h
                return _chat_cache
    except Exception:
        pass
    print("[telegram] fant ingen chat – send /start til boten din i Telegram")
    return None


def send(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID") or (_discover_chat(token) if token else None)
    if not token or not chat:
        print("[telegram] ikke satt opp – meldingen skrives her i stedet:\n" + text)
        return False
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat, "text": text, "disable_web_page_preview": True},
        timeout=30,
    )
    if not r.ok:
        print(f"[telegram] feil {r.status_code}: {r.text[:200]}")
    return r.ok
