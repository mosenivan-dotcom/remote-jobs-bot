"""All user-facing bot texts (Russian, HTML parse mode). No text literals in handlers."""

from html import escape

from app.core.clarify import ANY, QuestionKey
from app.core.profile_edit import EditableField
from app.core.search import VacancyCard
from app.core.service import StoredData
from app.llm.schemas import Profile
from app.resume.extract import ResumeErrorCode

# --- onboarding ---------------------------------------------------------------

WELCOME = (
    "Привет! Я подбираю <b>только полностью удалённые</b> вакансии под ваше резюме — "
    "из любых сфер, не только IT. Гибрид и офис не показываю.\n\n"
    "Как это работает: вы присылаете резюме, я задаю пару вопросов и собираю подборку "
    "с объяснением, почему каждая вакансия подходит.\n\n"
    "Чтобы продолжить, нужно согласие на обработку персональных данных."
)
BTN_AGREE = "Согласен"
BTN_POLICY = "Политика"
CONSENT_REQUIRED = "Сначала нужно согласие на обработку данных — нажмите /start."
CONSENT_THANKS = "Спасибо! Согласие сохранено."
WELCOME_BACK = (
    "С возвращением! Профиль на месте.\n/profile — посмотреть и изменить\n/resume — новое резюме"
)

POLICY_SUMMARY = (
    "<b>Как мы обращаемся с вашими данными</b>\n\n"
    "• Храним: Telegram ID, текст резюме <b>без контактов</b>, профиль поиска, "
    "дату согласия, историю подборок.\n"
    "• Исходный файл резюме не сохраняем — только извлечённый текст.\n"
    "• Телефон, email, адрес, ссылки и ФИО вырезаем до любой автоматической обработки.\n"
    "• Для разбора резюме и подбора вакансий используем языковую модель зарубежного "
    "провайдера (текст и профиль — без контактов).\n"
    "• Не откликаемся на вакансии от вашего имени и не передаём резюме работодателям.\n"
    "• /delete_me удаляет всё без следа."
)
BTN_POLICY_FULL = "Полный текст политики"

# --- resume -------------------------------------------------------------------

ASK_RESUME = (
    "Пришлите резюме файлом <b>PDF или DOCX</b> (до 10 МБ) или просто текстом в сообщении.\n"
    "Нет резюме — нажмите кнопку, задам 4 коротких вопроса."
)
BTN_NO_RESUME = "Нет резюме"
PARSING = "Разбираю резюме…"
ALREADY_PARSING = (
    "Ещё разбираю предыдущее резюме, подождите. Если резюме длинное и пришло несколькими "
    "сообщениями — лучше пришлите его файлом."
)
PARSE_LIMIT = "Слишком много резюме за час. Попробуйте позже — профиль можно поправить в /profile."
LLM_FAILED = (
    "Не получилось разобрать резюме — сервис сейчас перегружен. "
    "Попробуйте ещё раз через минуту или нажмите «Нет резюме»."
)
FILE_TOO_LARGE = "Файл больше 10 МБ. Пришлите файл поменьше или текст резюме сообщением."
RESUME_ERRORS: dict[ResumeErrorCode, str] = {
    ResumeErrorCode.TOO_LARGE: FILE_TOO_LARGE,
    ResumeErrorCode.UNSUPPORTED: (
        "Этот формат не подходит. Нужен PDF или DOCX (файлы с макросами не принимаю) "
        "— или пришлите текст сообщением."
    ),
    ResumeErrorCode.BROKEN: "Не смог открыть файл — похоже, он повреждён. Попробуйте другой.",
    ResumeErrorCode.TOO_COMPLEX: (
        "Файл слишком тяжёлый для разбора. Пришлите другой файл или текст резюме сообщением."
    ),
    ResumeErrorCode.TOO_SHORT: (
        "Слишком мало текста для резюме (нужно хотя бы 100 символов). Пришлите резюме "
        "целиком — файлом или текстом: опыт, должности, навыки. Если PDF — это скан, "
        "скопируйте текст в сообщение или нажмите «Нет резюме»."
    ),
}

FORM_ROLE = "Кем хотите работать? Напишите должность, например «бухгалтер» или «дизайнер»."
FORM_EXPERIENCE = "Сколько лет опыта в этой роли?"
FORM_EXPERIENCE_OPTIONS: dict[str, str] = {
    "0": "Нет опыта",
    "1": "1–2 года",
    "3": "3–5 лет",
    "6": "6+ лет",
}
FORM_SKILLS = "Перечислите главные навыки через запятую."
FORM_SALARY = "Минимальная зарплата в месяц?"
FORM_ROLE_EMPTY = "Напишите должность словами, пожалуйста."

# --- profile ------------------------------------------------------------------

UNDERSTOOD = "<b>Понял так:</b>"
BTN_RIGHT = "Верно"
BTN_FIX = "Исправить"
BTN_EDIT = "Изменить"
BTN_NEW_RESUME = "Новое резюме"
BTN_DONE = "Готово"
PROFILE_READY = "Профиль готов ✅ Посмотреть и изменить его можно в /profile."
PROFILE_SAVED = "Сохранил изменения ✅ Новая подборка по обновлённому профилю — /search"
NO_PROFILE = "Профиля пока нет. Пришлите резюме — /resume"
CHOOSE_FIELD = "Что исправить?"
ENTER_VALUE = "Напишите новое значение."
ENTER_LIST = "Напишите новые значения через запятую."
ENTER_TIMEZONE = "Напишите часовой пояс, например «UTC+3», «МСК+2» или «любой»."
CHOOSE_VALUE = "Выберите вариант:"
EDIT_FAILED = "Не понял значение. Попробуйте ещё раз."
SESSION_EXPIRED = "Эта кнопка устарела. Начните заново: /start"

FIELD_NAMES: dict[EditableField, str] = {
    EditableField.ROLES: "Роли",
    EditableField.SKILLS: "Навыки",
    EditableField.EXPERIENCE_YEARS: "Опыт, лет",
    EditableField.LEVEL: "Уровень",
    EditableField.LANGUAGES: "Языки",
    EditableField.SALARY_MIN: "Зарплата от",
    EditableField.SPHERES: "Сферы",
    EditableField.EMPLOYMENT_FORM: "Оформление",
    EditableField.TIMEZONE: "Часовой пояс",
    EditableField.EMPLOYMENT_TYPE: "Занятость",
}

CHOICE_LABELS: dict[str, str] = {
    "intern": "Стажёр",
    "junior": "Junior",
    "middle": "Middle",
    "senior": "Senior",
    "lead": "Lead / руководитель",
    "labor_contract": "ТК (трудовой договор)",
    "contractor": "ИП / самозанятость",
    "full": "Полная",
    "part": "Частичная",
    "project": "Проектная",
    ANY: "Любое",
}

# --- clarifying questions -----------------------------------------------------

QUESTIONS: dict[QuestionKey, str] = {
    QuestionKey.SALARY_MIN: "Минимальная зарплата в месяц, на руки?",
    QuestionKey.EMPLOYMENT_FORM: "Какое оформление подходит?",
    QuestionKey.TIMEZONE: "В каком часовом поясе удобно работать?",
    QuestionKey.EMPLOYMENT_TYPE: "Какая занятость нужна?",
}
TIMEZONE_LABELS: dict[str, str] = {
    "UTC+2": "МСК−1",
    "UTC+3": "МСК",
    "UTC+5": "МСК+2",
    "UTC+7": "МСК+4",
    ANY: "Любой",
}
SALARY_ANY = "Не важно"

# --- privacy, help, misc ------------------------------------------------------

DELETE_CONFIRM = (
    "Удалить все ваши данные: профиль, резюме, историю и согласие? Отменить будет нельзя."
)
BTN_DELETE_YES = "Да, удалить всё"
BTN_DELETE_NO = "Отмена"
DELETED = "Готово, все данные удалены. Чтобы начать заново — /start"
NOTHING_TO_DELETE = "О вас ничего не хранится."
DELETE_CANCELLED = "Ничего не удалил."

HELP = (
    "Я подбираю только полностью удалённые вакансии под ваше резюме.\n\n"
    "/start — начать\n"
    "/profile — профиль: посмотреть и изменить\n"
    "/resume — загрузить новое резюме\n"
    "/search — новая подборка\n"
    "/privacy — какие данные храню\n"
    "/delete_me — удалить все данные\n"
    "/help — эта справка"
)

# --- digest -------------------------------------------------------------------

SEARCHING = "Подбираю вакансии…"
SEARCH_BUSY = "Уже подбираю, секунду."
SEARCH_LIMIT = "Слишком много подборок за час. Попробуйте позже."
SEARCH_NO_PROFILE = "Сначала нужен профиль — пришлите резюме: /resume"
NO_VACANCIES = (
    "Подходящих удалённых вакансий пока не нашёл. Попробуйте расширить профиль — "
    "добавить роли и навыки или снизить минимальную зарплату. База пополняется каждый день."
)
NO_MORE_VACANCIES = (
    "Новых подходящих вакансий больше нет. Можно расширить профиль или заглянуть позже — "
    "база пополняется каждый день."
)
DIGEST_MORE = "Показать ещё или поправить профиль?"
BTN_OPEN = "Открыть вакансию"
BTN_LIKE = "👍"
BTN_DISLIKE = "👎"
BTN_MORE = "Ещё 5"
BTN_SUBSCRIBE = "Подписаться на новые"
BTN_EDIT_PROFILE = "Изменить профиль"
FEEDBACK_LIKE = "Учту: больше похожих"
FEEDBACK_DISLIKE = "Учту: такие не показываю"
SUBSCRIBE_SOON = "Подписка на новые вакансии появится в ближайшем обновлении."
SALARY_UNKNOWN = "не указана"
FALLBACK_REASON = "Подходит по вашим ролям и навыкам."
UNKNOWN = (
    "Не понял. Чтобы загрузить резюме, пришлите его файлом (PDF, DOCX) или текстом целиком. "
    "Список команд — /help"
)
USE_BUTTONS = (
    "Выберите вариант кнопкой ниже. Новое резюме можно прислать целиком — файлом или текстом."
)
TYPED_ANSWER_FAILED = "Не понял ответ — выберите вариант кнопкой ниже или напишите иначе."
TOO_MANY_REQUESTS = "Слишком много сообщений подряд. Подождите минуту, пожалуйста."
INTERNAL_ERROR = "Что-то пошло не так. Попробуйте ещё раз чуть позже."

CURRENCY_SIGNS = {"RUB": "₽", "USD": "$", "EUR": "€"}

COMMANDS: dict[str, str] = {
    "start": "Начать",
    "search": "Новая подборка",
    "profile": "Мой профиль",
    "resume": "Загрузить резюме",
    "privacy": "Мои данные",
    "delete_me": "Удалить мои данные",
    "help": "Справка",
}


# --- formatting ---------------------------------------------------------------


def money(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def salary_label(value: str) -> str:
    return SALARY_ANY if value == ANY else f"от {money(int(value))} ₽"


def option_label(key: QuestionKey, value: str) -> str:
    if key is QuestionKey.SALARY_MIN:
        return salary_label(value)
    if key is QuestionKey.TIMEZONE:
        return TIMEZONE_LABELS.get(value, value)
    return CHOICE_LABELS.get(value, value)


def _years(value: float) -> str:
    number = f"{value:g}"
    whole = int(value)
    if value != whole:
        return f"{number} года"
    if whole % 10 == 1 and whole % 100 != 11:
        return f"{number} год"
    if whole % 10 in (2, 3, 4) and whole % 100 not in (12, 13, 14):
        return f"{number} года"
    return f"{number} лет"


def field_value(profile: Profile, field: EditableField) -> str | None:
    """Human-readable value of a profile field, or None when it is empty."""
    value = getattr(profile, field.value)
    if value is None or value == []:
        return None
    if isinstance(value, list):
        return ", ".join(value)
    if field is EditableField.EXPERIENCE_YEARS:
        return _years(float(value))
    if field is EditableField.SALARY_MIN:
        if value == 0:
            return SALARY_ANY
        currency = {"RUB": "₽", "USD": "$", "EUR": "€"}.get(profile.salary_currency or "RUB")
        return f"от {money(int(value))} {currency or profile.salary_currency}"
    if field is EditableField.TIMEZONE:
        return CHOICE_LABELS[ANY] if value == ANY else str(value)
    return CHOICE_LABELS.get(str(value), str(value))


def format_profile(profile: Profile) -> str:
    lines = []
    for field in EditableField:
        value = field_value(profile, field)
        if value is not None:
            lines.append(f"<b>{FIELD_NAMES[field]}:</b> {escape(value)}")
    return "\n".join(lines) if lines else "пока пусто"


def understood(profile: Profile) -> str:
    return f"{UNDERSTOOD}\n{format_profile(profile)}"


def my_profile(profile: Profile) -> str:
    return f"<b>Ваш профиль</b>\n{format_profile(profile)}"


def stored_data(data: StoredData | None) -> str:
    if data is None:
        return f"{POLICY_SUMMARY}\n\nСейчас о вас ничего не хранится."
    consent = data.consent_at.strftime("%d.%m.%Y") if data.consent_at else "нет"
    return (
        f"{POLICY_SUMMARY}\n\n<b>Что хранится сейчас:</b>\n"
        f"• согласие: {consent} (версия политики {escape(data.policy_version or '—')})\n"
        f"• резюме (текст без контактов): {data.resumes}\n"
        f"• профиль: {'есть' if data.has_profile else 'нет'}\n"
        f"• показанные вакансии и ваши оценки 👍/👎: {data.vacancies_shown}"
    )


def salary_range(low: int | None, high: int | None, currency: str | None) -> str:
    if low is None and high is None:
        return SALARY_UNKNOWN
    sign = CURRENCY_SIGNS.get(currency or "RUB", currency or "")
    if low is not None and high is not None and low != high:
        return f"{money(low)}–{money(high)} {sign}"
    if low is not None and high is not None:
        return f"{money(low)} {sign}"
    if low is not None:
        return f"от {money(low)} {sign}"
    return f"до {money(high or 0)} {sign}"


def fallback_reason(skills: list[str]) -> str:
    if skills:
        return f"Совпадают навыки: {', '.join(skills)}."
    return FALLBACK_REASON


def vacancy_card(card: VacancyCard) -> str:
    """One vacancy: title, company, salary, limits, source and date, why it fits."""
    lines = [f"<b>{escape(card.title)}</b>"]
    if card.company:
        lines.append(escape(card.company))
    lines.append(f"Зарплата: {salary_range(card.salary_from, card.salary_to, card.currency)}")
    if card.geo_restriction:
        lines.append(f"Ограничение: {escape(card.geo_restriction)}")
    source = escape(card.source)
    if card.published_at is not None:
        source += f" · {card.published_at.strftime('%d.%m.%Y')}"
    lines.append(source)
    reason = card.reason or fallback_reason(card.matched_skills)
    lines.append(f"\n<i>{escape(reason)}</i>")
    return "\n".join(lines)


def digest_footer(shown: int, has_more: bool, first: bool) -> str:
    """Message under the cards; also the whole answer when nothing was found."""
    if shown == 0:
        return NO_VACANCIES if first else NO_MORE_VACANCIES
    if shown < 5 and not has_more:
        return (
            f"Подходящих вакансий сейчас только {shown}. Чтобы находилось больше, "
            "расширьте профиль — роли, навыки или минимальную зарплату."
        )
    return DIGEST_MORE
