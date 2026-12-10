from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)


def phone_share_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📱 Kontaktni ulashish", request_contact=True)],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def executor_task_keyboard(task_code: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Qabul qildim", callback_data=f"accept:{task_code}"),
                InlineKeyboardButton(text="📤 Bajarildi", callback_data=f"submit:{task_code}"),
            ],
            [
                InlineKeyboardButton(text="⏳ Muddat so'rash", callback_data=f"extend:{task_code}"),
            ],
        ]
    )


def signer_task_keyboard(task_code: str, mini_app_url: str | None = None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="✍️ Imzolash", callback_data=f"sign_ask:{task_code}"),
            InlineKeyboardButton(text="↩️ Qaytarish", callback_data=f"return_ask:{task_code}"),
        ]
    ]
    if mini_app_url:
        rows.append(
            [InlineKeyboardButton(text="📊 Panelda ochish", web_app=WebAppInfo(url=mini_app_url))]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_sign_keyboard(task_code: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Ha, imzolayman", callback_data=f"sign_yes:{task_code}"),
                InlineKeyboardButton(text="❌ Bekor qilish", callback_data=f"sign_no:{task_code}"),
            ]
        ]
    )