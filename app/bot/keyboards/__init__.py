"""Inline keyboards and their callback data."""

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.bot import texts
from app.core.clarify import QUESTIONS, QuestionKey
from app.core.profile_edit import CHOICE_FIELDS, EditableField


class ConsentCb(CallbackData, prefix="consent"):
    action: str  # agree | policy


class ResumeCb(CallbackData, prefix="resume"):
    action: str  # none


class FormCb(CallbackData, prefix="form"):
    step: str  # experience | salary
    value: str


class ProfileCb(CallbackData, prefix="profile"):
    action: str  # right | fix | edit | done | new_resume


class AnswerCb(CallbackData, prefix="answer"):
    key: QuestionKey
    value: str


class FieldCb(CallbackData, prefix="field"):
    field: EditableField


class ChoiceCb(CallbackData, prefix="choice"):
    field: EditableField
    value: str


class DeleteCb(CallbackData, prefix="delete"):
    action: str  # yes | no


def consent(policy_url: str | None) -> InlineKeyboardMarkup:
    policy = (
        InlineKeyboardButton(text=texts.BTN_POLICY, url=policy_url)
        if policy_url
        else InlineKeyboardButton(
            text=texts.BTN_POLICY, callback_data=ConsentCb(action="policy").pack()
        )
    )
    agree = InlineKeyboardButton(
        text=texts.BTN_AGREE, callback_data=ConsentCb(action="agree").pack()
    )
    return InlineKeyboardMarkup(inline_keyboard=[[agree, policy]])


def no_resume() -> InlineKeyboardMarkup:
    button = InlineKeyboardButton(
        text=texts.BTN_NO_RESUME, callback_data=ResumeCb(action="none").pack()
    )
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


def form_experience() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for value, label in texts.FORM_EXPERIENCE_OPTIONS.items():
        builder.button(text=label, callback_data=FormCb(step="experience", value=value))
    builder.adjust(2)
    return builder.as_markup()


def form_salary() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for value in QUESTIONS[QuestionKey.SALARY_MIN].options:
        builder.button(
            text=texts.salary_label(value), callback_data=FormCb(step="salary", value=value)
        )
    builder.adjust(2)
    return builder.as_markup()


def confirm_profile() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=texts.BTN_RIGHT, callback_data=ProfileCb(action="right"))
    builder.button(text=texts.BTN_FIX, callback_data=ProfileCb(action="fix"))
    return builder.as_markup()


def profile_actions() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=texts.BTN_EDIT, callback_data=ProfileCb(action="edit"))
    builder.button(text=texts.BTN_NEW_RESUME, callback_data=ProfileCb(action="new_resume"))
    return builder.as_markup()


def question(key: QuestionKey) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for value in QUESTIONS[key].options:
        builder.button(
            text=texts.option_label(key, value), callback_data=AnswerCb(key=key, value=value)
        )
    builder.adjust(2)
    return builder.as_markup()


def edit_fields() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for field in EditableField:
        builder.button(text=texts.FIELD_NAMES[field], callback_data=FieldCb(field=field))
    builder.button(text=texts.BTN_DONE, callback_data=ProfileCb(action="done"))
    builder.adjust(2)
    return builder.as_markup()


def field_choices(field: EditableField) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for value in CHOICE_FIELDS[field]:
        builder.button(
            text=texts.CHOICE_LABELS.get(value, value),
            callback_data=ChoiceCb(field=field, value=value),
        )
    builder.adjust(2)
    return builder.as_markup()


def delete_confirm() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=texts.BTN_DELETE_YES, callback_data=DeleteCb(action="yes"))
    builder.button(text=texts.BTN_DELETE_NO, callback_data=DeleteCb(action="no"))
    return builder.as_markup()
