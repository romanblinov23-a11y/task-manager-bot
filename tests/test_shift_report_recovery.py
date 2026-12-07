import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.error import NetworkError
from bot import shift_reports as flow


@pytest.fixture(autouse=True)
def reset_dialogs():
    flow._pending.clear()
    yield
    flow._pending.clear()


def answers_through_composition():
    answers = {q['key']: 'нет' for q in flow._QUESTIONS[:20]}
    answers.update(revenue_total='300', revenue_cash='100', revenue_noncash='200',
                   avg_check='100', guests='3', staff_hours='20',
                   revenue_total_prev='250', avg_check_prev='100', guests_prev='2')
    return answers


def setup_draft(monkeypatch, answers):
    monkeypatch.setattr(flow, 'create_or_get_draft', lambda *args: {
        'id': 164, 'data': dict(answers)})
    monkeypatch.setattr(flow, '_is_market_supervisor', lambda *args: True)
    monkeypatch.setattr(flow, 'get_previous_week_report', lambda *args: None)
    return {'id': 1, 'name': 'Парк Горького'}


def test_restart_resumes_at_stop_list_with_all_saved_answers(monkeypatch):
    answers = answers_through_composition()
    market = setup_draft(monkeypatch, answers)
    message = SimpleNamespace(reply_text=AsyncMock())
    asyncio.run(flow._begin_collection(None, message, 123, market, '2026-12-06'))
    state = flow._pending['123']
    assert state['step_index'] == 20
    assert state['questions'][20]['key'] == 'tomorrow_stop_list'
    assert state['answers'] == answers
    text = message.reply_text.call_args.args[0]
    assert 'Шаг 21 из 24' in text and 'Стоп-лист' in text
    assert state['question_delivered'] is True


def test_fresh_draft_starts_at_first_question(monkeypatch):
    market = setup_draft(monkeypatch, {})
    message = SimpleNamespace(reply_text=AsyncMock())
    asyncio.run(flow._begin_collection(None, message, 123, market, '2026-12-06'))
    assert flow._pending['123']['step_index'] == 0
    assert 'Шаг 1 из 27' in message.reply_text.call_args.args[0]


def test_zero_is_an_answer_when_resuming(monkeypatch):
    answers = answers_through_composition()
    answers['revenue_cash'] = '0'
    answers['revenue_noncash'] = '300'
    market = setup_draft(monkeypatch, answers)
    asyncio.run(flow._begin_collection(None, SimpleNamespace(reply_text=AsyncMock()), 123, market, '2026-12-06'))
    assert flow._pending['123']['step_index'] == 20


def test_retry_delivery_does_not_skip_or_write_another_answer(monkeypatch):
    state = {'report_id': 164, 'step_index': 20, 'questions': list(flow._QUESTIONS),
             'answers': answers_through_composition()}
    flow._pending['123'] = state
    message = SimpleNamespace(reply_text=AsyncMock(side_effect=[NetworkError('offline'), None]))
    delay = AsyncMock()
    monkeypatch.setattr(flow.asyncio, 'sleep', delay)
    asyncio.run(flow._ask_current_question(None, message, '123'))
    assert message.reply_text.await_count == 2
    assert message.reply_text.call_args_list[0] == message.reply_text.call_args_list[1]
    assert state['step_index'] == 20 and state['question_delivered'] is True
    assert 'tomorrow_stop_list' not in state['answers']
    delay.assert_awaited_once_with(1)


def test_failed_delivery_does_not_consume_repeat_as_next_answer(monkeypatch):
    state = {'report_id': 164, 'step_index': 20, 'questions': list(flow._QUESTIONS),
             'answers': answers_through_composition()}
    flow._pending['123'] = state
    monkeypatch.setattr(flow.asyncio, 'sleep', AsyncMock())
    failed = SimpleNamespace(reply_text=AsyncMock(side_effect=NetworkError('offline')))
    asyncio.run(flow._ask_current_question(None, failed, '123'))
    assert failed.reply_text.await_count == 3 and state['question_delivered'] is False
    message = SimpleNamespace(text='Продолжить', reply_text=AsyncMock())
    update = SimpleNamespace(effective_user=SimpleNamespace(id=123), effective_message=message)
    assert asyncio.run(flow.on_shift_report_reply(update, SimpleNamespace(bot=None))) is True
    assert state['step_index'] == 20 and 'tomorrow_stop_list' not in state['answers']
    assert 'Шаг 21 из 24' in message.reply_text.call_args.args[0]


def test_answer_saved_before_next_prompt_fails_and_can_resume_after_restart(monkeypatch):
    from monitoring.db import get_connection
    from monitoring.shift_reports import create_or_get_draft, get_report
    c = get_connection()
    c.execute("INSERT INTO market(name, our_point_name) VALUES ('Тест', 'Тест')")
    mid = c.execute('SELECT id FROM market WHERE name="Тест"').fetchone()['id']
    c.commit(); c.close()
    report = create_or_get_draft(mid, '2026-12-06', 123)
    answers = answers_through_composition()
    answers.pop('shift_composition')
    flow._pending['123'] = {'report_id': report['id'], 'step_index': 19,
                           'questions': list(flow._QUESTIONS), 'answers': answers}
    monkeypatch.setattr(flow.asyncio, 'sleep', AsyncMock())
    message = SimpleNamespace(text='Утро: 4 бариста. Вечер: 9 бариста.',
                              reply_text=AsyncMock(side_effect=NetworkError('offline')))
    update = SimpleNamespace(effective_user=SimpleNamespace(id=123), effective_message=message)
    asyncio.run(flow.on_shift_report_reply(update, SimpleNamespace(bot=None)))
    stored = get_report(report['id'])['data']
    assert stored['shift_composition'] == message.text
    assert 'tomorrow_stop_list' not in stored
    flow._pending.clear()
    monkeypatch.setattr(flow, '_is_market_supervisor', lambda *a: True)
    reply = SimpleNamespace(reply_text=AsyncMock())
    asyncio.run(flow._begin_collection(None, reply, 123, {'id': mid, 'name': 'Тест'}, '2026-12-06'))
    assert 'Шаг 21 из 24' in reply.reply_text.call_args.args[0]
    assert get_report(report['id'])['data'] == stored


def test_restart_does_not_skip_question_after_reconciliation_fix(monkeypatch):
    answers = answers_through_composition()
    answers['revenue_cash'] = '200'
    market = setup_draft(monkeypatch, answers)
    monkeypatch.setattr(flow, 'save_report_data', lambda *a: None)
    message = SimpleNamespace(reply_text=AsyncMock())
    asyncio.run(flow._begin_collection(None, message, 123, market, '2026-12-06'))
    state = flow._pending['123']
    state['awaiting_fix_key'] = 'revenue_cash'
    update = SimpleNamespace(effective_user=SimpleNamespace(id=123),
                             effective_message=SimpleNamespace(text='100', reply_text=AsyncMock()))
    asyncio.run(flow.on_shift_report_reply(update, SimpleNamespace(bot=None)))
    assert state['step_index'] == 20
    assert 'Стоп-лист' in update.effective_message.reply_text.call_args.args[0]
