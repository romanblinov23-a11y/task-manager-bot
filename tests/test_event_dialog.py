import pytest
from manager_report.event_dialog import accept, prompt, event_date
from manager_report.questions import parse_answer


@pytest.fixture
def report():
    return {'month': '2026-11', 'model': {'days': {'2026-11-25': {}}}}


def test_event_review_add_back_and_finish(report):
    draft = {}
    prompt(draft)
    for value in ('25.11', 'ДР спота', 'Гости и команда', 'Подарков не хватило. Повторим с большим запасом.'):
        assert not accept(draft, value, report)
    assert 'Гости и команда' in prompt(draft)[0]
    assert accept(draft, 'готово', report)
    assert not accept(draft, 'назад', report)
    assert 'comment' not in draft['item']
    assert not accept(draft, 'Исправленный итог', report)
    assert not accept(draft, 'ещё мероприятие', report)
    assert len(draft['items']) == 1
    assert not accept(draft, 'назад', report)
    assert draft['item']['title'] == 'ДР спота'


def test_none_and_invalid_date(report):
    assert accept({}, 'нет мероприятий', report)
    with pytest.raises(ValueError, match='календаре'):
        event_date('31.11', report)
    with pytest.raises(ValueError, match='отчетного месяца'):
        event_date('25.10', report)
    assert event_date('25.11.2026.', report) == '2026-11-25'


def test_legacy_screenshot_format(report):
    result = parse_answer({'kind': 'events'}, 'ДР спота: 25.11.2026 | ДР спота | Спот и гости | Повторим.', report)
    assert result[0]['participants'] == 'Спот и гости'
