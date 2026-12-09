import copy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from revenue.inventory import fetch_inventory_report, InventoryUnavailableError
from fp_report.inventory import positions_from_snapshot, summarize


def row(ident=696, when='30.11.2026', status='approved', spot=392, kind='inventory_new'):
    return {'document_id': ident, 'date': when, 'status': status, 'spot_id': spot, 'type': kind}


def position(code='coffee', amount=-6000):
    return {'nomenclature_id': code, 'name': 'Кофе', 'value': 9.0, 'accounting_quantity': 10.0,
            'quantity_difference': -1.0, 'amount_difference': amount, 'status': 'actual', 'have_drafts': False}


def client(registry=None, positions=None, document=None):
    registry = registry if registry is not None else [row()]
    document = document or {'id': 696, 'number': '696', 'spot_id': 392, 'status': 'approved',
                           'date': '2026-11-30 23:59:59', 'updated_at': '2026-12-08 08:30:01'}
    positions = [position()] if positions is None else positions
    def response(data):return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'success': True, 'data': data})
    def post(url, json):
        page = json['page']; start = (page - 1) * 100
        return response({'data': registry[start:start + 100], 'meta': {
            'total': len(registry), 'current_page': page, 'pages': max(1, (len(registry) + 99) // 100), 'per_page': 100}})
    def get(url, params):return response(positions if url.endswith('/stage/result') else copy.deepcopy(document))
    http = SimpleNamespace(post=Mock(side_effect=post), get=Mock(side_effect=get))
    return SimpleNamespace(_client=http, switch_spot=Mock(), _with_retry=lambda fn: fn())


def test_latest_approved_inside_month_not_latest_draft_or_deleted():
    c = client([row(610, '05.11.2026'), row(696, '30.11.2026'), row(700, '30.11.2026', 'pending'), row(710, '30.11.2026', 'deleted')])
    result = fetch_inventory_report(c, 'park_gorkogo', '2026-11')
    assert result['document_id'] == 696 and result['document_date'] == '2026-11-30'
    assert result['totals']['shortage_total'] == -6000
    assert c._client.post.call_args.kwargs['json']['date_to'] == '2026-11-30'
    assert c._client.post.call_args.kwargs['json']['status'] == ['approved']
    assert all('/create' not in call.args[0] and '/approve' not in call.args[0] for call in c._client.get.call_args_list)


def test_last_approved_may_be_in_middle_of_month():
    doc = {'id': 696, 'number': '696', 'date': '2026-11-19 20:00:00', 'spot_id': 392, 'status': 'approved'}
    result = fetch_inventory_report(client([row(696, '19.11.2026')], document=doc), 'park_gorkogo', '2026-11')
    assert result['document_date'] == '2026-11-19'


def test_same_day_tie_uses_newer_document_id():
    result = fetch_inventory_report(client([row(695), row(696)]), 'park_gorkogo', '2026-11')
    assert result['document_id'] == 696


def test_complete_pagination_finds_last_approved_document():
    records = [row(i, '01.11.2026') for i in range(1, 101)] + [row(696)]
    c = client(records)
    assert fetch_inventory_report(c, 'park_gorkogo', '2026-11')['document_id'] == 696
    assert c._client.post.call_count == 2


@pytest.mark.parametrize('records', [[], [row(status='pending')], [row(status='deleted')]])
def test_no_approved_document_is_not_a_zero_inventory(records):
    with pytest.raises(InventoryUnavailableError, match='нет утвержденной'):
        fetch_inventory_report(client(records), 'park_gorkogo', '2026-11')


@pytest.mark.parametrize('bad', [row(when='01.12.2026'), row(when='31.10.2026'), row(spot=71)])
def test_wrong_period_or_spot_is_rejected(bad):
    with pytest.raises(InventoryUnavailableError):
        fetch_inventory_report(client([bad]), 'park_gorkogo', '2026-11')


@pytest.mark.parametrize('field,value', [('spot_id', 71), ('status', 'pending'), ('date', '2026-10-30 23:59:59'), ('id', 695)])
def test_document_identity_date_and_approval_are_checked(field, value):
    doc = {'id': 696, 'date': '2026-11-30 23:59:59', 'spot_id': 392, 'status': 'approved'}
    doc[field] = value
    with pytest.raises(InventoryUnavailableError):
        fetch_inventory_report(client(document=doc), 'park_gorkogo', '2026-11')


@pytest.mark.parametrize('field,value', [('amount_difference', None), ('amount_difference', 'nan'),
    ('value', None), ('accounting_quantity', None), ('quantity_difference', 2),
    ('have_drafts', True), ('status', 'deleted'), ('status', 'recalc')])
def test_incomplete_or_unsaved_rows_do_not_enter_totals(field, value):
    item = position();item[field] = value
    with pytest.raises(InventoryUnavailableError):
        fetch_inventory_report(client(positions=[item]), 'park_gorkogo', '2026-11')


def test_empty_and_duplicate_positions_rejected():
    for items in ([], [position(), position()]):
        with pytest.raises(InventoryUnavailableError):
            fetch_inventory_report(client(positions=items), 'park_gorkogo', '2026-11')


def test_document_changed_during_read_is_not_frozen():
    c = client();original = c._client.get.side_effect;count = 0
    def changing(url, params):
        nonlocal count
        result = original(url, params)
        if url.endswith('/get'):
            count += 1
            if count == 2:
                data = result.json()['data'];data['status'] = 'pending'
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'success': True, 'data': data})
        return result
    c._client.get.side_effect = changing
    with pytest.raises(InventoryUnavailableError, match='изменилась'):
        fetch_inventory_report(c, 'park_gorkogo', '2026-11')


def test_latest_legacy_document_does_not_fall_back_to_earlier_new_inventory():
    with pytest.raises(InventoryUnavailableError, match='старого формата'):
        fetch_inventory_report(client([row(696), row(697, kind='inventory')]), 'park_gorkogo', '2026-11')


def test_signed_totals_and_analysis_match_frozen_rows():
    source = fetch_inventory_report(client(positions=[position(), position('milk', 1500)]), 'park_gorkogo', '2026-11')
    stored = positions_from_snapshot(source, 'park_gorkogo', '2026-11')
    summary = summarize(stored)
    assert summary['shortage_total'] == source['totals']['shortage_total'] == -6000
    assert summary['surplus_total'] == source['totals']['surplus_total'] == 1500
    assert summary['net_total'] == source['totals']['net_total'] == -4500
    assert summary['explained'][0].code == 'coffee'
    with pytest.raises(ValueError):positions_from_snapshot(source, 'okko', '2026-11')
    with pytest.raises(ValueError):positions_from_snapshot(source, 'park_gorkogo', '2026-10')


def test_partial_registry_response_is_rejected():
    c = client()
    c._client.post.side_effect = None
    c._client.post.return_value = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
        'success': True, 'data': {'data': [row()], 'meta': {'total': 10, 'pages': 1, 'current_page': 1, 'per_page': 100}}})
    with pytest.raises(InventoryUnavailableError, match='не полностью'):
        fetch_inventory_report(c, 'park_gorkogo', '2026-11')


def test_frozen_empty_inventory_never_turns_into_zero_totals():
    with pytest.raises(ValueError, match='пустые данные'):
        positions_from_snapshot({'source': 'nimba', 'status': 'approved', 'spot_key': 'park_gorkogo',
                                 'month': '2026-11', 'positions': []}, 'park_gorkogo', '2026-11')
