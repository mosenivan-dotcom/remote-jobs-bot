"""FSM states for bot scenarios (stored in Redis)."""

from aiogram.fsm.state import State, StatesGroup


class Onboarding(StatesGroup):
    waiting_resume = State()
    parsing = State()
    form_role = State()
    form_experience = State()
    form_skills = State()
    form_salary = State()
    confirm = State()
    clarify = State()
    edit_field = State()
    edit_value = State()


# Keys of the FSM data dictionary.
DATA_PROFILE = "profile"
DATA_QUESTIONS = "questions"
DATA_EDIT_FIELD = "edit_field"
DATA_AFTER_EDIT = "after_edit"  # "confirm" (onboarding) or "profile" (/profile)
DATA_FORM = "form"
