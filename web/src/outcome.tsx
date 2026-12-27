import { rub, time } from "./client";
import { Dialog, Product } from "./ui";
import type { View } from "./types";

export function Outcome({
  view,
  close,
  openPlan,
}: {
  view: View;
  close: () => void;
  openPlan?: () => void;
}) {
  const { data, totals: t, events } = view;
  if (!t) return null;
  const { store, shift, balance, approved, cards } = data;
  const tz = store.timezone;
  const estimate = approved?.advice.margin;
  const allocated = Object.values(balance.sales).flat();
  const automatic = allocated
    .filter((a) => a.estimated)
    .reduce((sum, a) => sum + a.units, 0);
  const deviations = events.filter((e) => !!e.detail.reason);
  return (
    <Dialog title="Разбор смены" close={close}>
      <p>
        {store.name} · {t.day} · {time(shift.start, tz)} – {time(shift.end, tz)}
      </p>
      <div className="row">
        <span className={"pill " + (t.closed ? "ok" : "wait")}>
          {t.closed ? "Смена закрыта" : "Итог на " + time(data.as_of, tz)}
        </span>
        {approved && <span>План v{approved.revision}</span>}
      </div>
      <div className="line">
        <strong>Фактическая маржа</strong>
        <strong>{rub(t.margin)}</strong>
      </div>
      <div className="line">
        Выручка за вычетом возвратов <b>{rub(t.revenue)}</b>
      </div>
      <div className="line">
        Себестоимость выпуска <b>{rub(t.costs)}</b>
      </div>
      <div className="line">
        Запуски печей <b>{rub(t.startup)}</b>
      </div>
      <div className="line">
        Утилизация <b>{rub(t.disposal)}</b>
      </div>
      <div className="line">
        Сверхурочные <b>{rub(t.overtime)}</b>
      </div>
      {estimate != null && (
        <p>
          На момент утверждения ожидали изменение маржи {rub(estimate)} к
          варианту без допекания. Это значение не входит в выручку.
        </p>
      )}
      <div className="line">
        Выпуск / брак{" "}
        <b>
          {t.produced} / {t.rejected} шт.
        </b>
      </div>
      <div className="line">
        Продажи / списания{" "}
        <b>
          {t.sold} / {t.waste} шт.
        </b>
      </div>
      {automatic > 0 && (
        <p>
          Для {automatic} шт. партия продажи определена расчётно по ближайшему
          сроку годности.
        </p>
      )}
      <h3>Время без товара</h3>
      {Object.entries(t.absence_by_sku).map(([sku, n]) => (
        <div key={sku} className="line">
          <Product sku={sku} name={cards[sku]?.name ?? sku} />
          <b>{n} мин</b>
        </div>
      ))}
      {!t.availability_known && <p>Подтверждённых наблюдений пока нет.</p>}
      {t.unknown_minutes > 0 && (
        <p>
          Ещё {t.unknown_minutes} мин по изделиям без подтверждения наличия. Эти
          периоды исключены.
        </p>
      )}
      {!!deviations.length && (
        <details>
          <summary>Отклонения и пояснения · {deviations.length}</summary>
          {deviations.map((e) => (
            <div key={e.source + "/" + e.key} className="line">
              <b>{time(e.at, tz)}</b>
              <span>{e.detail.reason}</span>
              <small>{e.actor}</small>
            </div>
          ))}
        </details>
      )}
      {openPlan && (
        <button className="primary full" onClick={openPlan}>
          Перейти к плану дня
        </button>
      )}
    </Dialog>
  );
}
