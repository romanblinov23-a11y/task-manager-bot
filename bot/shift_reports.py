import asyncio
import html
import logging
import re
from datetime import date as _date
from datetime import timedelta

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes
from telegram.error import NetworkError

logger = logging.getLogger(__name__)

from bot.onboarding import get_display_name
from config.settings import ROMAN_TELEGRAM_ID, SHIFT_REPORT_ESCALATE_OFFSET_MINUTES
from config.timeutil import add_minutes_to_hhmm, fmt_date, parse_date
from config.timeutil import now as tz_now
from config.timeutil import today as tz_today
from monitoring.managers import (
    get_market_supervisor,
    get_markets_for_manager,
    has_reports_access,
    is_owner,
    is_reports_editor,
    market_reports_enabled,
)
from monitoring.markets import get_effective_shift_report_time, get_market, list_markets
from monitoring.shift_reports import (
    create_or_get_draft,
    delete_report,
    get_previous_week_report,
    get_report,
    get_report_by_date,
    get_report_chat,
    list_report_dates_for_month,
    list_reports_by_status_and_date,
    save_report_data,
    set_report_status,
    update_report_date,
)
from monitoring.spot_events import events_for_day
from monitoring.shift_schedule import get_scheduled_manager, list_markets_with_shift
from monitoring.writeoff_plan import get_writeoff_plan, writeoff_plan_amounts
from revenue.daily_plan import fetch_daily_plan
from revenue.plan_report import MONTH_NAMES_RU

_WEEKDAY_RU = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]

# Вопросы в порядке образца отчёта (не прозы ТЗ — там расходился порядок
# "Комплимент"/"Питание" с образцом; ориентируемся на образец).
_QUESTIONS = [
    {"key": "revenue_total", "kind": "money", "prompt": "💰 Общая выручка за день\nНапример: 324675,87"},
    {"key": "revenue_cash", "kind": "money", "prompt": "💵 Наличная выручка\nНапример: 324 675,87"},
    {"key": "revenue_noncash", "kind": "money", "prompt": "💳 Безналичная выручка\nНапример: 324675,87"},
    {"key": "cash_balance", "kind": "money", "prompt": "Остаток наличных в кассе на конец смены\nСколько наличных лежит в кассе после закрытия смены. Например: 1 000,00"},
    {"key": "avg_check", "kind": "money", "prompt": "🧾 Средний чек за смену\nНапример: 789,87"},
    {"key": "guests", "kind": "guests", "prompt": "👥 Количество гостей\nНапример: 1 234"},
    {
        "key": "staff_hours",
        "kind": "hours",
        "prompt": (
            "🕒 Отработанные часы смены\n"
            "Сколько часов суммарно отработала сегодня команда точки (менеджеры, бариста, «уютные»), "
            "БЕЗ учёта клинеров. Например: 42,5"
        ),
    },
    {
        "key": "writeoff_expiry",
        "kind": "money",
        "prompt": "🗑 Списания «Истёк срок годности»\nЗа сегодня, себестоимость. Например: 7 189,87",
    },
    {
        "key": "writeoff_compliment",
        "kind": "money",
        "prompt": "🎁 Списания «Комплимент»\nЗа сегодня, себестоимость. Например: 7 189,87",
    },
    {
        "key": "writeoff_staff_meals",
        "kind": "money",
        "prompt": "🍽 Списания «Питание сотрудников»\nЗа сегодня, себестоимость. Например: 7 189,87",
    },
    {"key": "writeoff_defects", "kind": "money", "prompt": "Списания «Порча, брак, ошибка» за сегодня\nПорча, брак и ошибки сотрудников, по себестоимости. Истёкший срок годности сюда не включай — он отдельной строкой. Например: 1 000,00"},
    {"key": "writeoff_development", "kind": "money", "prompt": "Списания «Проработка меню, пролив, помол» за сегодня\nПробы и проработка меню, пролив, настройка помола, по себестоимости. Например: 1 000,00"},
    {"key": "avg_service_time", "kind": "time", "prompt": "⏱ Среднее время отдачи за день\nФормат ЧЧ:ММ. Например: 00:05"},
    {
        "key": "comment_general",
        "kind": "text",
        "prompt": (
            "📝 Общая работа точки\n"
            "Как прошла смена, с какими трудностями столкнулись, а с чем справились хорошо? На что обратить "
            "внимание менеджеру следующего дня?"
        ),
    },
    {
        "key": "comment_service",
        "kind": "text",
        "prompt": (
            "🙂 Обслуживание гостей\n"
            "Как проходило сегодня? Были позитивные отзывы? Как гости реагировали на новинки в меню, если такие есть?"
        ),
    },
    {"key": "comment_conflicts", "kind": "text", "prompt": "⚠️ Конфликтные ситуации\nБыли сегодня? Опиши, если да — или напиши «не было»."},
    {
        "key": "comment_equipment",
        "kind": "text",
        "prompt": (
            "🔧 Оборудование\n"
            "Что с техникой, интерьером, мебелью? Если что-то неисправно — сообщи, даже если уже говорил(а) об этом раньше."
        ),
    },
    {
        "key": "comment_weather_flow",
        "kind": "text",
        "prompt": (
            "🌤 Погода и поток гостей\n"
            "Какая была погода и как она влияла на поток в течение дня? Что ещё могло повлиять, если сравнить с планом?"
        ),
    },
    {
        "key": "comment_events",
        "kind": "text",
        "prompt": "📅 Значимые события\nБыли события или мероприятия поблизости, которые повлияли на поток гостей — в любую сторону?",
    },
    {
        "key": "shift_composition",
        "kind": "text",
        "prompt": (
            "👩‍🍳 Состав смены\n"
            "Сколько всего человек было на смене и сколько по каждой должности. "
            "Например: 5 человек, 2 бариста, 2 кассира, 1 управляющий. "
            "Если состав утром и вечером различался — укажи отдельно."
        ),
    },
    {
        "key": "tomorrow_stop_list",
        "kind": "text",
        "prompt": "🛑 Стоп-лист на завтра\nЧто завтра будет в стоп-листе?",
    },
    {
        "key": "tomorrow_start_list",
        "kind": "text",
        "prompt": "🚀 Старт-лист на завтра\nЧто завтра будет в старт-листе?",
    },
    {
        "key": "tomorrow_events",
        "kind": "text",
        "prompt": "📅 Значимые события завтра\nКакие значимые события пройдут поблизости завтра?",
    },
    {
        "key": "tomorrow_inspiration",
        "kind": "text",
        "prompt": "🌿 Вдохновение для команды\nНапиши что-то вдохновляющее для своей команды на утро!",
    },
]

_FIELD_LABELS = {
    "writeoff_development": "Проработка меню, пролив, помол",
    "writeoff_defects": "Порча, брак, ошибка",
    "cash_balance": "Остаток наличных в кассе",
    "revenue_total": "Выручка",
    "revenue_cash": "Наличные",
    "revenue_noncash": "Безнал",
    "avg_check": "Средний чек",
    "guests": "Гости",
    "staff_hours": "Часы смены (без клинеров)",
    "writeoff_expiry": "Срок годности",
    "writeoff_compliment": "Комплимент",
    "writeoff_staff_meals": "Питание",
    "avg_service_time": "Среднее время отдачи",
    "comment_general": "Общая работа точки",
    "comment_service": "Обслуживание гостей",
    "comment_conflicts": "Конфликтные ситуации",
    "comment_equipment": "Оборудование",
    "comment_weather_flow": "Погода и поток гостей",
    "comment_events": "Значимые события",
    "shift_composition": "Состав смены",
    "tomorrow_stop_list": "Стоп-лист на завтра",
    "tomorrow_start_list": "Старт-лист на завтра",
    "tomorrow_events": "Значимые события на завтра",
    "tomorrow_inspiration": "Вдохновение для команды",
    "revenue_total_prev": "Выручка (сравнение)",
    "avg_check_prev": "Средний чек (сравнение)",
    "guests_prev": "Гости (сравнение)",
}

# Поля для сравнения с той же датой на прошлой неделе — запрашиваются
# дополнительно только если за прошлую неделю нет согласованного отчёта.
_BASELINE_FIELD_DEFS = {
    "revenue_total_prev": {"key": "revenue_total_prev", "kind": "money", "prompt": "📊 Выручка на сравниваемую дату\nНапример: 324675,87"},
    "avg_check_prev": {"key": "avg_check_prev", "kind": "money", "prompt": "📊 Средний чек на сравниваемую дату\nНапример: 789,87"},
    "guests_prev": {"key": "guests_prev", "kind": "guests", "prompt": "📊 Количество гостей на сравниваемую дату\nНапример: 1 234"},
}

_QUESTION_BY_KEY = {q["key"]: q for q in _QUESTIONS}
_QUESTION_BY_KEY.update(_BASELINE_FIELD_DEFS)

# telegram_user_id (str) заполняющего -> {"market_id", "market_name", "report_date",
# "report_id", "step_index", "answers", "is_supervisor_filling"}
_pending: dict[str, dict] = {}

# Manual immediate delivery and the scheduled job share the same status check.
_finance_delivery_lock = asyncio.Lock()


# telegram_user_id (str) -> {"report_id": int, "field_key": str} — точечная правка поля
_editing: dict[str, dict] = {}

# telegram_user_id (str) владельца -> {"report_id": int} — ждём текст замечания для управляющего
_pending_more_info: dict[str, dict] = {}

# telegram_user_id (str) владельца -> {"report_id": int} — ждём новую дату для отчёта (/view_reports)
_awaiting_date_edit: dict[str, dict] = {}


def _parse_amount(text: str) -> float | None:
    # \s тут — не только обычный пробел: телефонная клавиатура вставляет
    # между тысячами узкий неразрывный пробел (U+202F), неразрывный (U+00A0)
    # и другие юникодные пробелы — убираем их все разом, не только два вида.
    cleaned = re.sub(r"\s", "", text).replace(",", ".")
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return value if value >= 0 else None


def _parse_int(text: str) -> int | None:
    cleaned = re.sub(r"\s", "", text)
    return int(cleaned) if cleaned.isdigit() else None


def _format_money(value: float) -> str:
    """Строгий формат для итогового отчёта: 1 111 111,11 — пробел как
    разделитель тысяч, запятая как разделитель копеек, всегда два знака
    после запятой, даже если копейки нулевые."""
    return f"{value:,.2f}".replace(",", " ").replace(".", ",")


def _format_count(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def _money_field(data: dict, key: str) -> str:
    value = _parse_amount(data.get(key, "") or "")
    return _format_money(value) if value is not None else "—"


def _count_field(data: dict, key: str) -> str:
    value = _parse_int(data.get(key, "") or "")
    return _format_count(value) if value is not None else "—"


def _hours_field(data: dict, key: str) -> str:
    value = _parse_amount(data.get(key, "") or "")
    return f"{value:.1f}".replace(".", ",") if value is not None else "—"


def _validate_reconciliation(answers: dict) -> tuple[str, list[str]] | None:
    """Сверка сумм: наличные+безнал должны совпадать с выручкой до копейки,
    средний чек должен совпадать с выручкой/гости с точностью до рубля.
    Вызывается после каждого ответа — срабатывает, только когда все нужные
    для конкретной проверки поля уже заполнены. Возвращает текст ошибки и
    список полей, любое из которых может быть неверным — сотрудник сам
    выбирает, какое поправить, вместо того чтобы гадать за него."""
    total = _parse_amount(answers.get("revenue_total", "") or "")
    cash = _parse_amount(answers.get("revenue_cash", "") or "")
    noncash = _parse_amount(answers.get("revenue_noncash", "") or "")
    if total is not None and cash is not None and noncash is not None:
        if abs(round(cash + noncash, 2) - round(total, 2)) > 0.005:
            return (
                f"⚠️ Наличные + Безнал = {_format_money(cash)} + {_format_money(noncash)} = "
                f"{_format_money(cash + noncash)}, а выручка указана как {_format_money(total)} — не сходится.",
                ["revenue_total", "revenue_cash", "revenue_noncash"],
            )

    avg_check = _parse_amount(answers.get("avg_check", "") or "")
    guests = _parse_int(answers.get("guests", "") or "")
    if total is not None and avg_check is not None and guests:
        expected = total / guests
        if round(expected) != round(avg_check):
            return (
                f"⚠️ При выручке {_format_money(total)} и {guests} гостях средний чек должен быть "
                f"≈ {_format_money(expected)}, а указано {_format_money(avg_check)} — не сходится.",
                ["revenue_total", "avg_check", "guests"],
            )
    return None


def _validate(kind: str, text: str) -> tuple[str | None, str | None]:
    text = text.strip()
    if kind == "money":
        if _parse_amount(text) is None:
            return None, "🤔 Не понял число. Попробуй ещё раз, например: 324675,87"
        return text, None
    if kind == "guests":
        if _parse_int(text) is None:
            return None, "🤔 Нужно целое число. Попробуй ещё раз, например: 737"
        return text, None
    if kind == "hours":
        value = _parse_amount(text)
        if value is None or value <= 0:
            return None, "🤔 Не понял число часов. Попробуй ещё раз, например: 42,5"
        return text, None
    if kind == "time":
        if not re.fullmatch(r"\d{1,2}:[0-5]\d", text):
            return None, "🤔 Нужен формат ЧЧ:ММ. Попробуй ещё раз, например: 00:05"
        return text.zfill(5), None
    if not text:
        return None, "🤔 Не может быть пустым — напиши хотя бы коротко:"
    return text, None


def _is_market_supervisor(user_id: int, market_id: int) -> bool:
    supervisor = get_market_supervisor(market_id)
    return bool(supervisor and supervisor["telegram_user_id"] == user_id)


def _kickoff_keyboard(market_id: int, report_date: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📝 Заполню сам", callback_data=f"shrep_fill:{market_id}:{report_date}"),
                InlineKeyboardButton("🚫 Не работаю сегодня", callback_data=f"shrep_absent:{market_id}:{report_date}"),
            ]
        ]
    )


def _approval_keyboard_supervisor(report_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Согласовать", callback_data=f"shrep_svapprove:{report_id}"),
                InlineKeyboardButton("✏️ Редактировать", callback_data=f"shrep_edit:{report_id}"),
            ]
        ]
    )


def _approval_keyboard_owner(report_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Согласовать", callback_data=f"shrep_ownapprove:{report_id}"),
                InlineKeyboardButton("💬 Запросить дополнения", callback_data=f"shrep_moreinfo:{report_id}"),
            ]
        ]
    )


def _fyi_keyboard_owner(report_id: int) -> InlineKeyboardMarkup:
    """Для рынков, не подключённых к чату финпартнёров (market.send_to_finance
    = 0, решает Рома, см. bot.market_settings) — согласование не нужно,
    отчёт приходит только для ознакомления, но с той же возможностью
    задать уточняющий вопрос управляющему, что и «💬 Запросить дополнения»
    у обычного согласования (см. on_shift_report_more_info)."""
    return InlineKeyboardMarkup([[InlineKeyboardButton("❓ Задать вопрос управляющему", callback_data=f"shrep_moreinfo:{report_id}")]])


def _edit_field_keyboard(report: dict) -> InlineKeyboardMarkup:
    report_id = report["id"]
    buttons = [
        [InlineKeyboardButton(_FIELD_LABELS[q["key"]], callback_data=f"shrep_editfield:{report_id}:{q['key']}")]
        for q in _QUESTIONS
    ]
    for key in _BASELINE_FIELD_DEFS:
        if key in report["data"]:
            buttons.append([InlineKeyboardButton(_FIELD_LABELS[key], callback_data=f"shrep_editfield:{report_id}:{key}")])
    buttons.append([InlineKeyboardButton("↩️ Отмена", callback_data=f"shrep_editcancel:{report_id}")])
    return InlineKeyboardMarkup(buttons)


def _fix_field_keyboard_collection(keys: list[str]) -> InlineKeyboardMarkup:
    """Кнопки выбора поля при сведении сумм ещё во время сбора отчёта —
    сотрудник мог ошибиться в любом из участвующих в проверке полей, не
    обязательно в том, что спрашивали последним."""
    return InlineKeyboardMarkup([[InlineKeyboardButton(_FIELD_LABELS[k], callback_data=f"shrep_fixfield:{k}")] for k in keys])


def _fix_field_keyboard_edit(report_id: int, keys: list[str]) -> InlineKeyboardMarkup:
    """То же самое, но при правке уже собранного отчёта — переиспользует
    те же callback'и, что и «✏️ Редактировать»."""
    return InlineKeyboardMarkup([[InlineKeyboardButton(_FIELD_LABELS[k], callback_data=f"shrep_editfield:{report_id}:{k}")] for k in keys])


def _delta_text(current: float, previous: float, decimals: int = 2) -> str:
    """«12,34% ↗️» — Δ% и стрелка направления, без обрамления. Пустая
    строка, если сравнивать не с чем (previous = 0/None). decimals=0 —
    для чата команды, где точный процент не нужен, важна только тенденция."""
    if not previous:
        return ""
    pct = (current - previous) / previous * 100
    arrow = "↗️" if pct > 0 else ("↘️" if pct < 0 else "➡️")
    pct_str = f"{abs(pct):.{decimals}f}".replace(".", ",")
    return f"{pct_str}% {arrow}"


def _format_delta(current: float, previous: float) -> str:
    """Δ% к той же дате прошлой недели, со стрелкой направления — для
    отчёта финпартнёрам, где раньше значение уже показано в скобках."""
    delta = _delta_text(current, previous)
    return f"    {delta}" if delta else ""


def _money_compare_line(label: str, data: dict, key: str) -> str:
    current = _parse_amount(data.get(key, "") or "")
    current_str = _format_money(current) if current is not None else "—"
    prev_raw = data.get(f"{key}_prev")
    prev = _parse_amount(prev_raw or "") if prev_raw is not None else None
    if current is not None and prev is not None:
        return f"{label}: {current_str} ({_format_money(prev)}){_format_delta(current, prev)}"
    return f"{label}: {current_str}"


def _count_compare_line(label: str, data: dict, key: str) -> str:
    current = _parse_int(data.get(key, "") or "")
    current_str = _format_count(current) if current is not None else "—"
    prev_raw = data.get(f"{key}_prev")
    prev = _parse_int(prev_raw or "") if prev_raw is not None else None
    if current is not None and prev is not None:
        return f"{label}: {current_str} ({_format_count(prev)}){_format_delta(current, prev)}"
    return f"{label}: {current_str}"


def _writeoff_compare_line(label: str, data: dict, key: str, plan_value: float | None) -> str:
    """Как _money_compare_line — тот же плоский стиль без ₽ и эмодзи (см.
    render_finance_report), но сравнение не с прошлой неделей, а с нормой
    списаний (% от факт. выручки, см. monitoring.writeoff_plan) — и
    цветная стрелка (см. _colored_arrow), т.к. для списаний ниже нормы
    хорошо, а не выше."""
    current = _parse_amount(data.get(key, "") or "")
    current_str = _format_money(current) if current is not None else "—"
    if current is None or plan_value is None:
        return f"{label}: {current_str}"
    delta = _delta_text_colored(current, plan_value, decimals=0, higher_is_better=False)
    delta_part = f", {delta}" if delta else ""
    return f"{label}: {current_str} (норма {_format_money(plan_value)}{delta_part})"


def _finance_service_time(data: dict) -> str:
    value = str(data.get("avg_service_time") or "").strip()
    if re.fullmatch(r"\d{1,2}:[0-5]\d", value):
        return value.zfill(5)
    return value or "—"


def _finance_previous_line(data: dict, key: str, *, count: bool = False) -> str:
    parse = _parse_int if count else _parse_amount
    formatter = _format_count if count else _format_money
    previous = parse(data.get(f"{key}_prev", "") or "")
    current = parse(data.get(key, "") or "")
    if previous is None:
        return "(—) — —"
    prefix = f"({formatter(previous)})"
    if current is None or previous == 0:
        return f"{prefix} — —"
    pct = (current - previous) / previous * 100
    arrow = "↗️" if pct > 0 else ("↘️" if pct < 0 else "➡️")
    percent = f"{abs(pct):.2f}".replace(".", ",")
    return f"{prefix} {arrow} {percent}%"


def render_finance_report(market: dict, report_date: str, data: dict) -> str:
    """Ежедневный отчёт в чат ФП по формату партнёров."""
    weekday = _WEEKDAY_RU[_date.fromisoformat(report_date).weekday()].capitalize()
    lines = [
        f"{fmt_date(report_date)} {weekday}",
        "",
        f"выручка: {_money_field(data, 'revenue_total')}",
        f"наличные: {_money_field(data, 'revenue_cash')}",
        f"безнал: {_money_field(data, 'revenue_noncash')}",
        _finance_previous_line(data, "revenue_total"),
        "",
        f"остаток наличных в кассе: {_money_field(data, 'cash_balance')}",
        "",
        f"средний чек: {_money_field(data, 'avg_check')}",
        _finance_previous_line(data, "avg_check", count=False),
        "",
        f"гости: {_count_field(data, 'guests')}",
        _finance_previous_line(data, "guests", count=True),
        "",
        f"срок годности: {_money_field(data, 'writeoff_expiry')}",
        f"комплимент: {_money_field(data, 'writeoff_compliment')}",
        f"питание: {_money_field(data, 'writeoff_staff_meals')}",
        f"порча, брак, ошибка: {_money_field(data, 'writeoff_defects')}",
        f"проработка меню, пролив, помол: {_money_field(data, 'writeoff_development')}",
        "",
        f"среднее время отдачи за день: {_finance_service_time(data)}",
        "",
        "комментарий по смене:",
        "",
        f"1. Общая работа точки\n{data.get('comment_general', '—')}",
        "",
        f"2. Обслуживание гостей\n{data.get('comment_service', '—')}",
        "",
        f"3. Конфликтные ситуации\n{data.get('comment_conflicts', '—')}",
        "",
        f"4. Оборудование и технические\n{data.get('comment_equipment', '—')}",
        "",
        f"5. Погода и поток гостей\n{data.get('comment_weather_flow', '—')}",
        "",
        f"6. Значимые события\n{data.get('comment_events', '—')}",
        "",
        "7. Сколько человек было на смене с разбивкой по должностям",
        data.get("shift_composition", "—"),
    ]
    return "\n".join(lines)


def _plan_compare_line_money(label: str, data: dict, key: str, plan_value: float | None, higher_is_better: bool = True) -> str:
    """Как _money_compare_line — тот же плоский стиль без ₽ и эмодзи, но
    сравнение с планом (а не прошлой неделей) и цветная стрелка (см.
    _colored_arrow). Используется только в render_owner_finance_report —
    внутреннем варианте отчёта для Ромы, наружу (финпартнёрам) не идёт."""
    current = _parse_amount(data.get(key, "") or "")
    current_str = _format_money(current) if current is not None else "—"
    if current is None or plan_value is None:
        return f"{label}: {current_str}"
    delta = _delta_text_colored(current, plan_value, decimals=0, higher_is_better=higher_is_better)
    delta_part = f", {delta}" if delta else ""
    return f"{label}: {current_str} (план {_format_money(plan_value)}{delta_part})"


def _plan_compare_line_count(label: str, data: dict, key: str, plan_value: int | None) -> str:
    current = _parse_int(data.get(key, "") or "")
    current_str = _format_count(current) if current is not None else "—"
    if current is None or plan_value is None:
        return f"{label}: {current_str}"
    delta = _delta_text_colored(current, plan_value, decimals=0)
    delta_part = f", {delta}" if delta else ""
    return f"{label}: {current_str} (план {_format_count(plan_value)}{delta_part})"


def _writeoff_compare_line(label: str, data: dict, key: str, plan_value: float | None) -> str:
    """Как _money_compare_line — тот же плоский стиль без ₽ и эмодзи, но
    сравнение не с прошлой неделей, а с нормой списаний (% от факт.
    выручки, см. monitoring.writeoff_plan) — и цветная стрелка (см.
    _colored_arrow), т.к. для списаний ниже нормы хорошо, а не выше.
    Используется только в render_owner_finance_report."""
    current = _parse_amount(data.get(key, "") or "")
    current_str = _format_money(current) if current is not None else "—"
    if current is None or plan_value is None:
        return f"{label}: {current_str}"
    delta = _delta_text_colored(current, plan_value, decimals=0, higher_is_better=False)
    delta_part = f", {delta}" if delta else ""
    return f"{label}: {current_str} (норма {_format_money(plan_value)}{delta_part})"


def render_owner_finance_report(market: dict, report_date: str, data: dict, plan: dict | None) -> str:
    """Версия отчёта только для Ромы (согласование как владельца, и архив
    /view_reports) — в отличие от render_finance_report (то, что видит
    Управляющий и что реально уходит финпартнёрам), здесь выручка/средний
    чек/гости сравниваются с ПЛАНОМ на день (а не прошлой неделей, план —
    из Surf Coffee/ручной, см. revenue.daily_plan.fetch_daily_plan), и
    списания — с нормой (% от факт. выручки, см. monitoring.writeoff_plan),
    оба с цветной стрелкой, как в отчёте команде (см. render_team_report).
    Новый формат ещё не согласован с партнёрами, поэтому наружу эта
    версия не уходит — только Роме, во внутреннем чате."""
    weekday = _WEEKDAY_RU[_date.fromisoformat(report_date).weekday()].capitalize()

    plan_revenue = plan["revenue_plan"] if plan else None
    plan_checks = plan["checks_plan"] if plan else None
    plan_avg_check = (plan_revenue / plan_checks) if plan and plan_checks else None

    revenue = _parse_amount(data.get("revenue_total", "") or "")
    writeoff_plan = get_writeoff_plan(market["id"])
    if writeoff_plan and revenue is not None:
        amounts = writeoff_plan_amounts(writeoff_plan, revenue)
        expiry_plan, compliment_plan, staff_meals_plan = amounts["expiry"], amounts["compliment"], amounts["staff_meals"]
    else:
        expiry_plan = compliment_plan = staff_meals_plan = None

    lines = [
        f"Отчет {fmt_date(report_date)} {weekday}",
        "",
        _plan_compare_line_money("выручка", data, "revenue_total", plan_revenue),
        f"наличные: {_money_field(data, 'revenue_cash')}",
        f"безнал: {_money_field(data, 'revenue_noncash')}",
        "",
        _plan_compare_line_money("средний чек", data, "avg_check", plan_avg_check),
        "",
        _plan_compare_line_count("гости", data, "guests", plan_checks),
        "",
        _writeoff_compare_line("срок годности", data, "writeoff_expiry", expiry_plan),
        _writeoff_compare_line("комплимент", data, "writeoff_compliment", compliment_plan),
        _writeoff_compare_line("питание", data, "writeoff_staff_meals", staff_meals_plan),
        "",
        f"Среднее время отдачи за день: {data.get('avg_service_time', '—')}",
        "",
        "Комментарий:",
        "",
        f"Общая работа точки: {data.get('comment_general', '—')}",
        "",
        f"Обслуживание гостей: {data.get('comment_service', '—')}",
        "",
        f"Конфликтные ситуации: {data.get('comment_conflicts', '—')}",
        "",
        f"Оборудование: {data.get('comment_equipment', '—')}",
        "",
        f"Погода и поток гостей: {data.get('comment_weather_flow', '—')}",
        "",
        f"Значимые события: {data.get('comment_events', '—')}",
        "Состав смены:",
        data.get("shift_composition", "—"),
    ]
    return "\n".join(lines)


def _esc(text: str | None) -> str:
    """Экранирует &/</> в свободном тексте сотрудника — сообщения команде
    точки идут с parse_mode=HTML (нужен ради <b> в заголовках секций), и
    без экранирования спецсимвол в чьём-то комментарии сломал бы разметку
    всего сообщения. Отчёт финпартнёрам этого не касается — он остаётся
    обычным текстом без parse_mode, там экранировать нечего."""
    return html.escape(text, quote=False) if text else "—"


def _colored_arrow(current: float, plan_value: float, higher_is_better: bool) -> str:
    """🟢/🔴 передаёт «хорошо/плохо для бизнеса», а не просто «выросло/
    упало»: для выручки/чеков/SPMH выше плана — хорошо (higher_is_better),
    а для списаний, наоборот, ниже плана — хорошо (higher_is_better=False)
    — стрелка при этом всегда показывает реальное направление факта
    относительно плана, цвет вокруг неё — оценку этого направления."""
    if current > plan_value:
        return "🟢▲" if higher_is_better else "🔴▲"
    if current < plan_value:
        return "🔴▼" if higher_is_better else "🟢▼"
    return "⚪️➡️"


def _delta_text_colored(current: float, plan_value: float, decimals: int = 0, higher_is_better: bool = True) -> str:
    """«+6,0% 🟢▲» — Δ% к плану с цветной стрелкой (см. _colored_arrow).
    Пустая строка, если сравнивать не с чем (plan_value = 0/None)."""
    if not plan_value:
        return ""
    pct = (current - plan_value) / plan_value * 100
    sign = "+" if pct > 0 else ("−" if pct < 0 else "")
    pct_str = f"{abs(pct):.{decimals}f}".replace(".", ",")
    return f"{sign}{pct_str}% {_colored_arrow(current, plan_value, higher_is_better)}"


def _plan_money_sentence(label: str, data: dict, key: str, plan_value: float | None, higher_is_better: bool = True) -> str:
    current = _parse_amount(data.get(key, "") or "")
    current_str = f"{_format_money(current)} ₽" if current is not None else "—"
    if current is None or plan_value is None:
        return f"{label}: {current_str}"
    delta = _delta_text_colored(current, plan_value, decimals=0, higher_is_better=higher_is_better)
    delta_part = f", {delta}" if delta else ""
    return f"{label}: {current_str} (план {_format_money(plan_value)} ₽{delta_part})"


def _plan_count_sentence(label: str, data: dict, key: str, plan_value: int | None) -> str:
    current = _parse_int(data.get(key, "") or "")
    current_str = _format_count(current) if current is not None else "—"
    if current is None or plan_value is None:
        return f"{label}: {current_str}"
    delta = _delta_text_colored(current, plan_value, decimals=0)
    delta_part = f", {delta}" if delta else ""
    return f"{label}: {current_str} (план {_format_count(plan_value)}{delta_part})"


def render_team_report(market: dict, report_date: str, data: dict, plan: dict | None) -> str:
    """Вечерний отчёт для чата команды точки — уходит сразу после сбора,
    без цепочки согласований (см. _dispatch_team_report_now). Выручка/чеки/
    средний чек сравниваются с планом на месяц — план забирается из Surf
    Coffee (см. revenue.daily_plan.fetch_daily_plan, вызывающий код
    получает его заранее и передаёт сюда готовым, т.к. сам запрос
    асинхронный/сетевой, а эта функция — чистое форматирование), а не с
    прошлой неделей, как в отчёте для финпартнёров. «Чеки» — то же поле
    «Гости», что и в остальном отчёте (отдельно чеки не считаем).
    Часы смены (без клинеров) и SPMH (выручка ÷ часы, считает бот) —
    справочные, без плана: часы больше/меньше — не хорошо и не плохо само
    по себе, а для SPMH пока сравниваем с тем же днём прошлой недели, а не
    с планом (плана по часам не заводим). Списания сравниваются с дневной
    нормой по точке — % от выручки (см. monitoring.writeoff_plan,
    /set_writeoff_plan), план в рублях считаем от ФАКТИЧЕСКОЙ выручки за
    сегодня (в утреннем сообщении команде — наоборот, от плановой, см.
    render_team_morning_message). В отличие от выручки/чеков/SPMH, для
    списаний ниже плана — хорошо (зелёная стрелка), выше — плохо (см.
    _colored_arrow). Если норма ещё не задана владельцем — показываем
    только факт, без сравнения.
    Формат — «френдли», под аудиторию (в основном молодые сотрудники): по
    метрике на строку с эмодзи вместо плотного текста, реальный жирный
    через HTML (см. _dispatch_team_report_now — parse_mode="HTML"), без
    строгих требований к формату, в отличие от отчёта финпартнёрам."""
    plan_revenue = plan["revenue_plan"] if plan else None
    plan_checks = plan["checks_plan"] if plan else None
    plan_avg_check = (plan_revenue / plan_checks) if plan and plan_checks else None
    weekday = _WEEKDAY_RU[_date.fromisoformat(report_date).weekday()]

    revenue = _parse_amount(data.get("revenue_total", "") or "")
    hours = _parse_amount(data.get("staff_hours", "") or "")
    spmh = revenue / hours if revenue is not None and hours else None
    spmh_line = f"📈 SPMH: {_format_money(spmh)} ₽/ч" if spmh is not None else "📈 SPMH: —"
    if spmh is not None:
        prev_report = get_previous_week_report(market["id"], report_date)
        prev_data = prev_report["data"] if prev_report else {}
        prev_revenue = _parse_amount(prev_data.get("revenue_total", "") or "")
        prev_hours = _parse_amount(prev_data.get("staff_hours", "") or "")
        prev_spmh = prev_revenue / prev_hours if prev_revenue is not None and prev_hours else None
        if prev_spmh:
            delta = _delta_text_colored(spmh, prev_spmh, decimals=1)
            spmh_line = f"📈 SPMH: {_format_money(spmh)} ₽/ч (неделю назад {_format_money(prev_spmh)} ₽/ч, {delta})"

    writeoff_plan = get_writeoff_plan(market["id"])
    if writeoff_plan and revenue is not None:
        plan_amounts = writeoff_plan_amounts(writeoff_plan, revenue)
        expiry_plan = plan_amounts["expiry"]
        compliment_plan = plan_amounts["compliment"]
        staff_meals_plan = plan_amounts["staff_meals"]
    else:
        expiry_plan = compliment_plan = staff_meals_plan = None

    lines = [
        f"Йоу! Мы закрыли ещё один день ({weekday}, {fmt_date(report_date)}), вот что получилось 👇",
        "",
        "<b>📊 Показатели</b>",
        _plan_money_sentence("💰 Выручка", data, "revenue_total", plan_revenue),
        _plan_count_sentence("🧾 Чеков", data, "guests", plan_checks),
        _plan_money_sentence("🎯 Средний чек", data, "avg_check", plan_avg_check),
        f"⏱ Среднее время отдачи: {data.get('avg_service_time', '—')}",
        f"🕒 Часы смены (без клинеров): {_hours_field(data, 'staff_hours')} ч",
        spmh_line,
        "",
        "<b>♻️ Списания</b>",
        _plan_money_sentence("🗑 Срок годности", data, "writeoff_expiry", expiry_plan, higher_is_better=False),
        _plan_money_sentence("🎁 Комплимент", data, "writeoff_compliment", compliment_plan, higher_is_better=False),
        _plan_money_sentence("🍽 Питание", data, "writeoff_staff_meals", staff_meals_plan, higher_is_better=False),
        "",
        "<b>💬 Как прошла смена</b>",
        f"📝 Общая работа: {_esc(data.get('comment_general'))}",
        f"🙋 Обслуживание гостей: {_esc(data.get('comment_service'))}",
        f"⚠️ Конфликты: {_esc(data.get('comment_conflicts'))}",
        f"🔧 Оборудование: {_esc(data.get('comment_equipment'))}",
        f"🌤 Погода и поток гостей: {_esc(data.get('comment_weather_flow'))}",
        f"📅 Ждём завтра: {_esc(data.get('tomorrow_events'))}",
        "",
        "А теперь Серферы, пора отдыхать! Ведь если благодарности нет внутри, нечем будет награждать! 🌿",
    ]
    return "\n".join(lines)


def render_team_morning_message(market: dict, date_iso: str, plan: dict | None) -> str | None:
    """План продаж, события маркетолога на сегодня и пожелания вечерней команды.

    При наличии событий отправляется и без плана продаж.
    """
    events = events_for_day(market["id"], date_iso)
    if not plan and not events:
        return None
    revenue = plan["revenue_plan"] if plan else None
    checks = plan["checks_plan"] if plan else None
    avg_check = revenue / checks if checks and revenue is not None else 0

    yesterday = (_date.fromisoformat(date_iso) - timedelta(days=1)).isoformat()
    prev_report = get_report_by_date(market["id"], yesterday)
    prev_data = prev_report["data"] if prev_report else {}
    weekday = _WEEKDAY_RU[_date.fromisoformat(date_iso).weekday()]

    writeoff_plan = get_writeoff_plan(market["id"])
    writeoff_lines = []
    if writeoff_plan and revenue is not None:
        amounts = writeoff_plan_amounts(writeoff_plan, revenue)
        writeoff_lines = [
            "",
            "<b>♻️ Норма списаний на сегодня</b>",
            f"🗑 Срок годности: {_format_money(amounts['expiry'])} ₽",
            f"🎁 Комплимент: {_format_money(amounts['compliment'])} ₽",
            f"🍽 Питание: {_format_money(amounts['staff_meals'])} ₽",
        ]

    event_lines = []
    if events:
        event_lines = ["", "<b>📍 Мероприятия на споте сегодня</b>"]
        event_lines.extend(
            f"{e['event_time']} — {html.escape(e['title'])}; ожидаем {e['participants']} чел."
            for e in events
        )
    plan_lines = [
        "<b>🎯 План на сегодня</b>",
        f"💰 Выручка: {_format_money(revenue)} ₽",
        f"🧾 Чеков: {_format_count(checks) if checks is not None else '—'}",
        f"🎯 Средний чек: {_format_money(avg_check)} ₽",
    ] if plan else ["План продаж на сегодня пока не загружен."]
    lines = [
        f"Доброе утро, Серферы! ☀️ {weekday.capitalize()}, {fmt_date(date_iso)} — новый день, новая волна 🌊",
        "",
        *plan_lines,
        *writeoff_lines,
        *event_lines,
        "",
        "<b>🚀 Старт-лист</b>",
        _esc(prev_data.get("tomorrow_start_list")),
        "",
        "<b>🛑 Стоп-лист</b>",
        _esc(prev_data.get("tomorrow_stop_list")),
        "",
        "<b>📅 Ждём сегодня</b>",
        _esc(prev_data.get("tomorrow_events")),
        "",
        "<b>🌿 От вечерней команды</b>",
        _esc(prev_data.get("tomorrow_inspiration")),
    ]
    return "\n".join(lines)


async def _offer_report_or_absence(bot: Bot, telegram_user_id: int, market: dict, report_date: str) -> None:
    try:
        await bot.send_message(
            chat_id=telegram_user_id,
            text="👋 Привет! Пора сдавать вечерний отчёт по смене.",
            reply_markup=_kickoff_keyboard(market["id"], report_date),
        )
    except Exception:
        pass


async def _send_for_supervisor_approval(bot: Bot, report_id: int) -> None:
    report = get_report(report_id)
    market = get_market(report["market_id"])
    supervisor = get_market_supervisor(report["market_id"])
    if not supervisor:
        await _send_for_owner_approval(bot, report_id)
        return
    set_report_status(report_id, "awaiting_supervisor")
    text = render_finance_report(market, report["report_date"], report["data"])
    await bot.send_message(
        chat_id=supervisor["telegram_user_id"],
        text=f"📋 Отчёт за {fmt_date(report['report_date'])} на согласование:\n\n{text}",
        reply_markup=_approval_keyboard_supervisor(report_id),
    )


async def _send_for_owner_approval(bot: Bot, report_id: int) -> None:
    """Не у каждого рынка есть чат финпартнёров (market.send_to_finance,
    решает Рома — см. bot.market_settings). Если его нет — отчёт всё равно
    приходит Роме, но только для ознакомления: без обязательного
    согласования (статус сразу 'approved', так что и утренняя эскалация
    его не тронет) и без реальной рассылки в чат (см. send_pending_reports),
    только с возможностью задать управляющему уточняющий вопрос. Рома
    видит отдельную, более подробную версию отчёта — с планом по всем
    показателям (см. render_owner_finance_report) — не ту, что уходит
    финпартнёрам."""
    report = get_report(report_id)
    market = get_market(report["market_id"])
    plan = await asyncio.to_thread(fetch_daily_plan, report["market_id"], report["report_date"])
    text = render_owner_finance_report(market, report["report_date"], report["data"], plan)
    if market.get("send_to_finance", 1):
        set_report_status(report_id, "awaiting_owner")
        await bot.send_message(
            chat_id=ROMAN_TELEGRAM_ID,
            text=f"📋 Отчёт за {fmt_date(report['report_date'])} на согласование:\n\n{text}",
            reply_markup=_approval_keyboard_owner(report_id),
        )
    else:
        set_report_status(report_id, "approved")
        await bot.send_message(
            chat_id=ROMAN_TELEGRAM_ID,
            text=(
                f"📋 Отчёт за {fmt_date(report['report_date'])} по «{market['name']}» — для ознакомления "
                f"(рынок не подключён к чату финпартнёров):\n\n{text}"
            ),
            reply_markup=_fyi_keyboard_owner(report_id),
        )


def _build_questions(report_date: str, answers: dict) -> list[dict]:
    """Основные 16 вопросов, плюс — только если для сравнения ещё нет
    данных (нет согласованного отчёта за ту же дату прошлой недели и они
    не введены вручную ранее) — 3 дополнительных вопроса на выручку/чек/
    гостей за прошлую неделю, чтобы было с чем сравнивать в самом отчёте."""
    if all(k in answers for k in _BASELINE_FIELD_DEFS):
        return list(_QUESTIONS)
    prev_date = (_date.fromisoformat(report_date) - timedelta(days=7)).isoformat()
    weekday_name = _WEEKDAY_RU[_date.fromisoformat(prev_date).weekday()]
    baseline = [
        {
            "key": "revenue_total_prev",
            "kind": "money",
            "prompt": (
                f"📊 Не нашёл отчёт за прошлую {weekday_name} ({fmt_date(prev_date)}) для сравнения — "
                "подскажи вручную, какая тогда была выручка?\nНапример: 324675,87"
            ),
        },
        {"key": "avg_check_prev", "kind": "money", "prompt": f"📊 Какой был средний чек в прошлую {weekday_name}?\nНапример: 789,87"},
        {"key": "guests_prev", "kind": "guests", "prompt": f"📊 Сколько было гостей в прошлую {weekday_name}?\nНапример: 1 234"},
    ]
    return baseline + list(_QUESTIONS)


async def _ask_current_question(bot: Bot, message, user_id: str) -> None:
    state = _pending[user_id]
    idx = state["step_index"]
    questions = state["questions"]
    if idx >= len(questions):
        await _finish_collection(bot, message, user_id)
        return
    progress = f"Шаг {idx + 1} из {len(questions)}"
    # Answers are already committed. Never advance again when only delivery failed.
    state["question_delivered"] = False
    text = f"{progress}\n\n{questions[idx]['prompt']}"
    if state.get("resuming"):
        text = "Предыдущие ответы сохранены. Продолжаем с незаполненного вопроса.\n\n" + text
    for attempt in range(3):
        try:
            await message.reply_text(text)
        except NetworkError:
            if attempt == 2:
                logger.exception("Не доставлен вопрос отчета %s, шаг %s; ответы сохранены", state["report_id"], idx + 1)
                return
            await asyncio.sleep(attempt + 1)
        else:
            state["question_delivered"] = True
            state.pop("resuming", None)
            return


async def _dispatch_team_report_now(bot: Bot, market: dict, report_date: str, data: dict) -> bool:
    """Отчёт для чата команды точки уходит сразу после того, как менеджер
    закончил заполнение — без цепочки согласований (в отличие от отчёта
    финпартнёрам): это просто ежедневная сводка для самой команды, никто
    её не утверждает. Возвращает True, если чат привязан и отправка
    удалась."""
    team_chat = get_report_chat(market["id"], "team")
    if not team_chat:
        return False
    plan = await asyncio.to_thread(fetch_daily_plan, market["id"], report_date)
    text = render_team_report(market, report_date, data, plan)
    if team_chat.get("mention"):
        text = f"{team_chat['mention']}\n\n{text}"
    try:
        await bot.send_message(
            chat_id=team_chat["chat_id"], text=text, parse_mode="HTML", message_thread_id=team_chat.get("message_thread_id")
        )
    except Exception:
        return False
    return True


async def _finish_collection(bot: Bot, message, user_id: str) -> None:
    state = _pending.pop(user_id)
    report_id = state["report_id"]
    report = get_report(report_id)
    market = get_market(report["market_id"])
    team_sent = await _dispatch_team_report_now(bot, market, report["report_date"], report["data"])
    team_note = " Отчёт для команды точки уже ушёл в чат." if team_sent else ""
    if state["is_supervisor_filling"]:
        await message.reply_text(f"🎉 Спасибо, отчёт готов!{team_note} Отправляю Роману на согласование.")
        await _send_for_owner_approval(bot, report_id)
    else:
        await message.reply_text(f"🎉 Спасибо, отчёт готов!{team_note} Отправляю управляющему на согласование.")
        await _send_for_supervisor_approval(bot, report_id)


SHIFT_REPORT_METRICS_GUIDE = """📖 Шпаргалка: откуда брать цифры для отчёта

Смотрим всё в iiko. Главное правило — сначала выбрать нужный период: все показатели должны быть за один и тот же день.

<b>1. Отчёт о прибылях и убытках</b>
— Выручка: итоговая выручка за день
— Срок годности: сумма списаний по статье «Срок годности»
— Комплимент: сумма списаний по статье «Комплимент»
— Питание: сумма списаний по статье «Питание»

<b>2. Отчёт о движении денежных средств</b>
— Наличные: сумма наличных, полученных за день
— Безнал искать не нужно, просто вычти: Безнал = Выручка − Наличные

<b>3. OLAP-отчёт по продажам</b>
— Гости: количество гостей
— Среднее время отдачи: это «Задержка начала приготовления (средняя)»

Средний чек тоже считать не нужно — формула простая: Средний чек = Выручка ÷ Гости

Пользуйтесь, кайфуйте!"""


def _instruction_keyboard(market_id: int, report_date: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📖 Да, пришли инструкцию", callback_data=f"shrep_instr:{market_id}:{report_date}:yes")],
            [InlineKeyboardButton("✅ Не нужна, я знаю, где смотреть", callback_data=f"shrep_instr:{market_id}:{report_date}:no")],
        ]
    )


async def _offer_instructions(message, market: dict, report_date: str) -> None:
    await message.reply_text(
        "Прежде чем начнём — подскажи: нужна инструкция, где брать показатели для отчёта, или ты уже знаешь, где что смотреть? 🧭",
        reply_markup=_instruction_keyboard(market["id"], report_date),
    )


async def on_shift_report_instruction_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, market_id_str, report_date, choice = query.data.split(":", 3)
    market_id = int(market_id_str)
    market = get_market(market_id)
    if not market:
        await query.answer("Рынок не найден", show_alert=True)
        return
    user_id = query.from_user.id
    await query.answer()
    await query.edit_message_reply_markup(reply_markup=None)
    if choice == "yes":
        await query.message.reply_text(SHIFT_REPORT_METRICS_GUIDE, parse_mode="HTML")
    await _begin_collection(context.bot, query.message, user_id, market, report_date)


async def _begin_collection(bot: Bot, message, user_id: int, market: dict, report_date: str) -> None:
    report = create_or_get_draft(market["id"], report_date, user_id)
    answers = dict(report.get("data") or {})
    if not all(k in answers for k in _BASELINE_FIELD_DEFS):
        prev_report = get_previous_week_report(market["id"], report_date)
        if prev_report and all(k in prev_report["data"] for k in ("revenue_total", "avg_check", "guests")):
            answers.setdefault("revenue_total_prev", prev_report["data"]["revenue_total"])
            answers.setdefault("avg_check_prev", prev_report["data"]["avg_check"])
            answers.setdefault("guests_prev", prev_report["data"]["guests"])

    questions = _build_questions(report_date, answers)
    step_index = next((i for i, question in enumerate(questions)
                       if not str(answers.get(question["key"], "")).strip()), len(questions))
    _pending[str(user_id)] = {
        "market_id": market["id"],
        "market_name": market["name"],
        "report_date": report_date,
        "report_id": report["id"],
        "step_index": step_index,
        "resuming": step_index > 0,
        "answers": answers,
        "questions": questions,
        "is_supervisor_filling": _is_market_supervisor(user_id, market["id"]),
    }
    recon = _validate_reconciliation(answers)
    if recon:
        await _handle_reconciliation_failure(message, _pending[str(user_id)], recon[0], recon[1])
        return
    await _ask_current_question(bot, message, str(user_id))


async def on_shift_report_fill(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, market_id_str, report_date = query.data.split(":", 2)
    market_id = int(market_id_str)
    market = get_market(market_id)
    if not market:
        await query.answer("Рынок не найден", show_alert=True)
        return
    await query.answer()
    await query.edit_message_reply_markup(reply_markup=None)
    await _offer_instructions(query.message, market, report_date)


_STATUS_LABELS = {
    "awaiting_supervisor": "уже отправлен управляющему на согласование",
    "awaiting_owner": "уже отправлен Роману на согласование",
    "approved": "уже согласован, ждёт рассылки",
    "dispatched": "уже разослан",
}


def _manual_market_pick_keyboard(markets: list[dict]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(m["name"], callback_data=f"shrep_manualmarket:{m['id']}")] for m in markets])


def _manual_date_keyboard(market_id: int) -> InlineKeyboardMarkup:
    """Принудительный запуск регулярно путают по дню — менеджер открывает его на следующее утро,
    и без явного вопроса отчёт улетает с датой запуска, а не датой смены (см. _start_manual_report)."""
    today = tz_today()
    yesterday = today - timedelta(days=1)
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(f"Вчера, {fmt_date(yesterday.isoformat())}", callback_data=f"shrep_manualdate:{market_id}:{yesterday.isoformat()}")],
            [InlineKeyboardButton(f"Сегодня, {fmt_date(today.isoformat())}", callback_data=f"shrep_manualdate:{market_id}:{today.isoformat()}")],
        ]
    )


async def _start_manual_report(message, market: dict) -> None:
    await message.reply_text(f"«{market['name']}» — за какой день отчёт?", reply_markup=_manual_date_keyboard(market["id"]))


async def on_shift_report_manual_date_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _, market_id_str, date_iso = query.data.split(":", 2)
    market = get_market(int(market_id_str))
    if not market:
        await query.edit_message_text("Рынок не найден.")
        return
    existing = get_report_by_date(market["id"], date_iso)
    if existing and existing["status"] != "collecting":
        label = _STATUS_LABELS.get(existing["status"], "уже обработан")
        await query.edit_message_text(f"Отчёт по «{market['name']}» за {fmt_date(date_iso)} {label}.")
        return
    await query.edit_message_text(f"«{market['name']}», {fmt_date(date_iso)}")
    await _offer_instructions(query.message, market, date_iso)


async def on_shift_report_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/shift_report — принудительно начать (или продолжить) сегодняшний
    вечерний отчёт, не дожидаясь автоматического опроса в 22:00. Доступно
    любому активному менеджеру рынка (не только назначенному по графику) и
    владельцу — например, если график ещё не загружен, отчёт нужно сдать
    раньше срока, или сдаёт не тот, кто был по графику."""
    user = update.effective_user
    if not has_reports_access(user.id):
        await update.effective_message.reply_text("Эта команда доступна только сотрудникам с выданным блоком «Отчёты по смене».")
        return

    markets = list_markets() if is_owner(user.id) else get_markets_for_manager(user.id)
    if not markets:
        await update.effective_message.reply_text("Нет доступных рынков — сначала пройдите онбординг через /start.")
        return

    if len(markets) == 1:
        await _start_manual_report(update.effective_message, markets[0])
        return

    await update.effective_message.reply_text("По какому рынку вносим отчёт?", reply_markup=_manual_market_pick_keyboard(markets))


async def on_shift_report_manual_market_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    market_id = int(query.data.split(":", 1)[1])
    market = get_market(market_id)
    if not market:
        await query.answer("Рынок не найден", show_alert=True)
        return
    await query.answer()
    await query.edit_message_text(f"Рынок: {market['name']}")
    await _start_manual_report(query.message, market)


def _reset_available_markets(user_id: int) -> list[dict]:
    if is_owner(user_id):
        return list_markets()
    return get_markets_for_manager(user_id)


def _reset_market_pick_keyboard(markets: list[dict]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(m["name"], callback_data=f"shrep_resetmarket:{m['id']}")] for m in markets])


def _reset_confirm_keyboard(market_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🗑 Да, сбросить", callback_data=f"shrep_resetconfirm:{market_id}"),
                InlineKeyboardButton("Отмена", callback_data="shrep_resetcancel"),
            ]
        ]
    )


async def on_reset_shift_report_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/reset_shift_report — владелец или Управляющий удаляет сегодняшний
    отчёт целиком (собранные ответы или согласование), чтобы прогнать
    /shift_report заново — например, если сегодняшний отчёт завели по
    ошибке или для тестирования."""
    user = update.effective_user
    if not is_reports_editor(user.id):
        await update.effective_message.reply_text(
            "Сбрасывать отчёт может только владелец или Управляющий с выданным блоком «Отчёты по смене»."
        )
        return
    markets = _reset_available_markets(user.id)
    if not markets:
        await update.effective_message.reply_text("Нет доступных рынков — сначала пройдите онбординг через /start.")
        return
    await update.effective_message.reply_text(
        "По какому рынку сбросить сегодняшний отчёт?", reply_markup=_reset_market_pick_keyboard(markets)
    )


async def on_reset_shift_report_market_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_reports_editor(query.from_user.id):
        await query.answer()
        return
    market_id = int(query.data.split(":", 1)[1])
    market = get_market(market_id)
    if not market or market_id not in {m["id"] for m in _reset_available_markets(query.from_user.id)}:
        await query.answer("Рынок не найден", show_alert=True)
        return
    date_iso = tz_today().isoformat()
    if not get_report_by_date(market_id, date_iso):
        await query.answer()
        await query.edit_message_text(f"На «{market['name']}» отчёта за сегодня и не было — сбрасывать нечего.")
        return
    await query.answer()
    await query.edit_message_text(
        f"⚠️ Удалить сегодняшний отчёт по «{market['name']}» целиком (собранные ответы, согласование)? Действие необратимо.",
        reply_markup=_reset_confirm_keyboard(market_id),
    )


async def on_reset_shift_report_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_reports_editor(query.from_user.id):
        await query.answer()
        return
    market_id = int(query.data.split(":", 1)[1])
    market = get_market(market_id)
    if not market or market_id not in {m["id"] for m in _reset_available_markets(query.from_user.id)}:
        await query.answer("Рынок не найден", show_alert=True)
        return
    await query.answer("Сбрасываю…")
    delete_report(market_id, tz_today().isoformat())
    await query.edit_message_text(f"✅ Отчёт по «{market['name']}» за сегодня сброшен. Запустите заново через /shift_report.")


async def on_reset_shift_report_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_reports_editor(query.from_user.id):
        await query.answer()
        return
    await query.answer()
    await query.edit_message_text("Отменено.")


_VIEW_STATUS_ICONS = {
    "collecting": "🕓",
    "awaiting_supervisor": "🔁",
    "awaiting_owner": "⏳",
    "approved": "✅",
    "dispatched": "📨",
}


def _view_market_pick_keyboard(markets: list[dict]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(m["name"], callback_data=f"shrep_viewmarket:{m['id']}")] for m in markets])


def _view_month_options() -> list[tuple[int, int]]:
    """(год, месяц) — текущий и 2 предыдущих, от нового к старому."""
    today = tz_today()
    months = []
    for delta in (0, -1, -2):
        m = today.month + delta
        y = today.year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        months.append((y, m))
    return months


def _view_month_keyboard(market_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(f"{MONTH_NAMES_RU[m]} {y}", callback_data=f"shrep_viewmonth:{market_id}:{y:04d}-{m:02d}")]
            for y, m in _view_month_options()
        ]
    )


def _view_day_keyboard(market_id: int, reports: list[dict]) -> InlineKeyboardMarkup:
    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for report in reports:
        day = report["report_date"][8:10]
        icon = _VIEW_STATUS_ICONS.get(report["status"], "")
        row.append(InlineKeyboardButton(f"{day} {icon}", callback_data=f"shrep_viewday:{market_id}:{report['report_date']}"))
        if len(row) == 4:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("↩️ Другой месяц", callback_data=f"shrep_viewmarket:{market_id}")])
    return InlineKeyboardMarkup(buttons)


def _view_report_keyboard(report_id: int) -> InlineKeyboardMarkup:
    """Действия в архиве: вернуть отчёт управляющему на правку
    (переиспользует ровно тот же путь, что и «💬 Запросить дополнения» при
    обычном согласовании, см. on_shift_report_more_info — статус
    откатывается на 'awaiting_supervisor', управляющему уходит замечание
    владельца и пикер полей для точечной правки), принудительно
    (пере)отправить именно этот отчёт в чат финпартнёров (см.
    on_view_reports_force_send_finance) — например, если авторассылка в
    10:00 не сработала (чат подключили позже) или нужно переслать
    исправленную версию ещё раз, — поправить дату отчёта (см.
    on_view_reports_edit_date), если его завели не под тем днём, — либо
    удалить отчёт целиком (см. on_view_reports_delete) — например,
    тестовый/ошибочный, заведённый не по делу."""
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📨 Отправить в чат ФП", callback_data=f"shrep_forcesend:{report_id}")],
            [InlineKeyboardButton("📤 Отправить на доработку управляющему", callback_data=f"shrep_moreinfo:{report_id}")],
            [InlineKeyboardButton("✏️ Изменить дату", callback_data=f"shrep_editdate:{report_id}")],
            [InlineKeyboardButton("🗑 Удалить отчёт", callback_data=f"shrep_delrep:{report_id}")],
        ]
    )


def _delete_report_confirm_keyboard(report_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🗑 Да, удалить", callback_data=f"shrep_delrepconfirm:{report_id}"),
                InlineKeyboardButton("Отмена", callback_data="shrep_delrepcancel"),
            ]
        ]
    )


async def on_view_reports_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«🗑 Удалить отчёт» в архиве (/view_reports) — например, тестовый или
    заведённый по ошибке отчёт. Необратимо, поэтому с подтверждением (см.
    on_view_reports_delete_confirm)."""
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    report_id = int(query.data.split(":", 1)[1])
    report = get_report(report_id)
    market = get_market(report["market_id"]) if report else None
    if not report or not market:
        await query.answer("Отчёт не найден", show_alert=True)
        return
    await query.answer()
    await query.message.reply_text(
        f"⚠️ Удалить отчёт «{market['name']}» за {fmt_date(report['report_date'])} целиком? Действие необратимо.",
        reply_markup=_delete_report_confirm_keyboard(report_id),
    )


async def on_view_reports_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    report_id = int(query.data.split(":", 1)[1])
    report = get_report(report_id)
    if not report:
        await query.answer("Уже удалён", show_alert=True)
        await query.edit_message_reply_markup(reply_markup=None)
        return
    market = get_market(report["market_id"])
    market_name = market["name"] if market else f"#{report['market_id']}"
    report_date = report["report_date"]
    delete_report(report["market_id"], report_date)
    await query.answer("Удалено")
    await query.edit_message_text(f"🗑 Отчёт «{market_name}» за {fmt_date(report_date)} удалён.")


async def on_view_reports_delete_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    await query.edit_message_text("Отмена — отчёт не тронут.")


def _send_finance_now_keyboard(report_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(
        "📨 Отправить в чат ФП сейчас", callback_data=f"shrep_forcesend:now:{report_id}")]])


async def _send_approved_finance_report(bot: Bot, report_id: int) -> str:
    async with _finance_delivery_lock:
        report = get_report(report_id)
        if not report:
            return "missing"
        if report["status"] == "dispatched":
            return "already_sent"
        if report["status"] != "approved":
            return "not_approved"
        market = get_market(report["market_id"])
        if not market:
            return "missing"
        if not market.get("send_to_finance", 1):
            return "disabled"
        finance_chat = get_report_chat(report["market_id"], "finance")
        if not finance_chat:
            return "no_chat"
        text = render_finance_report(market, report["report_date"], report["data"])
        if finance_chat.get("mention"):
            text = f"{finance_chat['mention']}\n\n{text}"
        try:
            await bot.send_message(chat_id=finance_chat["chat_id"], text=text,
                                   message_thread_id=finance_chat.get("message_thread_id"))
        except Exception as exc:
            logger.warning("Не отправлен согласованный отчет %s (%s)", report_id, type(exc).__name__)
            return "failed"
        set_report_status(report_id, "dispatched")
        return "sent"


async def on_shift_report_send_finance_now(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer("Отправлять отчет в чат ФП может только владелец", show_alert=True)
        return
    raw_id = query.data.rsplit(":", 1)[-1]
    if not raw_id.isdigit():
        await query.answer("Отчет не найден", show_alert=True)
        return
    await query.answer()
    result = await _send_approved_finance_report(context.bot, int(raw_id))
    if result in ("sent", "already_sent"):
        text = "✅ Отчёт отправлен в чат ФП." if result == "sent" else "✅ Этот отчёт уже отправлен в чат ФП."
        try:
            await query.edit_message_text(text, reply_markup=None)
        except Exception:
            # Delivery is already committed: a failed UI update must not resend it.
            logger.warning("Не обновлена кнопка отправленного отчета %s", raw_id)
        return
    errors = {
        "missing": "Отчет или проект не найден.",
        "not_approved": "Отчет сейчас не согласован. Сначала согласуй его актуальную версию.",
        "disabled": "Для этого проекта отправка в чат ФП отключена в настройках.",
        "no_chat": "Для этой кофейни не привязан чат ФП. Подключи его через /register_report_chat и нажми кнопку снова.",
        "failed": "Не получилось отправить отчет в чат ФП. Проверь доступ бота к чату и нажми кнопку снова. Отчет сохранен.",
    }
    await query.message.reply_text(errors[result])


async def on_view_reports_force_send_finance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«📨 Отправить в чат ФП» в архиве (/view_reports) — принудительно
    (пере)отправляет отчёт за выбранный день в реальный чат финпартнёров,
    независимо от текущего статуса (даже если он уже 'dispatched' — можно
    послать повторно) и независимо от автоматической рассылки в 10:00 (см.
    send_pending_reports, которая берёт только вчерашние 'approved').
    Версия текста — ВНЕШНЯЯ (render_finance_report), та же, что уходит
    туда обычно, без владельческого плана."""
    query = update.callback_query
    if query.data.startswith("shrep_forcesend:now:"):
        await on_shift_report_send_finance_now(update, context)
        return
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    report_id = int(query.data.split(":", 1)[1])
    report = get_report(report_id)
    market = get_market(report["market_id"]) if report else None
    if not report or not market:
        await query.answer("Отчёт не найден", show_alert=True)
        return

    finance_chat = get_report_chat(report["market_id"], "finance")
    if not finance_chat:
        await query.answer(
            "Для этой кофейни не привязан чат финпартнёров — см. /register_report_chat", show_alert=True
        )
        return

    text = render_finance_report(market, report["report_date"], report["data"])
    if finance_chat.get("mention"):
        text = f"{finance_chat['mention']}\n\n{text}"
    try:
        await context.bot.send_message(
            chat_id=finance_chat["chat_id"], text=text, message_thread_id=finance_chat.get("message_thread_id")
        )
    except Exception:
        await query.answer("Не получилось отправить — проверьте, что бот всё ещё в чате финпартнёров", show_alert=True)
        return

    set_report_status(report["id"], "dispatched")
    await query.answer("Отправлено в чат ФП ✅", show_alert=True)


async def on_view_reports_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/view_reports — владелец открывает любой отчёт по смене за любой
    день: сначала кофейня (если их несколько), потом месяц (текущий и 2
    предыдущих), потом конкретная дата — в списке только даты, на которые
    отчёт реально есть, с иконкой статуса."""
    if not is_owner(update.effective_user.id):
        return
    markets = list_markets()
    if not markets:
        await update.effective_message.reply_text("Пока нет ни одной кофейни.")
        return
    if len(markets) == 1:
        await update.effective_message.reply_text(
            f"Кофейня: {markets[0]['name']}. Какой месяц?", reply_markup=_view_month_keyboard(markets[0]["id"])
        )
        return
    await update.effective_message.reply_text("По какой кофейне смотрим отчёты?", reply_markup=_view_market_pick_keyboard(markets))


async def on_view_reports_market_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    market_id = int(query.data.split(":", 1)[1])
    market = get_market(market_id)
    if not market:
        await query.answer("Кофейня не найдена", show_alert=True)
        return
    await query.answer()
    await query.edit_message_text(f"Кофейня: {market['name']}. Какой месяц?", reply_markup=_view_month_keyboard(market_id))


async def on_view_reports_month_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    _, market_id_raw, year_month = query.data.split(":", 2)
    market_id = int(market_id_raw)
    market = get_market(market_id)
    if not market:
        await query.answer("Кофейня не найдена", show_alert=True)
        return
    year, month = (int(part) for part in year_month.split("-"))
    reports = list_report_dates_for_month(market_id, year, month)
    await query.answer()
    if not reports:
        await query.edit_message_text(
            f"«{market['name']}», {MONTH_NAMES_RU[month]} {year} — отчётов за этот месяц нет.",
            reply_markup=_view_month_keyboard(market_id),
        )
        return
    await query.edit_message_text(
        f"«{market['name']}», {MONTH_NAMES_RU[month]} {year} — какой день?",
        reply_markup=_view_day_keyboard(market_id, reports),
    )


async def _send_report_view(message, market: dict, report: dict) -> None:
    plan = await asyncio.to_thread(fetch_daily_plan, market["id"], report["report_date"])
    text = render_owner_finance_report(market, report["report_date"], report["data"], plan)
    await message.reply_text(text, reply_markup=_view_report_keyboard(report["id"]))


async def on_view_reports_day_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    _, market_id_raw, report_date = query.data.split(":", 2)
    market_id = int(market_id_raw)
    market = get_market(market_id)
    report = get_report_by_date(market_id, report_date)
    if not market or not report:
        await query.answer("Отчёт не найден", show_alert=True)
        return
    await query.answer()
    await _send_report_view(query.message, market, report)


async def on_view_reports_edit_date(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«✏️ Изменить дату» в архиве (/view_reports) — репорт нередко
    заводится под датой, когда его реально заполнили, а не датой смены,
    за которую он на самом деле (например, сдали на следующее утро). Ждём
    от владельца новую дату свободным текстом (см. on_view_reports_edit_date_reply)."""
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    report_id = int(query.data.split(":", 1)[1])
    report = get_report(report_id)
    if not report:
        await query.answer("Отчёт не найден", show_alert=True)
        return
    await query.answer()
    _awaiting_date_edit[str(query.from_user.id)] = {"report_id": report_id}
    await query.message.reply_text(
        f"Сейчас у отчёта дата {fmt_date(report['report_date'])}. На какую дату исправить? "
        "Можно в любом привычном формате (например, 14.09.2026 или «вчера»)."
    )


async def on_view_reports_edit_date_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user_id = str(update.effective_user.id)
    state = _awaiting_date_edit.get(user_id)
    if not state:
        return False
    del _awaiting_date_edit[user_id]

    report = get_report(state["report_id"])
    if not report:
        await update.effective_message.reply_text("Отчёт больше недоступен.")
        return True

    new_date = parse_date(update.effective_message.text or "")
    if not new_date:
        await update.effective_message.reply_text("Не понял дату — попробуйте, например, 14.09.2026.")
        _awaiting_date_edit[user_id] = state
        return True

    market = get_market(report["market_id"])
    if not update_report_date(report["id"], new_date):
        await update.effective_message.reply_text(
            f"У «{market['name']}» уже есть другой отчёт за {fmt_date(new_date)} — сначала разберитесь с ним "
            "(например, объедините вручную или удалите ненужный через /reset_shift_report)."
        )
        return True

    report = get_report(report["id"])
    await update.effective_message.reply_text(f"✅ Дата отчёта изменена на {fmt_date(new_date)}.")
    await _send_report_view(update.effective_message, market, report)
    return True


async def on_shift_report_absent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, market_id_str, report_date = query.data.split(":", 2)
    market_id = int(market_id_str)
    market = get_market(market_id)
    if not market:
        await query.answer("Рынок не найден", show_alert=True)
        return
    user_id = query.from_user.id
    await query.answer()
    await query.edit_message_reply_markup(reply_markup=None)

    supervisor = get_market_supervisor(market_id, exclude_telegram_user_id=user_id)
    if supervisor:
        await query.message.reply_text("Хорошо, передал управляющему.")
        await _offer_report_or_absence(context.bot, supervisor["telegram_user_id"], market, report_date)
    else:
        await query.message.reply_text("Хорошо, сообщил владельцу.")
        await context.bot.send_message(
            chat_id=ROMAN_TELEGRAM_ID,
            text=f"⚠️ На «{market['name']}» некому сдать отчёт за {report_date} — менеджер по графику недоступен, управляющего нет.",
        )


async def _handle_reconciliation_failure(message, state: dict, error: str, keys: list[str]) -> None:
    save_report_data(state["report_id"], state["answers"])
    await message.reply_text(f"{error}\n\nКакое из полей поправить?", reply_markup=_fix_field_keyboard_collection(keys))


async def on_shift_report_fix_field(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Сотрудник выбрал, какое из полей поправить, после того как суммы не
    сошлись — открывает именно этот вопрос повторно, не трогая остальные
    уже собранные ответы."""
    query = update.callback_query
    user_id = str(query.from_user.id)
    state = _pending.get(user_id)
    if not state:
        await query.answer()
        return

    key = query.data.split(":", 1)[1]
    question = _QUESTION_BY_KEY.get(key)
    if not question:
        await query.answer()
        return

    state["awaiting_fix_key"] = key
    await query.answer()
    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text(question["prompt"])


async def on_shift_report_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Забирает ответы на вопросы вечернего отчёта. Возвращает True, если
    сообщение обработано — по конвенции остальных claim-хендлеров в
    on_private_text."""
    user_id = str(update.effective_user.id)
    state = _pending.get(user_id)
    if not state:
        return False

    if state.get("question_delivered") is False:
        # The user has not seen the next question. Do not treat a repeated answer
        # or a request to continue as an answer to a different field.
        state["resuming"] = True
        await _ask_current_question(context.bot, update.effective_message, user_id)
        return True

    fix_key = state.get("awaiting_fix_key")
    if fix_key:
        question = _QUESTION_BY_KEY[fix_key]
        text = update.effective_message.text or ""
        value, error = _validate(question["kind"], text)
        if error:
            await update.effective_message.reply_text(error)
            return True

        state["answers"][fix_key] = value
        del state["awaiting_fix_key"]
        recon = _validate_reconciliation(state["answers"])
        if recon:
            await _handle_reconciliation_failure(update.effective_message, state, recon[0], recon[1])
            return True

        state["step_index"] = next((i for i, q in enumerate(state["questions"])
                                    if not str(state["answers"].get(q["key"], "")).strip()), len(state["questions"]))
        save_report_data(state["report_id"], state["answers"])
        await _ask_current_question(context.bot, update.effective_message, user_id)
        return True

    idx = state["step_index"]
    questions = state["questions"]
    if idx >= len(questions):
        return False
    question = questions[idx]
    text = update.effective_message.text or ""
    value, error = _validate(question["kind"], text)
    if error:
        await update.effective_message.reply_text(error)
        return True

    state["answers"][question["key"]] = value
    recon = _validate_reconciliation(state["answers"])
    if recon:
        await _handle_reconciliation_failure(update.effective_message, state, recon[0], recon[1])
        return True

    state["step_index"] += 1
    save_report_data(state["report_id"], state["answers"])
    await _ask_current_question(context.bot, update.effective_message, user_id)
    return True


async def on_shift_report_supervisor_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    report_id = int(query.data.split(":", 1)[1])
    report = get_report(report_id)
    if not report:
        await query.answer("Отчёт не найден", show_alert=True)
        return
    if not (is_owner(query.from_user.id) or _is_market_supervisor(query.from_user.id, report["market_id"])):
        await query.answer()
        return
    await query.answer("Согласовано")
    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text("✅ Согласовано, отправляю Роману.")
    await _send_for_owner_approval(context.bot, report_id)


async def on_shift_report_owner_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    report_id = int(query.data.split(":", 1)[1])
    async with _finance_delivery_lock:
        report = get_report(report_id)
        if not report:
            await query.answer("Отчёт не найден", show_alert=True)
            return
        if report["status"] == "dispatched":
            await query.answer("Этот отчет уже отправлен в чат ФП", show_alert=True)
            return
        if report["status"] not in ("awaiting_owner", "approved"):
            await query.answer("Отчет сейчас не ожидает согласования владельца", show_alert=True)
            return
        if report["status"] == "awaiting_owner":
            set_report_status(report_id, "approved")
    await query.answer("Согласовано")
    await query.message.reply_text("✅ Согласовано. Отчёт готов к отправке в чат финпартнёров.",
                                   reply_markup=_send_finance_now_keyboard(report_id))
    await query.edit_message_reply_markup(reply_markup=None)


async def on_shift_report_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    report_id = int(query.data.split(":", 1)[1])
    report = get_report(report_id)
    if not report:
        await query.answer("Отчёт не найден", show_alert=True)
        return
    if not (is_owner(query.from_user.id) or _is_market_supervisor(query.from_user.id, report["market_id"])):
        await query.answer()
        return
    await query.answer()
    await query.edit_message_reply_markup(reply_markup=_edit_field_keyboard(report))


async def on_shift_report_edit_field(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, report_id_str, key = query.data.split(":", 2)
    report_id = int(report_id_str)
    report = get_report(report_id)
    question = _QUESTION_BY_KEY.get(key)
    if not report or not question:
        await query.answer("Не найдено", show_alert=True)
        return
    if not (is_owner(query.from_user.id) or _is_market_supervisor(query.from_user.id, report["market_id"])):
        await query.answer()
        return
    _editing[str(query.from_user.id)] = {"report_id": report_id, "field_key": key}
    await query.answer()
    await query.message.reply_text(f"Новое значение — {_FIELD_LABELS[key]}:\n{question['prompt']}")


async def on_shift_report_edit_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    report_id = int(query.data.split(":", 1)[1])
    report = get_report(report_id)
    if not report:
        await query.answer()
        return
    await query.answer()
    keyboard = _approval_keyboard_supervisor(report_id) if report["status"] == "awaiting_supervisor" else _approval_keyboard_owner(report_id)
    await query.edit_message_reply_markup(reply_markup=keyboard)


async def on_shift_report_edit_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user_id = str(update.effective_user.id)
    state = _editing.get(user_id)
    if not state:
        return False

    report = get_report(state["report_id"])
    if not report:
        del _editing[user_id]
        await update.effective_message.reply_text("Отчёт больше недоступен.")
        return True

    question = _QUESTION_BY_KEY[state["field_key"]]
    text = update.effective_message.text or ""
    value, error = _validate(question["kind"], text)
    if error:
        await update.effective_message.reply_text(error)
        return True

    data = report["data"]
    candidate = dict(data)
    candidate[question["key"]] = value
    recon = _validate_reconciliation(candidate)
    if recon:
        error_text, keys = recon
        del _editing[user_id]
        await update.effective_message.reply_text(
            f"{error_text}\n\nКакое из полей поправить?", reply_markup=_fix_field_keyboard_edit(report["id"], keys)
        )
        return True

    del _editing[user_id]
    data = candidate
    save_report_data(report["id"], data)
    market = get_market(report["market_id"])
    text_out = render_finance_report(market, report["report_date"], data)
    keyboard = _approval_keyboard_supervisor(report["id"]) if report["status"] == "awaiting_supervisor" else _approval_keyboard_owner(report["id"])
    await update.effective_message.reply_text(f"✅ Обновлено.\n\n{text_out}", reply_markup=keyboard)
    return True


async def on_shift_report_more_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(query.from_user.id):
        await query.answer()
        return
    report_id = int(query.data.split(":", 1)[1])
    report = get_report(report_id)
    if not report:
        await query.answer("Отчёт не найден", show_alert=True)
        return
    _pending_more_info[str(query.from_user.id)] = {"report_id": report_id}
    await query.answer()
    await query.message.reply_text("Что нужно дополнить или уточнить? Напиши одним сообщением — перешлю управляющему.")


async def on_shift_report_more_info_reply(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Замечание владельца пересылается управляющему вместе с пикером полей
    (тем же, что у «✏️ Редактировать») — управляющий правит конкретное поле
    целиком, а не дописывает текст поверх него: так отчёт не отклоняется от
    шаблона посторонними фразами вроде "Дополнение от управляющего"."""
    owner_id = str(update.effective_user.id)
    state = _pending_more_info.pop(owner_id, None)
    if not state:
        return False

    report = get_report(state["report_id"])
    if not report:
        await update.effective_message.reply_text("Отчёт больше недоступен.")
        return True

    market = get_market(report["market_id"])
    supervisor = get_market_supervisor(report["market_id"])
    note = update.effective_message.text or ""
    if not supervisor:
        await update.effective_message.reply_text("У рынка нет управляющего — некому передать замечание.")
        return True

    set_report_status(report["id"], "awaiting_supervisor")
    await context.bot.send_message(
        chat_id=supervisor["telegram_user_id"],
        text=(
            f"💬 Рома просит поправить отчёт по «{market['name']}» за {fmt_date(report['report_date'])}:\n"
            f"«{note}»\n\nВыбери, что поправить:"
        ),
        reply_markup=_edit_field_keyboard(report),
    )
    await update.effective_message.reply_text("Передал управляющему.")
    return True


async def send_shift_report_kickoffs(bot: Bot) -> None:
    """Каждая точка закрывается в своё время (см. market.shift_report_time,
    /set_evening_report) — эта функция вызывается раз в минуту (см. main.py)
    и для каждого рынка с записью в графике на сегодня сверяет, не наступило
    ли именно СЕЙЧАС его собственное время сбора отчёта; если да —
    предлагает назначенному менеджеру заполнить отчёт. Пропускает рынки, у
    которых Управляющему сейчас отключён блок «Отчёты по смене» — владелец
    сознательно ещё не подключил рынок к отчётности."""
    date_iso = tz_today().isoformat()
    now_hhmm = tz_now().strftime("%H:%M")
    for market in list_markets_with_shift(date_iso):
        if not market_reports_enabled(market["id"]):
            continue
        if get_effective_shift_report_time(market) != now_hhmm:
            continue
        await _offer_report_or_absence(bot, market["scheduled_manager_id"], market, date_iso)


def _escalation_shift_date(market: dict) -> str:
    """Смена, которую нужно проверять ПРЯМО СЕЙЧАС для эскалации. Обычно
    это сегодня, но если у точки время сбора отчёта позднее настолько,
    что +SHIFT_REPORT_ESCALATE_OFFSET_MINUTES уходит за полночь, момент
    самой эскалации физически наступает уже на следующий календарный
    день — тогда смена, которую проверяем, это ВЧЕРА. Раньше здесь всегда
    брали tz_today(), и для поздних точек (offset уводит за полночь) это
    приводило к тому, что эскалация не находила уже существующий отчёт
    за вчера (искала за "сегодня"), заново предлагала кнопки — и, если по
    ним заполняли, отчёт заводился под неверной, более поздней датой,
    хотя реально был за вчерашнюю смену."""
    hour, minute = (int(part) for part in get_effective_shift_report_time(market).split(":"))
    wraps_past_midnight = hour * 60 + minute + SHIFT_REPORT_ESCALATE_OFFSET_MINUTES >= 24 * 60
    base = tz_today() - timedelta(days=1) if wraps_past_midnight else tz_today()
    return base.isoformat()


async def send_shift_report_escalations(bot: Bot) -> None:
    """Эскалация — не в абсолютное время, а через SHIFT_REPORT_ESCALATE_
    OFFSET_MINUTES минут после СВОЕГО времени сбора отчёта каждой точки
    (см. market.shift_report_time). Вызывается раз в минуту (см. main.py).
    Если по рынку с записью в графике на нужную смену (см.
    _escalation_shift_date — почти всегда сегодня, но для точек с поздним
    временем сбора может быть вчера) отчёт так и не начали сдавать
    управляющему, сообщает управляющему (или владельцу, если управляющего
    нет) и предлагает те же две кнопки (см. main.py). Рынки с отключённым
    у Управляющего блоком «Отчёты по смене» пропускаются — см.
    market_reports_enabled."""
    now_hhmm = tz_now().strftime("%H:%M")
    for market in list_markets():
        if not market_reports_enabled(market["id"]):
            continue
        escalate_time = add_minutes_to_hhmm(get_effective_shift_report_time(market), SHIFT_REPORT_ESCALATE_OFFSET_MINUTES)
        if escalate_time != now_hhmm:
            continue
        shift_date = _escalation_shift_date(market)
        scheduled_manager_id = get_scheduled_manager(market["id"], shift_date)
        if not scheduled_manager_id:
            continue
        report = get_report_by_date(market["id"], shift_date)
        if report and report["status"] != "collecting":
            continue

        manager_name = get_display_name(scheduled_manager_id)
        supervisor = get_market_supervisor(market["id"])
        if supervisor:
            await bot.send_message(
                chat_id=supervisor["telegram_user_id"],
                text=f"⚠️ {manager_name} не сдал(а) отчёт по «{market['name']}» за {fmt_date(shift_date)}.",
            )
            await _offer_report_or_absence(bot, supervisor["telegram_user_id"], market, shift_date)
        else:
            await bot.send_message(
                chat_id=ROMAN_TELEGRAM_ID,
                text=f"⚠️ {manager_name} не сдал(а) отчёт по «{market['name']}» за {fmt_date(shift_date)}, управляющего нет.",
            )


_OWNER_ESCALATION_STATUS_LABELS = {
    None: "отчёт вообще не начат",
    "collecting": "отчёт начат, но так и не заполнен до конца",
    "awaiting_supervisor": "отчёт ждёт согласования управляющего",
    "awaiting_owner": "отчёт ждёт согласования у тебя",
}


async def send_shift_report_owner_escalations(bot: Bot) -> None:
    """09:00 — последний рубеж: если вчерашний отчёт рынка так и не дошёл
    до согласования Романом (approved/dispatched), сообщает ему напрямую —
    независимо от того, сработала ли эскалация управляющему в 23:30
    (см. main.py). Рынки с отключённым у Управляющего блоком «Отчёты по
    смене» пропускаются — см. market_reports_enabled."""
    yesterday = (tz_today() - timedelta(days=1)).isoformat()
    for market in list_markets_with_shift(yesterday):
        if not market_reports_enabled(market["id"]):
            continue
        report = get_report_by_date(market["id"], yesterday)
        if report and report["status"] in ("approved", "dispatched"):
            continue

        manager_name = get_display_name(market["scheduled_manager_id"])
        status_text = _OWNER_ESCALATION_STATUS_LABELS.get(report["status"] if report else None, "отчёт не завершён")
        await bot.send_message(
            chat_id=ROMAN_TELEGRAM_ID,
            text=(
                f"⏰ Отчёт по «{market['name']}» за {fmt_date(yesterday)} до сих пор не готов: {status_text} "
                f"(ответственный по графику: {manager_name})."
            ),
        )


async def send_pending_reports(bot: Bot) -> None:
    """10:00 — рассылает вчерашние согласованные отчёты в зарегистрированный
    чат финпартнёров (см. main.py, bot/report_chat_registration.py). Чат
    команды точки сюда не входит — тот отчёт уже ушёл сразу после сбора,
    без согласований (см. _dispatch_team_report_now). Рынки с
    market.send_to_finance = 0 тоже проходят через статус 'approved' (см.
    _send_for_owner_approval — там это автоматическое, не ручное
    согласование), но реальной отправки для них не происходит — Рома уже
    получил их только для ознакомления."""
    yesterday = (tz_today() - timedelta(days=1)).isoformat()
    for report in list_reports_by_status_and_date(yesterday, "approved"):
        market = get_market(report["market_id"])
        if not market:
            continue

        if not market.get("send_to_finance", 1):
            set_report_status(report["id"], "dispatched")
            continue
        await _send_approved_finance_report(bot, report["id"])



async def send_team_morning_messages(bot: Bot) -> None:
    """Утреннее напоминание команде точки (см. main.py): план на сегодня +
    старт/стоп-лист, события, пожелание из вчерашнего вечернего отчёта.
    Без плана продаж отправляет сообщение, если есть мероприятия на сегодня.
    Пропускает рынки без плана и мероприятий и рынки с отключённым
    у Управляющего блоком «Отчёты по смене» (market_reports_enabled)."""
    date_iso = tz_today().isoformat()
    for market in list_markets():
        if not market_reports_enabled(market["id"]):
            continue
        team_chat = get_report_chat(market["id"], "team")
        if not team_chat:
            continue
        plan = await asyncio.to_thread(fetch_daily_plan, market["id"], date_iso)
        text = render_team_morning_message(market, date_iso, plan)
        if text is None:
            continue
        if team_chat.get("mention"):
            text = f"{team_chat['mention']}\n\n{text}"
        try:
            await bot.send_message(
                chat_id=team_chat["chat_id"], text=text, parse_mode="HTML", message_thread_id=team_chat.get("message_thread_id")
            )
        except Exception:
            pass
