import copy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from revenue.surfcoffee_client import SurfCoffeeClient, REPORT_CLOSING_STAGES
from manager_report import service

MONTH = '2026-11'


def response(stages=None, period=MONTH, status='in_progress'):
    return {'success': True, 'data': {'closing': {'id': 42, 'period': period, 'status': status},
            'stages': stages if stages is not None else {key: 'approved' for key, _ in REPORT_CLOSING_STAGES}}}


def client_for(body=None, closed=False):
    client = SurfCoffeeClient.__new__(SurfCoffeeClient)
    client.get_month_admission = Mock(return_value={'month': MONTH, 'closed': closed})
    client._with_retry = lambda fn: fn()
    r = SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)
    client._client = SimpleNamespace(get=Mock(return_value=r))
    return client


def test_five_stages_permit_report_without_changing_closed_status():
    client = client_for(response())
    result = client.get_report_admission('okko', MONTH)
    assert result['report_allowed'] is True and result['closed'] is False
    assert result['basis'] == 'first_five_stages'
    assert len(result['required_stages']) == 5
    assert client._client.get.call_args.kwargs['params'] == {'check_completion_screen': 0}


def test_closed_historical_month_does_not_need_current_closing_steps():
    client = client_for(closed=True)
    assert client.get_report_admission('okko', MONTH)['report_allowed'] is True
    client._client.get.assert_not_called()


@pytest.mark.parametrize('bad_status', ['pending', 'in_progress', 'failed', 'error', 'unknown'])
@pytest.mark.parametrize('position', range(5))
def test_every_first_stage_is_required(position, bad_status):
    body = response()
    body['data']['stages'][REPORT_CLOSING_STAGES[position][0]] = bad_status
    result = client_for(body).get_report_admission('okko', MONTH)
    assert result['report_allowed'] is False
    assert result['required_stages'][position]['completed'] is False


def test_completed_fifth_stage_awaiting_next_button_is_sufficient():
    body = response()
    body['data']['stages'][REPORT_CLOSING_STAGES[4][0]] = 'completed'
    body['data']['stages'].update(kpi_approval='pending', dividends_distribution='pending', finish_closing='pending')
    assert client_for(body).get_report_admission('okko', MONTH)['report_allowed'] is True


def test_later_stages_cannot_replace_missing_early_stage():
    body = response()
    body['data']['stages']['documents_relevance'] = 'pending'
    body['data']['stages'].update(kpi_approval='approved', dividends_distribution='approved', finish_closing='approved')
    assert client_for(body).get_report_admission('okko', MONTH)['report_allowed'] is False


@pytest.mark.parametrize('status', ['resetting', 'reset', 'failed', 'unavailable', 'not_available', 'ready', 'unknown'])
def test_reset_or_error_cannot_reuse_old_successful_stages(status):
    assert client_for(response(status=status)).get_report_admission('okko', MONTH)['report_allowed'] is False


def test_steps_for_another_month_do_not_admit_report():
    with pytest.raises(RuntimeError, match='месяцу'):
        client_for(response(period='2026-10')).get_report_admission('okko', MONTH)


@pytest.mark.parametrize('body', [None, {}, {'success': False}, {'success': True, 'data': {}},
    response(stages={}), response(stages={key: True for key, _ in REPORT_CLOSING_STAGES})])
def test_unknown_or_malformed_status_never_admits(body):
    with pytest.raises(RuntimeError):
        client_for(body).get_report_admission('okko', MONTH)


def test_gate_is_before_financial_collection_and_lists_missing_steps(monkeypatch):
    class Client:
        def __init__(self, *args): pass
        def login(self): pass
        def get_report_admission(self, *args):
            return {'report_allowed': False, 'required_stages': [
                {'title': title, 'completed': i != 3} for i, (_, title) in enumerate(REPORT_CLOSING_STAGES)]}
        def get_pnl_year(self, *args): pytest.fail('Financial data must not be loaded before admission')
        def close(self): pass
    monkeypatch.setattr(service, 'SurfCoffeeClient', Client)
    with pytest.raises(service.OpenMonthError, match='4. Проверка вознаграждений'):
        service.collect('okko', MONTH, None)


def test_five_completed_stages_reach_next_gate_without_full_closure(monkeypatch):
    class Client:
        def __init__(self, *args): pass
        def login(self): pass
        def get_report_admission(self, *args): return {'month': MONTH, 'closed': False, 'report_allowed': True}
        def close(self): pass
    monkeypatch.setattr(service, 'SurfCoffeeClient', Client)
    with pytest.raises(service.MissingPlansError):
        service.collect('okko', MONTH, None)


def test_error_in_later_stage_does_not_cancel_completed_first_five():
    body = response(status='error')
    body['data']['stages']['kpi_approval'] = 'failed'
    assert client_for(body).get_report_admission('okko', MONTH)['report_allowed'] is True
