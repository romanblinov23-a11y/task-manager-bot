import pytest
from manager_report.questions import payroll_question, parse_answer


@pytest.mark.parametrize('fot,expected', [(100000, 'больше'), (150000, 'меньше')])
def test_question_shows_both_totals_breakdown_and_direction(fot, expected):
    model = {'fot': fot, 'payroll_rows': [
        {'label': 'Часы', 'amount': 120000},
        {'label': 'Удержания', 'amount': -5000},
        {'label': 'НДФЛ', 'amount': 9239.94},
    ]}
    text = payroll_question(model)
    assert '124 239,94 ₽' in text
    assert 'Расшифровка ' + expected in text
    assert '• Удержания: -5 000,00 ₽' in text
    assert 'НДФЛ управляющего' in text
    assert 'Причина пока не установлена' in text
    assert parse_answer({'kind': 'payroll_note'}, 'Причина пока не установлена. Нужна сверка начислений с ФОТ в P&L', {})
