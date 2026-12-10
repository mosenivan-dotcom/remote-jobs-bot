"""Test harness: feeds updates to the real dispatcher with a fake Telegram API session."""

import itertools
from collections.abc import AsyncGenerator, Mapping
from datetime import UTC, datetime
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import EditMessageText, GetFile, SendMessage, TelegramMethod
from aiogram.methods.base import TelegramType
from aiogram.types import (
    CallbackQuery,
    Chat,
    Document,
    File,
    InlineKeyboardMarkup,
    Message,
    Update,
    User,
)

from app.bot.dispatcher import create_dispatcher
from app.core.limits import RateLimiter
from app.core.search import SearchService
from app.core.service import ProfileService

USER_ID = 1001


class FakeSession(BaseSession):
    """Records every Bot API call and returns plausible results without network."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[TelegramMethod[Any]] = []
        self.files: dict[str, bytes] = {}
        self._ids = itertools.count(1000)

    async def close(self) -> None:
        return None

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[TelegramType],
        timeout: int | None = None,  # noqa: ASYNC109 - aiogram signature
    ) -> TelegramType:
        self.requests.append(method)
        result: Any
        if isinstance(method, SendMessage | EditMessageText):
            result = Message(
                message_id=next(self._ids),
                date=datetime.now(UTC),
                chat=Chat(id=USER_ID, type="private"),
                text=method.text,
            ).as_(bot)
        elif isinstance(method, GetFile):
            result = File(file_id=method.file_id, file_unique_id="u", file_path=method.file_id).as_(
                bot
            )
        else:
            result = True
        return result  # type: ignore[no-any-return]

    async def stream_content(
        self,
        url: str,
        headers: Mapping[str, Any] | None = None,
        timeout: int = 30,  # noqa: ASYNC109 - aiogram signature
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        file_id = url.rsplit("/", 1)[-1]
        yield self.files[file_id]


class MemoryCounters:
    def __init__(self) -> None:
        self.values: dict[str, int] = {}

    async def incr(self, name: str) -> int:
        self.values[name] = self.values.get(name, 0) + 1
        return self.values[name]

    async def expire(self, name: str, time: int) -> bool:
        return True


class BotHarness:
    def __init__(
        self,
        service: ProfileService,
        search: SearchService,
        rate_limit: int = 1000,
        policy_url: str | None = None,
    ) -> None:
        self.session = FakeSession()
        self.bot = Bot(
            "42:TEST",
            session=self.session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        self.storage = MemoryStorage()
        self.dp: Dispatcher = create_dispatcher(
            self.storage,
            service,
            search,
            RateLimiter(MemoryCounters(), rate_limit, 60),
            policy_url=policy_url,
            resume_max_bytes=10_000,
        )
        self._update_ids = itertools.count(1)
        self._seen = 0

    def _message(self, chat_type: str = "private", **fields: Any) -> Message:
        return Message(
            message_id=next(self._update_ids),
            date=datetime.now(UTC),
            chat=Chat(id=USER_ID, type=chat_type),
            from_user=User(id=USER_ID, is_bot=False, first_name="Test"),
            **fields,
        )

    async def send_text(self, text: str, chat_type: str = "private") -> None:
        update = Update(
            update_id=next(self._update_ids), message=self._message(chat_type, text=text)
        )
        await self.dp.feed_update(self.bot, update)

    async def send_document(
        self, data: bytes, name: str = "cv.pdf", size: int | None = None
    ) -> None:
        file_id = f"file{len(self.session.files)}"
        self.session.files[file_id] = data
        document = Document(
            file_id=file_id,
            file_unique_id=file_id,
            file_name=name,
            file_size=len(data) if size is None else size,
        )
        update = Update(update_id=next(self._update_ids), message=self._message(document=document))
        await self.dp.feed_update(self.bot, update)

    async def press(self, callback_data: str) -> None:
        update = Update(
            update_id=next(self._update_ids),
            callback_query=CallbackQuery(
                id=str(next(self._update_ids)),
                from_user=User(id=USER_ID, is_bot=False, first_name="Test"),
                chat_instance="ci",
                message=self._message(text="previous"),
                data=callback_data,
            ),
        )
        await self.dp.feed_update(self.bot, update)

    def new_requests(self) -> list[TelegramMethod[Any]]:
        """Bot API calls made since the previous call of this method."""
        requests = self.session.requests[self._seen :]
        self._seen = len(self.session.requests)
        return requests

    def replies(self) -> list[str]:
        """Texts of messages sent or edited since the previous check."""
        return [
            request.text or ""
            for request in self.new_requests()
            if isinstance(request, SendMessage | EditMessageText)
        ]

    def last_markup(self) -> InlineKeyboardMarkup | None:
        for request in reversed(self.session.requests):
            if isinstance(request, SendMessage | EditMessageText):
                markup = request.reply_markup
                return markup if isinstance(markup, InlineKeyboardMarkup) else None
        return None

    def buttons(self) -> dict[str, str]:
        """Text -> callback data of the last inline keyboard."""
        markup = self.last_markup()
        if markup is None:
            return {}
        return {
            button.text: button.callback_data or button.url or ""
            for row in markup.inline_keyboard
            for button in row
        }
