import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import BoundedSemaphore
from time import perf_counter

from ds.domain.bakery import Conflict
from ds.domain.distribution import Seasonal
from ds.domain.frame import Frame
from ds.domain.planning import Draw, ForecastQuery
from ds.domain.releases import (
    Bundle,
    Deployment,
    Interval,
    Trace,
    TraceMode,
    points,
)
from ds.service.forecast import Engine, PredictionFailed
from ds.service.ports import Context, Transactions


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
