from telegram import BotCommand, BotCommandScopeChat, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from bot.consent_flow import send_consent_request
from bot.market_operator import parse_operator_paste
from bot.market_schedule import start_schedule_flow
from bot.onboarding import (
    get_onboarded_employees,
    list_legacy_employees,
    notify_owners_of_pending,
    remove_legacy_employee,
    request_registration,
)
from bot.regulations import send_next_regulation
from bot.trainee_onboarding import start_trainee_track
from config.chats import get_all_bindings, get_all_thread_bindings, get_project_for_chat, register_chat, unregister_chat
from config.settings import OWNER_TELEGRAM_IDS
from monitoring.constants import (
    AVAILABLE_BLOCKS,
    BLOCK_ACCOUNTING,
    BLOCK_HANDOVER,
    BLOCK_LABELS,
    BLOCK_MEETINGS,
    BLOCK_MONITORING,
    BLOCK_REPORTS,
    MANAGER_POSITIONS,
)
from monitoring.db import reset_market_players
from monitoring.managers import (
    acknowledge_block,
    approve_manager,
    get_acknowledged_blocks,
    get_manager,
    get_manager_blocks,
    get_managers_for_market,
    get_market_supervisor,
    get_markets_for_manager,
    is_owner,
    reject_manager,
    remove_manager,
    set_manager_blocks,
    set_manager_market,
    set_manager_position,
)
from monitoring.markets import (
    create_market,
    get_market,
    get_market_by_name,
    list_markets,
    set_market_consent_text,
    set_market_operator,
    set_market_surf_spot_key,
)
from revenue.market_mapping import available_spot_keys
from revenue.surfcoffee_client import SPOTS



# telegram_user_id (str) владельца -> True, если ждём от него название нового проекта
# telegram_user_id (str) владельца -> {"step": "name"|"operator"|"consent_text", "name", "operator_fields"} —
# состояние цепочки /add_project (название → реквизиты → текст согласия)
_awaiting_new_project: dict[str, dict] = {}

# telegram_user_id (str) владельца -> {"uid": int, "selected": set[str]} — сессия редактирования блоков
_pending_blocks: dict[str, dict] = {}

_STATUS_LABELS = {"pending": "🕓 Ожидает подтверждения", "active": "✅ Активен"}


class _ChatMessenger:
    """Адаптер с интерфейсом .reply_text для отправки НОВОГО сообщения по
    chat_id (а не ответа на существующее) — нужен, чтобы переиспользовать
    bot.market_schedule.start_schedule_flow сразу после подтверждения
    нового Управляющего, без правки самого market_schedule.py."""

    def __init__(self, bot, chat_id: int):
        self._bot = bot
        self._chat_id = chat_id

    async def reply_text(self, text, reply_markup=None):
        return await self._bot.send_message(chat_id=self._chat_id, text=text, reply_markup=reply_markup)


def _commands_for_manager(manager: dict) -> list[BotCommand]:
    """Меню команд в Telegram, положенное этому сотруднику — зависит от
    выданных блоков и (для блока «Мониторинг») от должности: командами
    редактирования списка конкурентов и расписания пользуется только
    Управляющий, остальные роли ходят только на сам мониторинг. Блок
    открывается в меню только после того, как выдан владельцем И сотрудник
    подтвердил, что прочитал его регламент (см. send_next_regulation).
    /set_monthly_plan показывается Управляющему только если хотя бы один
    из его рынков НЕ подключён к Surf Coffee (см. market.surf_spot_key,
    /add_project) — для подключённых план бот забирает сам."""
    uid = manager["telegram_user_id"]
    blocks = set(get_manager_blocks(uid)) & set(get_acknowledged_blocks(uid))
    commands: list[BotCommand] = []
    if manager["status"] == "active" and manager["position"] in ("Маркетолог", "Управляющий"):
        commands.append(BotCommand("spot_events", "Загрузить мероприятия проекта на неделю"))
    if manager['status'] == 'active' and manager['position'] == 'Управляющий':
        commands.append(BotCommand('manager_report', 'Ежемесячный отчет управляющего'))
        commands.append(BotCommand('menu', 'Главное меню с кнопками'))
    if BLOCK_MONITORING in blocks:
        if manager["position"] == "Управляющий":
            commands.append(BotCommand("add_competitor", "Добавить конкурента на рынок"))
            commands.append(BotCommand("close_competitor", "Закрыть/открыть конкурента"))
            commands.append(BotCommand("schedule", "Настроить дни мониторинга рынка"))
            commands.append(BotCommand("fix_reading", "Исправить дату снятия у точки"))
        commands.append(BotCommand("monitoring", "Провести мониторинг конкурентов"))
        commands.append(BotCommand("dashboard_market", "Дашборд по рынку"))
    if BLOCK_REPORTS in blocks:
        if manager["position"] == "Управляющий":
            commands.append(BotCommand("set_shift_schedule", "Загрузить график смен на 2 недели"))
            commands.append(BotCommand("set_evening_report", "Настроить вечерний отчёт: время сбора и чек-лист"))
            commands.append(BotCommand("reset_shift_report", "⚠️ Сбросить сегодняшний отчёт по смене"))
            if any(not m.get("surf_spot_key") for m in get_markets_for_manager(uid)):
                commands.append(BotCommand("set_monthly_plan", "Загрузить план по выручке/чекам на месяц"))
        commands.append(BotCommand("shift_report", "Внести отчёт по смене принудительно"))
    if BLOCK_MEETINGS in blocks and manager["position"] == "Управляющий":
        commands.append(BotCommand("set_meeting_schedule", "Настроить ритм собраний"))
        commands.append(BotCommand("announce_meeting", "Собрать повестку и разослать ближайшее собрание"))
    if BLOCK_ACCOUNTING in blocks and manager["position"] == "Управляющий":
        commands.append(BotCommand("accounting", "Работа с системой учёта: план, факт"))
    if BLOCK_HANDOVER in blocks:
        if manager["position"] == "Управляющий":
            commands.append(BotCommand("set_handover_schedule", "Загрузить график пересменок на 2 недели"))
            commands.append(BotCommand("set_handover_report", "Настроить пересменку: время запроса и чек-лист"))
            commands.append(BotCommand("reset_handover_report", "⚠️ Сбросить сегодняшнюю пересменку"))
        commands.append(BotCommand("handover_report", "Внести пересменку принудительно"))
    if commands:
        commands.append(BotCommand("regulations", "Регламенты работы с ботом"))
    return commands


async def sync_employee_commands(bot, uid: int, *, notify: bool = True) -> None:
    """Обновляет персональное меню команд сотрудника в Telegram под его
    текущие блоки/роль/статус. Если доступа нет (ещё не подтверждён или
    удалён) — персональное меню снимается, и он видит только дефолтное
    (/start, см. main.py), пока владелец не подтвердит доступ."""
    from bot.menu import sync_keyboard, is_roman
    if notify:
        from bot.release_updates import baseline_current_release
        baseline_current_release(uid)
    if is_roman(uid):
        await sync_keyboard(bot, uid, notify=notify)
        return
    manager = get_manager(uid)
    if not manager or manager["status"] != "active":
        try:
            await bot.delete_my_commands(scope=BotCommandScopeChat(chat_id=uid))
        except Exception:
            pass
        await sync_keyboard(bot, uid, notify=notify)
        return
    commands = _commands_for_manager(manager)
    try:
        if commands:
            await bot.set_my_commands(commands, scope=BotCommandScopeChat(chat_id=uid))
        else:
            await bot.delete_my_commands(scope=BotCommandScopeChat(chat_id=uid))
    except Exception:
        pass
    await sync_keyboard(bot, uid, notify=notify)


def _manager_list_keyboard(markets: list[dict], legacy: list[dict]) -> InlineKeyboardMarkup:
    """Стартовый экран /employees — сначала выбор проекта (сотрудники
    смотрятся по проекту, см. on_employees_market_choice), плюс не
    привязанные пока ни к одному проекту сотрудники (пришли онбордиться,
    но не дошли до выбора) и общий список всех, кто хоть раз писал боту."""
    buttons = []
    for e in legacy:
        buttons.append(
            [
                InlineKeyboardButton(f"📨 {e['name']} — не выбрал(а) проект", callback_data=f"mgr_nudge:{e['user_id']}"),
                InlineKeyboardButton("🗑", callback_data=f"mgr_legacy_remove:{e['user_id']}"),
            ]
        )
    for m in markets:
        buttons.append([InlineKeyboardButton(m["name"], callback_data=f"empl_market:{m['id']}")])
    buttons.append([InlineKeyboardButton("📋 Все, кто писал боту", callback_data="mgr_onboarded")])
    return InlineKeyboardMarkup(buttons)


def _manager_card_text(manager: dict, markets: list[dict]) -> str:
    markets_label = ", ".join(m["name"] for m in markets) or "—"
    blocks_label = ", ".join(BLOCK_LABELS[b] for b in get_manager_blocks(manager["telegram_user_id"])) or "нет"
    return (
        f"{manager['name']} (ID {manager['telegram_user_id']})\n"
        f"Роль: {manager['position'] or '—'}\n"
        f"Проект(ы): {markets_label}\n"
        f"Блоки: {blocks_label}\n"
        f"Статус: {_STATUS_LABELS[manager['status']]}"
    )


def _manager_card_keyboard(manager: dict) -> InlineKeyboardMarkup:
    uid = manager["telegram_user_id"]
    rows = []
    if manager["status"] == "pending":
        rows.append(
            [
                InlineKeyboardButton("✅ Подтвердить", callback_data=f"mgr_approve:{uid}"),
                InlineKeyboardButton("❌ Отклонить", callback_data=f"mgr_reject:{uid}"),
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton("✏️ Роль", callback_data=f"mgr_role:{uid}"),
                InlineKeyboardButton("🔁 Проект", callback_data=f"mgr_market:{uid}"),
            ]
        )
        if manager["status"] == "active":
            rows.append([InlineKeyboardButton("🗑 Удалить", callback_data=f"mgr_remove:{uid}")])
    rows.append([InlineKeyboardButton("🧩 Блоки", callback_data=f"mgr_blocks:{uid}")])
    rows.append([InlineKeyboardButton("↩️ К списку", callback_data="mgr_list")])
    return InlineKeyboardMarkup(rows)


def _role_pick_keyboard(uid: int) -> InlineKeyboardMarkup:
    buttons = []
    for i in range(0, len(MANAGER_POSITIONS), 2):
        row = [InlineKeyboardButton(MANAGER_POSITIONS[i], callback_data=f"mgr_setrole:{uid}:{i}")]
        if i + 1 < len(MANAGER_POSITIONS):
            row.append(InlineKeyboardButton(MANAGER_POSITIONS[i + 1], callback_data=f"mgr_setrole:{uid}:{i + 1}"))
        buttons.append(row)
    buttons.append([InlineKeyboardButton("↩️ Отмена", callback_data=f"mgr_select:{uid}")])
    return InlineKeyboardMarkup(buttons)


def _market_pick_keyboard(uid: int) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(m["name"], callback_data=f"mgr_setmarket:{uid}:{m['id']}")] for m in list_markets()
    ]
    buttons.append([InlineKeyboardButton("↩️ Отмена", callback_data=f"mgr_select:{uid}")])
    return InlineKeyboardMarkup(buttons)


def _blocks_keyboard(uid: int, selected: set[str]) -> InlineKeyboardMarkup:
    rows = []
    for block_key in AVAILABLE_BLOCKS:
        mark = "✅ " if block_key in selected else "⬜ "
        rows.append([InlineKeyboardButton(f"{mark}{BLOCK_LABELS[block_key]}", callback_data=f"mgr_toggleblock:{uid}:{block_key}")])
    rows.append([InlineKeyboardButton("✔️ Готово", callback_data=f"mgr_blocksdone:{uid}")])
    return InlineKeyboardMarkup(rows)


def _list_view_text(markets: list[dict], legacy: list[dict]) -> str:
    if not markets and not legacy:
        return "Пока нет ни одного рынка — сначала /add_project."
    text = "Сотрудники — по какому проекту?"
    if legacy:
        text += (
            "\n\n📨 — уже писали боту раньше, но не выбрали проект и роль. "
            "Нажмите на имя, чтобы прислать им этот вопрос сейчас."
        )
    return text


async def _reply_manager_list(message) -> None:
    markets = list_markets()
    legacy = list_legacy_employees()
    await message.reply_text(_list_view_text(markets, legacy), reply_markup=_manager_list_keyboard(markets, legacy))


async def on_employees_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/employees — сотрудники бота, сгруппированные по проекту. Список
    конкретного менеджера (роль, блоки, проект) — карточка mgr_select не
    поменялась, поменялся только вход в неё."""
    if not is_owner(update.effective_user.id):
        return
    await _reply_manager_list(update.effective_message)


async def on_manager_back_to_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    await query.answer()
    markets = list_markets()
    legacy = list_legacy_employees()
    await query.edit_message_text(_list_view_text(markets, legacy), reply_markup=_manager_list_keyboard(markets, legacy))


def _market_employees_keyboard(market_id: int, managers: list[dict]) -> InlineKeyboardMarkup:
    buttons = []
    for m in managers:
        icon = {"pending": "🕓", "active": "✅"}[m["status"]]
        buttons.append(
            [InlineKeyboardButton(f"{icon} {m['name']} ({m['position'] or '—'})", callback_data=f"mgr_select:{m['telegram_user_id']}")]
        )
    buttons.append([InlineKeyboardButton("↩️ Другой проект", callback_data="mgr_list")])
    return InlineKeyboardMarkup(buttons)


async def on_employees_market_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    market_id = int(query.data.split(":", 1)[1])
    market = get_market(market_id)
    if not market:
        await query.answer("Рынок не найден", show_alert=True)
        return
    managers = get_managers_for_market(market_id)
    await query.answer()
    text = f"Сотрудники «{market['name']}»:" if managers else f"На «{market['name']}» пока нет ни одного сотрудника."
    await query.edit_message_text(text, reply_markup=_market_employees_keyboard(market_id, managers))


async def on_manager_nudge(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    user_id = int(query.data.split(":", 1)[1])
    await query.answer("Отправляю…")
    try:
        await request_registration(context.bot, user_id)
    except Exception:
        await query.edit_message_text("Не получилось отправить — возможно, сотрудник ещё ни разу не писал боту в личку.")
        return
    await query.edit_message_text(f"📨 Отправил(а) вопрос про проект и роль сотруднику (ID {user_id}).")


async def on_manager_legacy_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    user_id = int(query.data.split(":", 1)[1])
    await query.answer()
    await query.edit_message_text(
        f"Удалить сотрудника (ID {user_id}) из списка? Он "
        "сможет позже снова написать боту и пройти онбординг заново.",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🗑 Да, удалить", callback_data=f"mgr_legacy_remove_confirm:{user_id}"),
                    InlineKeyboardButton("↩️ Отмена", callback_data="mgr_list"),
                ]
            ]
        ),
    )


async def on_manager_legacy_remove_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    user_id = int(query.data.split(":", 1)[1])
    removed = remove_legacy_employee(user_id)
    await query.answer("Удалено" if removed else "Уже не найден")
    markets = list_markets()
    legacy = list_legacy_employees()
    await query.edit_message_text(_list_view_text(markets, legacy), reply_markup=_manager_list_keyboard(markets, legacy))


def _project_chat_bindings_keyboard(market_id: int, project: str) -> InlineKeyboardMarkup:
    bindings = [(chat_id, p, source) for chat_id, p, source in get_all_bindings() if p == project]
    thread_bindings = [(chat_id, thread_id, p) for chat_id, thread_id, p in get_all_thread_bindings() if p == project]
    rows = [
        [InlineKeyboardButton(f"{chat_id}", callback_data=f"mgr_chat_select:{chat_id}")]
        for chat_id, _project, _source in bindings
    ]
    rows += [
        [InlineKeyboardButton(f"{chat_id} (ветка {thread_id})", callback_data=f"mgr_chatthread_select:{chat_id}:{thread_id}")]
        for chat_id, thread_id, _project in thread_bindings
    ]
    rows.append([InlineKeyboardButton("↩️ Назад", callback_data=f"chats_market:{market_id}")])
    return InlineKeyboardMarkup(rows)


def _chat_thread_card_text(chat_id: int, thread_id: int, project: str) -> str:
    return f"Чат {chat_id}\nВетка (топик): {thread_id}\nПроект: {project}\nПривязано через /register_project — только эта ветка"


def _chat_thread_card_keyboard(chat_id: int, thread_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🗑 Отвязать", callback_data=f"mgr_chatthread_unbind:{chat_id}:{thread_id}")],
            [InlineKeyboardButton("↩️ К чатам", callback_data="chats_list")],
        ]
    )


def _chat_card_text(chat_id: int, project: str, source: str) -> str:
    source_label = "из .env (CHAT_PROJECT_MAP)" if source == "env" else "через /register_project"
    return f"Чат {chat_id}\nПроект: {project}\nИсточник: {source_label}"


def _chat_card_keyboard(chat_id: int, source: str) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton("🔁 Сменить проект", callback_data=f"mgr_chat_market:{chat_id}")]]
    if source == "runtime":
        rows.append([InlineKeyboardButton("🗑 Отвязать", callback_data=f"mgr_chat_unbind:{chat_id}")])
    rows.append([InlineKeyboardButton("↩️ К чатам", callback_data="chats_list")])
    return InlineKeyboardMarkup(rows)


def _chat_market_pick_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(m["name"], callback_data=f"mgr_chat_setmarket:{chat_id}:{m['id']}")] for m in list_markets()
    ]
    buttons.append([InlineKeyboardButton("↩️ Отмена", callback_data=f"mgr_chat_select:{chat_id}")])
    return InlineKeyboardMarkup(buttons)


def _chats_market_pick_keyboard(markets: list[dict]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(m["name"], callback_data=f"chats_market:{m['id']}")] for m in markets])


def _chats_menu_keyboard(market_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📋 Рабочие чаты проекта", callback_data=f"chats_work:{market_id}")],
            [InlineKeyboardButton("📨 Чаты рассылок отчётов", callback_data=f"chats_reports:{market_id}")],
            [InlineKeyboardButton("↩️ Другой проект", callback_data="chats_list")],
        ]
    )


def _report_chats_keyboard(market_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💰 Чат финпартнёров", callback_data=f"shrc_view:{market_id}:finance")],
            [InlineKeyboardButton("👥 Чат команды точки", callback_data=f"shrc_view:{market_id}:team")],
            [InlineKeyboardButton("↩️ Назад", callback_data=f"chats_market:{market_id}")],
        ]
    )


async def on_chats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/chats — чаты по проекту: отдельно рабочий чат (куда бот собирает
    привязка рабочих чатов, /register_project) и чаты рассылок отчётов по смене
    (финпартнёры/команда точки, /register_report_chat)."""
    if not is_owner(update.effective_user.id):
        return
    markets = list_markets()
    if not markets:
        await update.effective_message.reply_text("Пока нет ни одного рынка — сначала /add_project.")
        return
    await update.effective_message.reply_text("Чаты — по какому проекту?", reply_markup=_chats_market_pick_keyboard(markets))


async def on_chats_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    await query.answer()
    markets = list_markets()
    if not markets:
        await query.edit_message_text("Пока нет ни одного рынка.")
        return
    await query.edit_message_text("Чаты — по какому проекту?", reply_markup=_chats_market_pick_keyboard(markets))


async def on_chats_market_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    market_id = int(query.data.split(":", 1)[1])
    market = get_market(market_id)
    if not market:
        await query.answer("Рынок не найден", show_alert=True)
        return
    await query.answer()
    await query.edit_message_text(f"Проект: {market['name']}. Какие чаты?", reply_markup=_chats_menu_keyboard(market_id))


async def on_chats_work(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    market_id = int(query.data.split(":", 1)[1])
    market = get_market(market_id)
    if not market:
        await query.answer("Рынок не найден", show_alert=True)
        return
    await query.answer()
    keyboard = _project_chat_bindings_keyboard(market_id, market["name"])
    if len(keyboard.inline_keyboard) == 1:
        await query.edit_message_text(
            f"Для «{market['name']}» нет привязанных рабочих чатов. Чтобы привязать — вызовите /register_project внутри нужной группы.",
            reply_markup=keyboard,
        )
        return
    await query.edit_message_text(f"Рабочие чаты «{market['name']}»:", reply_markup=keyboard)


async def on_chats_reports(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    market_id = int(query.data.split(":", 1)[1])
    market = get_market(market_id)
    if not market:
        await query.answer("Рынок не найден", show_alert=True)
        return
    await query.answer()
    await query.edit_message_text(f"Чаты рассылок отчётов «{market['name']}»:", reply_markup=_report_chats_keyboard(market_id))


async def on_manager_chat_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    chat_id = int(query.data.split(":", 1)[1])
    binding = next((b for b in get_all_bindings() if b[0] == chat_id), None)
    if not binding:
        await query.answer("Не найден", show_alert=True)
        return
    await query.answer()
    _, project, source = binding
    await query.edit_message_text(_chat_card_text(chat_id, project, source), reply_markup=_chat_card_keyboard(chat_id, source))


async def on_manager_chat_market(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    chat_id = int(query.data.split(":", 1)[1])
    await query.answer()
    await query.edit_message_text("Выберите проект для этого чата:", reply_markup=_chat_market_pick_keyboard(chat_id))


async def on_manager_chat_set_market(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    _, chat_id_str, market_id_str = query.data.split(":", 2)
    chat_id, market_id = int(chat_id_str), int(market_id_str)
    market = get_market(market_id)
    if not market:
        await query.answer("Проект не найден", show_alert=True)
        return
    register_chat(chat_id, market["name"])
    await query.answer("Привязано")
    await query.edit_message_text(
        _chat_card_text(chat_id, market["name"], "runtime"), reply_markup=_chat_card_keyboard(chat_id, "runtime")
    )


async def on_manager_chat_unbind(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    chat_id = int(query.data.split(":", 1)[1])
    await query.answer()
    await query.edit_message_text(
        f"Точно отвязать чат {chat_id} от проекта?",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🗑 Да, отвязать", callback_data=f"mgr_chat_unbind_confirm:{chat_id}"),
                    InlineKeyboardButton("↩️ Отмена", callback_data=f"mgr_chat_select:{chat_id}"),
                ]
            ]
        ),
    )


async def on_manager_chat_unbind_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    chat_id = int(query.data.split(":", 1)[1])
    unregister_chat(chat_id)
    await query.answer("Отвязано")
    await query.edit_message_text(
        f"✅ Чат {chat_id} отвязан.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("↩️ К чатам", callback_data="chats_list")]]),
    )


async def on_manager_chat_thread_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    _, chat_id_str, thread_id_str = query.data.split(":")
    chat_id, thread_id = int(chat_id_str), int(thread_id_str)
    binding = next((b for b in get_all_thread_bindings() if b[0] == chat_id and b[1] == thread_id), None)
    if not binding:
        await query.answer("Не найдено", show_alert=True)
        return
    await query.answer()
    _, _, project = binding
    await query.edit_message_text(
        _chat_thread_card_text(chat_id, thread_id, project), reply_markup=_chat_thread_card_keyboard(chat_id, thread_id)
    )


async def on_manager_chat_thread_unbind(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    _, chat_id_str, thread_id_str = query.data.split(":")
    chat_id, thread_id = int(chat_id_str), int(thread_id_str)
    await query.answer()
    await query.edit_message_text(
        f"Точно отвязать ветку {thread_id} чата {chat_id} от проекта?",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🗑 Да, отвязать", callback_data=f"mgr_chatthread_unbind_confirm:{chat_id}:{thread_id}"),
                    InlineKeyboardButton("↩️ Отмена", callback_data=f"mgr_chatthread_select:{chat_id}:{thread_id}"),
                ]
            ]
        ),
    )


async def on_manager_chat_thread_unbind_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    _, chat_id_str, thread_id_str = query.data.split(":")
    chat_id, thread_id = int(chat_id_str), int(thread_id_str)
    unregister_chat(chat_id, thread_id)
    await query.answer("Отвязано")
    await query.edit_message_text(
        f"✅ Ветка {thread_id} чата {chat_id} отвязана.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("↩️ К чатам", callback_data="chats_list")]]),
    )


async def on_manager_onboarded(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«📋 Все, кто писал боту» — читает то же, что раньше показывала
    упразднённая команда /onboarded: все, кого бот хоть раз видел в личке
    с их именем и проектом, определённым по чатам, где их
    видели."""
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    await query.answer()
    employees = get_onboarded_employees()
    lines = ["📋 Все, кто хоть раз писал боту:"]
    if not employees:
        lines.append("Пока никто не онбордился.")
    else:
        for emp in employees:
            display_name = emp["real_name"] or emp["full_name"] or "(без имени)"
            username_part = f"@{emp['username']}" if emp["username"] else "без username"
            projects = sorted({p for c in emp["chats"] if (p := get_project_for_chat(c))})
            projects_part = ", ".join(projects) if projects else "не видели в привязанных чатах"
            lines.append(f"- {display_name} ({username_part}, ID {emp['user_id']}) — {projects_part}")
    await query.edit_message_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("↩️ К списку", callback_data="mgr_list")]]),
    )


async def on_manager_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    uid = int(query.data.split(":", 1)[1])
    manager = get_manager(uid)
    if not manager:
        await query.answer("Не найден", show_alert=True)
        return
    markets = get_markets_for_manager(uid)
    await query.answer()
    await query.edit_message_text(_manager_card_text(manager, markets), reply_markup=_manager_card_keyboard(manager))


async def _check_supervisor_conflict(query, uid: int) -> bool:
    """True, если назначение uid Управляющим блокируется конфликтом — на
    каком-то из его рынков уже есть другой активный Управляющий (у рынка
    может быть только один). Уже показывает алерт владельцу, если нашёл."""
    for market in get_markets_for_manager(uid):
        existing = get_market_supervisor(market["id"], exclude_telegram_user_id=uid)
        if existing:
            await query.answer(
                f"На проекте «{market['name']}» (он же рынок для мониторинга) уже есть Управляющий — {existing['name']}. "
                "Сначала смените его роль через /employees, потом назначайте нового.",
                show_alert=True,
            )
            return True
    return False


async def _notify_approved(bot, manager: dict, uid: int) -> None:
    blocks = get_manager_blocks(uid)
    if blocks:
        labels = ", ".join(BLOCK_LABELS[b] for b in blocks)
        text = f"✅ Рома подтвердил твою заявку! Теперь тебе доступны опции: {labels}."
    else:
        text = "✅ Рома подтвердил твою заявку, но пока без выданных блоков — уточни у Ромы."
    try:
        await bot.send_message(chat_id=uid, text=text)
    except Exception:
        pass


async def _prompt_new_supervisor_schedule(bot, uid: int) -> None:
    """Сразу после того, как человек становится Управляющим рынка,
    спрашиваем у него дни недели для мониторинга — не нужно ждать, пока он
    сам вспомнит про /schedule."""
    markets = get_markets_for_manager(uid)
    if not markets:
        return
    market = markets[0]
    messenger = _ChatMessenger(bot, uid)
    await messenger.reply_text(f"Вы — Управляющий проекта «{market['name']}» (он же рынок для мониторинга). Выберите дни недели для мониторинга конкурентов:")
    await start_schedule_flow(messenger, str(uid), market)


async def on_manager_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Подтверждение заявки — сначала владелец выбирает блоки (см.
    on_manager_blocks_done, mode="approve"): статус становится 'active',
    сотруднику открываются команды и приходят регламенты только ПОСЛЕ
    того, как блоки выбраны и нажато «Готово», а не сразу по клику
    «Подтвердить»."""
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    uid = int(query.data.split(":", 1)[1])
    manager = get_manager(uid)
    if not manager:
        await query.answer("Заявка уже неактуальна", show_alert=True)
        return

    if manager["position"] == "Управляющий" and await _check_supervisor_conflict(query, uid):
        return

    if manager["position"] == "Стажёр":
        # "Стажёр" не выбирает блоки — доступа к направлениям бота у этой
        # позиции нет вообще, вместо этого сразу запускается программа
        # онбординга (согласие на ПДн → этапы, см. bot.trainee_onboarding).
        set_manager_blocks(uid, [])
        approve_manager(uid)
        await query.answer("Подтверждено")
        await query.edit_message_text(f"✅ Доступ подтверждён для {manager['name']} (ID {uid}) — «Стажёр».")
        await sync_employee_commands(context.bot, uid)
        await start_trainee_track(context.bot, uid)
        return

    owner_id = str(query.from_user.id)
    _pending_blocks[owner_id] = {"uid": uid, "selected": set(get_manager_blocks(uid)), "mode": "approve"}
    await query.answer()
    await query.edit_message_text(
        f"Какие блоки бота выдать {manager['name']}? Команды и регламенты откроются только после «Готово».",
        reply_markup=_blocks_keyboard(uid, _pending_blocks[owner_id]["selected"]),
    )


async def on_manager_reject(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    uid = int(query.data.split(":", 1)[1])
    manager = get_manager(uid)
    if not manager:
        await query.answer("Заявка уже неактуальна", show_alert=True)
        return
    reject_manager(uid)
    await query.answer("Отклонено")
    await query.edit_message_text(f"❌ Заявка {manager['name']} (ID {uid}) отклонена.")
    try:
        await context.bot.send_message(chat_id=uid, text="❌ Владелец отклонил заявку на доступ к боту.")
    except Exception:
        pass


def _pending_applicant_market(uid: int) -> dict | None:
    markets = get_markets_for_manager(uid)
    return markets[0] if markets else None


async def on_manager_supervisor_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Первая ступень согласования: Управляющий рынка одобряет заявку —
    после этого она уходит на финальное подтверждение владельцу (см.
    bot.onboarding.notify_supervisor_of_pending/on_role_choice)."""
    query = update.callback_query
    uid = int(query.data.split(":", 1)[1])
    manager = get_manager(uid)
    market = _pending_applicant_market(uid)
    if not manager or not market:
        await query.answer("Заявка уже неактуальна", show_alert=True)
        return
    supervisor = get_market_supervisor(market["id"])
    if not supervisor or supervisor["telegram_user_id"] != query.from_user.id:
        await query.answer()
        return

    await query.answer("Одобрено")
    await query.edit_message_text(f"✅ Одобрено. Жду окончательного подтверждения от Ромы: {manager['name']} — «{manager['position']}».")
    await notify_owners_of_pending(context, uid, manager["name"], manager["position"], market["name"])


async def on_manager_supervisor_reject(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    uid = int(query.data.split(":", 1)[1])
    manager = get_manager(uid)
    market = _pending_applicant_market(uid)
    if not manager or not market:
        await query.answer("Заявка уже неактуальна", show_alert=True)
        return
    supervisor = get_market_supervisor(market["id"])
    if not supervisor or supervisor["telegram_user_id"] != query.from_user.id:
        await query.answer()
        return

    reject_manager(uid)
    await query.answer("Отклонено")
    await query.edit_message_text(f"❌ Заявка {manager['name']} отклонена.")
    try:
        await context.bot.send_message(chat_id=uid, text="❌ Управляющий проекта отклонил вашу заявку на доступ к боту.")
    except Exception:
        pass
    for owner_id in OWNER_TELEGRAM_IDS:
        try:
            await context.bot.send_message(
                chat_id=int(owner_id),
                text=f"ℹ️ Управляющий «{market['name']}» отклонил заявку {manager['name']} («{manager['position']}»), до тебя она не дошла.",
            )
        except Exception:
            pass


async def on_manager_role(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    uid = int(query.data.split(":", 1)[1])
    await query.answer()
    await query.edit_message_text("Выберите новую роль:", reply_markup=_role_pick_keyboard(uid))


async def on_manager_set_role(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    _, uid_str, index_str = query.data.split(":", 2)
    uid, index = int(uid_str), int(index_str)
    if index < 0 or index >= len(MANAGER_POSITIONS):
        await query.answer()
        return
    position = MANAGER_POSITIONS[index]

    if position == "Управляющий" and await _check_supervisor_conflict(query, uid):
        return

    manager_before = get_manager(uid)
    previous_position = manager_before["position"] if manager_before else None

    set_manager_position(uid, position)
    manager = get_manager(uid)
    markets = get_markets_for_manager(uid)
    await query.answer("Роль изменена")
    await query.edit_message_text(_manager_card_text(manager, markets), reply_markup=_manager_card_keyboard(manager))
    await sync_employee_commands(context.bot, uid)
    try:
        await context.bot.send_message(chat_id=uid, text=f"Владелец изменил твою роль на «{position}».")
    except Exception:
        pass

    if position == "Управляющий" and previous_position != "Управляющий" and manager["status"] == "active":
        await _prompt_new_supervisor_schedule(context.bot, uid)


async def on_manager_market(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    uid = int(query.data.split(":", 1)[1])
    await query.answer()
    await query.edit_message_text("Выберите новый проект:", reply_markup=_market_pick_keyboard(uid))


async def on_manager_set_market(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    _, uid_str, market_id_str = query.data.split(":", 2)
    uid, market_id = int(uid_str), int(market_id_str)
    market = get_market(market_id)
    if not market:
        await query.answer("Проект не найден", show_alert=True)
        return

    manager = get_manager(uid)
    if manager and manager["position"] == "Управляющий":
        existing = get_market_supervisor(market_id, exclude_telegram_user_id=uid)
        if existing:
            await query.answer(
                f"На проекте «{market['name']}» (он же рынок для мониторинга) уже есть Управляющий — {existing['name']}. "
                "Сначала смените его роль через /employees.",
                show_alert=True,
            )
            return

    set_manager_market(uid, market_id)
    manager = get_manager(uid)
    markets = get_markets_for_manager(uid)
    await query.answer("Проект изменён")
    await query.edit_message_text(_manager_card_text(manager, markets), reply_markup=_manager_card_keyboard(manager))
    try:
        await context.bot.send_message(chat_id=uid, text=f"Владелец переназначил тебя на проект «{market['name']}».")
    except Exception:
        pass

    if manager["position"] == "Управляющий" and manager["status"] == "active":
        await _prompt_new_supervisor_schedule(context.bot, uid)


async def on_manager_blocks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    uid = int(query.data.split(":", 1)[1])
    manager = get_manager(uid)
    if not manager:
        await query.answer("Не найден", show_alert=True)
        return
    owner_id = str(query.from_user.id)
    _pending_blocks[owner_id] = {"uid": uid, "selected": set(get_manager_blocks(uid)), "mode": "edit"}
    await query.answer()
    await query.edit_message_text(
        f"Какие блоки бота доступны {manager['name']}?", reply_markup=_blocks_keyboard(uid, _pending_blocks[owner_id]["selected"])
    )


async def on_manager_toggle_block(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    _, uid_str, block_key = query.data.split(":", 2)
    if block_key not in AVAILABLE_BLOCKS:
        await query.answer("Этот раздел больше недоступен", show_alert=True)
        return
    uid = int(uid_str)
    owner_id = str(query.from_user.id)
    pending = _pending_blocks.get(owner_id)
    if not pending or pending["uid"] != uid:
        await query.answer("Сессия неактуальна, откройте карточку заново", show_alert=True)
        return
    if block_key in pending["selected"]:
        pending["selected"].discard(block_key)
    else:
        pending["selected"].add(block_key)
    await query.answer()
    await query.edit_message_reply_markup(reply_markup=_blocks_keyboard(uid, pending["selected"]))


async def on_manager_blocks_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    uid = int(query.data.split(":", 1)[1])
    owner_id = str(query.from_user.id)
    pending = _pending_blocks.get(owner_id)
    if not pending or pending["uid"] != uid:
        await query.answer("Сессия неактуальна", show_alert=True)
        return

    selected = [b for b in AVAILABLE_BLOCKS if b in pending["selected"]]
    mode = pending.get("mode", "edit")
    set_manager_blocks(uid, selected)
    del _pending_blocks[owner_id]

    if mode == "approve":
        approve_manager(uid)
        manager = get_manager(uid)
        blocks_label = ", ".join(BLOCK_LABELS[b] for b in selected) or "нет"
        await query.answer("Подтверждено")
        await query.edit_message_text(f"✅ Доступ подтверждён для {manager['name']} (ID {uid}). Блоки: {blocks_label}.")
        await _notify_approved(context.bot, manager, uid)
        await sync_employee_commands(context.bot, uid)
        await send_next_regulation(_ChatMessenger(context.bot, uid), uid)
        await send_consent_request(context.bot, uid)
        return

    manager = get_manager(uid)
    markets = get_markets_for_manager(uid)
    await query.answer("Сохранено")
    await query.edit_message_text(_manager_card_text(manager, markets), reply_markup=_manager_card_keyboard(manager))
    await sync_employee_commands(context.bot, uid)

    blocks_label = ", ".join(BLOCK_LABELS[b] for b in selected) or "ничего (доступ ко всем блокам отключён)"
    try:
        await context.bot.send_message(chat_id=uid, text=f"Владелец изменил доступные тебе блоки бота: {blocks_label}.")
    except Exception:
        pass
    await send_next_regulation(_ChatMessenger(context.bot, uid), uid)


async def on_regulation_ack(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Сотрудник подтвердил, что прочитал регламент своего блока (кнопка
    под текстом регламента). Открывает команды этого блока в личном меню и
    отправляет следующий регламент, если выдан ещё один блок, который пока
    не подтверждён. Когда подтверждать больше нечего — сообщает, что всё
    открыто, и (для Управляющего с блоком «Мониторинг») сразу предлагает
    выбрать дни недели для мониторинга."""
    query = update.callback_query
    uid = query.from_user.id
    block_key = query.data.split(":", 1)[1]
    if block_key == 'spot_events':
        manager = get_manager(uid)
        if not manager or manager['status'] != 'active' or manager['position'] != 'Маркетолог':
            await query.answer('Регламент доступен подтверждённому Маркетологу', show_alert=True)
            return
    elif block_key not in AVAILABLE_BLOCKS:
        await query.answer("Этот раздел больше недоступен", show_alert=True)
        return
    await query.answer("Принято")
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass

    if block_key == 'spot_events':
        from monitoring.spot_events import acknowledge_marketer_regulation
        acknowledge_marketer_regulation(uid)
    else:
        acknowledge_block(uid, block_key)
    await sync_employee_commands(context.bot, uid)
    sent_next = await send_next_regulation(_ChatMessenger(context.bot, uid), uid)
    if sent_next:
        return

    await context.bot.send_message(
        chat_id=uid,
        text="Готово! Теперь тебе доступны все команды по твоим блокам — посмотри меню (кнопка ☰ рядом с полем ввода).",
    )
    manager = get_manager(uid)
    if manager and manager["position"] == "Управляющий" and BLOCK_MONITORING in get_manager_blocks(uid):
        await _prompt_new_supervisor_schedule(context.bot, uid)


async def on_manager_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    uid = int(query.data.split(":", 1)[1])
    manager = get_manager(uid)
    if not manager:
        await query.answer("Не найден", show_alert=True)
        return
    await query.answer()
    await query.edit_message_text(
        f"Точно удалить доступ у {manager['name']} (ID {uid})? История его снятий и наблюдений сохранится.",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🗑 Да, удалить", callback_data=f"mgr_remove_confirm:{uid}"),
                    InlineKeyboardButton("↩️ Отмена", callback_data=f"mgr_select:{uid}"),
                ]
            ]
        ),
    )


async def on_manager_remove_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    uid = int(query.data.split(":", 1)[1])
    manager = get_manager(uid)
    if not manager:
        await query.answer("Не найден", show_alert=True)
        return
    remove_manager(uid)
    await query.answer("Удалено")
    await query.edit_message_text(f"🚫 Доступ отозван у {manager['name']} (ID {uid}).")
    await sync_employee_commands(context.bot, uid)
    try:
        await context.bot.send_message(
            chat_id=uid,
            text="🚫 Владелец отозвал твой доступ к боту. Если понадобится вернуться — напиши /start и пройди онбординг заново.",
        )
    except Exception:
        pass


_OPERATOR_REQUIRED_LABELS = {"Название": "operator_name", "ИНН": "operator_inn", "Адрес": "operator_address"}


def _operator_prompt(project_name: str) -> str:
    return (
        f"Реквизиты юрлица/ИП — оператора персональных данных для «{project_name}» — одним сообщением, "
        "по строке на поле:\n\n"
        "Название: ООО «Ромашка»\nИНН: 1234567890\nОГРН: 1234567890123\nАдрес: г. Москва, ул. Примерная, д. 1\n\n"
        "Если реквизитов пока нет под рукой — напиши «пропустить», добавишь позже через /set_operator "
        "(без них согласие сотрудников собирать не получится)."
    )


async def on_add_project_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/add_project — цепочка шагов, прежде чем рынок реально появится в
    боте: название → привязка к Surf Coffee (да/нет, и если да — какая
    точка) → реквизиты юрлица-оператора ПДн → текст согласия (готовый от
    юристов или автогенерация). Привязка к Surf Coffee решает, будет ли
    план по выручке/чекам тянуться автоматически (revenue.daily_plan) или
    его придётся вносить вручную через /set_monthly_plan — а также какой
    текст регламента «Отчёт по смене» увидит Управляющий этой точки (см.
    bot/regulations.py)."""
    if not is_owner(update.effective_user.id):
        return
    _awaiting_new_project[str(update.effective_user.id)] = {"step": "name"}
    await update.effective_message.reply_text("Название нового проекта/точки?")


async def on_manager_admin_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Забирает текстовые ответы цепочки /add_project (название → реквизиты
    → текст согласия), если она ожидается от этого пользователя. Возвращает
    True, если сообщение обработано (по конвенции остальных «claim or pass»
    хендлеров в on_private_text)."""
    user_id = str(update.effective_user.id)
    state = _awaiting_new_project.get(user_id)
    if not state:
        return False

    text = (update.effective_message.text or "").strip()

    if state["step"] == "name":
        if not text:
            del _awaiting_new_project[user_id]
            await update.effective_message.reply_text("Пустое название, отменил добавление проекта.")
            return True
        if get_market_by_name(text):
            del _awaiting_new_project[user_id]
            await update.effective_message.reply_text(f"Проект «{text}» уже существует.")
            return True
        state["name"] = text
        state["step"] = "surf_check"
        await update.effective_message.reply_text(
            f"«{text}» — это точка Surf Coffee? Если да, план по выручке и чекам бот будет забирать сам "
            "из системы учёта. Если нет — план придётся вносить вручную через /set_monthly_plan.\n\n"
            "Ответь «да» или «нет»."
        )
        return True

    if state["step"] == "surf_check":
        answer = text.lower()
        if answer in ("нет", "no", "-", "н"):
            state["surf_spot_key"] = ""
            state["step"] = "operator"
            await update.effective_message.reply_text(_operator_prompt(state["name"]))
            return True
        if answer in ("да", "yes", "y", "д"):
            available = available_spot_keys()
            if not available:
                state["surf_spot_key"] = ""
                state["step"] = "operator"
                await update.effective_message.reply_text(
                    "Все известные точки Surf Coffee в системе учёта уже привязаны к другим проектам — "
                    "план для этого проекта придётся вносить вручную через /set_monthly_plan."
                )
                await update.effective_message.reply_text(_operator_prompt(state["name"]))
                return True
            state["available_spots"] = available
            state["step"] = "surf_spot"
            options = "\n".join(f"{i}. {SPOTS[key]['title']}" for i, key in enumerate(available, start=1))
            await update.effective_message.reply_text(f"Какая именно точка? Ответь номером:\n\n{options}")
            return True
        await update.effective_message.reply_text("Не понял ответ, ответь «да» или «нет».")
        return True

    if state["step"] == "surf_spot":
        available = state.get("available_spots", [])
        if not text.isdigit() or not (1 <= int(text) <= len(available)):
            await update.effective_message.reply_text(f"Ответь числом от 1 до {len(available)}.")
            return True
        state["surf_spot_key"] = available[int(text) - 1]
        state["step"] = "operator"
        await update.effective_message.reply_text(_operator_prompt(state["name"]))
        return True

    if state["step"] == "operator":
        if text.lower() in ("пропустить", "-", "нет"):
            state["operator_fields"] = {}
        else:
            fields = parse_operator_paste(text)
            missing = [label for label, key in _OPERATOR_REQUIRED_LABELS.items() if key not in fields]
            if missing:
                await update.effective_message.reply_text(
                    f"🤔 Не хватает полей: {', '.join(missing)}. Проверь формат, вставь ещё раз, или напиши «пропустить»."
                )
                return True
            state["operator_fields"] = fields
        state["step"] = "consent_text"
        await update.effective_message.reply_text(
            "Есть готовый текст согласия на обработку персональных данных от юристов оператора? "
            "Пришли целиком одним сообщением — или напиши «нет», тогда бот соберёт текст сам из реквизитов "
            "(если они заданы)."
        )
        return True

    # state["step"] == "consent_text"
    del _awaiting_new_project[user_id]
    consent_text = "" if text.lower() in ("нет", "-", "пропустить") else text
    market = create_market(state["name"])
    if state.get("surf_spot_key"):
        set_market_surf_spot_key(market["id"], state["surf_spot_key"])
    fields = state.get("operator_fields") or {}
    if fields:
        set_market_operator(
            market["id"], fields.get("operator_name", ""), fields.get("operator_inn", ""),
            fields.get("operator_ogrn", ""), fields.get("operator_address", ""),
        )
    if consent_text:
        set_market_consent_text(market["id"], consent_text)

    ready = bool(consent_text) or bool(fields.get("operator_name"))
    note = (
        ""
        if ready
        else "\n\n⚠️ Текст согласия ещё не готов — заполните /set_operator или /set_consent_text, "
        "прежде чем добавлять сотрудников."
    )
    await update.effective_message.reply_text(
        f"✅ Проект «{state['name']}» добавлен — теперь появится в онбординге через /start.{note}"
    )
    return True


def _reset_market_pick_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(m["name"], callback_data=f"reset_monitoring_market:{m['id']}")] for m in list_markets()]
    )


def _reset_confirm_keyboard(market_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🗑 Да, обнулить", callback_data=f"reset_monitoring_confirm:{market_id}"),
                InlineKeyboardButton("Отмена", callback_data="reset_monitoring_cancel"),
            ]
        ]
    )


async def on_reset_monitoring_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_owner(update.effective_user.id):
        return
    markets = list_markets()
    if not markets:
        await update.effective_message.reply_text("Пока нет ни одного рынка.")
        return
    await update.effective_message.reply_text(
        "По какому рынку обнулить данные конкурентов (снятия, факторы, наблюдения)? "
        "Менеджеры и их привязка к рынку не тронутся.",
        reply_markup=_reset_market_pick_keyboard(),
    )


async def on_reset_monitoring_market_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    market_id = int(query.data.split(":", 1)[1])
    market = get_market(market_id)
    if not market:
        await query.answer("Рынок не найден", show_alert=True)
        return
    await query.answer()
    await query.edit_message_text(
        f"⚠️ Удалить всех конкурентов, их факторы, снятия и наблюдения на рынке «{market['name']}»? "
        "Менеджеры и расписание мониторинга останутся. Действие необратимо.",
        reply_markup=_reset_confirm_keyboard(market_id),
    )


async def on_reset_monitoring_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    market_id = int(query.data.split(":", 1)[1])
    market = get_market(market_id)
    if not market:
        await query.answer("Рынок не найден", show_alert=True)
        return
    await query.answer("Обнуляю…")
    reset_market_players(market_id)
    await query.edit_message_text(f"✅ Данные конкурентов на рынке «{market['name']}» обнулены. Можно добавлять заново через /add_competitor.")


async def on_reset_monitoring_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    await query.answer()
    await query.edit_message_text("Отменено, ничего не удалено.")
