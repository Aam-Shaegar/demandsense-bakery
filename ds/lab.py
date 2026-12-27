import argparse
from contextlib import closing
from pathlib import Path
from time import sleep

import psycopg
from botocore.exceptions import BotoCoreError, ClientError
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from ds.bootstrap import predictor
from ds.demo import ANCHOR, accounts, seed_demo, trial_for_candidate
from ds.ml.synthetic import history
from ds.repository.migrate import migrate
from ds.repository.postgres import Postgres
from ds.resources import UtcClock, connection, local_profile, object_store, secret
from ds.service.ports import Context
from ds.service.releases import Rollout
from ds.service.snapshots import SnapshotBuilder


def scope(store: str) -> Context:
    return Context(
        network="training", store=store, actor="operator", roles=accounts()[0].roles, now=ANCHOR
    )


def provision() -> None:
    owner = secret("DS_OWNER")
    if conninfo_to_dict(owner)["host"] != "db" or conninfo_to_dict(owner)["dbname"] != "bakery":
        raise ValueError("Нужна изолированная база учебного проекта")
    print("Migrations", migrate(owner))
    with psycopg.connect(owner) as db:
        for role in ("app", "forecast", "training"):
            credentials = conninfo_to_dict(Path("/run/secrets/" + role).read_text().strip())
            name = credentials["user"]
            if name != "bakery_" + role:
                raise ValueError("Проверьте учётную запись сервиса")
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (name,)).fetchone():
                db.execute(
                    sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
                        sql.Identifier(name), sql.Literal(credentials["password"])
                    )
                )
            db.execute(
                sql.SQL("GRANT {} TO {}").format(sql.Identifier("ds_" + role), sql.Identifier(name))
            )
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
    objects = object_store()
    for attempt in range(45):
        try:
            objects.client.head_bucket(Bucket=objects.bucket)
            print("Storage ready")
            return
        except BotoCoreError, ClientError:
            if attempt == 44:
                raise
            sleep(1)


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
