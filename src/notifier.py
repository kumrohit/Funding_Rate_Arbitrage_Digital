"""
Notification system.
Supports Telegram bot and console logging.
"""

import requests
from .logger import get_logger

logger = get_logger(__name__)


class Notifier:
    """
    Send alerts via Telegram and/or console.
    Set TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID in .env to enable Telegram.
    """

    def __init__(self, telegram_token: str = "", telegram_chat_id: str = ""):
        self.telegram_token = telegram_token
        self.telegram_chat_id = telegram_chat_id
        self._telegram_enabled = bool(telegram_token and telegram_chat_id)
        if self._telegram_enabled:
            logger.info("Telegram notifications enabled")
        else:
            logger.info("Telegram not configured — console-only notifications")

    def send(self, message: str) -> None:
        """Send alert to all configured channels."""
        logger.info("[ALERT] %s", message)
        if self._telegram_enabled:
            self._send_telegram(message)

    def _send_telegram(self, message: str) -> None:
        url = f"https://api.telegram.org/bot{self.telegram_token}/sendMessage"
        try:
            resp = requests.post(url, json={
                "chat_id": self.telegram_chat_id,
                "text": message,
                "parse_mode": "HTML",
            }, timeout=10)
            if not resp.ok:
                logger.warning("Telegram delivery failed: %s", resp.text)
        except requests.RequestException as exc:
            logger.warning("Telegram request failed: %s", exc)
