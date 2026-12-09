import calendar
import logging
from datetime import time as dt_time

from telegram import BotCommand, BotCommandScopeChat, BotCommandScopeDefault
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from bot.menu import on_menu_command, on_menu_callback, sync_keyboard
from bot.portfolio import on_portfolio_command, on_portfolio_callback
from bot.manager_report_flow import (
    on_manager_report_command, on_manager_kpi_plan_command, on_manager_report_callback,
)
from manager_report.storage import recover_deliveries
from monitoring.broadcasts import recover as recover_broadcasts
from bot.manager_report_lifecycle import callback as on_manager_report_lifecycle_callback, schedule as schedule_manager_reports
from bot.spot_event_schedule import send_event_schedule_notices
from bot.spot_events import on_events_command, on_events_callback
from bot.accounting_flow import (
    on_accounting_command,
    on_accounting_fact_choice,
    on_accounting_market_choice,
    on_accounting_menu_choice,
    on_accounting_plan_choice,
)
from bot.chat_registration import on_register_project, on_register_project_choice, on_register_project_scope_choice
from bot.competitors import (
    on_add_competitor_command,
    on_add_competitor_factor_field_choice,
    on_add_competitor_factors_choice,
    on_add_competitor_format_choice,
    on_add_competitor_market_choice,
    on_add_competitor_own_first_choice,
    on_add_competitor_own_name_confirm,
    on_add_competitor_reading_choice,
    on_close_competitor_command,
    on_close_competitor_confirm,
    on_close_competitor_pick,
    on_close_market_choice,
    on_set_own_point_cancel,
    on_set_own_point_command,
    on_set_own_point_confirm,
    on_set_own_point_market_choice,
    on_set_own_point_pick,
)
from bot.consent_flow import on_pdn_consent, on_request_consents_command, on_request_consents_market_choice
from bot.dashboard_cmd import on_dashboard_aggregate_choice, on_dashboard_command, on_dashboard_market_choice
from bot.data_export import (
    on_export_operator_data_command,
    on_export_operator_data_delete,
    on_export_operator_data_delete_cancel,
    on_export_operator_data_delete_confirm,
    on_export_operator_data_market_choice,
)
from bot.fix_reading import on_fix_reading_command, on_fix_reading_market_choice, on_fix_reading_pick
from bot.handlers import on_group_message
from bot.handover_reports import (
    on_handover_absent,
    on_handover_fill,
    on_handover_fix_field,
    on_handover_report_command,
    on_handover_report_manual_market_choice,
    on_reset_handover_report_cancel,
    on_reset_handover_report_command,
    on_reset_handover_report_confirm,
    on_reset_handover_report_market_choice,
    send_handover_kickoffs,
)
from bot.handover_schedule_flow import (
    on_set_handover_schedule_cancel,
    on_set_handover_schedule_command,
    on_set_handover_schedule_confirm,
    on_set_handover_schedule_market_choice,
    send_handover_schedule_requests,
)
from bot.handover_setup import (
    on_set_handover_report_command,
    on_set_handover_report_market_choice,
    on_set_handover_report_next,
)
from bot.manager_admin import (
    on_add_project_command,
    on_manager_approve,
    on_manager_back_to_list,
    on_manager_blocks,
    on_manager_blocks_done,
    on_manager_chat_market,
    on_manager_chat_select,
    on_manager_chat_set_market,
    on_manager_chat_thread_select,
    on_manager_chat_thread_unbind,
    on_manager_chat_thread_unbind_confirm,
    on_manager_chat_unbind,
    on_manager_chat_unbind_confirm,
    on_manager_legacy_remove,
    on_manager_legacy_remove_confirm,
    on_manager_market,
    on_manager_nudge,
    on_manager_onboarded,
    on_manager_reject,
    on_manager_remove,
    on_manager_remove_confirm,
    on_manager_role,
    on_manager_select,
    on_manager_set_market,
    on_manager_set_role,
    on_manager_supervisor_approve,
    on_manager_supervisor_reject,
    on_manager_toggle_block,
    on_employees_command,
    on_employees_market_choice,
    on_chats_command,
    on_chats_list,
    on_chats_market_choice,
    on_chats_reports,
    on_chats_work,
    on_regulation_ack,
    on_reset_monitoring_cancel,
    on_reset_monitoring_command,
    on_reset_monitoring_confirm,
    on_reset_monitoring_market_choice,
    sync_employee_commands,
)
from bot.meetings import (
    on_announce_meeting_command,
    on_announce_meeting_market_choice,
    on_announce_meeting_type_choice,
    on_meeting_cancel,
    on_meeting_confirm,
    on_meeting_invite_roman_choice,
    on_meeting_postpone,
    on_meeting_schedule_market_choice,
    on_meeting_schedule_type_choice,
    on_set_meeting_schedule_command,
    send_meeting_confirmations,
)
from bot.messaging import (
    on_command_navigation,
    on_broadcast_block_choice,
    on_broadcast_cancel,
    on_broadcast_command,
    on_broadcast_confirm,
    on_broadcast_market_choice,
    on_broadcast_position_choice,
    on_broadcast_scope_choice,
    on_message_chat_command,
    on_message_chat_pick,
    on_message_command,
    on_message_pick,
)
from bot.messaging_menu import on_messaging_choice, on_messaging_command
from bot.market_operator import (
    on_set_consent_text_cancel,
    on_set_consent_text_command,
    on_set_consent_text_confirm,
    on_set_consent_text_market_choice,
    on_set_operator_cancel,
    on_set_operator_command,
    on_set_operator_confirm,
    on_set_operator_market_choice,
)
from bot.market_schedule import (
    on_schedule_command,
    on_schedule_day_toggle,
    on_schedule_done,
    on_schedule_market_choice,
)
from bot.market_settings import (
    on_market_settings_back,
    on_market_settings_command,
    on_market_settings_market_choice,
    on_market_settings_toggle_finance,
    on_market_settings_toggle_fp,
)
from bot.monitor_chats import (
    on_monitor_chats_command,
    on_monitor_chats_edit,
    on_monitor_chats_list,
    on_monitor_chats_remove,
    on_monitor_chats_remove_confirm,
    on_monitor_chats_select,
    on_register_monitor_chat,
)
from bot.monitoring_flow import (
    on_monitoring_assign_choice,
    on_monitoring_category_choice,
    on_monitoring_command,
    on_monitoring_date_choice,
    on_monitoring_factor_confirm,
    on_monitoring_factors_choice,
    on_monitoring_finish,
    on_monitoring_market_choice,
    on_monitoring_obs_choice,
    on_monitoring_pick,
    on_monitoring_ready,
    on_monitoring_skip,
    on_monitoring_start_button,
    send_monitoring_reminders,
)
from bot.monthly_plan_flow import (
    on_set_monthly_plan_cancel,
    on_set_monthly_plan_command,
    on_set_monthly_plan_confirm,
    on_set_monthly_plan_market_choice,
    send_monthly_plan_requests,
)
from bot.onboarding import on_force_onboard, on_help, on_project_choice, on_role_choice, on_start
from bot.trainee_onboarding import on_trainee_advance, on_trainee_graduate
from bot.private import on_private_document, on_private_text
from bot.regulations import on_regulations_command, on_regulations_view
from bot.report_chat_registration import (
    on_register_report_chat,
    on_register_report_chat_market,
    on_register_report_chat_role,
    on_report_chats_command,
    on_report_chats_list,
    on_report_chats_unbind,
    on_report_chats_view,
)
from bot.revenue_flow import (
    on_revenue_choice,
    on_revenue_command,
    on_revenue_fact_month_choice,
    on_revenue_fact_spot_choice,
    on_revenue_plan_month_choice,
    on_revenue_plan_spot_choice,
    on_revenue_pnl_choice,
    send_monthly_revenue_report,
    send_weekly_revenue_report,
)
from bot.fp_report_flow import on_fp_report_command, on_fp_report_market_choice
from bot.shift_dashboard_command import on_shift_dashboard_command
from bot.shift_reports import (
    on_reset_shift_report_cancel,
    on_reset_shift_report_command,
    on_reset_shift_report_confirm,
    on_reset_shift_report_market_choice,
    on_shift_report_absent,
    on_shift_report_command,
    on_shift_report_edit,
    on_shift_report_edit_cancel,
    on_shift_report_edit_field,
    on_shift_report_edit_reply,
    on_shift_report_fill,
    on_shift_report_instruction_choice,
    on_shift_report_fix_field,
    on_shift_report_manual_date_choice,
    on_shift_report_manual_market_choice,
    on_shift_report_more_info,
    on_shift_report_more_info_reply,
    on_shift_report_owner_approve,
    on_shift_report_reply,
    on_shift_report_supervisor_approve,
    on_view_reports_command,
    on_view_reports_day_choice,
    on_view_reports_delete,
    on_view_reports_delete_cancel,
    on_view_reports_delete_confirm,
    on_view_reports_edit_date,
    on_view_reports_force_send_finance,
    on_view_reports_market_choice,
    on_view_reports_month_choice,
    send_pending_reports,
    send_shift_report_escalations,
    send_shift_report_kickoffs,
    send_shift_report_owner_escalations,
    send_team_morning_messages,
)
from bot.shift_report_setup import (
    on_set_evening_report_command,
    on_set_evening_report_market_choice,
    on_set_evening_report_next,
    on_set_evening_report_reply,
)
from bot.shift_schedule_flow import (
    on_set_shift_schedule_cancel,
    on_set_shift_schedule_command,
    on_set_shift_schedule_confirm,
    on_set_shift_schedule_market_choice,
    on_set_shift_schedule_reply,
    send_shift_schedule_requests,
)
from bot.writeoff_plan_flow import (
    on_set_writeoff_plan_cancel,
    on_set_writeoff_plan_command,
    on_set_writeoff_plan_confirm,
    on_set_writeoff_plan_market_choice,
)
from config.settings import (
    DASHBOARD_PORT,
    MEETING_CONFIRM_TIME,
    MONITORING_REMINDER_TIME,
    MONTHLY_PLAN_REMINDER_TIME,
    OWNER_TELEGRAM_IDS,
    ROMAN_TELEGRAM_ID,
    REVENUE_REPORT_TIME,
    SHIFT_REPORT_DISPATCH_TIME,
    SHIFT_REPORT_OWNER_ESCALATE_TIME,
    SHIFT_SCHEDULE_REMINDER_TIME,
    TEAM_MORNING_REPORT_TIME,
    TELEGRAM_BOT_TOKEN,
    TZ,
)
from config.timeutil import today as tz_today
from dashboard.server import start_dashboard_server
from monitoring.db import init_schema as init_monitoring_schema
from monitoring.managers import has_fp_report_access, list_managers
from personal_data.db import init_schema as init_personal_data_schema

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

_WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


async def _monitoring_reminder_job(context) -> None:
    await send_monitoring_reminders(context.bot)


def _is_shift_schedule_request_day() -> bool:
    """14-е число или последний день месяца — дни, когда бот сам просит у
    управляющего график смен на 2 недели вперёд."""
    today = tz_today()
    last_day_of_month = calendar.monthrange(today.year, today.month)[1]
    return today.day == 14 or today.day == last_day_of_month


async def _shift_schedule_reminder_job(context) -> None:
    if _is_shift_schedule_request_day():
        await send_shift_schedule_requests(context.bot)


async def _shift_report_kickoff_job(context) -> None:
    await send_shift_report_kickoffs(context.bot)


async def _shift_report_escalate_job(context) -> None:
    await send_shift_report_escalations(context.bot)


async def _shift_report_owner_escalate_job(context) -> None:
    await send_shift_report_owner_escalations(context.bot)


async def _shift_report_dispatch_job(context) -> None:
    await send_pending_reports(context.bot)


async def _release_updates_job(context) -> None:
    from bot.release_updates import send_current_release
    try:
        await send_current_release(context.bot)
    except Exception:
        logging.getLogger(__name__).exception('Не удалось доставить уведомления об обновлении; бот продолжает работу')


async def _manager_report_schedule_job(context) -> None:
    await schedule_manager_reports(context.bot)


async def _spot_event_schedule_job(context) -> None:
    await send_event_schedule_notices(context.bot)


async def _team_morning_report_job(context) -> None:
    await send_team_morning_messages(context.bot)


async def _handover_schedule_reminder_job(context) -> None:
    if _is_shift_schedule_request_day():
        await send_handover_schedule_requests(context.bot)


async def _handover_kickoff_job(context) -> None:
    await send_handover_kickoffs(context.bot)


async def _monthly_plan_reminder_job(context) -> None:
    if tz_today().day == 25:
        await send_monthly_plan_requests(context.bot)


async def _meeting_confirmation_job(context) -> None:
    await send_meeting_confirmations(context.bot)


async def _revenue_weekly_job(context) -> None:
    await send_weekly_revenue_report(context.bot)


async def _revenue_monthly_job(context) -> None:
    if tz_today().day == 1:
        await send_monthly_revenue_report(context.bot)


def _parse_time(value: str, tzinfo) -> dt_time:
    hour, minute = (int(part) for part in value.split(":"))
    return dt_time(hour=hour, minute=minute, tzinfo=tzinfo)


_ROMAN_COMMANDS = [
    BotCommand("portfolio", "Живые финансы проектов и дивиденды УК"),
    BotCommand("menu", "Главное меню с кнопками"),
    BotCommand("manager_report", "Ежемесячный отчет управляющего"),
    BotCommand("manager_kpi_plan", "Планы гостевых KPI по спотам"),
    BotCommand("spot_events", "Загрузить мероприятия проекта на неделю"),
    BotCommand("employees", "Сотрудники бота — по проекту"),
    BotCommand("chats", "Чаты — по проекту: рабочий и рассылки отчётов"),
    BotCommand("monitor_chats", "Чаты под мониторингом триггерных слов"),
    BotCommand("add_project", "Добавить проект/точку Surf"),
    BotCommand("market_settings", "Настройка рынка: ПДн, финпартнёры, чаты отчётов, нормы списаний"),
    BotCommand("dashboard_market", "Дашборд по рынку"),
    BotCommand("view_reports", "Посмотреть отчёт по смене за любой день"),
    BotCommand("shift_dashboard", "Живой дашборд по отчётам смен: цифры, погода, корреляции"),
    BotCommand("founders_report", "Отчёт для учредителей"),
    BotCommand("revenue", "Выручка: отчёты, план/факт, P&L"),
    BotCommand("messaging", "Написать сотруднику, в чат или разослать группе"),
    BotCommand("regulations", "Регламенты работы с ботом"),
    BotCommand("help", "Справка по кнопкам и командам"),
]

_ONBOARDING_COMMANDS = [BotCommand("start", "Пройти онбординг")]


async def _set_bot_commands(app) -> None:
    # По умолчанию — только /start, пока не пройден онбординг и владелец не
    # подтвердил доступ (см. bot.manager_admin.sync_employee_commands —
    # персональное меню появляется только после подтверждения).
    await app.bot.set_my_commands(_ONBOARDING_COMMANDS, scope=BotCommandScopeDefault())
    # Для владельцев в личке — полный список
    for owner_id in OWNER_TELEGRAM_IDS:
        await app.bot.set_my_commands(
            [command for command in _ROMAN_COMMANDS if command.command not in ("founders_report", "manager_kpi_plan", "manager_report", "portfolio") or has_fp_report_access(int(owner_id))],
            scope=BotCommandScopeChat(chat_id=int(owner_id)),
        )
    if ROMAN_TELEGRAM_ID:
        await sync_keyboard(app.bot, int(ROMAN_TELEGRAM_ID), notify=False)
    # Уже подтверждённым сотрудникам восстанавливаем их персональное меню —
    # иначе после смены дефолтного списка на /start они бы его потеряли.
    for manager in list_managers():
        if manager["status"] == "active":
            await sync_employee_commands(app.bot, manager["telegram_user_id"], notify=False)

    await _release_updates_job(app)


def main() -> None:
    init_monitoring_schema()
    recover_deliveries()
    recover_broadcasts()
    init_personal_data_schema()
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).post_init(_set_bot_commands).build()

    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.COMMAND, on_command_navigation), group=-1)
    app.add_handler(CommandHandler("portfolio", on_portfolio_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(on_portfolio_callback, pattern=r"^pf:"))
    app.add_handler(CommandHandler("menu", on_menu_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(on_menu_callback, pattern=r"^nav:"))
    app.add_handler(CommandHandler("manager_report", on_manager_report_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("manager_kpi_plan", on_manager_kpi_plan_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(on_manager_report_callback, pattern=r"^mr:"))
    app.add_handler(CallbackQueryHandler(on_manager_report_lifecycle_callback, pattern=r"^ml:"))
    app.add_handler(CommandHandler("spot_events", on_events_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CallbackQueryHandler(on_events_callback, pattern=r"^events:"))
    app.add_handler(CommandHandler("start", on_start, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("help", on_help, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("spravka", on_help, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("register_project", on_register_project, filters=filters.ChatType.GROUPS))
    app.add_handler(CommandHandler("register_monitor_chat", on_register_monitor_chat, filters=filters.ChatType.GROUPS))
    app.add_handler(CommandHandler("onboard", on_force_onboard, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("regulations", on_regulations_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("employees", on_employees_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("chats", on_chats_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("monitor_chats", on_monitor_chats_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("add_project", on_add_project_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("reset_monitoring", on_reset_monitoring_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("fix_reading", on_fix_reading_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("add_competitor", on_add_competitor_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("close_competitor", on_close_competitor_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("set_own_point", on_set_own_point_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("schedule", on_schedule_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("monitoring", on_monitoring_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("dashboard_market", on_dashboard_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("set_shift_schedule", on_set_shift_schedule_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("set_evening_report", on_set_evening_report_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("set_monthly_plan", on_set_monthly_plan_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("set_writeoff_plan", on_set_writeoff_plan_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("register_report_chat", on_register_report_chat, filters=filters.ChatType.GROUPS))
    app.add_handler(CommandHandler("report_chats", on_report_chats_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("shift_report", on_shift_report_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("reset_shift_report", on_reset_shift_report_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("view_reports", on_view_reports_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("shift_dashboard", on_shift_dashboard_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("founders_report", on_fp_report_command, filters=filters.ChatType.PRIVATE))
    # Старое имя оставлено для сохранённых инструкций и привычных команд Романа.
    app.add_handler(CommandHandler("fp_report", on_fp_report_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("set_handover_schedule", on_set_handover_schedule_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("set_handover_report", on_set_handover_report_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("handover_report", on_handover_report_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("reset_handover_report", on_reset_handover_report_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("messaging", on_messaging_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("revenue", on_revenue_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("accounting", on_accounting_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("message", on_message_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("message_chat", on_message_chat_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("broadcast", on_broadcast_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("set_meeting_schedule", on_set_meeting_schedule_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("announce_meeting", on_announce_meeting_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("market_settings", on_market_settings_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("set_operator", on_set_operator_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("set_consent_text", on_set_consent_text_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("export_operator_data", on_export_operator_data_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(CommandHandler("request_consents", on_request_consents_command, filters=filters.ChatType.PRIVATE))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.TEXT & ~filters.COMMAND, on_group_message))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, on_private_text))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.Document.ALL, on_private_document))
    app.add_handler(CallbackQueryHandler(on_register_project_choice, pattern=r"^regchat:"))
    app.add_handler(CallbackQueryHandler(on_register_project_scope_choice, pattern=r"^regchatscope:"))
    app.add_handler(CallbackQueryHandler(on_project_choice, pattern=r"^onb_project:"))
    app.add_handler(CallbackQueryHandler(on_role_choice, pattern=r"^onb_role:"))
    app.add_handler(CallbackQueryHandler(on_pdn_consent, pattern=r"^pdn_consent:"))
    app.add_handler(CallbackQueryHandler(on_request_consents_market_choice, pattern=r"^reqconsent_market:"))
    app.add_handler(CallbackQueryHandler(on_trainee_advance, pattern=r"^trainee_advance:"))
    app.add_handler(CallbackQueryHandler(on_trainee_graduate, pattern=r"^trainee_graduate:"))
    app.add_handler(CallbackQueryHandler(on_manager_select, pattern=r"^mgr_select:"))
    app.add_handler(CallbackQueryHandler(on_manager_nudge, pattern=r"^mgr_nudge:"))
    app.add_handler(CallbackQueryHandler(on_manager_legacy_remove_confirm, pattern=r"^mgr_legacy_remove_confirm:"))
    app.add_handler(CallbackQueryHandler(on_manager_legacy_remove, pattern=r"^mgr_legacy_remove:"))
    app.add_handler(CallbackQueryHandler(on_manager_approve, pattern=r"^mgr_approve:"))
    app.add_handler(CallbackQueryHandler(on_manager_reject, pattern=r"^mgr_reject:"))
    app.add_handler(CallbackQueryHandler(on_manager_supervisor_approve, pattern=r"^mgr_svapprove:"))
    app.add_handler(CallbackQueryHandler(on_manager_supervisor_reject, pattern=r"^mgr_svreject:"))
    app.add_handler(CallbackQueryHandler(on_manager_set_role, pattern=r"^mgr_setrole:"))
    app.add_handler(CallbackQueryHandler(on_manager_role, pattern=r"^mgr_role:"))
    app.add_handler(CallbackQueryHandler(on_manager_set_market, pattern=r"^mgr_setmarket:"))
    app.add_handler(CallbackQueryHandler(on_manager_market, pattern=r"^mgr_market:"))
    app.add_handler(CallbackQueryHandler(on_manager_remove_confirm, pattern=r"^mgr_remove_confirm:"))
    app.add_handler(CallbackQueryHandler(on_manager_remove, pattern=r"^mgr_remove:"))
    app.add_handler(CallbackQueryHandler(on_manager_back_to_list, pattern=r"^mgr_list$"))
    app.add_handler(CallbackQueryHandler(on_employees_market_choice, pattern=r"^empl_market:"))
    app.add_handler(CallbackQueryHandler(on_manager_toggle_block, pattern=r"^mgr_toggleblock:"))
    app.add_handler(CallbackQueryHandler(on_manager_blocks_done, pattern=r"^mgr_blocksdone:"))
    app.add_handler(CallbackQueryHandler(on_manager_blocks, pattern=r"^mgr_blocks:"))
    app.add_handler(CallbackQueryHandler(on_manager_onboarded, pattern=r"^mgr_onboarded$"))
    app.add_handler(CallbackQueryHandler(on_chats_list, pattern=r"^chats_list$"))
    app.add_handler(CallbackQueryHandler(on_chats_market_choice, pattern=r"^chats_market:"))
    app.add_handler(CallbackQueryHandler(on_chats_work, pattern=r"^chats_work:"))
    app.add_handler(CallbackQueryHandler(on_chats_reports, pattern=r"^chats_reports:"))
    app.add_handler(CallbackQueryHandler(on_monitor_chats_list, pattern=r"^monchat_list$"))
    app.add_handler(CallbackQueryHandler(on_monitor_chats_select, pattern=r"^monchat_select:"))
    app.add_handler(CallbackQueryHandler(on_monitor_chats_edit, pattern=r"^monchat_edit:"))
    app.add_handler(CallbackQueryHandler(on_monitor_chats_remove_confirm, pattern=r"^monchat_removeconfirm:"))
    app.add_handler(CallbackQueryHandler(on_monitor_chats_remove, pattern=r"^monchat_remove:"))
    app.add_handler(CallbackQueryHandler(on_manager_chat_unbind_confirm, pattern=r"^mgr_chat_unbind_confirm:"))
    app.add_handler(CallbackQueryHandler(on_manager_chat_unbind, pattern=r"^mgr_chat_unbind:"))
    app.add_handler(CallbackQueryHandler(on_manager_chat_set_market, pattern=r"^mgr_chat_setmarket:"))
    app.add_handler(CallbackQueryHandler(on_manager_chat_market, pattern=r"^mgr_chat_market:"))
    app.add_handler(CallbackQueryHandler(on_manager_chat_select, pattern=r"^mgr_chat_select:"))
    app.add_handler(CallbackQueryHandler(on_manager_chat_thread_unbind_confirm, pattern=r"^mgr_chatthread_unbind_confirm:"))
    app.add_handler(CallbackQueryHandler(on_manager_chat_thread_unbind, pattern=r"^mgr_chatthread_unbind:"))
    app.add_handler(CallbackQueryHandler(on_manager_chat_thread_select, pattern=r"^mgr_chatthread_select:"))
    app.add_handler(CallbackQueryHandler(on_regulation_ack, pattern=r"^reg_ack:"))
    app.add_handler(CallbackQueryHandler(on_regulations_view, pattern=r"^reg_view:"))
    app.add_handler(CallbackQueryHandler(on_reset_monitoring_market_choice, pattern=r"^reset_monitoring_market:"))
    app.add_handler(CallbackQueryHandler(on_reset_monitoring_confirm, pattern=r"^reset_monitoring_confirm:"))
    app.add_handler(CallbackQueryHandler(on_reset_monitoring_cancel, pattern=r"^reset_monitoring_cancel$"))
    app.add_handler(CallbackQueryHandler(on_fix_reading_market_choice, pattern=r"^fixr_market:"))
    app.add_handler(CallbackQueryHandler(on_fix_reading_pick, pattern=r"^fixr_pick:"))
    app.add_handler(CallbackQueryHandler(on_add_competitor_market_choice, pattern=r"^addc_market:"))
    app.add_handler(CallbackQueryHandler(on_add_competitor_format_choice, pattern=r"^addc_format:"))
    app.add_handler(CallbackQueryHandler(on_add_competitor_reading_choice, pattern=r"^addc_reading:"))
    app.add_handler(CallbackQueryHandler(on_add_competitor_factors_choice, pattern=r"^addc_factors:"))
    app.add_handler(CallbackQueryHandler(on_add_competitor_factor_field_choice, pattern=r"^addc_factor:"))
    app.add_handler(CallbackQueryHandler(on_add_competitor_own_first_choice, pattern=r"^addc_ownfirst:"))
    app.add_handler(CallbackQueryHandler(on_add_competitor_own_name_confirm, pattern=r"^addc_ownnameconfirm:"))
    app.add_handler(CallbackQueryHandler(on_close_market_choice, pattern=r"^cc_market:"))
    app.add_handler(CallbackQueryHandler(on_close_competitor_pick, pattern=r"^cc_pick:"))
    app.add_handler(CallbackQueryHandler(on_close_competitor_confirm, pattern=r"^cc_confirm:"))
    app.add_handler(CallbackQueryHandler(on_set_own_point_market_choice, pattern=r"^ownpt_market:"))
    app.add_handler(CallbackQueryHandler(on_set_own_point_pick, pattern=r"^ownpt_pick:"))
    app.add_handler(CallbackQueryHandler(on_set_own_point_confirm, pattern=r"^ownpt_confirm:"))
    app.add_handler(CallbackQueryHandler(on_set_own_point_cancel, pattern=r"^ownpt_cancel$"))
    app.add_handler(CallbackQueryHandler(on_schedule_market_choice, pattern=r"^sched_market:"))
    app.add_handler(CallbackQueryHandler(on_schedule_day_toggle, pattern=r"^sched_day:"))
    app.add_handler(CallbackQueryHandler(on_schedule_done, pattern=r"^sched_done:"))
    app.add_handler(CallbackQueryHandler(on_monitoring_market_choice, pattern=r"^monf_market:"))
    app.add_handler(CallbackQueryHandler(on_monitoring_start_button, pattern=r"^monf_go:"))
    app.add_handler(CallbackQueryHandler(on_monitoring_ready, pattern=r"^monf_ready$"))
    app.add_handler(CallbackQueryHandler(on_monitoring_pick, pattern=r"^monf_pick:"))
    app.add_handler(CallbackQueryHandler(on_monitoring_finish, pattern=r"^monf_finish$"))
    app.add_handler(CallbackQueryHandler(on_monitoring_assign_choice, pattern=r"^monf_assign:"))
    app.add_handler(CallbackQueryHandler(on_monitoring_skip, pattern=r"^monf_skip:"))
    app.add_handler(CallbackQueryHandler(on_monitoring_date_choice, pattern=r"^monf_date:"))
    app.add_handler(CallbackQueryHandler(on_monitoring_obs_choice, pattern=r"^monf_obs:"))
    app.add_handler(CallbackQueryHandler(on_monitoring_category_choice, pattern=r"^monf_cat:"))
    app.add_handler(CallbackQueryHandler(on_monitoring_factors_choice, pattern=r"^monf_factors:"))
    app.add_handler(CallbackQueryHandler(on_monitoring_factor_confirm, pattern=r"^monf_factorconfirm:"))
    app.add_handler(CallbackQueryHandler(on_dashboard_market_choice, pattern=r"^dash_market:"))
    app.add_handler(CallbackQueryHandler(on_dashboard_aggregate_choice, pattern=r"^dash_all$"))
    app.add_handler(CallbackQueryHandler(on_set_shift_schedule_market_choice, pattern=r"^shsched_market:"))
    app.add_handler(CallbackQueryHandler(on_set_shift_schedule_confirm, pattern=r"^shsched_confirm$"))
    app.add_handler(CallbackQueryHandler(on_set_shift_schedule_cancel, pattern=r"^shsched_cancel$"))
    app.add_handler(CallbackQueryHandler(on_set_evening_report_market_choice, pattern=r"^evrep_market:"))
    app.add_handler(CallbackQueryHandler(on_set_evening_report_next, pattern=r"^evrep_next:"))
    app.add_handler(CallbackQueryHandler(on_set_monthly_plan_market_choice, pattern=r"^monthplan_market:"))
    app.add_handler(CallbackQueryHandler(on_set_monthly_plan_confirm, pattern=r"^monthplan_confirm$"))
    app.add_handler(CallbackQueryHandler(on_set_monthly_plan_cancel, pattern=r"^monthplan_cancel$"))
    app.add_handler(CallbackQueryHandler(on_set_writeoff_plan_market_choice, pattern=r"^writeoffplan_market:"))
    app.add_handler(CallbackQueryHandler(on_set_writeoff_plan_confirm, pattern=r"^writeoffplan_confirm$"))
    app.add_handler(CallbackQueryHandler(on_set_writeoff_plan_cancel, pattern=r"^writeoffplan_cancel$"))
    app.add_handler(CallbackQueryHandler(on_register_report_chat_market, pattern=r"^shrc_market:"))
    app.add_handler(CallbackQueryHandler(on_register_report_chat_role, pattern=r"^shrc_role:"))
    app.add_handler(CallbackQueryHandler(on_report_chats_list, pattern=r"^shrc_list$"))
    app.add_handler(CallbackQueryHandler(on_report_chats_view, pattern=r"^shrc_view:"))
    app.add_handler(CallbackQueryHandler(on_report_chats_unbind, pattern=r"^shrc_unbind:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_manual_market_choice, pattern=r"^shrep_manualmarket:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_manual_date_choice, pattern=r"^shrep_manualdate:"))
    app.add_handler(CallbackQueryHandler(on_reset_shift_report_market_choice, pattern=r"^shrep_resetmarket:"))
    app.add_handler(CallbackQueryHandler(on_reset_shift_report_confirm, pattern=r"^shrep_resetconfirm:"))
    app.add_handler(CallbackQueryHandler(on_reset_shift_report_cancel, pattern=r"^shrep_resetcancel$"))
    app.add_handler(CallbackQueryHandler(on_view_reports_market_choice, pattern=r"^shrep_viewmarket:"))
    app.add_handler(CallbackQueryHandler(on_view_reports_month_choice, pattern=r"^shrep_viewmonth:"))
    app.add_handler(CallbackQueryHandler(on_view_reports_day_choice, pattern=r"^shrep_viewday:"))
    app.add_handler(CallbackQueryHandler(on_view_reports_force_send_finance, pattern=r"^shrep_forcesend:"))
    app.add_handler(CallbackQueryHandler(on_view_reports_edit_date, pattern=r"^shrep_editdate:"))
    app.add_handler(CallbackQueryHandler(on_view_reports_delete, pattern=r"^shrep_delrep:"))
    app.add_handler(CallbackQueryHandler(on_view_reports_delete_confirm, pattern=r"^shrep_delrepconfirm:"))
    app.add_handler(CallbackQueryHandler(on_view_reports_delete_cancel, pattern=r"^shrep_delrepcancel$"))
    app.add_handler(CallbackQueryHandler(on_shift_report_fill, pattern=r"^shrep_fill:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_instruction_choice, pattern=r"^shrep_instr:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_fix_field, pattern=r"^shrep_fixfield:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_absent, pattern=r"^shrep_absent:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_supervisor_approve, pattern=r"^shrep_svapprove:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_owner_approve, pattern=r"^shrep_ownapprove:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_edit_field, pattern=r"^shrep_editfield:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_edit_cancel, pattern=r"^shrep_editcancel:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_edit, pattern=r"^shrep_edit:"))
    app.add_handler(CallbackQueryHandler(on_shift_report_more_info, pattern=r"^shrep_moreinfo:"))
    app.add_handler(CallbackQueryHandler(on_set_handover_schedule_market_choice, pattern=r"^hosched_market:"))
    app.add_handler(CallbackQueryHandler(on_set_handover_schedule_confirm, pattern=r"^hosched_confirm$"))
    app.add_handler(CallbackQueryHandler(on_set_handover_schedule_cancel, pattern=r"^hosched_cancel$"))
    app.add_handler(CallbackQueryHandler(on_set_handover_report_market_choice, pattern=r"^hosetup_market:"))
    app.add_handler(CallbackQueryHandler(on_set_handover_report_next, pattern=r"^hosetup_next:"))
    app.add_handler(CallbackQueryHandler(on_handover_report_manual_market_choice, pattern=r"^horep_manualmarket:"))
    app.add_handler(CallbackQueryHandler(on_reset_handover_report_market_choice, pattern=r"^horep_resetmarket:"))
    app.add_handler(CallbackQueryHandler(on_reset_handover_report_confirm, pattern=r"^horep_resetconfirm:"))
    app.add_handler(CallbackQueryHandler(on_reset_handover_report_cancel, pattern=r"^horep_resetcancel$"))
    app.add_handler(CallbackQueryHandler(on_handover_fill, pattern=r"^horep_fill:"))
    app.add_handler(CallbackQueryHandler(on_handover_absent, pattern=r"^horep_absent:"))
    app.add_handler(CallbackQueryHandler(on_handover_fix_field, pattern=r"^horep_fixfield:"))
    app.add_handler(CallbackQueryHandler(on_messaging_choice, pattern=r"^msgmenu:"))
    app.add_handler(CallbackQueryHandler(on_revenue_choice, pattern=r"^revenue:"))
    app.add_handler(CallbackQueryHandler(on_revenue_pnl_choice, pattern=r"^rev_pnl:"))
    app.add_handler(CallbackQueryHandler(on_revenue_plan_month_choice, pattern=r"^rev_planm:"))
    app.add_handler(CallbackQueryHandler(on_revenue_plan_spot_choice, pattern=r"^rev_plans:"))
    app.add_handler(CallbackQueryHandler(on_revenue_fact_month_choice, pattern=r"^rev_factm:"))
    app.add_handler(CallbackQueryHandler(on_revenue_fact_spot_choice, pattern=r"^rev_facts:"))
    app.add_handler(CallbackQueryHandler(on_accounting_market_choice, pattern=r"^acct_market:"))
    app.add_handler(CallbackQueryHandler(on_accounting_menu_choice, pattern=r"^acct_menu:"))
    app.add_handler(CallbackQueryHandler(on_accounting_plan_choice, pattern=r"^acct_planm:"))
    app.add_handler(CallbackQueryHandler(on_accounting_fact_choice, pattern=r"^acct_factm:"))
    app.add_handler(CallbackQueryHandler(on_message_pick, pattern=r"^msg_pick:"))
    app.add_handler(CallbackQueryHandler(on_message_chat_pick, pattern=r"^msgchat_pick:"))
    app.add_handler(CallbackQueryHandler(on_broadcast_scope_choice, pattern=r"^bcast_scope:"))
    app.add_handler(CallbackQueryHandler(on_broadcast_market_choice, pattern=r"^bcast_market:"))
    app.add_handler(CallbackQueryHandler(on_broadcast_position_choice, pattern=r"^bcast_position:"))
    app.add_handler(CallbackQueryHandler(on_broadcast_block_choice, pattern=r"^bcast_block:"))
    app.add_handler(CallbackQueryHandler(on_broadcast_confirm, pattern=r"^bcast_confirm(?::[0-9a-f]{12})?$"))
    app.add_handler(CallbackQueryHandler(on_broadcast_cancel, pattern=r"^bcast_cancel(?::[0-9a-f]{12})?$"))
    app.add_handler(CallbackQueryHandler(on_market_settings_market_choice, pattern=r"^msett_market:"))
    app.add_handler(CallbackQueryHandler(on_market_settings_toggle_finance, pattern=r"^msett_togglefinance:"))
    app.add_handler(CallbackQueryHandler(on_market_settings_toggle_fp, pattern=r"^msett_togglefp:"))
    app.add_handler(CallbackQueryHandler(on_fp_report_market_choice, pattern=r"^fpr_market:"))
    app.add_handler(CallbackQueryHandler(on_market_settings_back, pattern=r"^msett_back$"))
    app.add_handler(CallbackQueryHandler(on_set_operator_market_choice, pattern=r"^setop_market:"))
    app.add_handler(CallbackQueryHandler(on_set_operator_confirm, pattern=r"^setop_confirm$"))
    app.add_handler(CallbackQueryHandler(on_set_operator_cancel, pattern=r"^setop_cancel$"))
    app.add_handler(CallbackQueryHandler(on_set_consent_text_market_choice, pattern=r"^setconsent_market:"))
    app.add_handler(CallbackQueryHandler(on_set_consent_text_confirm, pattern=r"^setconsent_confirm$"))
    app.add_handler(CallbackQueryHandler(on_set_consent_text_cancel, pattern=r"^setconsent_cancel$"))
    app.add_handler(CallbackQueryHandler(on_export_operator_data_market_choice, pattern=r"^expdata_market:"))
    app.add_handler(CallbackQueryHandler(on_export_operator_data_delete_confirm, pattern=r"^expdata_delete_confirm:"))
    app.add_handler(CallbackQueryHandler(on_export_operator_data_delete_cancel, pattern=r"^expdata_delete_cancel$"))
    app.add_handler(CallbackQueryHandler(on_export_operator_data_delete, pattern=r"^expdata_delete:"))
    app.add_handler(CallbackQueryHandler(on_meeting_schedule_market_choice, pattern=r"^meetsched_market:"))
    app.add_handler(CallbackQueryHandler(on_meeting_schedule_type_choice, pattern=r"^meetsched_type:"))
    app.add_handler(CallbackQueryHandler(on_announce_meeting_market_choice, pattern=r"^announce_market:"))
    app.add_handler(CallbackQueryHandler(on_announce_meeting_type_choice, pattern=r"^announce_type:"))
    app.add_handler(CallbackQueryHandler(on_meeting_confirm, pattern=r"^meet_confirm:"))
    app.add_handler(CallbackQueryHandler(on_meeting_cancel, pattern=r"^meet_cancel:"))
    app.add_handler(CallbackQueryHandler(on_meeting_postpone, pattern=r"^meet_postpone:"))
    app.add_handler(CallbackQueryHandler(on_meeting_invite_roman_choice, pattern=r"^meet_inviteroman:"))

    app.job_queue.run_daily(_monitoring_reminder_job, time=_parse_time(MONITORING_REMINDER_TIME, TZ))
    app.job_queue.run_daily(_shift_schedule_reminder_job, time=_parse_time(SHIFT_SCHEDULE_REMINDER_TIME, TZ))
    # Каждая точка сама задаёт своё время сбора отчёта (/set_evening_report,
    # market.shift_report_time) — единого времени на всех больше нет, поэтому
    # кикофф и эскалация сверяются раз в минуту, а не по одному общему run_daily.
    app.job_queue.run_repeating(_shift_report_kickoff_job, interval=60, first=0)
    app.job_queue.run_repeating(_shift_report_escalate_job, interval=60, first=0)
    app.job_queue.run_daily(_shift_report_owner_escalate_job, time=_parse_time(SHIFT_REPORT_OWNER_ESCALATE_TIME, TZ))
    app.job_queue.run_daily(_shift_report_dispatch_job, time=_parse_time(SHIFT_REPORT_DISPATCH_TIME, TZ))
    app.job_queue.run_repeating(_spot_event_schedule_job, interval=60, first=5)
    app.job_queue.run_repeating(_manager_report_schedule_job, interval=60, first=10)
    app.job_queue.run_repeating(_release_updates_job, interval=300, first=300)
    app.job_queue.run_daily(_team_morning_report_job, time=_parse_time(TEAM_MORNING_REPORT_TIME, TZ))
    app.job_queue.run_daily(_handover_schedule_reminder_job, time=_parse_time(SHIFT_SCHEDULE_REMINDER_TIME, TZ))
    # Как и у вечернего отчёта, каждая точка задаёт своё время запроса
    # пересменки — кикофф сверяется раз в минуту, а не одним run_daily.
    app.job_queue.run_repeating(_handover_kickoff_job, interval=60, first=0)
    app.job_queue.run_daily(_monthly_plan_reminder_job, time=_parse_time(MONTHLY_PLAN_REMINDER_TIME, TZ))
    app.job_queue.run_daily(_meeting_confirmation_job, time=_parse_time(MEETING_CONFIRM_TIME, TZ))
    # Выручка (revenue/, перенесено из "Аналитика Ивана"): недельный и месячный
    # автоотчёты остаются — они дают тренд/аналитику, которых нет в отчёте по
    # смене. Ежедневный автоотчёт ОТКЛЮЧЁН: по всем точкам, подключённым к
    # Surf Coffee, Рома и так каждый день получает план+факт по этой же точке
    # в самом отчёте по смене (см. render_owner_finance_report) — дублировать
    # его отдельным сообщением из НИМБа не нужно. Ручной вызов остаётся
    # доступен через /revenue → «📊 Отчёт за сегодня», если понадобится.
    app.job_queue.run_daily(
        _revenue_weekly_job,
        time=_parse_time(REVENUE_REPORT_TIME, TZ),
        days=(_WEEKDAYS["mon"],),
    )
    app.job_queue.run_daily(_revenue_monthly_job, time=_parse_time(REVENUE_REPORT_TIME, TZ))

    # Живой дашборд (dashboard/) — отдельный HTTP-сервер в своём потоке,
    # не трогает жизненный цикл PTB ниже (см. dashboard/server.py). До того,
    # как Рома включит публичный домен в Railway (Settings → Networking),
    # порт просто никуда не смотрит наружу — команда /shift_dashboard сама
    # предупредит, если PUBLIC_BASE_URL ещё не задан.
    app.bot_data["menu_commands"] = {command: handler.callback for handlers in app.handlers.values() for handler in handlers if isinstance(handler, CommandHandler) for command in handler.commands}
    start_dashboard_server(DASHBOARD_PORT)

    app.run_polling()


if __name__ == "__main__":
    main()
