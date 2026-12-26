from datetime import UTC, date, datetime, timedelta

from ds.demo_users import STORES, identities
from ds.domain.access import Account
from ds.domain.bakery import Card, Load, Oven, Reserve, Shift, Staff, Store
from ds.domain.events import Event, Sale
from ds.domain.exchange import Mapping
from ds.domain.pilot import Day, Design, Trial, analyze, freeze
from ds.domain.validation import PlanValidator
from ds.repository.postgres import Postgres
from ds.service.actions import Action, RecordBatchAction, project
from ds.service.plans import ApprovePlan
from ds.service.ports import Context

ANCHOR = datetime(2026, 9, 10, 13, tzinfo=UTC)


def accounts() -> list[Account]:
    return [Account.model_validate(row) for row in identities()]


def products() -> list[Card]:
    cards = []
    for sku, title, group, tray, bake, temperature, price, cost in [
        ("croissant", "Круассан", "puff", 6, 20, 180, 12000, 4500),
        ("bread", "Хлеб зерновой", "bread", 4, 35, 210, 16500, 7200),
        ("bun", "Булочка с корицей", "puff", 6, 25, 180, 11000, 4300),
        ("focaccia", "Фокачча", "bread", 5, 30, 200, 14000, 5200),
    ]:
        cards.append(
            Card(
                sku=sku,
                name=title,
                group=group,
                version=1,
                valid_from=ANCHOR - timedelta(days=180),
                tray=tray,
                bake=bake,
                cool=10,
                temperature=temperature,
                price=price,
                cost=cost,
                life=240,
                approved=True,
                ingredients={"flour_g": 65, "butter_g": 12},
                substitutes=() if sku != "bun" else ("croissant",),
            )
        )
    return cards


def pilot_example() -> tuple[Trial, tuple[Day, ...]]:
    start = date(2026, 8, 24)
    history = []
    clusters = {}
    for index in range(12):
        pair = index // 2
        store = "cohort" + str(index)
        clusters[store] = "oven" + str(index)
        for t in range(14):
            baseline = 500000 + pair * 120000 + (t % 7) * 1500
            history.append(
                Day(
                    store=store,
                    day=start - timedelta(days=14 - t),
                    traffic=300 + pair * 100,
                    margin=baseline + (index % 2) * ((t // 7) * 400 + 100),
                    produced=300 + pair * 100,
                    waste=12 + pair,
                    open_minutes=500,
                    missing_minutes=20,
                    overtime=15,
                    assortment=("croissant", "bun", "bread"),
                )
            )
    trial = freeze(
        Design(
            id="pilot-aug",
            start=start,
            days=7,
            seed=731,
            clusters=clusters,
            model="archived-1",
            rules="bakery-v1",
            useful=13000,
            daily_cost=13000,
            key_skus=("croissant",),
            history=tuple(history),
        ),
        True,
    )
    measured = []
    for row in history:
        if row.day >= start - timedelta(days=7):
            continue
        index = int(row.store.removeprefix("cohort"))
        pair = index // 2
        extra = trial.group(row.store) == "treatment"
        margin = (15000, 15000, 15000, 15000, 21000, 27000)[pair] if extra else 0
        delay = (3, 3, 3, 3, 1, 0)[pair] if extra else 0
        measured.append(
            row.model_copy(
                update={
                    "day": row.day + timedelta(days=14),
                    "margin": row.margin + margin + index % 2 * 200,
                    "missing_minutes": 20 + delay,
                    "rejected": int(extra and row.day.weekday() == 1),
                    "waste": row.waste - int(extra),
                    "overtime": row.overtime + int(extra),
                }
            )
        )
    return trial, tuple(measured)


def trial_for_candidate(version: str) -> Trial:
    trial, _ = pilot_example()
    assignments: dict[str, str] = {}
    for previous in trial.design.clusters:
        group = trial.group(previous)
        key = "s7" if group == "treatment" else "s8"
        assignments[previous] = key if key not in assignments.values() else previous
    design = trial.design.model_copy(
        update={
            "start": ANCHOR.date(),
            "id": "fall",
            "model": version,
            "clusters": {assignments[k]: v for k, v in trial.design.clusters.items()},
            "history": tuple(
                r.model_copy(update={"store": assignments[r.store]}) for r in trial.design.history
            ),
        }
    )
    return freeze(design, True)


def seed_demo(db: Postgres) -> None:
    cards = products()
    trial, measured = pilot_example()
    report = analyze(trial, measured)
    for i, (code, name) in enumerate(STORES):

        def at(minute: int, store: str = code) -> Context:
            return Context(
                network="training",
                store=store,
                actor="operator",
                roles=("manager", "lead", "baker"),
                now=ANCHOR + timedelta(minutes=minute),
            )

        start = at(-360).now
        end = at(150).now
        shift = Shift(
            id="day",
            store=code,
            start=start,
            end=end,
            ovens=tuple(
                Oven(
                    id=str(j),
                    name=f"Печь {j}",
                    trays=3,
                    temperatures=(180, 200, 210),
                    start_cost=6000,
                    setup=5,
                )
                for j in (1, 2)
            ),
            staff=(Staff(start=start, end=end, people=3),),
            blanks={card.sku: 48 for card in cards},
            shelf_limit={card.sku: 60 for card in cards},
            reserves=(Reserve(id="order1", sku="bread", due=at(100).now, units=6),),
        )
        with db(at(-370)) as tx:
            tx.add_store(Store(id=code, name=name, timezone="Europe/Moscow"))
            for card in cards:
                tx.add_card(card)
                tx.exchange.set_mapping(Mapping(code=card.sku, unit="pcs", sku=card.sku, factor=1))
            tx.add_shift(shift)
            tx.portfolio.start(trial)
            tx.portfolio.finish(trial.design.id, measured, report)
            tx.commit()
        loads = tuple(
            Load(
                id=f"lot-{code}-{j}",
                card=cards[index],
                oven=oven,
                start=at(minute).now,
                trays=trays,
            )
            for j, (index, oven, minute, trays) in enumerate(
                [
                    (0, "1", -115, 3),
                    (1, "2", -100, 3),
                    (2, "1", -65, 2),
                    (3, "2", -50, 2),
                    (0, "1", 0, 2),
                    (2, "2", 15, 2),
                    (1, "1", 35, 2),
                    (3, "2", 65, 2),
                    (2, "1", 90, 1),
                ]
            )
        )
        office = ApprovePlan(db, PlanValidator())
        office.draft(at(-359), "day", 0, loads, "Утренняя загрузка и подтверждённый заказ")
        office.execute(at(-358), "day", 1)
        for j, load in enumerate(loads[:4]):
            actions = [
                Action.model_validate(
                    {
                        "key": f"{load.id}-{kind}",
                        "kind": kind,
                        "plan": 2,
                        "batch": load.id,
                        "at": t,
                        "units": quantity,
                    }
                )
                for kind, t, quantity in [
                    ("start", load.start, 0),
                    ("yield", load.finish, load.units),
                    ("shelf", load.ready, load.units),
                ]
            ]
            RecordBatchAction(db).execute(at(-1), "day", actions)
            sold = [14, 9, 9, 5][j] - i
            with db(at(-1)) as tx:
                tx.events.append(
                    Event(
                        shift="day",
                        source="pos",
                        key=f"sale-{code}-{j}",
                        actor="register",
                        at=at(-2).now,
                        received=at(-1).now,
                        detail=Sale(
                            kind="sale",
                            sku=load.card.sku,
                            units=sold,
                            amount=sold * load.card.price,
                        ),
                    )
                )
                project(tx, at(-1), "day")
                tx.commit()
        with db(at(0)) as tx:
            tx.reconcile_pos("day")
            tx.commit()
