import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from bot import fp_report_flow as flow
from fp_report import session as storage


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, 'FP_REPORTS_DIR', tmp_path)
    monkeypatch.setattr(flow, 'has_fp_report_access', lambda uid: uid == 42)
    message = SimpleNamespace(reply_text=AsyncMock())
    update = SimpleNamespace(effective_user=SimpleNamespace(id=42), effective_message=message)
    return update, message


def test_change_stale_month_preserves_uploaded_files(chat):
    update, message = chat
    storage.save_session(42, {'month': '2026-09', 'stage': 'files'})
    template = storage.session_dir(42) / 'template.docx'
    template.write_bytes(b'template')
    inventory = storage.session_dir(42) / 'inventory.xlsx'
    inventory.write_bytes(b'inventory')
    asyncio.run(flow.on_fp_report_command(update, SimpleNamespace(args=['2026-10'])))
    assert storage.load_session(42)['month'] == '2026-10'
    assert template.read_bytes() == b'template'
    assert inventory.read_bytes() == b'inventory'
    assert flow._month_before(storage.load_session(42)['month']) == '2026-09'
    assert 'Октябрь 2026' in message.reply_text.call_args_list[0].args[0]


def test_resume_shows_saved_month_without_silently_changing_it(chat):
    update, message = chat
    storage.save_session(42, {'month': '2026-09', 'stage': 'files'})
    asyncio.run(flow.on_fp_report_command(update, SimpleNamespace(args=[])))
    assert storage.load_session(42)['month'] == '2026-09'
    assert 'Сентябрь 2026' in message.reply_text.call_args_list[0].args[0]


def test_new_report_defaults_to_last_calendar_month(chat, monkeypatch):
    update, _ = chat
    monkeypatch.setattr(flow, 'tz_now', lambda: datetime(2026, 11, 9))
    monkeypatch.setattr(flow, '_available_markets', lambda uid: [{'id': 1, 'name': 'Парк'}])
    asyncio.run(flow.on_fp_report_command(update, SimpleNamespace(args=[])))
    assert storage.load_session(42)['month'] == '2026-10'


@pytest.mark.parametrize('month', ['2026-13', '2026-0', '0000-01', 'октябрь'])
def test_invalid_period_does_not_change_session(chat, month):
    update, _ = chat
    asyncio.run(flow.on_fp_report_command(update, SimpleNamespace(args=[month])))
    assert storage.load_session(42) is None


def test_cannot_change_month_after_collection(chat):
    update, _ = chat
    storage.save_session(42, {'month': '2026-09', 'stage': 'questions'})
    asyncio.run(flow.on_fp_report_command(update, SimpleNamespace(args=['2026-10'])))
    assert storage.load_session(42)['month'] == '2026-09'


def test_incompatible_previous_report_blocks_change(chat, monkeypatch):
    update, _ = chat
    storage.save_session(42, {'month': '2026-09', 'stage': 'files'})
    (storage.session_dir(42) / 'previous.docx').write_bytes(b'previous')
    monkeypatch.setattr(flow, 'month_label_of', lambda path: 'Август 2026')
    asyncio.run(flow.on_fp_report_command(update, SimpleNamespace(args=['2026-10'])))
    assert storage.load_session(42)['month'] == '2026-09'


def test_january_previous_period():
    assert flow._month_before('2026-01') == '2025-12'


def test_non_owner_cannot_resume_saved_session(chat):
    _, message = chat
    storage.save_session(99, {'month': '2026-10', 'stage': 'files'})
    update = SimpleNamespace(effective_user=SimpleNamespace(id=99), effective_message=message)
    asyncio.run(flow.on_fp_report_command(update, SimpleNamespace(args=[])))
    assert 'только Роману' in message.reply_text.call_args.args[0]
    assert storage.load_session(99)['stage'] == 'files'


def test_old_manager_buttons_are_denied(chat):
    _, message = chat
    query = SimpleNamespace(from_user=SimpleNamespace(id=99), answer=AsyncMock(), edit_message_text=AsyncMock(), data='fpr_market:1:2026-10')
    asyncio.run(flow.on_fp_report_market_choice(SimpleNamespace(callback_query=query), SimpleNamespace()))
    query.answer.assert_awaited_once()
    assert query.answer.call_args.kwargs['show_alert'] is True
    query.edit_message_text.assert_not_awaited()
    assert storage.load_session(99) is None


def test_manager_files_and_answers_do_not_reach_old_session(chat):
    _, message = chat
    storage.save_session(99, {'month': '2026-10', 'stage': 'files'})
    update = SimpleNamespace(effective_user=SimpleNamespace(id=99), effective_message=message)
    assert asyncio.run(flow.on_fp_report_document(update, SimpleNamespace())) is False
    assert asyncio.run(flow.on_fp_report_reply(update, SimpleNamespace())) is False
    message.reply_text.assert_not_awaited()


def test_only_roman_has_founders_report_access(monkeypatch):
    from monitoring import managers
    monkeypatch.setattr(managers, 'ROMAN_TELEGRAM_ID', '42')
    monkeypatch.setattr(managers, 'OWNER_TELEGRAM_IDS', {'42', '99'})
    assert managers.has_fp_report_access(42)
    assert not managers.has_fp_report_access(99)  # Даже другой владелец.
    assert not managers.has_fp_report_access(100)


def test_migration_removes_old_staff_report_block():
    from monitoring.db import get_connection, init_schema
    from monitoring.managers import register_manager
    from monitoring.markets import create_market
    market = create_market('Отчёт учредителям')
    register_manager(99, 'Управляющий', 'Управляющий', market['id'])
    conn = get_connection()
    try:
        conn.execute("UPDATE manager SET blocks='monitoring,fp_report,accounting', blocks_ack='fp_report,monitoring' WHERE telegram_user_id=99")
        conn.commit()
    finally:
        conn.close()
    init_schema()
    conn = get_connection()
    try:
        row = conn.execute('SELECT blocks,blocks_ack FROM manager WHERE telegram_user_id=99').fetchone()
        assert row['blocks'] == 'monitoring,accounting'
        assert row['blocks_ack'] == 'monitoring'
    finally:
        conn.close()


def test_finished_report_goes_only_to_roman(chat, monkeypatch, tmp_path):
    _, message = chat
    report = tmp_path / 'report.docx'
    report.write_bytes(b'report')
    monkeypatch.setattr(flow, 'get_market', lambda mid: {'name': 'Парк', 'surf_spot_key': 'park_gorkogo'})
    monkeypatch.setattr(flow, 'load_inputs', lambda uid: {key: {} for key in ['pnl', 'manager', 'vozn', 'komanda', 'shtat', 'grafik']})
    monkeypatch.setattr(flow, 'load_save_positions', lambda path: [])
    monkeypatch.setattr(flow, '_previous_defaults', lambda uid: {})
    monkeypatch.setattr(flow, 'build_report', lambda **kwargs: str(report))
    monkeypatch.setattr(flow, 'count_open_fields', lambda path: 0)
    bot = SimpleNamespace(send_document=AsyncMock())
    asyncio.run(flow._finish(message, SimpleNamespace(bot=bot), 42, {'market_id': 1, 'month': '2026-10', 'answers': {}}))
    bot.send_document.assert_awaited_once()
    assert bot.send_document.call_args.kwargs['chat_id'] == 42
    assert 'учредителей' in bot.send_document.call_args.kwargs['caption']


def test_founders_command_is_hidden_from_other_owners(monkeypatch):
    import main
    monkeypatch.setattr(main, 'OWNER_TELEGRAM_IDS', {'42', '99'})
    monkeypatch.setattr(main, 'has_fp_report_access', lambda uid: uid == 42)
    monkeypatch.setattr(main, 'list_managers', lambda: [])
    bot = SimpleNamespace(set_my_commands=AsyncMock())
    asyncio.run(main._set_bot_commands(SimpleNamespace(bot=bot)))
    menus = {call.kwargs['scope'].chat_id: [command.command for command in call.args[0]] for call in bot.set_my_commands.call_args_list if hasattr(call.kwargs['scope'], 'chat_id')}
    assert 'founders_report' in menus[42]
    assert 'founders_report' not in menus[99]


def inventory_snapshot():
    return {'source': 'nimba', 'spot_key': 'park_gorkogo', 'month': '2026-11',
            'document_id': 696, 'document_number': '696', 'document_date': '2026-11-30',
            'status': 'approved', 'positions': [{'code': 'coffee', 'name': 'Кофе', 'book_qty': 10.0,
            'fact_qty': 9.0, 'diff_qty': -1.0, 'diff_sum': -6000.0}]}


def test_inventory_excel_no_longer_required_and_existing_documents_resume(chat, monkeypatch):
    update, message = chat
    session = {'market_id': 1, 'month': '2026-11', 'stage': 'files'}
    storage.save_session(42, session)
    directory = storage.session_dir(42)
    (directory / 'template.docx').write_bytes(b'template')
    (directory / 'previous.docx').write_bytes(b'previous')
    collect = AsyncMock()
    monkeypatch.setattr(flow, '_start_collect', collect)
    asyncio.run(flow.on_fp_report_command(update, SimpleNamespace(args=[])))
    collect.assert_awaited_once()
    assert flow._missing_files(42, session) == []
    assert (directory / 'template.docx').read_bytes() == b'template'
    assert (directory / 'previous.docx').read_bytes() == b'previous'


def test_collection_uses_nimba_inventory_when_excel_not_uploaded(chat, monkeypatch):
    storage.save_session(42, {'month': '2026-11', 'stage': 'collecting'})
    source = {'inventory': inventory_snapshot()}
    fetch = Mock(return_value=source)
    monkeypatch.setattr(flow, 'fetch_nimba_inputs', fetch)
    observed = {}
    def questions(inputs, positions, month, previous):
        observed['positions'] = positions
        return [{'key': 'inv:coffee'}]
    monkeypatch.setattr(flow, 'build_questions', questions)
    inputs, result = flow._collect_sync(42, 'park_gorkogo', '2026-11')
    fetch.assert_called_once_with('park_gorkogo', '2026-11', include_inventory=True)
    assert result == [{'key': 'inv:coffee'}]
    assert observed['positions'][0].diff_sum == -6000
    assert inputs['inventory']['document_id'] == 696
    assert 'loaded_at' in inputs['inventory']


def test_uploaded_excel_remains_an_explicit_fallback(chat, monkeypatch):
    from fp_report.inventory import Position
    storage.save_session(42, {'month': '2026-11', 'stage': 'retry', 'inventory_file_month': '2026-11'})
    (storage.session_dir(42) / 'inventory.xlsx').write_bytes(b'excel')
    fetch = Mock(return_value={})
    monkeypatch.setattr(flow, 'fetch_nimba_inputs', fetch)
    monkeypatch.setattr(flow, 'load_save_positions', lambda path: [Position('milk', 'Молоко', 3., 1., -2., -200.)])
    monkeypatch.setattr(flow, 'build_questions', lambda *args: [])
    inputs, _ = flow._collect_sync(42, 'park_gorkogo', '2026-11')
    fetch.assert_called_once_with('park_gorkogo', '2026-11', include_inventory=False)
    assert inputs['inventory']['source'] == 'xlsx'
    assert inputs['inventory']['positions'][0]['diff_sum'] == -200


def test_old_excel_not_reused_for_another_report_month(chat, monkeypatch):
    storage.save_session(42, {'month': '2026-11', 'stage': 'collecting', 'inventory_file_month': None})
    (storage.session_dir(42) / 'inventory.xlsx').write_bytes(b'old excel')
    fetch = Mock(return_value={'inventory': inventory_snapshot()})
    monkeypatch.setattr(flow, 'fetch_nimba_inputs', fetch)
    monkeypatch.setattr(flow, 'load_save_positions', lambda path: pytest.fail('Old Excel must not be used'))
    monkeypatch.setattr(flow, 'build_questions', lambda *args: [])
    inputs, _ = flow._collect_sync(42, 'park_gorkogo', '2026-11')
    assert inputs['inventory']['source'] == 'nimba'
    assert (storage.session_dir(42) / 'inventory.xlsx').read_bytes() == b'old excel'


def test_final_docx_uses_frozen_inventory_and_real_date_after_restart(chat, monkeypatch, tmp_path):
    _, message = chat
    report = tmp_path / 'finished.docx';report.write_bytes(b'finished')
    inputs = {key: {} for key in ['pnl', 'manager', 'vozn', 'komanda', 'shtat', 'grafik']}
    inputs['inventory'] = inventory_snapshot()
    storage.save_session(42, {'market_id': 1, 'month': '2026-11', 'stage': 'questions', 'answers': {}})
    storage.save_inputs(42, inputs)
    monkeypatch.setattr(flow, 'get_market', lambda mid: {'name': 'Парк', 'surf_spot_key': 'park_gorkogo'})
    monkeypatch.setattr(flow, 'load_save_positions', lambda *args: pytest.fail('Must use frozen NIMB snapshot'))
    monkeypatch.setattr(flow, 'fetch_nimba_inputs', lambda *args: pytest.fail('Must not reread NIMB at build time'))
    monkeypatch.setattr(flow, '_previous_defaults', lambda uid: {})
    build = Mock(return_value=str(report))
    monkeypatch.setattr(flow, 'build_report', build)
    monkeypatch.setattr(flow, 'count_open_fields', lambda path: 0)
    bot = SimpleNamespace(send_document=AsyncMock())
    asyncio.run(flow._finish(message, SimpleNamespace(bot=bot), 42, storage.load_session(42)))
    assert build.call_args.kwargs['inventory_date'] == '2026-11-30'
    assert build.call_args.kwargs['inventory_positions'][0].diff_sum == -6000
    bot.send_document.assert_awaited_once()
    assert bot.send_document.call_args.kwargs['chat_id'] == 42


def test_inventory_failure_keeps_documents_and_does_not_create_zero_questions(chat, monkeypatch):
    _, message = chat
    session = {'market_id': 1, 'month': '2026-11', 'stage': 'collecting', 'answers': {}}
    storage.save_session(42, session)
    (storage.session_dir(42) / 'template.docx').write_bytes(b'template')
    (storage.session_dir(42) / 'previous.docx').write_bytes(b'previous')
    monkeypatch.setattr(flow, 'get_market', lambda mid: {'surf_spot_key': 'park_gorkogo'})
    def failed(*args):raise ValueError('Нет утвержденной инвентаризации')
    monkeypatch.setattr(flow, '_collect_sync', failed)
    asyncio.run(flow._collect(message, SimpleNamespace(), 42, session))
    assert storage.load_session(42)['stage'] == 'retry'
    assert 'questions' not in storage.load_session(42)
    assert (storage.session_dir(42) / 'template.docx').read_bytes() == b'template'
    assert (storage.session_dir(42) / 'previous.docx').read_bytes() == b'previous'
