"""Read the latest approved inventory in the selected month; never mutate documents."""
import calendar
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from revenue.surfcoffee_client import BASE_URL, SPOTS


class InventoryUnavailableError(ValueError):
    pass


def _get(client, route, params):
    response = client._with_retry(lambda: client._client.get(BASE_URL + '/api/v3/' + route, params=params))
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict) or body.get('success') is not True:
        raise InventoryUnavailableError('НИМБ не подтвердил получение инвентаризации.')
    return body.get('data')


def _identifier(value):
    if type(value) is not int or value <= 0:
        raise InventoryUnavailableError('НИМБ вернул неверный номер документа инвентаризации.')
    return value


def _registry_date(value):
    try:
        return datetime.strptime(value, '%d.%m.%Y').date()
    except (ValueError, TypeError):
        raise InventoryUnavailableError('Не удалось проверить дату инвентаризации.') from None


def _number(value):
    if isinstance(value, bool) or value is None:
        raise InventoryUnavailableError('В итогах инвентаризации отсутствует число.')
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise InventoryUnavailableError('В итогах инвентаризации неверное число.') from None
    if not result.is_finite():
        raise InventoryUnavailableError('В итогах инвентаризации неверное число.')
    return result


def fetch_inventory_report(client, spot_key, month):
    try:
        first = date.fromisoformat(month + '-01')
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    except (ValueError, TypeError):
        raise ValueError('Нужен месяц ГГГГ-ММ.') from None
    spot_id = SPOTS[spot_key]['id']
    client.switch_spot(spot_id)
    candidates = {}
    page, pages, total = 1, None, None
    while True:
        payload = {'page': page, 'per_page': 100, 'date_from': first.isoformat(), 'date_to': last.isoformat(),
                   'doc_type': ['inventory', 'inventory_new'], 'status': ['approved'],
                   'sort_by': 'date', 'order': 'desc'}
        response = client._with_retry(lambda: client._client.post(BASE_URL + '/api/v3/documents/list', json=payload))
        response.raise_for_status()
        body = response.json()
        data = body.get('data') if isinstance(body, dict) else None
        if not isinstance(body, dict) or body.get('success') is not True or not isinstance(data, dict):
            raise InventoryUnavailableError('Не удалось получить реестр инвентаризаций НИМБа.')
        rows, meta = data.get('data'), data.get('meta')
        if not isinstance(rows, list) or not isinstance(meta, dict):
            raise InventoryUnavailableError('НИМБ вернул неполный реестр инвентаризаций.')
        if any(type(meta.get(k)) is not int for k in ('current_page', 'pages', 'total', 'per_page')):
            raise InventoryUnavailableError('Не подтверждена полнота реестра инвентаризаций.')
        if meta['current_page'] != page or not 0 <= meta['pages'] <= 100 or meta['total'] < 0 or meta['per_page'] != 100:
            raise InventoryUnavailableError('Не подтверждена полнота реестра инвентаризаций.')
        if pages is not None and (pages != meta['pages'] or total != meta['total']):
            raise InventoryUnavailableError('Реестр изменился во время загрузки. Повтори получение данных.')
        pages, total = meta['pages'], meta['total']
        expected = min(100, max(0, total - (page - 1) * 100))
        if len(rows) != expected or pages != (total + 99) // 100 and not (total == 0 and pages == 1):
            raise InventoryUnavailableError('Реестр инвентаризаций загружен не полностью.')
        for row in rows:
            if not isinstance(row, dict) or row.get('spot_id') != spot_id:
                raise InventoryUnavailableError('Реестр вернул документ другого проекта.')
            if row.get('type') not in ('inventory', 'inventory_new'):
                raise InventoryUnavailableError('Реестр вернул неподходящий тип документа.')
            when = _registry_date(row.get('date'))
            if not first <= when <= last:
                raise InventoryUnavailableError('Реестр вернул инвентаризацию другого месяца.')
            if row.get('status') != 'approved':
                continue
            ident = _identifier(row.get('document_id'))
            candidate = {'id': ident, 'date': when, 'type': row['type']}
            if ident in candidates and candidates[ident] != candidate:
                raise InventoryUnavailableError('Противоречивые данные документа инвентаризации.')
            candidates[ident] = candidate
        if page >= pages:
            break
        page += 1
    if not candidates:
        raise InventoryUnavailableError('В отчетном месяце нет утвержденной инвентаризации. Утвердите документ в НИМБе или пришли Excel с итогами.')
    # Date is primary; increasing document ID breaks ties on the same calendar day.
    selected = max(candidates.values(), key=lambda row: (row['date'], row['id']))
    if selected['type'] != 'inventory_new':
        raise InventoryUnavailableError('Последняя утвержденная инвентаризация старого формата. Пришли ее итоги Excel; более ранний документ автоматически не подставляется.')
    doc = _get(client, 'documents/inventory/get', {'id': selected['id']})
    if not isinstance(doc, dict):
        raise InventoryUnavailableError('Не получен документ инвентаризации.')
    try:
        doc_date = datetime.strptime(doc['date'], '%Y-%m-%d %H:%M:%S').date()
    except (KeyError, ValueError, TypeError):
        raise InventoryUnavailableError('Не подтверждена дата выбранной инвентаризации.') from None
    if (doc.get('id') != selected['id'] or doc.get('spot_id') != spot_id or doc.get('status') != 'approved'
            or doc_date != selected['date'] or not first <= doc_date <= last):
        raise InventoryUnavailableError('Не подтверждены проект, дата или утверждение инвентаризации.')
    rows = _get(client, 'documents/inventory/stage/result', {'inventory_id': selected['id']})
    if not isinstance(rows, list) or not rows:
        raise InventoryUnavailableError('В утвержденной инвентаризации не получены построчные итоги. Пустой результат не принимается за нулевое расхождение.')
    positions, codes = [], set()
    for row in rows:
        if not isinstance(row, dict) or row.get('status') != 'actual' or row.get('have_drafts') is not False:
            raise InventoryUnavailableError('В итогах есть неактуальные строки или черновики. Проверь сохранение инвентаризации.')
        code, name = row.get('nomenclature_id'), row.get('name')
        if not isinstance(code, str) or not code or code in codes or not isinstance(name, str) or not name.strip():
            raise InventoryUnavailableError('В итогах отсутствуют или повторяются позиции.')
        codes.add(code)
        book, fact = _number(row.get('accounting_quantity')), _number(row.get('value'))
        diff, amount = _number(row.get('quantity_difference')), _number(row.get('amount_difference'))
        if abs((fact - book) - diff) > Decimal('0.001'):
            raise InventoryUnavailableError('Не сходятся количества в итогах инвентаризации.')
        positions.append({'code': code, 'name': name, 'book_qty': float(book), 'fact_qty': float(fact),
                          'diff_qty': float(diff), 'diff_sum': float(amount)})
    # Do not freeze a document that was changed or unapproved while it was read.
    after = _get(client, 'documents/inventory/get', {'id': selected['id']})
    stable = ('id', 'spot_id', 'date', 'status', 'updated_at', 'closed_at')
    if not isinstance(after, dict) or any(after.get(key) != doc.get(key) for key in stable):
        raise InventoryUnavailableError('Инвентаризация изменилась во время загрузки. Повтори получение данных.')
    amounts = [_number(row['diff_sum']) for row in positions]
    money = lambda value: float(value.quantize(Decimal('0.01')))
    return {'source': 'nimba', 'spot_key': spot_key, 'month': month,
            'document_id': doc['id'], 'document_number': str(doc.get('number') or doc['id']),
            'document_date': doc_date.isoformat(), 'status': 'approved', 'positions': positions,
            'totals': {'surplus_total': money(sum((a for a in amounts if a > 0), Decimal(0))),
                       'shortage_total': money(sum((a for a in amounts if a < 0), Decimal(0))),
                       'net_total': money(sum(amounts, Decimal(0)))}}
