import asyncio
import logging
import os
import re

from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.errors import FloodWaitError

load_dotenv()

API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
SESSION_NAME = os.getenv("SESSION_NAME", "pixel_chat_automation")

# A deliberate per-command ceiling prevents accidental runaway sending.
MAX_MESSAGES = 30
MIN_DELAY = 0
MAX_DELAY = 3600

COMMAND_RE = re.compile(
    r"^<soo=(\d+)(?:;\s*delay=(\d+(?:\.\d+)?))?>([\s\S]*?)</soo>$",
    re.IGNORECASE,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("pixel-chat-automation")


def parse_command(text):
    match = COMMAND_RE.fullmatch((text or "").strip())
    if not match:
        return None

    count = int(match.group(1))
    delay = float(match.group(2) or 0)
    message = match.group(3).strip()

    if not message:
        raise ValueError("Текст внутри <soo> не должен быть пустым.")
    if count < 1 or count > MAX_MESSAGES:
        raise ValueError(f"Количество должно быть от 1 до {MAX_MESSAGES}.")
    if delay < MIN_DELAY or delay > MAX_DELAY:
        raise ValueError("Задержка должна быть от 0 до 3600 секунд.")

    return count, delay, message


async def main():
    if not API_ID or not API_HASH:
        raise RuntimeError("Укажи API_ID и API_HASH в переменных окружения.")

    client = TelegramClient(SESSION_NAME, API_ID, API_HASH)

    @client.on(events.NewMessage(outgoing=True))
    async def repeat_handler(event):
        raw = event.raw_text or ""
        if not raw.lstrip().lower().startswith("<soo="):
            return

        try:
            parsed = parse_command(raw)
        except ValueError as exc:
            await event.reply(str(exc))
            return

        if parsed is None:
            return

        count, delay, message = parsed
        log.info("Запрос повторения: %s сообщений, задержка %s сек.", count, delay)

        # Remove the command so only the requested messages remain in the chat.
        try:
            await event.delete()
        except Exception:
            log.warning("Не удалось удалить исходную команду.")

        for index in range(count):
            try:
                await client.send_message(event.chat_id, message)
            except FloodWaitError as exc:
                # Respect Telegram's server-provided wait; never try to bypass it.
                wait_seconds = int(exc.seconds)
                log.warning("Telegram попросил подождать %s сек.", wait_seconds)
                await asyncio.sleep(wait_seconds)
                await client.send_message(event.chat_id, message)
            except Exception:
                log.exception("Ошибка отправки сообщения %s из %s.", index + 1, count)
                break

            if delay and index < count - 1:
                await asyncio.sleep(delay)

        log.info("Задача завершена.")

    await client.start()
    me = await client.get_me()
    log.info("PIXEL CHAT AUTOMATION запущен для аккаунта %s.", me.id)
    await client.run_until_disconnected()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Остановка.")
