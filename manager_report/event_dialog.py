"""Пошаговое заполнение мероприятий; черновик хранится в состоянии диалога."""
import re
from datetime import datetime

from manager_report.questions import bounded

FIELDS = ('date', 'title', 'participants', 'comment')


def event_date(text, report):
    value = text.strip().rstrip('.')
    match = re.fullmatch(r'(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?', value)
    if not match:
        raise ValueError('Пришли дату, например 25.11 или 25.11.2026.')
    day, month, year = match.groups()
    try:
        result = datetime(int(year or report['month'][:4]), int(month), int(day)).date().isoformat()
    except ValueError:
        raise ValueError('Такой даты нет в календаре. Проверь день и месяц.') from None
    if result[:7] != report['month']:
        raise ValueError('Нужна дата из отчетного месяца ' + report['month'] + '.')
    if result not in report['model']['days']:
        raise ValueError('На эту дату нет дневных данных НИМБа. Проверь дату.')
    return result


def prompt(draft):
    item = draft.setdefault('item', {})
    items = draft.setdefault('items', [])
    if draft.get('review'):
        listing = '\n\n'.join(
            f"{i}. {e['date'][8:10]}.{e['date'][5:7]} — {e['title']}\n"
            f"Участники: {e['participants']}\n{e['comment']}"
            for i, e in enumerate(items, 1))
        return 'Проверь мероприятия:\n\n' + listing, [('Ещё мероприятие', 'add'), ('Готово', 'done'), ('Изменить последнее', 'back')]
    step = len(item)
    hints = [
        'Когда прошло мероприятие? Пришли дату, например 25.11. Год возьму из отчёта.',
        'Как называлось мероприятие? Например: «День рождения спота».',
        'Кто участвовал? Например: «Гости и команда», «Сотрудники Яндекса» или «30 гостей». Точное число необязательно.',
        'Как прошло? Что сработало и что улучшить в следующий раз? До 220 символов. Выручку, чеки и средний чек возьму из НИМБа — переписывать их не нужно.',
    ]
    actions = [('Назад', 'back')] if step or items else []
    if not items and not item:
        actions.append(('Мероприятий не было', 'none'))
    return f'Мероприятие {len(items)+1} · {step+1}/4\n\n' + hints[step], actions


def accept(draft, text, report):
    """Изменяет только переданный черновик; True означает готовность сохранить."""
    item = draft.setdefault('item', {})
    items = draft.setdefault('items', [])
    command = text.strip().lower()
    if command == 'назад':
        if item:
            item.pop(next(reversed(item)))
        elif items:
            draft['item'] = items.pop()
            draft['item'].pop('comment')
        draft.pop('review', None)
        return False
    if draft.get('review'):
        if command == 'готово':
            return True
        if command in ('ещё мероприятие', 'еще мероприятие'):
            draft.pop('review', None)
            return False
        raise ValueError('Выбери «Ещё мероприятие», «Готово» или «Изменить последнее».')
    if command == 'нет мероприятий' and not items and not item:
        return True
    field = FIELDS[len(item)]
    if field == 'date':
        value = event_date(text, report)
    else:
        value = bounded(text, {'title': 80, 'participants': 80, 'comment': 220}[field],
                        {'title': 'Название', 'participants': 'Участники', 'comment': 'Итог'}[field])
    if field == 'title' and any(e['date'] == item['date'] and e['title'].casefold() == value.casefold() for e in items):
        raise ValueError('Это мероприятие уже добавлено. Укажи другое название или вернись к дате.')
    item[field] = value
    if field == 'comment':
        items.append(dict(item))
        draft['item'] = {}
        draft['review'] = True
    return False
