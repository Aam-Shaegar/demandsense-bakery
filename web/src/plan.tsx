import { useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  ChartNoAxesCombined,
  Check,
  ChevronRight,
  Clock3,
  GripVertical,
  Flame,
  Plus,
  RefreshCw,
  SlidersHorizontal,
  Trash2,
  TriangleAlert,
} from "lucide-react";
import {
  api,
  date,
  time,
  iso,
  uid,
  rub,
  instant,
  field,
  num,
  Failure,
  message,
} from "./client";
import {
  BreadArt,
  DateLabel,
  Dialog,
  Empty,
  Field,
  Metric,
  Product,
  Reasons,
  tone,
} from "./ui";
import { Outcome } from "./outcome";
import type { Load, PanelProps, Plan, Shift, Store, View } from "./types";

const plural = new Intl.PluralRules("ru-RU");
function quantity(n: number, one: string, few: string, many: string) {
  const count = plural.select(n);
  return n + " " + (count === "one" ? one : count === "few" ? few : many);
}

function startChoices(shift: Shift, tz: string) {
  const values = [];
  for (let ms = date(shift.start); ms < date(shift.end); ms += 300000)
    values.push(
      <option key={ms} value={iso(ms)}>
        {time(ms, tz)}
      </option>,
    );
  return values;
}

export function NewShift({
  serverNow,
  base,
  store,
  close,
  onSave,
}: {
  base?: Shift;
  serverNow: number;
  store: Store;
  close: () => void;
  onSave: (shift: Shift) => Promise<void>;
}) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const tz = store.timezone;
  const localDay = new Date(
    Math.max(serverNow, base ? date(base.start) : serverNow),
  ).toLocaleDateString("sv-SE", { timeZone: tz });
  const tomorrow = iso(Date.parse(localDay + "T00:00:00Z") + 86400000).slice(
    0,
    10,
  );
  const [ymd, setDay] = useState(tomorrow);
  const [opens, setOpen] = useState(base ? time(base.start, tz) : "08:00");
  const [closes, setClose] = useState(base ? time(base.end, tz) : "19:00");
  const moment = (ymd: string, hm: string) => {
    const midnight = Date.parse(ymd + "T00:00:00Z");
    for (let i = -840; i < 2160; i += 5) {
      const t = midnight + i * 60000;
      if (
        new Date(t).toLocaleDateString("sv-SE", { timeZone: tz }) === ymd &&
        time(t, tz) === hm
      )
        return iso(t);
    }
    throw new Error("Проверьте время в часовом поясе " + tz);
  };
  return (
    <Dialog title="Новая смена" close={close}>
      <form
        className="fields"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          try {
            const f = new FormData(e.currentTarget);
            const start = moment(field(f, "date"), field(f, "start"));
            const end = moment(field(f, "date"), field(f, "end"));
            const capacity = num(f, "capacity");
            const sku = field(f, "sku");
            const data = {
              ...base,
              id: "s-" + uid(),
              store: store.id,
              start,
              end,
              regular_until: null,
              reserves: [],
              staff: [{ start, end, people: num(f, "people") }],
              ovens: base?.ovens ?? [
                {
                  id: "oven1",
                  name: "Печь 1",
                  temperatures: [num(f, "temperature")],
                  trays: capacity,
                  available: true,
                  start_cost: num(f, "cost"),
                  setup: 5,
                },
              ],
              blanks: base?.blanks ?? { [sku]: num(f, "stock") },
              shelf_limit: base?.shelf_limit ?? { [sku]: num(f, "shelf") },
            };
            await onSave(data);
          } catch (e) {
            setError(message(e));
          } finally {
            setBusy(false);
          }
        }}
      >
        <p>
          {store.name} · {tz}
        </p>
        <div className="grid2">
          <label>
            Дата
            <input
              name="date"
              type="date"
              value={ymd}
              onChange={(e) => setDay(e.target.value)}
              required
            />
          </label>
          <Field
            name="people"
            label="Сотрудники"
            min={1}
            value={base?.staff[0]?.people ?? 2}
          />
          <label>
            Начало
            <input
              type="time"
              step="300"
              required
              name="start"
              value={opens}
              onChange={(e) => setOpen(e.target.value)}
            />
          </label>
          <label>
            Закрытие
            <input
              type="time"
              step="300"
              required
              name="end"
              value={closes}
              onChange={(e) => setClose(e.target.value)}
            />
          </label>
          {!base && (
            <>
              <label>
                Код изделия
                <input name="sku" required />
              </label>
              <Field label="Заготовки" name="stock" value={24} />
              <Field
                label="Вместимость витрины"
                name="shelf"
                min={1}
                value={48}
              />
              <Field label="Противни" name="capacity" min={1} value={3} />
              <Field label="Температура, °C" name="temperature" value={180} />
              <Field label="Запуск, коп." name="cost" value={6000} />
            </>
          )}
        </div>
        {ymd && opens && closes && (
          <strong aria-live="polite">
            {new Date(ymd + "T00:00:00Z").toLocaleDateString("ru-RU", {
              timeZone: "UTC",
              day: "numeric",
              month: "long",
              year: "numeric",
            })}{" "}
            · {opens}–{closes}
          </strong>
        )}
        {base && (
          <p>
            Печи, заготовки и вместимость скопируются из выбранной смены. Заказы
            нужно будет подтвердить отдельно.
          </p>
        )}
        {error && <p role="alert">{error}</p>}
        <button className="primary" disabled={busy}>
          Создать смену
        </button>
      </form>
    </Dialog>
  );
}

export function PlanDay(p: PanelProps) {
  const { data, latest, totals } = p.work.view;
  const { shift, store, approved, balance, cards } = data;
  const plan = latest ?? approved;
  const tz = store.timezone;
  const path = "shifts/" + shift.id;
  const loads = [...(plan?.loads ?? [])].sort(
    (a, b) => date(a.start) - date(b.start),
  );
  const fixed = (id: string) =>
    Boolean(balance.batches[id] || balance.preparing?.[id]);
  const pending = loads.filter((l) => !fixed(l.id));
  const [chosen, setChosen] = useState("");
  const [reviewed, setReviewed] = useState(0);
  const item = loads.find((l) => l.id === chosen) ?? pending[0] ?? loads[0];
  const [edit, setEdit] = useState<Load>();
  const [resources, setResources] = useState(false);
  const [compare, setCompare] = useState(false);
  const [outcome, setOutcome] = useState(false);
  const [changed, setChanged] = useState<Plan>();
  const [draftError, setDraftError] = useState("");
  const [mode, setMode] = useState<"timeline" | "list">("timeline");
  const [order, setOrder] = useState(false);
  const [deleted, setDeleted] = useState<string[]>([]);
  const manager = p.work.profile.roles.includes("manager");
  const canEdit =
    manager && !balance.closed && p.now < date(shift.end) && p.online;
  const occupied = Object.values(balance.batches).filter(
    (batch) => !batch.yielded,
  ).length;
  const difference = plan?.advice.margin;
  const candidates = plan?.advice.alternatives ?? [];
  const forecast = plan?.advice.forecast;
  const estimate = forecast?.items.find((i) => i.sku_id === item?.card.sku);
  const dailyOnly =
    store.daily_only && p.now >= date(shift.start) && !balance.closed;
  const delayed =
    !dailyOnly &&
    p.now >= date(shift.start) &&
    !balance.closed &&
    (data.cash_paused ||
      !data.complete_to ||
      p.now - date(data.complete_to) > 900000);
  const first = date(shift.start);
  const width = date(shift.end) - first;
  const zoom = width / 60000;
  const scroll = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = scroll.current;
    if (!el || !item) return;
    const track = el.querySelector(".track");
    if (!track) return;
    const px = track.clientWidth / width;
    const visible =
      el.clientWidth - (el.querySelector(".axis > span")?.clientWidth ?? 125);
    const desired = date(item.start) - first;
    const room = Math.max(0, Math.min(60 * 60000, (visible - 155) / px));
    let offset = Math.max(desired - room, 0);
    for (const load of loads.slice().reverse()) {
      const at = date(load.start) - first;
      if (
        at < offset &&
        at + load.card.bake * 60000 > offset &&
        (desired - at) * px < visible - 160
      ) {
        offset = Math.max(at, 0);
      }
    }
    el.scrollLeft = Math.round(offset * px);
  }, [mode, plan?.revision, shift.id, store.id]);
  const begin = (v: string) => ((date(v) - first) / width) * 100 + "%";
  const ticks = Array.from(
    { length: Math.ceil(zoom / 60) },
    (_, i) => first + i * 3600000,
  );
  const open = (load: Load) => {
    setEdit(load);
    setDraftError("");
  };
  function add() {
    const card = Object.values(cards)[0];
    if (!card || !shift.ovens.length) {
      p.notify("Сначала добавьте действующую карту и печь", true);
      return;
    }
    open({
      id: uid(),
      start: iso(
        Math.min(
          date(shift.end) - 300000,
          Math.max(first, Math.ceil(p.now / 300000) * 300000),
        ),
      ),
      trays: 1,
      oven: shift.ovens[0].id,
      card,
    });
  }
  async function publish(
    action: "draft" | "approve",
    value?: { reason: string; loads: Load[] },
  ) {
    const done = await p.run(
      async () => {
        try {
          await api(
            action === "approve"
              ? "plans/" + shift.id + "/approve"
              : path + "/draft",
            store.id,
            "POST",
            action === "approve" && plan?.advice.manager_review
              ? { reviewed_substitution: reviewed === plan.revision }
              : value,
            data.revision,
          );
        } catch (e) {
          if (e instanceof Failure && e.status === 409) {
            const current = await api<View>(path, store.id);
            if (current.latest && current.data.revision !== data.revision)
              setChanged(current.latest);
          }
          setDraftError(message(e));
          throw e;
        }
      },
      action === "draft"
        ? "Черновик сохранён. Пекарь пока видит прежние задания."
        : "План утверждён. Задания доступны пекарю.",
    );
    if (done) {
      setEdit(undefined);
      setCompare(false);
    }
  }
  async function modify(next: Load | null, reason: string) {
    const rest = loads.filter((l) => l.id !== edit?.id);
    await publish("draft", { reason, loads: next ? [...rest, next] : rest });
  }
  return (
    <>
      <div className="heading">
        <div>
          <div className="overline">
            Производство <span> / </span> {time(shift.start, tz)} –{" "}
            {time(shift.end, tz)}
          </div>
          <div className="tools">
            <h1>План дня</h1>
            <span
              className={
                "pill " +
                (balance.closed
                  ? ""
                  : plan?.state === "approved"
                    ? "ok"
                    : "wait")
              }
            >
              {balance.closed
                ? "Смена закрыта"
                : plan?.state === "approved"
                  ? "Утверждён"
                  : plan
                    ? "Черновик"
                    : "Нет плана"}{" "}
              {plan && "· v" + plan.revision}
            </span>
          </div>
        </div>
        <div className="actions">
          <button
            onClick={() => {
              setDeleted([]);
              setOrder(false);
              setResources(true);
            }}
            disabled={balance.closed || !p.online}
          >
            <SlidersHorizontal />
            Ресурсы
          </button>
          {canEdit && p.work.info.automatic && (
            <button
              disabled={
                p.busy ||
                dailyOnly ||
                delayed ||
                !!data.unresolved ||
                !!balance.conflicts.length
              }
              onClick={() =>
                p.run(
                  () => api(path + "/replan", store.id, "POST"),
                  "Расчёт завершён. Проверьте черновик.",
                )
              }
            >
              <RefreshCw />
              Пересчитать
            </button>
          )}
          {canEdit && plan?.state === "draft" && (
            <button className="primary" onClick={() => setCompare(true)}>
              <Check />
              Утвердить
            </button>
          )}
          {canEdit && plan?.state !== "draft" && (
            <button className="primary" onClick={add}>
              <Plus />
              Партия
            </button>
          )}
        </div>
      </div>
      {dailyOnly && (
        <div className="notice">
          Касса передаёт суточные итоги. На сегодня доступен ручной план, на
          завтра можно запросить расчёт.
        </div>
      )}
      {delayed && (
        <div className="notice">
          <TriangleAlert />
          Касса отстаёт более чем на 15 минут. Пересчёт приостановлен до сверки.
        </div>
      )}
      {balance.conflicts.length > 0 && (
        <div className="notice" role="status">
          <TriangleAlert />
          Пересчёт приостановлен. Старшему нужно открыть «Смену пекаря» и
          сверить расхождения · {balance.conflicts.length}
        </div>
      )}
      {data.unresolved > 0 && (
        <div className="notice">Строки кассы на сверке · {data.unresolved}</div>
      )}
      {forecast?.source === "seasonal" && !plan?.advice.warning && (
        <div className="notice">
          Использована сезонная медиана по интервалам наличия.
        </div>
      )}
      {plan?.advice.warning && (
        <div className="notice">{plan.advice.warning}</div>
      )}
      {forecast?.items
        .filter((i) => i.status === "insufficient_data")
        .map((i) => (
          <div className="notice" key={i.sku_id}>
            {cards[i.sku_id]?.name ?? i.sku_id} · Недостаточно истории. Добавьте
            задание вручную.
          </div>
        ))}
      <div className="metrics card">
        <Metric
          name="План выпуска"
          value={loads.reduce((s, l) => s + l.trays * l.card.tray, 0) + " шт."}
          detail={
            quantity(loads.length, "партия", "партии", "партий") + " по графику"
          }
        />
        <Metric
          name="Выпущено"
          value={balance.produced + " шт."}
          detail={"В печи сейчас · " + occupied}
        />
        <Metric
          name="Продано"
          value={balance.sold + " шт."}
          detail={"Списано · " + balance.waste + " шт."}
        />
        <Metric
          name="Маржа по факту"
          open={() => setOutcome(true)}
          value={rub(totals?.margin ?? 0)}
          detail={"Выручка · " + rub(balance.revenue)}
        />
      </div>
      {outcome && (
        <Outcome view={p.work.view} close={() => setOutcome(false)} />
      )}
      <section className="card schedule">
        <div className="row">
          <h2>Загрузка печей</h2>
          <div className="tools">
            <div className="seg">
              <button
                aria-pressed={mode === "timeline"}
                onClick={() => setMode("timeline")}
              >
                Шкала
              </button>
              <button
                aria-pressed={mode === "list"}
                onClick={() => setMode("list")}
              >
                Список
              </button>
            </div>
            {canEdit && plan?.state === "draft" && (
              <button className="text" onClick={add}>
                <Plus />
                Партия
              </button>
            )}
          </div>
        </div>
        {mode === "timeline" ? (
          <div
            className="scroll"
            tabIndex={0}
            role="region"
            aria-label="График работы печей"
            ref={scroll}
          >
            <div
              className="timeline"
              style={{ minWidth: Math.max(630, zoom * 5.12 + 125) }}
            >
              <div className="axis">
                <span>Печь</span>
                <div>
                  {ticks.map((t) => (
                    <small key={t} style={{ left: begin(iso(t)) }}>
                      {time(t, tz)}
                    </small>
                  ))}
                </div>
              </div>
              {shift.ovens.map((oven) => (
                <div className="lane" key={oven.id}>
                  <div>
                    <Flame size={18} />
                    <strong>{oven.name}</strong>
                    <small>
                      {oven.available
                        ? quantity(
                            oven.trays,
                            "противень",
                            "противня",
                            "противней",
                          )
                        : "Недоступна"}
                    </small>
                  </div>
                  <div
                    className="track"
                    onDragOver={(e) => e.preventDefault()}
                    onDrop={(e) => {
                      e.preventDefault();
                      const load = pending.find(
                        (l) => l.id === e.dataTransfer.getData("text/plain"),
                      );
                      if (!load || !canEdit) return;
                      const box = e.currentTarget.getBoundingClientRect();
                      const at =
                        Math.round(
                          (((e.clientX - box.left) / box.width) * width) /
                            300000,
                        ) *
                          300000 +
                        first;
                      open({
                        ...load,
                        oven: oven.id,
                        start: iso(Math.min(at, date(shift.end) - 300000)),
                      });
                    }}
                  >
                    {ticks.map((t) => (
                      <i key={t} style={{ left: begin(iso(t)) }} />
                    ))}
                    {loads
                      .filter((l) => l.oven === oven.id)
                      .map((load) => {
                        const locked = fixed(load.id);
                        const size = (load.card.bake / zoom) * 100;
                        return (
                          <button
                            key={load.id}
                            title={
                              load.card.name +
                              " · " +
                              time(load.start, tz) +
                              " · " +
                              load.trays * load.card.tray +
                              " шт."
                            }
                            className={
                              "bar " +
                              tone(load.card.sku) +
                              (locked ? " fixed" : "") +
                              (load.id === item?.id ? " picked" : "")
                            }
                            style={{
                              left: begin(load.start),
                              width: "calc(" + size + "% - 3px)",
                            }}
                            draggable={canEdit && !locked}
                            onDragStart={(e) =>
                              e.dataTransfer.setData("text/plain", load.id)
                            }
                            onClick={() => setChosen(load.id)}
                          >
                            <strong>{load.card.name}</strong>
                            <small>
                              {locked ? (
                                <Check size={13} />
                              ) : (
                                <GripVertical size={13} />
                              )}
                              {load.trays * load.card.tray} шт.
                            </small>
                          </button>
                        );
                      })}
                    {p.now >= first && p.now < date(shift.end) && (
                      <em
                        className="nowline"
                        style={{ left: begin(iso(p.now)) }}
                      />
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ) : (
          <div
            className="scroll"
            tabIndex={0}
            role="region"
            aria-label="Таблица плана"
          >
            <table>
              <thead>
                <tr>
                  <th>Изделие</th>
                  <th>Печь</th>
                  <th>Выпечка</th>
                  <th>Противни</th>
                  <th>Выкладка</th>
                  <th>Статус</th>
                </tr>
              </thead>
              <tbody>
                {loads.map((l) => (
                  <tr key={l.id}>
                    <td>
                      <button className="text" onClick={() => setChosen(l.id)}>
                        <Product sku={l.card.sku} name={l.card.name} />
                      </button>
                    </td>
                    <td>{shift.ovens.find((o) => o.id === l.oven)?.name}</td>
                    <td>
                      <DateLabel load={l} tz={tz} />
                    </td>
                    <td>
                      {l.trays} × {l.card.tray}
                    </td>
                    <td>
                      {time(
                        date(l.start) + (l.card.bake + l.card.cool) * 60000,
                        tz,
                      )}
                    </td>
                    <td>
                      {balance.batches[l.id]
                        ? "Начата"
                        : fixed(l.id)
                          ? "Подготовка"
                          : "По плану"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {!loads.length ? (
          <Empty>
            Загрузок пока нет. Создайте партию или запустите пересчёт.
          </Empty>
        ) : (
          <div className="legend">
            <span>
              <span className="marker" />
              Текущее время
            </span>
            <span>
              <Check size={15} />
              Начато
            </span>
            <span>
              {canEdit
                ? "Перетащите партию или выберите её для правки"
                : "Нажмите на партию для подробностей"}
            </span>
          </div>
        )}
      </section>
      <div className="split">
        {item && (
          <section className="card feature">
            <div className="kicker">
              <Clock3 size={15} />
              {item.id === pending[0]?.id
                ? "Ближайшая партия"
                : "Выбранная партия"}
            </div>
            <h2>{item.card.name}</h2>
            {item.card.sku.includes("croissant") ? (
              <BreadArt />
            ) : (
              <div className="bigIcon">
                <Flame />
              </div>
            )}
            <p>
              {shift.ovens.find((o) => o.id === item.oven)?.name} ·{" "}
              {item.card.temperature} °C · <DateLabel load={item} tz={tz} />
            </p>
            <div className="tools">
              <b className="large">{item.card.tray * item.trays} шт.</b>
              <span>
                {item.trays} × {item.card.tray} на противне
              </span>
            </div>
            <div className="operation">
              {item.card.thaw > 0 && (
                <span>
                  Разморозка{" "}
                  {time(
                    date(item.start) -
                      (item.card.thaw + item.card.proof) * 60000,
                    tz,
                  )}
                </span>
              )}
              {item.card.proof > 0 && (
                <span>
                  Расстойка{" "}
                  {time(date(item.start) - item.card.proof * 60000, tz)}
                </span>
              )}
              <span>
                Выкладка{" "}
                {time(
                  date(item.start) + (item.card.bake + item.card.cool) * 60000,
                  tz,
                )}
              </span>
              <span>
                Годен до{" "}
                {time(
                  date(item.start) + (item.card.bake + item.card.life) * 60000,
                  tz,
                )}
              </span>
            </div>
            {canEdit && !fixed(item.id) && (
              <button onClick={() => open(item)}>
                Изменить партию <ArrowRight />
              </button>
            )}
          </section>
        )}
        <section className="card detail">
          <div className="row">
            <h2>
              {forecast
                ? store.daily_only
                  ? "Продажи за день"
                  : "Прогноз спроса"
                : "Заказы и остатки"}
            </h2>
            <ChartNoAxesCombined />
          </div>
          {forecast ? (
            <>
              <p>
                {item?.card.name ?? "Смена"} ·{" "}
                {store.daily_only
                  ? "По итогам прошлых недель"
                  : forecast.source === "seasonal"
                    ? "Сезонная оценка"
                    : "До закрытия"}
              </p>
              {estimate && estimate.status === "ok" && (
                <div className="forecast">
                  {[estimate.p10, estimate.p50, estimate.p90].map((v, i) => (
                    <div key={i}>
                      <small>{["P10", "Медиана", "P90"][i]}</small>
                      <b>{v} шт.</b>
                    </div>
                  ))}
                </div>
              )}
              {estimate?.status === "ok" && (
                <p>
                  Риск нехватки текущего остатка ·{" "}
                  {(estimate.deficit * 100).toLocaleString("ru-RU", {
                    maximumFractionDigits: 1,
                  })}
                  %
                </p>
              )}
              {estimate?.status === "insufficient_data" && (
                <p>Нужна ручная оценка для этой позиции.</p>
              )}
              {difference != null && (
                <div className="row">
                  <span>Прибавка к марже по плану</span>
                  <strong>{rub(difference)}</strong>
                </div>
              )}
              <button className="text" onClick={() => setCompare(true)}>
                Основания расчёта <ChevronRight />
              </button>
            </>
          ) : (
            <>
              <p>
                {shift.reserves.length
                  ? "Резерв по подтверждённым заказам"
                  : "Подтверждённых заказов нет"}
              </p>
              {shift.reserves.map((o) => (
                <div className="line" key={o.id}>
                  <span>
                    {cards[o.sku]?.name ?? o.sku} · {time(o.due, tz)}
                  </span>
                  <b>
                    {o.units - (balance.fulfilled?.[o.id] ?? 0)} из {o.units}{" "}
                    шт. к выдаче
                  </b>
                </div>
              ))}
              {Object.values(cards).map((c) => (
                <div className="line" key={c.sku}>
                  <Product sku={c.sku} name={c.name} />
                  <span>
                    {Object.values(balance.lots)
                      .filter((l) => l.sku === c.sku && date(l.expires) > p.now)
                      .reduce((s, l) => s + l.shelf, 0)}{" "}
                    на витрине
                  </span>
                </div>
              ))}
            </>
          )}
        </section>
      </div>
      {edit && (
        <Dialog
          title={
            loads.some((l) => l.id === edit.id)
              ? "Изменить партию"
              : "Новая партия"
          }
          close={() => setEdit(undefined)}
        >
          <form
            className="fields"
            onSubmit={(e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              void modify(
                {
                  id: edit.id,
                  card: cards[field(f, "sku")],
                  oven: field(f, "oven"),
                  trays: num(f, "trays"),
                  start: field(f, "start"),
                },
                field(f, "reason"),
              );
            }}
          >
            <label>
              Изделие
              <select name="sku" defaultValue={edit.card.sku}>
                {Object.values(cards).map((c) => (
                  <option key={c.sku} value={c.sku}>
                    {c.name} · {c.tray} шт. на противне
                  </option>
                ))}
              </select>
            </label>
            <div className="grid2">
              <label>
                Печь
                <select name="oven" defaultValue={edit.oven}>
                  {shift.ovens.map((o) => (
                    <option value={o.id} key={o.id}>
                      {o.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Начало выпечки
                <select name="start" defaultValue={iso(date(edit.start))}>
                  {startChoices(shift, tz)}
                </select>
              </label>
              <Field name="trays" label="Противни" value={edit.trays} min={1} />
            </div>
            <Reasons />
            {draftError && <span role="alert">{draftError}</span>}
            <div className="row">
              {loads.some((l) => l.id === edit.id) && (
                <button
                  type="button"
                  className="danger"
                  onClick={(e) => {
                    const form = e.currentTarget.form!;
                    if (form.reportValidity())
                      void modify(null, field(new FormData(form), "reason"));
                  }}
                >
                  <Trash2 />
                  Убрать
                </button>
              )}
              <button className="primary" disabled={p.busy}>
                Сохранить черновик
              </button>
            </div>
          </form>
        </Dialog>
      )}
      {compare && plan && (
        <Dialog
          title={
            plan.state === "draft" ? "Проверка черновика" : "Обоснование плана"
          }
          close={() => setCompare(false)}
        >
          <p>
            Редакция {plan.revision} · {plan.reason}
          </p>
          {difference != null && (
            <div className="line">
              <strong>Ожидаемая прибавка к марже</strong>
              <strong>{rub(difference)}</strong>
            </div>
          )}
          {loads
            .filter((l) => !fixed(l.id))
            .map((l) => (
              <div className="line" key={l.id}>
                <span>
                  {l.card.name} · {l.trays * l.card.tray} шт.
                </span>
                <b>{time(l.start, tz)}</b>
              </div>
            ))}
          {loads.length > pending.length && (
            <small>
              Уже начато · {loads.length - pending.length}. Эти партии
              сохранены.
            </small>
          )}
          {approved?.loads
            .filter((l) => !loads.some((v) => v.id === l.id))
            .map((l) => (
              <p key={l.id} className="danger">
                Снято задание · {l.card.name}, {time(l.start, tz)}
              </p>
            ))}
          {plan.advice.substitution && (
            <section>
              <h3>Как влияют замены</h3>
              {(["none", "moderate"] as const).map((key) => {
                const option = plan.advice.substitution?.[key];
                return (
                  <div key={key} className="line">
                    <span>
                      {key === "none" ? "Без замен" : "С заменой 30%"}
                    </span>
                    <b>
                      {option
                        ? option.units + " шт. · " + rub(option.margin)
                        : "Нет допустимого графика"}
                    </b>
                  </div>
                );
              })}
              {plan.advice.manager_review && plan.state === "draft" && (
                <label className="tools">
                  <input
                    type="checkbox"
                    checked={reviewed === plan.revision}
                    onChange={(e) =>
                      setReviewed(e.target.checked ? plan.revision : 0)
                    }
                  />
                  Я сравнил варианты и подтверждаю выбор партии
                </label>
              )}
            </section>
          )}
          {candidates.length > 0 && (
            <>
              <h3>Варианты выпуска</h3>
              <div
                className="scroll"
                tabIndex={0}
                role="region"
                aria-label="Таблица плана"
              >
                <table className="options">
                  <thead>
                    <tr>
                      <th>Допечь</th>
                      <th>Ожид. продажи</th>
                      <th>Прибавка</th>
                    </tr>
                  </thead>
                  <tbody>
                    {candidates.map((o, i) => (
                      <tr
                        key={i}
                        className={o.selected ? "selected-option" : undefined}
                      >
                        <td>
                          {o.units} шт.
                          {o.selected && (
                            <Check size={16} aria-label="Рекомендовано" />
                          )}
                        </td>
                        <td>{o.expected_sales.toLocaleString("ru-RU")}</td>
                        <td>{rub(o.margin)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {candidates.length > 1 && (
                <details>
                  <summary>Состав вариантов и списания</summary>
                  {candidates.map((o, i) => (
                    <div className="option-breakdown" key={i}>
                      <strong>
                        {i + 1}. {o.units} шт. · {rub(o.margin)}{" "}
                        {o.selected ? " · Выбран" : ""}
                      </strong>
                      {o.loads?.map((row, idx) => (
                        <div key={idx}>
                          {time(row.at, tz)} · {cards[row.sku]?.name ?? row.sku}{" "}
                          · {row.trays} × {cards[row.sku]?.tray ?? "?"} ·{" "}
                          {shift.ovens.find((v) => v.id === row.oven)?.name}
                        </div>
                      ))}
                      {o.waste != null && (
                        <small>
                          Ожидается к списанию ·{" "}
                          {o.waste.toLocaleString("ru-RU")} шт.
                        </small>
                      )}
                    </div>
                  ))}
                </details>
              )}
            </>
          )}
          {plan.advice.costs && (
            <details>
              <summary>Затраты выбранного плана</summary>
              {(
                [
                  ["Дополнительный выпуск", plan.advice.costs.production],
                  ["Запуск печей", plan.advice.costs.startup],
                  ["Сверхурочная работа", plan.advice.costs.overtime],
                  ["Изменение графика", plan.advice.costs.change],
                  ["Ожидаемая утилизация", plan.advice.expected_disposal ?? 0],
                ] as const
              ).map(([name, value]) => (
                <div className="line" key={name}>
                  <span>{name}</span>
                  <b>{rub(value)}</b>
                </div>
              ))}
            </details>
          )}
          {forecast && (
            <p>
              Прогноз {plan.model}. Из выручки вычтены затраты всего выпуска и
              запуска. Фактический результат поступит после продаж.
            </p>
          )}
          {plan.state === "draft" && canEdit && (
            <button
              className="primary full"
              disabled={
                p.busy ||
                (!!plan.advice.manager_review && reviewed !== plan.revision)
              }
              onClick={() => publish("approve")}
            >
              <Check />
              Выдать задания пекарю
            </button>
          )}
        </Dialog>
      )}
      {changed && (
        <Dialog title="Редакция изменилась" close={() => setChanged(undefined)}>
          <p>
            Была версия {data.revision}. Сохранена версия {changed.revision} ·{" "}
            {changed.reason}
          </p>
          {changed.loads.map((l) => (
            <div className="line" key={l.id}>
              <span>
                {l.card.name} · {l.trays} противня
              </span>
              {time(l.start, tz)}
            </div>
          ))}
          <button
            className="primary"
            onClick={async () => {
              await p
                .sync()
                .then(() => {
                  setCompare(false);
                  setChanged(undefined);
                  setEdit(undefined);
                })
                .catch((e) => p.notify(message(e), true));
            }}
          >
            Загрузить новую редакцию
          </button>
        </Dialog>
      )}
      {resources && (
        <Dialog title="Ресурсы и заказы" close={() => setResources(false)}>
          <form
            className="fields"
            onSubmit={async (e) => {
              e.preventDefault();
              try {
                const f = new FormData(e.currentTarget);
                const reserves = shift.reserves.filter(
                  (r) => !deleted.includes(r.id),
                );
                if (order)
                  reserves.push({
                    id: uid(),
                    sku: field(f, "sku"),
                    units: num(f, "order"),
                    due: instant(shift.start, tz, field(f, "due")),
                  });
                const ok = await p.run(
                  () =>
                    api(path + "/resources", store.id, "PUT", {
                      generation: data.generation,
                      available: Object.fromEntries(
                        shift.ovens.map((o) => [o.id, f.has(o.id)]),
                      ),
                      blanks: Object.fromEntries(
                        Object.keys(shift.blanks).map((sku) => [
                          sku,
                          num(f, "blank-" + sku),
                        ]),
                      ),
                      reserves,
                      reason: field(f, "reason"),
                    }),
                  "Ресурсы обновлены",
                );
                if (ok) setResources(false);
              } catch (e) {
                p.notify(message(e), true);
              }
            }}
          >
            <h3>Доступность печей</h3>
            <div className="tools">
              {shift.ovens.map((o) => (
                <label key={o.id} className="check">
                  <input
                    type="checkbox"
                    name={o.id}
                    defaultChecked={o.available}
                  />
                  {o.name}
                </label>
              ))}
            </div>
            <h3>Заготовки на смену</h3>
            <div className="grid2">
              {Object.entries(shift.blanks).map(([sku, n]) => (
                <Field
                  key={sku}
                  name={"blank-" + sku}
                  label={cards[sku]?.name ?? sku}
                  value={n}
                />
              ))}
            </div>
            <h3>Подтверждённые заказы</h3>
            {shift.reserves
              .filter((r) => !deleted.includes(r.id))
              .map((r) => (
                <div className="line" key={r.id}>
                  {cards[r.sku]?.name ?? r.sku} · {r.units} шт. к{" "}
                  {time(r.due, tz)}
                  <small>
                    № {r.id} · выдано {balance.fulfilled?.[r.id] ?? 0} шт.
                  </small>
                  {manager && !balance.fulfilled?.[r.id] && (
                    <button
                      type="button"
                      className="text danger"
                      onClick={() => setDeleted([...deleted, r.id])}
                    >
                      Снять
                    </button>
                  )}
                </div>
              ))}
            {manager && (
              <button
                type="button"
                className="text"
                onClick={() => setOrder(!order)}
              >
                {order ? "Отменить добавление" : "+ Добавить заказ"}
              </button>
            )}
            {order && (
              <>
                <label>
                  Изделие
                  <select name="sku" required>
                    {Object.values(cards).map((c) => (
                      <option value={c.sku} key={c.sku}>
                        {c.name}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="grid2">
                  <Field name="order" min={1} label="Количество" />
                  <label>
                    Время выдачи
                    <input type="time" required name="due" />
                  </label>
                </div>
              </>
            )}
            <Reasons />
            <button className="primary" disabled={p.busy}>
              Сохранить изменения
            </button>
          </form>
        </Dialog>
      )}
    </>
  );
}
