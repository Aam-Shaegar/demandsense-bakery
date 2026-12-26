from collections import defaultdict
from datetime import datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from ds.domain.observations import Sample


def slot(at: datetime, tz: str) -> int:
    local = at.astimezone(ZoneInfo(tz))
    return local.weekday() * 48 + local.hour * 2 + local.minute // 30


class SeasonalIndex:
    def __init__(self, rows: list[Sample]):
        self.by_week: dict[tuple[str, str, int], list[Sample]] = defaultdict(list)
        self.recent: dict[tuple[str, str, datetime], Sample] = {}
        for row in sorted(rows, key=lambda x: x.start):
            if row.observed:
                self.by_week[row.store, row.sku, slot(row.start, row.timezone)].append(row)
                self.recent[row.store, row.sku, row.until] = row

    def values(self, store: str, sku: str, at: datetime, tz: str, cut: datetime) -> list[int]:
        matches = self.by_week[store, sku, slot(at, tz)]
        return [
            int(row.sold or 0)
            for row in matches
            if row.start < at and row.received <= cut and row.until <= cut
        ][-8:]

    def estimate(self, store: str, sku: str, at: datetime, tz: str, cut: datetime) -> float | None:
        known = self.values(store, sku, at, tz, cut)
        return float(median(known)) if known else None

    def pace(self, store: str, sku: str, at: datetime, cut: datetime) -> int | None:
        if at - cut >= timedelta(hours=2):
            return None
        boundary = cut.replace(minute=30 * (cut.minute // 30), second=0, microsecond=0)
        for offset in range(3):
            previous = self.recent.get((store, sku, boundary - timedelta(minutes=30 * offset)))
            if previous and previous.received <= cut and previous.until <= at:
                return previous.sold
        return None
