"""Minimal Telegram Bot API client (no extra dependencies).

Configured with TELEGRAM_BOT_TOKEN and TELEGRAM_BOT_USERNAME. When the token
is missing every call is a no-op, so the CRM works the same without a bot.
"""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

logger = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/{method}"


def is_configured():
    return bool(settings.TELEGRAM_BOT_TOKEN)


def link_url(token):
    """Deep link that opens the bot and sends ``/start <token>``."""
    if not (is_configured() and settings.TELEGRAM_BOT_USERNAME):
        return ""
    return f"https://t.me/{settings.TELEGRAM_BOT_USERNAME}?start={token}"


def call(method, **params):
    if not is_configured():
        return None
    request = urllib.request.Request(
        API.format(token=settings.TELEGRAM_BOT_TOKEN, method=method),
        data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        logger.warning("Telegram %s failed: %s", method, error)
        return None
    if not payload.get("ok"):
        logger.warning("Telegram %s refused: %s", method, payload.get("description"))
        return None
    return payload.get("result")


def send_message(chat_id, text):
    if not chat_id:
        return False
    return call(
        "sendMessage",
        chat_id=chat_id,
        text=text,
        disable_web_page_preview=True,
    ) is not None


def get_updates(offset=None):
    params = {"timeout": 0, "allowed_updates": ["message"]}
    if offset is not None:
        params["offset"] = offset
    return call("getUpdates", **params) or []
