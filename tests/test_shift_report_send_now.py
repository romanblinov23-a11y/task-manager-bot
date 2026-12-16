import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bot import shift_reports as flow


@pytest.fixture
def report(monkeypatch):
    state = {'id': 12, 'market_id': 1, 'report_date': '2026-12-15', 'status': 'approved', 'data': {}}
    market = {'id': 1, 'name': 'Парк', 'send_to_finance': 1}
    chat = {'chat_id': -100123, 'message_thread_id': 88, 'mention': '@fp_bot'}
    monkeypatch.setattr(flow, 'get_report', lambda rid: dict(state) if rid == 12 else None)
    monkeypatch.setattr(flow, 'set_report_status', lambda rid, status: state.update(status=status))
    monkeypatch.setattr(flow, 'get_market', lambda mid: market)
    monkeypatch.setattr(flow, 'get_report_chat', lambda *args: chat)
    monkeypatch.setattr(flow, 'render_finance_report', lambda *args: 'Внешний отчет ФП')
    monkeypatch.setattr(flow, 'is_owner', lambda uid: uid == 42)
    monkeypatch.setattr(flow, '_finance_delivery_lock', asyncio.Lock())
    return state, market, chat


def click(data='shrep_forcesend:now:12', uid=42):
    message = SimpleNamespace(reply_text=AsyncMock())
    q = SimpleNamespace(data=data, from_user=SimpleNamespace(id=uid), message=message,
                        answer=AsyncMock(), edit_message_text=AsyncMock(), edit_message_reply_markup=AsyncMock())
    return SimpleNamespace(callback_query=q)


def test_approval_confirmation_has_immediate_send_button(report):
    state, _, _ = report;state['status'] = 'awaiting_owner'
    update = click('shrep_ownerapprove:12')
    asyncio.run(flow.on_shift_report_owner_approve(update, SimpleNamespace()))
    assert state['status'] == 'approved'
    markup = update.callback_query.message.reply_text.call_args.kwargs['reply_markup']
    button = markup.inline_keyboard[0][0]
    assert 'Отправить в чат ФП сейчас' in button.text
    assert button.callback_data == 'shrep_forcesend:now:12'


def test_existing_callback_route_delivers_only_finance_version_with_thread_and_mention(report):
    state, _, _ = report;bot = SimpleNamespace(send_message=AsyncMock())
    update = click()
    asyncio.run(flow.on_view_reports_force_send_finance(update, SimpleNamespace(bot=bot)))
    bot.send_message.assert_awaited_once_with(chat_id=-100123, text='@fp_bot\n\nВнешний отчет ФП', message_thread_id=88)
    assert state['status'] == 'dispatched'
    assert update.callback_query.edit_message_text.call_args.kwargs['reply_markup'] is None


def test_repeated_click_does_not_send_twice(report):
    bot = SimpleNamespace(send_message=AsyncMock())
    async def run():
        await flow.on_view_reports_force_send_finance(click(), SimpleNamespace(bot=bot))
        await flow.on_view_reports_force_send_finance(click(), SimpleNamespace(bot=bot))
    asyncio.run(run())
    bot.send_message.assert_awaited_once()


def test_non_owner_cannot_send_report(report):
    bot = SimpleNamespace(send_message=AsyncMock());update = click(uid=99)
    asyncio.run(flow.on_view_reports_force_send_finance(update, SimpleNamespace(bot=bot)))
    bot.send_message.assert_not_awaited()
    assert update.callback_query.answer.call_args.kwargs['show_alert'] is True
    assert report[0]['status'] == 'approved'


@pytest.mark.parametrize('status', ['collecting', 'awaiting_owner', 'awaiting_supervisor'])
def test_stale_button_cannot_send_unapproved_or_reworked_report(report, status):
    report[0]['status'] = status;bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(flow.on_shift_report_send_finance_now(click(), SimpleNamespace(bot=bot)))
    bot.send_message.assert_not_awaited()
    assert report[0]['status'] == status


def test_delivery_failure_keeps_approval_for_retry(report):
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError('offline')))
    async def run():
        u = click()
        await flow.on_shift_report_send_finance_now(u, SimpleNamespace(bot=bot))
        assert report[0]['status'] == 'approved'
        assert 'нажми кнопку снова' in u.callback_query.message.reply_text.call_args.args[0]
        bot.send_message.side_effect = None
        await flow.on_shift_report_send_finance_now(click(), SimpleNamespace(bot=bot))
    asyncio.run(run())
    assert report[0]['status'] == 'dispatched'


def test_missing_chat_does_not_mark_report_dispatched(report):
    report[2].clear();bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(flow.on_shift_report_send_finance_now(click(), SimpleNamespace(bot=bot)))
    assert report[0]['status'] == 'approved'
    bot.send_message.assert_not_awaited()


def test_old_approval_button_cannot_reopen_sent_report(report):
    report[0]['status'] = 'dispatched';update = click('shrep_ownerapprove:12')
    asyncio.run(flow.on_shift_report_owner_approve(update, SimpleNamespace()))
    assert report[0]['status'] == 'dispatched'
    update.callback_query.message.reply_text.assert_not_awaited()


def test_manual_send_and_scheduled_snapshot_cannot_duplicate_report(report, monkeypatch):
    monkeypatch.setattr(flow, 'tz_today', lambda: date(2026, 12, 16))
    # Scheduler can have already selected the row before the manual send finishes.
    snapshot = dict(report[0])
    monkeypatch.setattr(flow, 'list_reports_by_status_and_date', lambda *args: [snapshot])
    async def slow_send(**kwargs):
        await asyncio.sleep(0.01)
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=slow_send))
    async def run():
        await asyncio.gather(flow.on_shift_report_send_finance_now(click(), SimpleNamespace(bot=bot)),
                             flow.send_pending_reports(bot))
    asyncio.run(run())
    bot.send_message.assert_awaited_once()
    assert report[0]['status'] == 'dispatched'


def test_scheduler_failure_keeps_report_available_to_immediate_send(report, monkeypatch):
    monkeypatch.setattr(flow, 'tz_today', lambda: date(2026, 12, 16))
    monkeypatch.setattr(flow, 'list_reports_by_status_and_date', lambda *args: [dict(report[0])])
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError('offline')))
    asyncio.run(flow.send_pending_reports(bot))
    assert report[0]['status'] == 'approved'


def test_successful_delivery_not_repeated_if_button_update_fails(report):
    bot = SimpleNamespace(send_message=AsyncMock());update = click()
    update.callback_query.edit_message_text.side_effect = RuntimeError('offline')
    async def run():
        await flow.on_shift_report_send_finance_now(update, SimpleNamespace(bot=bot))
        await flow.on_shift_report_send_finance_now(click(), SimpleNamespace(bot=bot))
    asyncio.run(run())
    bot.send_message.assert_awaited_once()
