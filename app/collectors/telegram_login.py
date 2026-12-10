"""One-time login of the collector's Telegram account: `make tg-login`.

The owner types the phone number and the code in this terminal; the session file is saved
to TELEGRAM_SESSION_PATH (git-ignored). Nothing personal is printed or logged.
"""

import asyncio
import sys

from app.collectors.telegram import create_client
from app.config import get_settings


async def main() -> int:
    settings = get_settings()
    if settings.telegram_api_id is None or settings.telegram_api_hash is None:
        print("TELEGRAM_API_ID и TELEGRAM_API_HASH не заданы в .env")
        return 1
    client = create_client(
        settings.telegram_session_path,
        settings.telegram_api_id,
        settings.telegram_api_hash.get_secret_value(),
        settings.telegram_flood_wait_max_seconds,
    )
    await client.start()  # asks for the phone, the code and the 2FA password if set
    try:
        authorized = await client.is_user_authorized()
    finally:
        await client.disconnect()
    print("Вход выполнен, сессия сохранена." if authorized else "Вход не выполнен.")
    return 0 if authorized else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
