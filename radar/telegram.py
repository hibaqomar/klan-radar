"""Sends messages to your Telegram chat. Token and chat id come from environment variables."""
from __future__ import annotations

import os

import requests


def send(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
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
