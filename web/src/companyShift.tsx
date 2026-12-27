import { useState } from "react";
import { CalendarPlus } from "lucide-react";
import { date, iso, message, num, uid } from "./client";
import { Dialog, Field } from "./ui";
import { useStoreData, Wait } from "./reports";
import type { Card, Shift, Store } from "./types";
import type { Schedule } from "./setup";

function next(day: string) {
  return iso(Date.parse(day + "T00:00:00Z") + 86400000).slice(0, 10);
}

function moment(day: string, hour: string, zone: string) {
  const at = Date.parse(day + "T" + hour + ":00Z");
  const format = new Intl.DateTimeFormat("sv-SE", {
    timeZone: zone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  const matches = [];
  for (let i = -840; i <= 840; i += 15) {
    const value = at + i * 60000;
    if (format.format(value) === day + " " + hour) matches.push(value);
  }
  if (matches.length !== 1)
    throw new Error(
      "Время отсутствует или повторяется при переводе часов. Выберите другое время.",
    );
  return iso(matches[0]);
}

type Props = {
  store: Store;
  serverNow: number;
  base?: Shift;
  close: () => void;
  onSave: (shift: Shift) => Promise<void>;
};
export function CompanyShift(p: Props) {
  const { rows: cards, error } = useStoreData<Card[]>("cards", p.store.id, 0);
  const config = useStoreData<Schedule>("schedule", p.store.id, 0);
  return (
    <Dialog title="Новая смена" close={p.close}>
      {cards && config.rows ? (
        <ShiftForm {...p} cards={cards} schedule={config.rows} />
      ) : (
        <Wait error={error || config.error} />
      )}
    </Dialog>
  );
}

function ShiftForm({
  store,
  serverNow,
  base,
  schedule,
  cards,
  onSave,
}: Props & { schedule: Schedule; cards: Card[] }) {
  const day = (at: number) =>
    new Date(at).toLocaleDateString("sv-SE", { timeZone: store.timezone });
  const today = day(serverNow);
  const first =
    base && date(base.end) > serverNow ? next(day(date(base.start))) : today;
  const [ymd, setDay] = useState(first);
  const [opens, setOpens] = useState(schedule.opens);
  const [closes, setCloses] = useState(schedule.closes);
  const [busy, wait] = useState(false);
  const [failure, warn] = useState("");
  const approved = cards.filter((c) => c.approved);
  if (!approved.length)
    return (
      <p>
        Перед созданием смены добавьте и утвердите хотя бы одну карту в разделе
        «Техкарты».
      </p>
    );
  const products = approved.filter(
    (c, i) => approved.findIndex((x) => x.sku === c.sku) === i,
  );
  return (
    <form
      className="fields"
      onSubmit={async (e) => {
        e.preventDefault();
        if (busy) return;
        wait(true);
        warn("");
        try {
          const f = new FormData(e.currentTarget);
          if (closes === opens)
            throw new Error("Укажите разное время начала и закрытия");
          const start = moment(ymd, opens, store.timezone),
            end = moment(
              closes < opens ? next(ymd) : ymd,
              closes,
              store.timezone,
            );
          if (date(end) <= serverNow)
            throw new Error("Выберите дату и время закрытия в будущем");
          const blanks: Record<string, number> = {},
            shelf_limit: Record<string, number> = {};
          const ovens = schedule.ovens.map((o) => ({
            ...o,
            available: f.has("oven-" + o.id),
          }));
          if (!ovens.some((o) => o.available))
            throw new Error("Выберите хотя бы одну работающую печь");
          for (const c of products) {
            const stock = num(f, "stock-" + c.sku),
              shelf = num(f, "limit-" + c.sku);
            const card = approved.find(
              (x) =>
                x.sku === c.sku &&
                date(x.valid_from) <= Math.max(serverNow, date(start)),
            );
            if (stock && !card)
              throw new Error(
                "На начало смены нет действующей карты для " + c.name,
              );
            if (
              stock &&
              card &&
              !ovens.some(
                (o) => o.available && o.temperatures.includes(card.temperature),
              )
            )
              throw new Error(
                "Для «" +
                  c.name +
                  "» нужна печь с режимом " +
                  card.temperature +
                  " °C. Настройте её в разделе «Компания» или укажите ноль заготовок.",
              );
            if (stock && card && shelf < card.tray)
              throw new Error(
                "На витрине должно быть место хотя бы для одного противня изделия «" +
                  c.name +
                  "»",
              );
            blanks[c.sku] = stock;
            shelf_limit[c.sku] = shelf;
          }
          await onSave({
            id: "s-" + uid(),
            store: store.id,
            start,
            end,
            staff: [{ start, end, people: num(f, "people") }],
            ovens,
            blanks,
            shelf_limit,
            regular_until: null,
            reserves: [],
            change_cost: schedule.change_cost,
          });
        } catch (e) {
          warn(message(e));
        } finally {
          wait(false);
        }
      }}
    >
      <p>
        {store.name} · {store.timezone}
      </p>
      <div className="grid2">
        <label>
          Дата
          <input
            type="date"
            name="date"
            required
            min={today}
            value={ymd}
            onChange={(e) => setDay(e.target.value)}
          />
        </label>
        <Field
          label="Сотрудники"
          name="people"
          min={1}
          value={schedule.people}
        />
        <label>
          Начало
          <input
            type="time"
            required
            step={300}
            value={opens}
            onChange={(e) => setOpens(e.target.value)}
          />
        </label>
        <label>
          Закрытие
          <input
            type="time"
            required
            step={300}
            value={closes}
            onChange={(e) => setCloses(e.target.value)}
          />
        </label>
      </div>
      {closes < opens && <small>Закрытие на следующий день</small>}
      <fieldset className="checks">
        <legend>Доступные печи</legend>
        {schedule.ovens.map((o) => (
          <label key={o.id} className="check">
            <input
              type="checkbox"
              name={"oven-" + o.id}
              defaultChecked={o.available}
            />
            {o.name} · {o.trays} противней · {o.temperatures.join(", ")} °C
          </label>
        ))}
      </fieldset>
      <div>
        <h3>Заготовки и витрина</h3>
        <small>
          Количество в штуках. Для изделий вне ассортимента укажите 0 заготовок.
        </small>
      </div>
      {products.map((c) => (
        <div key={c.sku} className="ovenFields fields">
          <strong>
            {c.name} · {c.tray} шт. на противне
          </strong>
          <div className="grid2">
            <Field
              label="Заготовки"
              name={"stock-" + c.sku}
              value={base?.blanks[c.sku] ?? 0}
            />
            <Field
              label="Мест на витрине"
              min={1}
              name={"limit-" + c.sku}
              value={base?.shelf_limit[c.sku] ?? c.tray}
            />
          </div>
        </div>
      ))}
      {failure && <p role="alert">{failure}</p>}
      <button className="primary" disabled={busy}>
        <CalendarPlus />
        Создать смену
      </button>
    </form>
  );
}
