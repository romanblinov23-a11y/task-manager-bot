import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.error import NetworkError
from bot import menu, release_notes, release_updates as releases
from monitoring.managers import register_manager, approve_manager, set_manager_blocks, acknowledge_block, set_manager_position
from monitoring.markets import list_markets


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(menu.settings, 'ROMAN_TELEGRAM_ID', '42')
    monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', {'id': '2026-12-09-inventory-test', 'changes': [
        {'roles': ['owner'], 'commands': ['founders_report'], 'text': 'Теперь инвентаризация загружается автоматически'}]})
    releases._sending = False
    yield
    releases._sending = False


def employee(uid=99, position='Управляющий'):
    register_manager(uid, 'Сотрудник', position, list_markets()[0]['id'])
    approve_manager(uid)
    return uid


def news(changes, ident='2026-12-09-role-test'):
    return {'id': ident, 'changes': changes}


def change(roles, commands, text):
    return {'roles': roles, 'commands': commands, 'text': text}


def test_inventory_release_only_to_roman_not_supervisors_or_marketers():
    employee();employee(100, 'Маркетолог');employee(101, 'Бариста')
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(releases.send_current_release(bot))
    bot.send_message.assert_awaited_once()
    call = bot.send_message.call_args.kwargs
    assert call['chat_id'] == 42 and 'инвентаризация' in call['text']
    assert 'Добавил кнопки' not in call['text']
    assert call['reply_markup'].is_persistent
    assert all(releases.seen(release_notes.CURRENT_RELEASE['id'], uid) for uid in (42, 99, 100, 101))


def test_ordinary_restart_never_repeats_delivered_or_irrelevant_release():
    employee()
    bot = SimpleNamespace(send_message=AsyncMock())
    async def run():
        await releases.send_current_release(bot)
        from monitoring.db import init_schema
        init_schema()
        await releases.send_current_release(bot)
    asyncio.run(run())
    assert bot.send_message.await_count == 1


def test_each_role_gets_only_its_relevant_changes(monkeypatch):
    employee();employee(100, 'Маркетолог')
    release = news([change(['owner'], ['founders_report'], 'Только владельцу'),
                    change(['Управляющий'], ['manager_report'], 'Новая анкета управляющего'),
                    change(['Маркетолог', 'Управляющий'], ['spot_events'], 'Обновлены мероприятия')])
    monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', release)
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(releases.send_current_release(bot))
    texts = {c.kwargs['chat_id']: c.kwargs['text'] for c in bot.send_message.call_args_list}
    assert set(texts) == {42, 99, 100}
    assert 'Только владельцу' in texts[42] and 'Новая анкета' not in texts[42]
    assert 'Новая анкета' in texts[99] and 'Обновлены мероприятия' in texts[99]
    assert 'Только владельцу' not in texts[99]
    assert 'Обновлены мероприятия' in texts[100] and 'Новая анкета' not in texts[100]


def test_role_is_not_enough_without_acknowledged_feature_access(monkeypatch):
    employee()
    release = news([change(['Управляющий'], ['shift_report'], 'Новый отчет по смене')])
    monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', release)
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(releases.send_current_release(bot))
    bot.send_message.assert_not_awaited()


def test_acknowledged_access_allows_relevant_shift_updates(monkeypatch):
    uid = employee();set_manager_blocks(uid, ['reports']);acknowledge_block(uid, 'reports')
    monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', news([change(['Управляющий'], ['shift_report'], 'Новый отчет по смене')]))
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(releases.send_current_release(bot))
    bot.send_message.assert_awaited_once()
    assert bot.send_message.call_args.kwargs['chat_id'] == uid


def test_pending_users_never_receive_release_notices(monkeypatch):
    register_manager(99, 'Ожидает', 'Управляющий', list_markets()[0]['id'])
    monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', news([change(['Управляющий'], ['manager_report'], 'Новая анкета')]))
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(releases.send_current_release(bot))
    bot.send_message.assert_not_awaited()


def test_new_release_delivered_once_without_replaying_old_release(monkeypatch):
    bot = SimpleNamespace(send_message=AsyncMock())
    async def run():
        await releases.send_current_release(bot)
        monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', news([change(['owner'], ['portfolio'], 'Новый дашборд')]))
        await releases.send_current_release(bot)
        await releases.send_current_release(bot)
    asyncio.run(run())
    assert bot.send_message.await_count == 2
    assert 'инвентаризация' not in bot.send_message.call_args.kwargs['text']


def test_newly_approved_user_gets_no_historical_release(monkeypatch):
    uid = employee()
    monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', news([change(['Управляющий'], ['manager_report'], 'Старое изменение')]))
    from bot.manager_admin import sync_employee_commands
    bot = SimpleNamespace(send_message=AsyncMock(), set_my_commands=AsyncMock(), delete_my_commands=AsyncMock())
    async def run():
        await sync_employee_commands(bot, uid)
        before = bot.send_message.await_count
        await releases.send_current_release(bot)
        assert bot.send_message.await_count == before
    asyncio.run(run())


def test_changed_role_does_not_receive_older_skipped_news(monkeypatch):
    uid = employee(99, 'Маркетолог')
    monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', news([change(['Управляющий'], ['manager_report'], 'Анкета управляющего')]))
    bot = SimpleNamespace(send_message=AsyncMock())
    async def run():
        await releases.send_current_release(bot)
        set_manager_position(uid, 'Управляющий')
        await releases.send_current_release(bot)
    asyncio.run(run())
    bot.send_message.assert_not_awaited()


def test_failed_delivery_can_retry_without_repeating_successes(monkeypatch):
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError('offline')))
    async def run():
        await releases.send_current_release(bot)
        assert not releases.seen(release_notes.CURRENT_RELEASE['id'], 42)
        bot.send_message.side_effect = None
        await releases.send_current_release(bot)
        await releases.send_current_release(bot)
    asyncio.run(run())
    assert bot.send_message.await_count == 2


def test_transient_network_failure_retried_and_then_recorded(monkeypatch):
    monkeypatch.setattr(releases.asyncio, 'sleep', AsyncMock())
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=[NetworkError('offline'), None]))
    asyncio.run(releases.send_current_release(bot))
    assert bot.send_message.await_count == 2
    assert releases.seen(release_notes.CURRENT_RELEASE['id'], 42)


def test_concurrent_dispatch_is_not_duplicated():
    bot = SimpleNamespace(send_message=AsyncMock())
    async def run():
        await asyncio.gather(releases.send_current_release(bot), releases.send_current_release(bot))
    asyncio.run(run())
    bot.send_message.assert_awaited_once()


def test_release_does_not_touch_broadcast_draft():
    from monitoring import broadcasts
    draft = broadcasts.start(42, [{'telegram_user_id': 99, 'name': 'Иван'}])
    before = copy.deepcopy(draft)
    asyncio.run(releases.send_current_release(SimpleNamespace(send_message=AsyncMock())))
    assert broadcasts.get(42) == before


def test_silent_startup_sync_never_sends_generic_keyboard_message():
    uid = employee();bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(menu.sync_keyboard(bot, uid, notify=False))
    bot.send_message.assert_not_awaited()
    from monitoring.db import get_connection
    c = get_connection()
    assert c.execute('SELECT 1 FROM bot_menu_keyboard WHERE user_id=?', (uid,)).fetchone() is None
    c.close()


def test_main_startup_is_silent_when_release_irrelevant(monkeypatch):
    import main
    employee();employee(100, 'Маркетолог')
    monkeypatch.setattr(main, 'ROMAN_TELEGRAM_ID', '42')
    monkeypatch.setattr(main, 'OWNER_TELEGRAM_IDS', {'42'})
    monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', news([change(['Бариста'], ['shift_report'], 'Изменение бариста')]))
    bot = SimpleNamespace(send_message=AsyncMock(), set_my_commands=AsyncMock(), delete_my_commands=AsyncMock())
    asyncio.run(main._set_bot_commands(SimpleNamespace(bot=bot)))
    bot.send_message.assert_not_awaited()
    assert bot.set_my_commands.await_count >= 3


def test_show_menu_records_actual_delivered_keyboard():
    uid = employee();message = SimpleNamespace(reply_text=AsyncMock())
    async def run():
        await menu.show_menu(message, uid)
        bot = SimpleNamespace(send_message=AsyncMock())
        await menu.sync_keyboard(bot, uid)
        bot.send_message.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize('bad', [None, {}, {'id': None, 'changes': []}, news([]),
    news([{'text': 'без доступа'}]), news([change(['owner'], ['portfolio'], 'x' * 501)])])
def test_invalid_manifest_is_rejected(bad):
    with pytest.raises(ValueError):releases.validate(bad)


def test_other_owner_does_not_receive_roman_private_release(monkeypatch):
    monkeypatch.setattr(menu.settings, 'OWNER_TELEGRAM_IDS', {'42', '99'})
    employee(99)
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(releases.send_current_release(bot))
    assert {c.kwargs['chat_id'] for c in bot.send_message.call_args_list} == {42}


def test_role_rechecked_before_retry_after_access_revocation(monkeypatch):
    uid = employee()
    monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', news([change(['Управляющий'], ['manager_report'], 'Новая анкета')]))
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError('offline')))
    async def run():
        await releases.send_current_release(bot)
        set_manager_position(uid, 'Бариста')
        bot.send_message.side_effect = None
        await releases.send_current_release(bot)
    asyncio.run(run())
    assert bot.send_message.await_count == 1
    assert releases.seen(release_notes.CURRENT_RELEASE['id'], uid)


def test_update_failure_does_not_abort_bot_startup(monkeypatch):
    import main
    monkeypatch.setattr(releases, 'send_current_release', AsyncMock(side_effect=RuntimeError('db unavailable')))
    asyncio.run(main._release_updates_job(SimpleNamespace(bot=SimpleNamespace())))


def test_release_does_not_reset_saved_report_session(monkeypatch, tmp_path):
    from fp_report import session
    monkeypatch.setattr(session, 'FP_REPORTS_DIR', tmp_path)
    saved = {'market_id': 1, 'month': '2026-11', 'stage': 'questions', 'index': 7, 'answers': {'a': 'Сохраненный ответ'}}
    session.save_session(42, saved)
    asyncio.run(releases.send_current_release(SimpleNamespace(send_message=AsyncMock())))
    assert session.load_session(42) == saved


def test_permission_revoked_during_network_backoff_stops_retry(monkeypatch):
    uid = employee()
    monkeypatch.setattr(release_notes, 'CURRENT_RELEASE', news([change(['Управляющий'], ['manager_report'], 'Новая анкета')]))
    monkeypatch.setattr(releases.asyncio, 'sleep', AsyncMock(side_effect=lambda *args: set_manager_position(uid, 'Бариста')))
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=NetworkError('offline')))
    asyncio.run(releases.send_current_release(bot))
    assert bot.send_message.await_count == 1
    assert releases.seen(release_notes.CURRENT_RELEASE['id'], uid)
