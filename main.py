import asyncio
import logging
import os
import re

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
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID", "0"))
PORT = int(os.getenv("PORT", "10000"))
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip() or None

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


def parse_command(text):
    match = COMMAND_RE.fullmatch((text or "").strip())
    if not match:
        return None

    count = int(match.group(1))
    delay = float(match.group(2) or 0)
    message_text = match.group(3).strip()

    if count < 1:
        raise ValueError("Количество должно быть положительным числом.")
    if delay < 0:
        raise ValueError("Задержка не может быть отрицательной.")
    if not message_text:
        raise ValueError("Текст внутри <soo> не должен быть пустым.")

    return count, delay, message_text


def is_admin(update):
    return (
        ADMIN_USER_ID > 0
        and update.effective_user is not None
        and update.effective_user.id == ADMIN_USER_ID
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await update.effective_message.reply_text(
        "PIXEL CHAT AUTOMATION подключён.\n"
        f"Твой Telegram ID: {user.id}\n"
        "Добавь этот ID в переменную ADMIN_USER_ID в настройках хостинга, "
        "чтобы включить управление.\n\n"
        "Пример: <soo=5>Привет</soo>\n"
        "С задержкой: <soo=5;delay=2>Привет</soo>\n"
        "Остановка: <soostop>"
    )


async def repeat_messages(chat_id, message_text, count, delay, bot):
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
                    log.warning(
                        "Telegram попросил подождать %.1f сек.; соблюдаю ожидание.",
                        wait_seconds,
                    )
                    await asyncio.sleep(wait_seconds)

            if delay and index < count - 1:
                await asyncio.sleep(delay)
    except asyncio.CancelledError:
        log.info("Задача в чате %s остановлена после %s сообщений.", chat_id, sent)
        raise
    except (Forbidden, TelegramError):
        log.exception("Telegram не разрешил продолжить отправку в чате %s.", chat_id)
    finally:
        active_tasks.pop(chat_id, None)
        log.info("Задача в чате %s завершена: %s из %s.", chat_id, sent, count)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    raw = message.text or ""
    normalized = raw.strip().lower()
    chat_id = update.effective_chat.id

    if normalized == "<soostop>":
        if not is_admin(update):
            return
        task = active_tasks.get(chat_id)
        if task and not task.done():
            task.cancel()
            await message.reply_text("Останавливаю повторение.")
        else:
            await message.reply_text("Сейчас ничего не отправляется.")
        return

    if not raw.lstrip().lower().startswith("<soo="):
        return
    if not is_admin(update):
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
    if existing and not existing.done():
        await message.reply_text(
            "В этом чате уже выполняется повторение. "
            "Отправь <soostop>, чтобы остановить его."
        )
        return

    task = asyncio.create_task(
        repeat_messages(chat_id, repeated_text, count, delay, context.bot)
    )
    active_tasks[chat_id] = task
    await message.reply_text(
        f"Начал отправку: {count} сообщений. "
        "Для остановки отправь <soostop>."
    )


def main():
    if not BOT_TOKEN:
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class SetupHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = (
                    "PIXEL CHAT AUTOMATION is deployed. "
                    "Add BOT_TOKEN in Render Environment to activate the bot.\\n"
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
        raise RuntimeError(
            "Не найдена RENDER_EXTERNAL_URL. Приложение должно запускаться на Render."
        )

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    log.info("PIXEL CHAT AUTOMATION запускается через Telegram webhook.")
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
