import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from threading import BoundedSemaphore
from time import perf_counter

from ds.domain.bakery import Conflict, RuleError
from ds.domain.distribution import Seasonal
from ds.domain.frame import Frame
from ds.domain.planning import Draw, ForecastQuery
from ds.domain.releases import (
    Bundle,
    Deployment,
    Interval,
    Trace,
    TraceMode,
    availability,
    deterioration,
    diagnostics,
    paired,
    points,
)
from ds.service.forecast import Engine, PredictionFailed
from ds.service.metrics import eligible, inputs_status
from ds.service.ports import Context, Transactions, UnitOfWork


class Routed:
    def __init__(self, db: Transactions, load: Callable[[Bundle], Engine]):
        self.db = db
        self.load = load
        self.background = ThreadPoolExecutor(max_workers=4, thread_name_prefix="comparison")
        self.available = BoundedSemaphore(4)

    def close(self) -> None:
        self.background.shutdown()

    def complete(self, request: str, future: Future[Draw]) -> None:
        self.available.release()
        if error := future.exception():
            logging.getLogger(__name__).warning(
                "comparison_failed request=%s type=%s", request, type(error).__name__
            )

    def execute(
        self,
        ctx: Context,
        state: Deployment,
        frame: Frame,
        query: ForecastQuery,
        version: str | None,
        mode: TraceMode,
    ) -> Draw:
        started = perf_counter()
        intervals: tuple[Interval, ...] = ()
        failed = True
        try:
            if version:
                with self.db(ctx) as tx:
                    reference = tx.releases.bundle(version)
                engine = self.load(reference)
            else:
                engine = Seasonal()
            result = engine.draw(frame, query)
            intervals = points(query, result, frame.data.store.timezone)
            failed = False
            return result
        except (ValueError, KeyError, ArithmeticError, OSError) as exc:
            raise PredictionFailed("Версия модели не отвечает") from exc
        finally:
            trace = Trace(
                request=query.request_id,
                version=version or "season-1",
                generation=state.generation,
                mode=mode,
                at=query.as_of,
                intervals=intervals,
                failed=failed,
                elapsed_ms=round(1000 * (perf_counter() - started)),
            )
            with self.db(ctx) as tx:
                tx.releases.record(trace)
                tx.commit()

    def draw(self, frame: Frame, query: ForecastQuery) -> Draw:
        ctx = Context(
            network=frame.network,
            store=frame.store,
            actor="inference",
            roles=("forecast",),
            now=query.as_of,
        )
        with self.db(ctx) as tx:
            state = tx.releases.route()
        if state.generation != frame.data.deployment:
            raise Conflict("Изменилось назначение модели. Создайте новый срез")
        compare = state.shadow or state.previous
        if not state.shadow and state.phase not in ("pilot", "active"):
            return self.execute(ctx, state, frame, query, state.active, "served")
        mode: TraceMode = "shadow" if state.shadow else "comparison"
        if self.available.acquire(blocking=False):
            try:
                other = self.background.submit(
                    self.execute, ctx, state, frame, query, compare, mode
                )
            except RuntimeError:
                self.available.release()
                logging.getLogger(__name__).warning(
                    "comparison_closed request=%s", query.request_id
                )
            else:
                other.add_done_callback(lambda future: self.complete(query.request_id, future))
        else:
            logging.getLogger(__name__).warning("comparison_busy request=%s", query.request_id)
        return self.execute(ctx, state, frame, query, state.active, "served")


def summary(ctx: Context, tx: UnitOfWork, state: Deployment) -> dict:
    since = max(state.changed or ctx.now - timedelta(days=14), ctx.now - timedelta(days=14))
    traces = tx.releases.traces(state.generation, since)
    history = tx.samples(since - timedelta(days=14), ctx.now)
    after = [r for r in history if r.start >= since]
    prior = [r for r in history if r.until <= since]
    today = availability(after)
    before = availability(prior)
    quality = diagnostics(after, traces)
    comparable = diagnostics(after, paired(traces, "comparison"))
    served = comparable.get("served", {}).get("all", {})
    baseline = comparable.get("comparison", {}).get("all", {})
    failure = any(t.failed and t.mode == "served" for t in traces)
    trigger = deterioration(
        served, baseline, today if sum(r.label != "unknown" for r in after) >= 30 else None, before
    )
    return {
        "quality": quality,
        "paired": comparable,
        "absence": today,
        "previous_absence": before,
        "traces": len(traces),
        "failures": sum(t.failed for t in traces),
        "shadow_runs": sum(
            t.mode == "shadow" and not t.failed and bool(t.intervals) for t in traces
        ),
        "trigger": "failure" if failure else trigger,
    }


def check_production_inputs(ctx: Context, tx: UnitOfWork) -> None:
    facts = tx.metrics.summary()
    share = 1 - facts["unmatched"] / facts["receipt_rows"] if facts["receipt_rows"] else None
    if not eligible(inputs_status(ctx, tx), share):
        raise RuleError("Нужны сверенные строки кассы и утверждённые карты активных позиций")


class Rollout:
    def __init__(self, db: Transactions, local: bool = False):
        self.db = db
        self.local = local

    def overview(self, ctx: Context) -> dict:
        ctx.require("admin", "director")
        with self.db(ctx) as tx:
            state = tx.releases.route()
            versions = [
                {
                    "version": v.version,
                    "schema": v.features,
                    "rules": v.rules,
                    "coverage": v.coverage,
                    "gain": v.gain,
                    "synthetic": v.synthetic,
                    "passed": v.passes,
                }
                for v in tx.releases.versions()
            ]
            return {"state": state, "versions": versions, **summary(ctx, tx, state)}

    def assign(
        self,
        ctx: Context,
        version: str,
        expected: int,
        coordinator: Context | None = None,
        experiment: str | None = None,
    ) -> Deployment:
        ctx.require("admin")
        trial = None
        if experiment is not None:
            if not coordinator or coordinator.network != ctx.network:
                raise RuleError("Укажите точку регистрации эксперимента")
            coordinator.require("admin")
            with self.db(coordinator) as tx:
                trial = tx.portfolio.protocol(experiment)
            if (
                ctx.store not in trial.design.clusters
                or trial.group(ctx.store) != "treatment"
                or trial.design.model != version
                or trial.design.rules != "bakery-v1"
                or (trial.synthetic and not self.local)
            ):
                raise RuleError("Точка или версия не соответствуют протоколу")
        with self.db(ctx) as tx:
            current = tx.releases.route()
            bundle = tx.releases.bundle(version)
            if current.generation != expected or version in (
                current.active,
                current.shadow if not trial else None,
            ):
                raise Conflict("Назначение или версия изменились")
            if current.phase == "pilot":
                raise Conflict("Версия закреплена за пилотом")
            if (bundle.synthetic and not self.local) or max(
                bundle.through, bundle.trained_until
            ) > ctx.now:
                raise RuleError("Проверьте среду и дату обучения")
            if trial:
                if not self.local:
                    check_production_inputs(ctx, tx)
                today = tx.store_info().day(ctx.now)
                if not trial.design.start <= today < trial.end:
                    raise RuleError("Дата вне пилота")
                evidence = summary(ctx, tx, current)
                if (
                    current.shadow != version
                    or not bundle.passes
                    or not evidence["shadow_runs"]
                    or evidence["failures"]
                ):
                    raise RuleError("Нужны прошедшая пороги версия и успешный теневой прогон")
                state = Deployment(
                    generation=expected + 1,
                    active=version,
                    previous=current.active,
                    phase="pilot",
                    changed=ctx.now,
                    experiment=experiment,
                )
            else:
                state = Deployment(
                    generation=expected + 1,
                    active=current.active,
                    previous=current.previous,
                    shadow=version,
                    phase="shadow",
                    changed=ctx.now,
                )
            tx.releases.pin(state)
            tx.audit(state.phase, version, state.model_dump(mode="json"))
            tx.commit()
            return state

    def finalize(
        self, ctx: Context, expected: int, coordinator: Context, experiment: str | None = None
    ) -> Deployment:
        ctx.require("admin")
        coordinator.require("director")
        if ctx.network != coordinator.network:
            raise RuleError("Сеть отчёта отличается")
        with self.db(coordinator) as tx:
            reports = tx.portfolio.reports()
        with self.db(ctx) as tx:
            state = tx.releases.route()
            if state.phase not in {"pilot", "shadow"} or state.generation != expected:
                raise Conflict("Проверьте назначение пилота")
            enrolled = state.phase == "pilot"
            candidate = state.active if enrolled else state.shadow
            trial = state.experiment if enrolled else experiment
            if (
                not candidate
                or not trial
                or not any(
                    r["id"] == trial
                    and r["model"] == candidate
                    and r["rules"] == "bakery-v1"
                    and r["decision"]["expand"]
                    and not r["synthetic"]
                    and (not enrolled or r["assignment"].get(ctx.store) == "treatment")
                    for r in reports
                )
            ):
                raise RuleError("Критерии расширения не выполнены")
            bundle = tx.releases.bundle(candidate)
            evidence = summary(ctx, tx, state)
            if (
                not bundle.passes
                or bundle.synthetic
                or evidence["failures"]
                or (not enrolled and not evidence["shadow_runs"])
                or (enrolled and evidence["trigger"])
            ):
                raise RuleError("Повторите контроль версии на точке")
            check_production_inputs(ctx, tx)
            promoted = Deployment(
                generation=expected + 1,
                phase="active",
                changed=ctx.now,
                active=candidate,
                experiment=trial,
                previous=state.previous if enrolled else state.active,
            )
            tx.releases.pin(promoted)
            tx.audit("expanded", candidate, promoted.model_dump(mode="json"))
            tx.commit()
            return promoted

    def rollback(self, ctx: Context, expected: int, reason: str) -> Deployment:
        ctx.require("admin", "worker")
        if not reason.strip():
            raise RuleError("Укажите основание возврата")
        with self.db(ctx) as tx:
            current = tx.releases.route()
            if current.generation != expected or current.phase not in {"pilot", "active", "shadow"}:
                raise Conflict("Нет назначения для возврата")
            shadow = current.phase == "shadow"
            target = current.active if shadow else current.previous
            affected = (
                tx.releases.affected(current.active, current.changed or ctx.now)
                if current.active and not shadow
                else []
            )
            bundle = tx.releases.bundle(target) if target else None
            state = Deployment(
                generation=expected + 1, active=target, phase="rollback", changed=ctx.now
            )
            tx.releases.pin(state)
            tx.audit(
                "model_rollback",
                current.active or "season-1",
                {
                    "target": target or "season-1",
                    "features": bundle.features if bundle else "seasonal",
                    "hash": bundle.sha256 if bundle else None,
                    "reason": reason,
                    "affected": affected,
                },
            )
            tx.commit()
            return state

    def monitor(self, ctx: Context) -> str | None:
        ctx.require("worker")
        with self.db(ctx) as tx:
            state = tx.releases.route()
            if state.phase not in {"pilot", "active"}:
                return None
            trigger = summary(ctx, tx, state)["trigger"]
        if trigger:
            self.rollback(ctx, state.generation, trigger)
        return trigger
