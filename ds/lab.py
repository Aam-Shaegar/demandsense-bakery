import argparse
from contextlib import closing
from time import sleep

import psycopg

from ds.bootstrap import predictor
from ds.demo import ANCHOR, accounts, seed_demo, trial_for_candidate
from ds.installation import initialize, wait_storage
from ds.ml.synthetic import history
from ds.repository.postgres import Postgres
from ds.resources import UtcClock, connection, local_profile, object_store
from ds.service.ports import Context
from ds.service.releases import Rollout
from ds.service.snapshots import SnapshotBuilder


def scope(store: str) -> Context:
    return Context(
        network="training", store=store, actor="operator", roles=accounts()[0].roles, now=ANCHOR
    )


def provision() -> None:
    with psycopg.connect(initialize()) as db:
        if db.execute("SELECT 1 FROM stores WHERE network='training' LIMIT 1").fetchone():
            result = db.execute("SELECT count(*) FROM shifts WHERE network='training'").fetchone()
            if not result or result[0] < 3:
                raise RuntimeError("Начальная загрузка прервана. Запустите отдельную смену")
            initialized = True
        else:
            initialized = False
    with closing(Postgres(connection())) as app:
        if not initialized:
            seed_demo(app)
        rows = history(731)
        for store in accounts()[0].stores:
            ctx = scope(store)
            with app(ctx) as tx:
                if not tx.samples(ANCHOR.replace(day=1), ANCHOR):
                    tx.append_samples([r for r in rows if r.store == store])
                    tx.commit()
    wait_storage()


def activate() -> None:
    ctx = scope("s7").model_copy(update={"now": UtcClock().now()})
    objects = object_store()
    with closing(Postgres(connection())) as db, closing(predictor(db, objects)) as client:
        with db(ctx) as tx:
            state = tx.releases.route()
            if state.phase not in {"baseline", "shadow"}:
                print("Existing assignment", state.phase)
                return
            bundle = next((v for v in tx.releases.versions() if v.synthetic and v.passes), None)
            if not bundle:
                raise RuntimeError("Нет проверенной учебной версии")
        trial = trial_for_candidate(bundle.version)
        rollout = Rollout(db, True)
        if not state.shadow:
            state = rollout.assign(ctx, bundle.version, state.generation)
        with db(ctx) as tx:
            query = SnapshotBuilder(objects).freeze(ctx, tx, tx.inputs("day", True))
            tx.commit()
        served, _ = client.predict(ctx, query)
        for _ in range(120):
            status = rollout.overview(ctx)
            if status["shadow_runs"] or status["failures"]:
                break
            sleep(0.1)
        if served.source != "seasonal" or not status["shadow_runs"]:
            raise RuntimeError("Нужна проверка теневой версии")
        with db(ctx) as tx:
            tx.portfolio.start(trial)
            tx.commit()
        current = rollout.assign(ctx, bundle.version, state.generation, ctx, trial.design.id)
        print("Verified", served.model_version, current.phase, current.active)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("task", choices=["provision", "activate"])
    args = parser.parse_args()
    if not local_profile():
        parser.error("Только локальный стенд")
    if args.task == "provision":
        provision()
    else:
        activate()


if __name__ == "__main__":
    main()
