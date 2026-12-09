"""Role-scoped release notes; independent of keyboard sync and broadcast drafts."""
import asyncio
import logging
import re
from datetime import datetime, timezone

from telegram.error import NetworkError
from config import settings
from monitoring.db import get_connection
from monitoring.managers import get_manager, list_managers
from bot import release_notes

logger = logging.getLogger(__name__)
_sending = False
_SCHEMA = '''CREATE TABLE IF NOT EXISTS bot_release_delivery (
 release_id TEXT NOT NULL, user_id INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('sent','skipped')), recorded_at TEXT NOT NULL,
 PRIMARY KEY(release_id,user_id)
)'''


def _connection():
    c = get_connection()
    try:
        c.execute(_SCHEMA)
        c.commit()
        return c
    except Exception:
        c.close()
        raise


def seen(release_id, uid):
    c = _connection()
    try:
        return c.execute('SELECT 1 FROM bot_release_delivery WHERE release_id=? AND user_id=?', (release_id, uid)).fetchone() is not None
    finally:
        c.close()


def record(release_id, uid, state):
    c = _connection()
    try:
        with c:
            c.execute('INSERT OR IGNORE INTO bot_release_delivery VALUES (?,?,?,?)',
                      (release_id, uid, state, datetime.now(timezone.utc).isoformat()))
    finally:
        c.close()


def baseline_current_release(uid):
    """Newly approved users get onboarding, not historical release notices."""
    release = release_notes.CURRENT_RELEASE
    if release:
        try:
            validate(release)
            record(release['id'], uid, 'skipped')
        except Exception as exc:
            logger.warning('Не удалось сохранить базовую версию обновлений пользователя %s (%s)', uid, type(exc).__name__)


def _profile(uid):
    from bot.menu import is_roman, allowed
    if is_roman(uid):
        return 'owner', allowed(uid) | {'menu', 'help', 'spravka'}
    manager = get_manager(uid)
    if not manager or manager['status'] != 'active':
        return None, set()
    from bot.manager_admin import _commands_for_manager
    return manager['position'], {c.command for c in _commands_for_manager(manager)}


def validate(release):
    if not isinstance(release, dict) or not isinstance(release.get('id'), str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}-[a-z0-9-]{1,60}', release.get('id', '')):
        raise ValueError('Нужен уникальный ID пользовательского обновления')
    changes = release.get('changes')
    if not isinstance(changes, list) or not 1 <= len(changes) <= 5:
        raise ValueError('В обновлении должно быть от 1 до 5 коротких изменений')
    for change in changes:
        if not isinstance(change, dict):
            raise ValueError('Неверное описание обновления')
        for field in ('roles', 'commands'):
            if not isinstance(change.get(field), list) or not change[field] or any(not isinstance(v, str) or not v for v in change[field]):
                raise ValueError('У каждого изменения должны быть роли и команды доступа')
        if not isinstance(change.get('text'), str) or not 1 <= len(change['text'].strip()) <= 500:
            raise ValueError('Описание изменения должно быть коротким')


def text_for(uid, release):
    role, commands = _profile(uid)
    if not role:
        return None
    notes = [c['text'].strip() for c in release['changes']
             if role in c['roles'] and commands.intersection(c['commands'])]
    if not notes:
        return None
    return 'Что нового в боте\n\n' + '\n\n'.join('• ' + text for text in dict.fromkeys(notes))


async def send_current_release(bot):
    global _sending
    if _sending:
        return
    release = release_notes.CURRENT_RELEASE
    if not release:
        return
    try:
        validate(release)
    except ValueError:
        logger.exception('Некорректное описание обновления; уведомления не отправлены')
        return
    _sending = True
    try:
        uids = {m['telegram_user_id'] for m in list_managers() if m['status'] == 'active'}
        if settings.ROMAN_TELEGRAM_ID:
            uids.add(int(settings.ROMAN_TELEGRAM_ID))
        from bot.menu import allowed, reply_keyboard, remember_keyboard
        for uid in sorted(uids):
            if seen(release['id'], uid):
                continue
            text = text_for(uid, release)
            if not text:
                record(release['id'], uid, 'skipped')
                continue
            for attempt in range(3):
                # A permission or role may change while a network retry waits.
                text = text_for(uid, release)
                if not text:
                    record(release['id'], uid, 'skipped')
                    break
                try:
                    kwargs = {'reply_markup': reply_keyboard(uid)} if allowed(uid) else {}
                    await bot.send_message(chat_id=uid, text=text, parse_mode=None, **kwargs)
                except NetworkError:
                    if attempt < 2:
                        await asyncio.sleep(attempt + 1)
                        continue
                    logger.warning('Не доставлено обновление %s пользователю %s: сеть', release['id'], uid)
                except Exception as exc:
                    logger.warning('Не доставлено обновление %s пользователю %s (%s)', release['id'], uid, type(exc).__name__)
                else:
                    record(release['id'], uid, 'sent')
                    if kwargs:
                        remember_keyboard(uid)
                break
    finally:
        _sending = False
