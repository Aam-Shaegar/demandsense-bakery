from datetime import timedelta
from hashlib import sha256

from ds.service.ports import Context, Transactions, UnitOfWork

RESPONSES = {
    "queue": (
        "Задержка отправки",
        "Интегратор",
        "Откройте «Обмен». Сверьте внешний номер с 1С и повторите задание после восстановления связи.",
    ),
    "forecast": (
        "Отказы прогноза",
        "Инженер ML",
        "Сверьте версию и сбой в журнале. Перейдите на предыдущую версию и повторите расчёт.",
    ),
    "receipts": (
        "Сверено менее 99% строк",
        "Управляющий",
        "Сопоставьте в «Обмене» коды с картами и единицами, затем передайте исходный пакет ещё раз.",
    ),
    "review": (
        "Открытые расхождения",
        "Старший смены",
        "Сверьте журнал смены с витриной и кассой. Проверьте незнакомые коды в обмене и подтвердите разбор.",
    ),
    "cards": (
        "Не хватает утверждённых карт",
        "Технолог",
        "Проверьте код, срок и режим изделия. Создайте карту и передайте её управляющему на утверждение.",
    ),
    "cash": (
        "Приостановлен расчёт по кассе",
        "Старший смены",
        "Проверьте отметку полноты, запросите недостающие чеки и подтвердите сверку в «Обмене».",
    ),
    "availability": (
        "Нарушена цель доступности",
        "Дежурный",
        "Сопоставьте внешний мониторинг с проверками готовности и проверьте хранилища.",
    ),
    "probes": (
        "Пропуски проверок готовности",
        "Дежурный",
        "Проверьте работу фонового процесса и доступ к API. Восстановите сбор метрик.",
    ),
    "latency": (
        "Пересчёт дольше минуты",
        "Дежурный",
        "Проверьте очередь, блокировки БД и ресурсы решателя. Сохраните проверенный план.",
    ),
}


def inputs_status(ctx: Context, tx: UnitOfWork) -> dict:
    missing: set[str] = set()
    active: set[str] = set()
    cash_lag = 0
    affected = []
    pending = 0
    for shift in tx.list_shifts():
        if ctx.now >= shift.end or shift.start - ctx.now > timedelta(days=1):
            continue
        data = tx.inputs(shift.id)
        if data.balance.closed:
            continue
        items = set(shift.blanks) | set(shift.shelf_limit) | set(shift.max_shortage)
        items.update(order.sku for order in shift.reserves)
        items.update(lot.sku for lot in data.balance.lots.values())
        active.update(items)
        missing.update(items - data.cards.keys())
        pending += data.unresolved + len(data.balance.conflicts)
        if data.store.daily_only or not shift.contains(ctx.now):
            continue
        age = max(0, int((ctx.now - (data.complete_to or shift.start)).total_seconds()))
        cash_lag = max(age, cash_lag)
        if age > 900 or data.cash_paused:
            affected.append(shift.id)
    return {
        "active_products": len(active),
        "missing_cards": sorted(missing),
        "cash_lag_s": cash_lag,
        "cash_blocked": affected,
        "open_issues": pending,
    }


def incident(ctx: Context, code: str, reference: str | None) -> dict:
    title, owner, action = RESPONSES[code]
    raw = f"{ctx.network}/{ctx.store}/{code}/{reference or ctx.now.date()}"
    return {
        "id": "DS-" + sha256(raw.encode()).hexdigest()[:12],
        "code": code,
        "title": title,
        "owner": owner,
        "action": action,
        "reference": reference,
    }


def eligible(facts: dict, match: float | None) -> bool:
    return bool(
        match is not None
        and match >= 0.99
        and facts["active_products"]
        and not facts["missing_cards"]
        and not facts["cash_blocked"]
        and not facts["open_issues"]
    )


class Monitoring:
    def __init__(self, db: Transactions):
        self.db = db

    def observe(self, ctx: Context, available: bool, elapsed_ms: int) -> None:
        ctx.require("worker")
        with self.db(ctx) as tx:
            tx.metrics.probe(available, elapsed_ms)
            tx.commit()

    def overview(self, ctx: Context) -> dict:
        ctx.require("admin", "director")
        with self.db(ctx) as tx:
            facts = tx.metrics.summary() | inputs_status(ctx, tx)
        predictions = facts["predictions"] + facts["model_failed"]
        failed = facts["model_failed"] / predictions if predictions else None
        match = 1 - facts["unmatched"] / facts["receipt_rows"] if facts["receipt_rows"] else None
        uptime = (
            facts["successful_probes"] / facts["expected_probes"]
            if facts["window_complete"]
            else None
        )
        alarms: dict[str, str | None] = {}
        if facts["stopped"] or facts["max_queue_s"] > 900:
            alarms["queue"] = facts["queue_reference"]
        if failed is not None and failed > 0.02:
            alarms["forecast"] = facts["recent_failure"].get("forecast_failure")
        if match is not None and match < 0.99:
            alarms["receipts"] = None
        if facts["open_issues"]:
            alarms["review"] = None
        if facts["missing_cards"]:
            alarms["cards"] = facts["missing_cards"][0]
        if facts["cash_blocked"]:
            alarms["cash"] = facts["cash_blocked"][0]
        if uptime is not None and uptime < 0.999:
            alarms["availability"] = None
        if (facts["probe_age_minutes"] or 0) > 2:
            alarms["probes"] = None
        if (facts["p95_ms"] or 0) > 60000:
            alarms["latency"] = None
        return facts | {
            "availability": uptime,
            "failure_rate": failed,
            "reconciled": match,
            "data_ready": eligible(facts, match),
            "alerts": list(alarms),
            "incidents": [incident(ctx, name, ref) for name, ref in alarms.items()],
        }
