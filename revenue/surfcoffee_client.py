"""
Клиент для работы с внутренним API Surf Coffee (surfis.surfcoffee.ru).

Перенесено из отдельного бота "Аналитик Иван" (~/Documents/ivan-analyst-bot)
почти без изменений — это уже рабочий, проверенный код.

Логика:
- Логинимся один раз, получаем JWT-токен и кладём его в заголовок Authorization
- Переключаемся между точками через GET /user/changeSpot?spot_id=...
- Получаем дневные/месячные данные через POST /dashboard/v2/get

ВАЖНО: это неофициальный API, найденный через анализ браузерных запросов.
Если Surf Coffee изменит структуру своего сайта, эндпоинты могут перестать работать.

Синхронный клиент (обычный httpx.Client, не async) — вызывающий код в
bot/revenue_flow.py и джобы в main.py оборачивают обращения к нему в
asyncio.to_thread, чтобы не блокировать event loop бота.
"""

import time

import httpx
import logging
from datetime import date
from dataclasses import dataclass

logger = logging.getLogger("revenue.surfcoffee_client")

BASE_URL = "https://surfis.surfcoffee.ru"
LOGIN_URL = f"{BASE_URL}/api/web/v1/login"
CHANGE_SPOT_URL = f"{BASE_URL}/api/v3/user/changeSpot"
DASHBOARD_V2_URL = f"{BASE_URL}/api/v3/dashboard/v2/get"
PNL_URL = f"{BASE_URL}/api/v3/reports/pnl/get"
MANAGER_REPORT_URL = f"{BASE_URL}/api/v3/reports/manager/reports"
MANAGER_GUESTS_URL = f"{BASE_URL}/api/v3/reports/manager/guests"
AWARDS_SHIFTS_URL = f"{BASE_URL}/api/v3/awards/new/shifts/get"
TEAM_URL = f"{BASE_URL}/api/v3/spot/team/get"
STAFF_NORM_URL = f"{BASE_URL}/api/v3/spot/staff_norm"
TIMETABLE_URL = f"{BASE_URL}/api/web/v1/timetable/list"

# Известные точки сети (ключ -> spot_id Surf Coffee). Ключи внутренние, к
# именам рынков в monitoring.markets не привязаны — "yandex" здесь и
# рынок "Yandex" там совпадают по смыслу, но это разные ID-пространства.
SPOTS = {
    "yandex": {"id": 71, "title": "Surf Coffee x Yandex"},
    "okko": {"id": 97, "title": "Surf Coffee x OKKO"},
    "park_gorkogo": {"id": 392, "title": "Surf Coffee x Park Gorkogo"},
}


# Порядок проверен по разделу НИМБа «Закрытие месяца», а не по порядку JSON.
REPORT_CLOSING_STAGES = (
    ('documents_relevance', 'Проверка готовности к закрытию'),
    ('reconciliation', 'Проверка взаиморасчетов'),
    ('cash_flow_update', 'Обновление и проверка ОДДС'),
    ('rewards_with_holdings', 'Проверка вознаграждений и удержаний'),
    ('preclose_reliability_index', 'Проверка удержаний IIKO и достоверности учета'),
)


@dataclass
class DayData:
    """Данные по одному дню из таблицы 'Анализ продаж'."""
    date: date
    plan_revenue: float
    fact_revenue: float
    percent: float  # отклонение факт/план, %
    nonfisc_revenue: float
    count_fact: int | None = None
    average_fact: float | None = None


@dataclass
class MonthSummary:
    """Агрегат по месяцу (из results)."""
    plan_sum: float
    fact_sum: float
    percent: float
    nonfisc_sum: float
    receipts_count_plan: int
    receipts_count_fact: int
    receipts_average_plan: float
    receipts_average_fact: float


class SurfCoffeeClient:
    def __init__(self, email: str, password: str):
        self.email = email
        self.password = password
        self._client = httpx.Client(
            base_url=BASE_URL,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0 (compatible; EniseyRevenueModule/1.0)",
            },
            timeout=30.0,
        )
        self._logged_in = False

    def _with_retry(self, fn) -> httpx.Response:
        """
        Вызывает fn() (lambda без аргументов, возвращающая httpx.Response).
        При 5xx повторяет до 3 раз с паузами 5с и 15с.
        4xx и успешные ответы возвращаются сразу.
        """
        delays = [5, 15]
        for attempt, delay in enumerate(delays, start=1):
            resp = fn()
            if resp.status_code < 500:
                return resp
            logger.warning(
                "Surf Coffee API вернул %s, повтор через %dс (попытка %d/3)",
                resp.status_code, delay, attempt,
            )
            time.sleep(delay)
        # Последняя попытка — не перехватываем, пусть raise_for_status сам сообщит об ошибке
        return fn()

    def login(self) -> None:
        """Логинимся и сохраняем JWT-токен для дальнейших запросов."""
        logger.info("Логинимся в Surf Coffee как %s", self.email)
        resp = self._with_retry(
            lambda: self._client.post(LOGIN_URL, json={"email": self.email, "password": self.password})
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("success", True):
            raise RuntimeError(f"Login failed: {data}")

        token = data["data"]["token"]
        # Все последующие запросы должны нести этот токен в заголовке Authorization
        self._client.headers["Authorization"] = f"Bearer {token}"

        self._logged_in = True
        logger.info("Успешный логин, токен сохранён")

    def _ensure_login(self) -> None:
        if not self._logged_in:
            self.login()

    def switch_spot(self, spot_id: int) -> None:
        """Переключает активную точку в текущей сессии."""
        self._ensure_login()
        resp = self._with_retry(lambda: self._client.get(CHANGE_SPOT_URL, params={"spot_id": spot_id}))
        resp.raise_for_status()
        if resp.json().get("success") is not True:
            raise RuntimeError("НИМБ не подтвердил переключение точки")
        logger.info("Переключились на spot_id=%s", spot_id)

    def get_month_raw(self, month: str) -> dict:
        """
        Возвращает сырой JSON по месяцу для ТЕКУЩЕЙ активной точки.
        month в формате 'YYYY-MM', например '2026-06'.
        Перед вызовом обязательно сделать switch_spot().
        """
        self._ensure_login()
        resp = self._with_retry(lambda: self._client.post(DASHBOARD_V2_URL, json={"month": month}))
        resp.raise_for_status()
        data = resp.json()
        if not data.get("success"):
            raise RuntimeError(f"dashboard/v2/get failed: {data}")
        return data["data"]

    def get_month_days(self, spot_key: str, month: str) -> list[DayData]:
        """
        Возвращает список DayData по точке spot_key за месяц month.
        spot_key — один из ключей SPOTS ('yandex', 'okko', 'park_gorkogo').
        Дни с нулевой фактической выручкой и датой в будущем отбрасываются.
        """
        spot_id = SPOTS[spot_key]["id"]
        self.switch_spot(spot_id)
        raw = self.get_month_raw(month)

        revenue_table = raw["table"]["revenue"]["data"]  # [{date, planning_revenue, fact_revenue, percent, ...}]
        by_period = raw["by_period"]["data"]  # {average: [...], count: [...], revenue: [...]}
        period_dates = raw["by_period"]["period"]  # ["01.06.2026", ...]

        # индекс дата(строка) -> позиция в массивах by_period
        date_to_idx = {d: i for i, d in enumerate(period_dates)}

        today = date.today()
        days: list[DayData] = []

        for row in revenue_table:
            # row["date"] выглядит как "2026-06-01 00:00:00"
            row_date = date.fromisoformat(row["date"].split(" ")[0])
            if row_date > today:
                continue  # будущий день, данных ещё нет

            date_str_short = row_date.strftime("%d.%m.%Y")
            idx = date_to_idx.get(date_str_short)

            count_fact = None
            average_fact = None
            if idx is not None:
                count_fact = by_period["count"][idx]
                average_fact = by_period["average"][idx]

            days.append(
                DayData(
                    date=row_date,
                    plan_revenue=row.get("planning_revenue", 0) or 0,
                    fact_revenue=row.get("fact_revenue", 0) or 0,
                    percent=row.get("percent", 0) or 0,
                    nonfisc_revenue=row.get("nonfiscRevenue", 0) or 0,
                    count_fact=count_fact,
                    average_fact=average_fact,
                )
            )

        return days

    def get_month_summary(self, spot_key: str, month: str) -> MonthSummary:
        """Возвращает агрегированную сводку (results) по точке за месяц."""
        spot_id = SPOTS[spot_key]["id"]
        self.switch_spot(spot_id)
        raw = self.get_month_raw(month)

        revenue_results = raw["table"]["revenue"]["results"]
        receipts_results = raw["table"]["receipts"]["results"]

        return MonthSummary(
            plan_sum=revenue_results.get("plan_sum", 0),
            fact_sum=revenue_results.get("fact_sum", 0),
            percent=revenue_results.get("percent", 0),
            nonfisc_sum=revenue_results.get("nonfisc_sum", 0),
            receipts_count_plan=receipts_results.get("count_plan", 0),
            receipts_count_fact=receipts_results.get("count_fact", 0),
            receipts_average_plan=receipts_results.get("average_plan", 0),
            receipts_average_fact=receipts_results.get("average_fact", 0),
        )

    def get_pnl_year(self, spot_key: str, year: int) -> dict:
        """
        Возвращает сырой JSON P&L по точке за год.
        year — целое число, например 2026.
        """
        spot_id = SPOTS[spot_key]["id"]
        self.switch_spot(spot_id)
        resp = self._with_retry(
            lambda: self._client.post(PNL_URL, json={"period": str(year)})
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("success"):
            raise RuntimeError(f"reports/pnl/get failed: {data}")
        return data["data"]

    def get_manager_report(self, spot_key: str, month: str) -> dict:
        """
        Отчёт управляющего (вкладки «Финансовый результат», «Выручка и затраты»,
        «Финансовая деятельность») по точке за месяц. month — 'YYYY-MM'.
        Месяц передаётся параметром date; сервер может вернуть другой период
        (тогда в actual_date не тот месяц), поэтому ответ сверяется и запрос
        повторяется. Гостевой поток — отдельный endpoint, здесь не входит.
        """
        spot_id = SPOTS[spot_key]["id"]
        self.switch_spot(spot_id)
        expected = date.fromisoformat(f"{month}-01").strftime("%d.%m.%Y")
        actual = None
        for _ in range(2):
            resp = self._with_retry(
                lambda: self._client.get(MANAGER_REPORT_URL, params={"date": month})
            )
            resp.raise_for_status()
            data = resp.json()
            if not data.get("success"):
                raise RuntimeError(f"reports/manager/reports failed: {data}")
            actual = data["data"].get("actual_date")
            if actual == expected:
                return data["data"]
        raise RuntimeError(f"reports/manager/reports вернул период {actual}, ожидали {expected}")

    def get_guests_report(self, spot_key: str, month: str) -> dict:
        """
        Вкладка «Гостевой поток» отчёта управляющего по точке за месяц (YYYY-MM).
        Месяц передаётся параметром date. В ответе нет actual_date, поэтому период
        проверяется по наличию первого дня запрошенного месяца (YYYY-MM-01);
        при отсутствии запрос повторяется один раз.
        """
        spot_id = SPOTS[spot_key]["id"]
        self.switch_spot(spot_id)
        marker = f"{month}-01"
        for _ in range(2):
            resp = self._with_retry(
                lambda: self._client.get(MANAGER_GUESTS_URL, params={"date": month})
            )
            resp.raise_for_status()
            if marker in resp.text:
                data = resp.json()
                if not data.get("success"):
                    raise RuntimeError(f"reports/manager/guests failed: {data}")
                return data["data"]
        raise RuntimeError(f"reports/manager/guests не вернул период {month} (нет даты {marker})")

    def get_awards_shifts(self, spot_key: str, month: str) -> dict:
        """Вознаграждения за смены по сотрудникам за месяц (YYYY-MM). Период сверяется по period.date."""
        self.switch_spot(SPOTS[spot_key]["id"])
        resp = self._with_retry(lambda: self._client.get(AWARDS_SHIFTS_URL, params={"date": month}))
        resp.raise_for_status()
        data = resp.json()
        if not data.get("success"):
            raise RuntimeError(f"awards/new/shifts/get failed: {data}")
        period = (data["data"].get("period") or {}).get("date")
        if period != f"{month}-01":
            raise RuntimeError(f"awards/new/shifts/get вернул период {period}, ожидали {month}-01")
        return data["data"]

    def get_team(self, spot_key: str) -> dict:
        """Действующие сотрудники точки (все страницы)."""
        self.switch_spot(SPOTS[spot_key]["id"])
        employees: list = []
        page = 1
        while True:
            body = {"page": page, "per_page": 50, "job_title_id": [], "dismissed": "actual"}
            resp = self._with_retry(lambda: self._client.post(TEAM_URL, json=body))
            resp.raise_for_status()
            data = resp.json()["data"]
            employees.extend(data["employees"])
            if page >= data["meta"]["last_page"]:
                break
            page += 1
        return {"employees": employees}

    def get_staff_norm(self, spot_key: str) -> dict:
        """Штатная норма и фактическая численность точки."""
        self.switch_spot(SPOTS[spot_key]["id"])
        resp = self._with_retry(lambda: self._client.get(STAFF_NORM_URL))
        resp.raise_for_status()
        data = resp.json()
        if not data.get("success"):
            raise RuntimeError(f"spot/staff_norm failed: {data}")
        return data["data"]

    def get_timetable(self, spot_key: str, month: str) -> dict:
        """График смен за месяц (YYYY-MM). Период проверяется по наличию первого дня месяца в results.dates."""
        self.switch_spot(SPOTS[spot_key]["id"])
        resp = self._with_retry(lambda: self._client.post(TIMETABLE_URL, json={"date": month}))
        resp.raise_for_status()
        data = resp.json()
        if not data.get("success"):
            raise RuntimeError(f"timetable/list failed: {data}")
        first_day = date.fromisoformat(f"{month}-01").strftime("%d.%m.%Y")
        dates = data["data"].get("results", {}).get("dates", [])
        if not any(first_day in d for d in dates):
            raise RuntimeError(f"timetable/list не вернул период {month} (нет {first_day})")
        return data["data"]

    def close(self):
        self._client.close()

    def get_inventory_report(self, spot_key: str, month: str) -> dict:
        """Последняя утвержденная инвентаризация из реестра за выбранный месяц."""
        from revenue.inventory import fetch_inventory_report
        return fetch_inventory_report(self, spot_key, month)

    def get_month_admission(self, spot_key: str, month: str) -> dict:
        """Явный статус закрытия. Отсутствующий/небулев статус — не разрешение."""
        self.switch_spot(SPOTS[spot_key]['id'])
        resp = self._with_retry(lambda: self._client.get(
            f'{BASE_URL}/api/v3/reports/pdr/get_months', params={'date': month}))
        resp.raise_for_status()
        body = resp.json()
        if body.get('success') is not True or not isinstance(body.get('data'), list):
            raise RuntimeError('Не получен статус закрытия месяца')
        rows = [row for row in body['data'] if row.get('month') == month]
        if len(rows) != 1 or type(rows[0].get('is_close')) is not bool:
            raise RuntimeError('Статус выбранного месяца неизвестен')
        return {'month': month, 'closed': rows[0]['is_close']}

    def get_report_admission(self, spot_key: str, month: str) -> dict:
        """Допуск к отчету: закрытый месяц либо первые пять завершенных этапов.

        Общий статус закрытия не меняется: его использует также дашборд.
        GET выполняется без показа/подтверждения экрана завершения закрытия.
        """
        admission = self.get_month_admission(spot_key, month)
        if admission['closed'] is True:
            return {**admission, 'report_allowed': True, 'basis': 'closed_month'}
        resp = self._with_retry(lambda: self._client.get(
            f'{BASE_URL}/api/v3/month-closing', params={'check_completion_screen': 0}))
        resp.raise_for_status()
        body = resp.json()
        data = body.get('data') if isinstance(body, dict) else None
        if not isinstance(body, dict) or body.get('success') is not True or not isinstance(data, dict):
            raise RuntimeError('Не получены этапы закрытия месяца')
        closing, stages = data.get('closing'), data.get('stages')
        if (not isinstance(closing, dict) or closing.get('period') != month
                or not isinstance(stages, dict) or not isinstance(closing.get('status'), str)):
            raise RuntimeError('Этапы закрытия не относятся к выбранному месяцу')
        if any(not isinstance(stages.get(key), str) for key, _ in REPORT_CLOSING_STAGES):
            raise RuntimeError('Получены неполные статусы первых пяти этапов')
        required = [{'code': key, 'title': title, 'status': stages[key],
                     'completed': stages[key] in ('approved', 'completed')}
                    for key, title in REPORT_CLOSING_STAGES]
        # Ошибка более позднего этапа не отменяет пройденные первые пять.
        # Сброс, недоступность и неизвестный статус не дают допуск по старым данным.
        blocked = closing['status'] not in ('in_progress', '1c-closing', 'completed', 'error')
        return {**admission, 'report_allowed': not blocked and all(r['completed'] for r in required),
                'basis': 'first_five_stages', 'closing_status': closing['status'],
                'closing_id': closing.get('id'), 'required_stages': required}

    def get_monthly_source(self, name: str, spot_key: str, month: str) -> dict:
        """Только проверенные маршруты чтения нового отчета управляющего."""
        routes = {
            'rating': 'manager_rating', 'payroll': 'awards/new/get',
            'bonuses': 'awards/new/bonus/get', 'bep': 'awards/new/bonus_bep/get',
            'contracts': 'awards/new/contract/get', 'other': 'awards/new/other/get',
            'holds': 'awards/new/other_hold/get', 'managers': 'awards/new/manager/get',
            'expense_plan': 'monthly_planning/expenses/get',
        }
        route = routes[name]
        self.switch_spot(SPOTS[spot_key]['id'])
        resp = self._with_retry(lambda: self._client.get(
            f'{BASE_URL}/api/v3/{route}', params={'date': month}))
        resp.raise_for_status()
        body = resp.json()
        if body.get('success') is not True or not isinstance(body.get('data'), dict):
            raise RuntimeError(f'Не получен источник {name}')
        data = body['data']
        period = data.get('period')
        actual = period.get('date', period.get('period')) if isinstance(period, dict) else period
        if isinstance(period, dict) and 'spot_id' in period and period['spot_id'] != SPOTS[spot_key]['id']:
            raise RuntimeError(f'Источник {name} относится к другой точке')
        if actual not in (month, month + '-01'):
            raise RuntimeError(f'Источник {name} вернул другой период')
        return data

    def get_distribution_year(self, spot_key: str, year: int) -> list:
        self.switch_spot(SPOTS[spot_key]['id'])
        resp = self._with_retry(lambda: self._client.get(
            f'{BASE_URL}/api/v3/reports/pdr/get', params={'date': str(year)}))
        resp.raise_for_status()
        body = resp.json()
        if body.get('success') is not True or not isinstance(body.get('data'), list):
            raise RuntimeError('Не получено распределение прибыли')
        if any(row.get('spot_id') != SPOTS[spot_key]['id'] for row in body['data']):
            raise RuntimeError('Распределение прибыли относится к другой точке')
        return body['data']

    def get_dividend_payments(self, spot_key: str, year: int) -> list:
        """Утвержденные операции «Дивиденды Партнерам», с датой операции, без реквизитов."""
        self.switch_spot(SPOTS[spot_key]['id'])
        response=self._with_retry(lambda:self._client.get(f'{BASE_URL}/api/v3/directories/money_transactions/cash_flow_articles'))
        response.raise_for_status();body=response.json()
        if body.get('success') is not True or not isinstance(body.get('data'),list):
            raise RuntimeError('Не получен справочник дивидендных операций')
        articles=[r['id'] for r in body['data'] if r.get('code')=='dividendy_partneram' and not r.get('deleted_at')]
        if len(articles)!=1:raise RuntimeError('Статья дивидендов не определена однозначно')
        article=articles[0];result=[];seen=set();page=1
        while True:
            payload={'page':page,'per_page':100,'dds_articles':[article],'status':[2],
                     'date_from':f'{year}-01-01','date_to':f'{year}-12-31'}
            response=self._with_retry(lambda:self._client.post(f'{BASE_URL}/api/v3/money_transactions/list',json=payload))
            response.raise_for_status();body=response.json()
            data=body.get('data') or {}
            if body.get('success') is not True or not isinstance(data,dict) or not isinstance(data.get('data'),list):
                raise RuntimeError('Не получен реестр дивидендных операций')
            for row in data['data']:
                if row.get('spot_id')!=SPOTS[spot_key]['id']:raise RuntimeError('Операция относится к другой точке')
                if row.get('status_id')!=2 or row.get('deleted_at'):continue
                if row.get('cash_flow_article_id')!=article or row.get('pay_type_id')!=1:
                    raise RuntimeError('Состав дивидендной операции требует сверки')
                if row.get('id') is None:raise RuntimeError('У платежа отсутствует идентификатор')
                if row['id'] in seen:continue
                seen.add(row['id'])
                # Создание записи не является датой перечисления. Отсутствующая дата остается неизвестной.
                actual=row.get('date')
                if actual is not None:
                    try:actual=date.fromisoformat(actual).isoformat()
                    except (TypeError,ValueError):raise RuntimeError('Неверная дата платежа') from None
                    if not actual.startswith(str(year)+'-'):continue
                from manager_report.model import number
                amount=number(row.get('amount'))
                if amount is None or amount<0:raise RuntimeError('Неверная сумма дивидендного платежа')
                result.append({'id':str(row['id']),'date':actual,'amount':amount})
            meta=data.get('meta') or {};last=meta.get('last_page')
            if type(last) is not int or meta.get('current_page')!=page or last<page or last>500:raise RuntimeError('Неизвестна полнота реестра выплат')
            if page==last:break
            page+=1
        return sorted(result,key=lambda r:(r['date'] or '',r['id']))
