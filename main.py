import asyncio
import logging
import os
import re
import time

from dotenv import load_dotenv
from telegram import Update
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
PORT = int(os.getenv("PORT", "10000"))
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip() or None

# Public bot: modest anti-spam safeguards apply to every user.
MAX_MESSAGES_PER_REQUEST = 20
USER_COOLDOWN_SECONDS = 15

COMMAND_RE = re.compile(
    r"^<soo=(\d+)(?:;\s*delay=(\d+(?:\.\d+)?))?>([\s\S]*?)</soo>$",
    re.IGNORECASE,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("pixel-chat-automation")

active_tasks = {}
last_request_at = {}


def parse_command(text):
    match = COMMAND_RE.fullmatch((text or "").strip())
    if not match:
        return None

    count = int(match.group(1))
    delay = float(match.group(2) or 0)
    message_text = match.group(3).strip()

    if count < 1 or count > MAX_MESSAGES_PER_REQUEST:
        raise ValueError(
            f"Для общего доступа разрешено от 1 до {MAX_MESSAGES_PER_REQUEST} сообщений за команду."
        )
    if delay < 0:
        raise ValueError("Задержка не может быть отрицательной.")
    if not message_text:
        raise ValueError("Текст внутри <soo> не должен быть пустым.")

    return count, delay, message_text


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "PIXEL CHAT AUTOMATION готов к работе. Им может пользоваться любой участник чата.\n\n"
        "Пример: <soo=5>Привет</soo>\n"
        "С задержкой: <soo=5;delay=2>Привет</soo>\n"
        "Остановка своей задачи: <soostop>\n"
        f"Ограничение общего доступа: до {MAX_MESSAGES_PER_REQUEST} сообщений за команду."
    )


async def repeat_messages(chat_id, owner_id, message_text, count, delay, bot):
    sent = 0
    try:
        for index in range(count):
            while True:
                try:
                    await bot.send_message(chat_id=chat_id, text=message_text)
                    sent += 1
                    break
                except RetryAfter as exc:
                    wait_seconds = exc.retry_after
                    if hasattr(wait_seconds, "total_seconds"):
                        wait_seconds = wait_seconds.total_seconds()
                    wait_seconds = max(1, float(wait_seconds))
                    log.warning("Telegram requested a wait of %.1f seconds.", wait_seconds)
                    await asyncio.sleep(wait_seconds)

            if delay and index < count - 1:
                await asyncio.sleep(delay)
    except asyncio.CancelledError:
        log.info("Task in chat %s cancelled after %s messages.", chat_id, sent)
        raise
    except (Forbidden, TelegramError):
        log.exception("Telegram refused to continue sending in chat %s.", chat_id)
    finally:
        current = active_tasks.get(chat_id)
        if current and current["owner_id"] == owner_id:
            active_tasks.pop(chat_id, None)
        log.info("Task in chat %s finished: %s of %s.", chat_id, sent, count)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None or chat is None:
        return

    raw = message.text or ""
    normalized = raw.strip().lower()
    chat_id = chat.id

    if normalized == "<soostop>":
        current = active_tasks.get(chat_id)
        if current and current["owner_id"] == user.id:
            current["task"].cancel()
            await message.reply_text("Останавливаю твою отправку.")
        else:
            await message.reply_text("У тебя нет активной задачи в этом чате.")
        return

    if not raw.lstrip().lower().startswith("<soo="):
        return

    try:
        parsed = parse_command(raw)
    except ValueError as exc:
        await message.reply_text(str(exc))
        return

    if parsed is None:
        return

    count, delay, repeated_text = parsed
    existing = active_tasks.get(chat_id)
    if existing and not existing["task"].done():
        await message.reply_text("В этом чате уже выполняется задача. Дождись её завершения.")
        return

    key = (chat_id, user.id)
    now = time.monotonic()
    remaining = USER_COOLDOWN_SECONDS - (now - last_request_at.get(key, 0))
    if remaining > 0:
        await message.reply_text(f"Подожди ещё {int(remaining) + 1} сек. перед следующей командой.")
        return

    last_request_at[key] = now
    task = asyncio.create_task(
        repeat_messages(chat_id, user.id, repeated_text, count, delay, context.bot)
    )
    active_tasks[chat_id] = {"task": task, "owner_id": user.id}
    await message.reply_text(
        f"Начал отправку: {count} сообщений. Для остановки отправь <soostop>."
    )


def main():
    if not BOT_TOKEN:
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class SetupHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = (
                    "PIXEL CHAT AUTOMATION is deployed. "
                    "Set BOT_TOKEN in Render Environment to activate the Telegram bot.\n"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format_string, *args):
                log.info("Setup page: " + format_string, *args)

        log.warning("BOT_TOKEN is not configured; waiting for Render Environment setup.")
        HTTPServer(("0.0.0.0", PORT), SetupHandler).serve_forever()
        return

    if not RENDER_EXTERNAL_URL:
        raise RuntimeError("RENDER_EXTERNAL_URL is missing; run this service on Render.")

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    log.info("PIXEL CHAT AUTOMATION starting with Telegram webhook.")
    app.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path="telegram-webhook",
        webhook_url=f"{RENDER_EXTERNAL_URL}/telegram-webhook",
        secret_token=WEBHOOK_SECRET,
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":
    main()
