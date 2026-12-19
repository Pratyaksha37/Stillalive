import smtplib
from email.message import EmailMessage

import httpx

from stillalive.config import get_settings


class ChannelError(Exception):
    pass


def send_email(to: str, subject: str, body: str) -> None:
    s = get_settings()
    if not s.smtp_host:
        raise ChannelError("SMTP is not configured")
    msg = EmailMessage()
    msg["From"] = s.smtp_from
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
        smtp.starttls()
        if s.smtp_user:
            smtp.login(s.smtp_user, s.smtp_password)
        smtp.send_message(msg)


def send_telegram(chat_id: str, text: str, http: httpx.Client | None = None) -> None:
    token = get_settings().telegram_bot_token
    if not token:
        raise ChannelError("Telegram bot token is not configured")
    client = http or httpx.Client(timeout=15)
    resp = client.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
    )
    if resp.status_code != 200:
        raise ChannelError(f"Telegram returned {resp.status_code}: {resp.text[:200]}")
