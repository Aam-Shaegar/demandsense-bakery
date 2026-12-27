import { useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  ChevronRight,
  Clock3,
  Flame,
  Play,
  Timer,
} from "lucide-react";
import { api, date, time, iso, uid, field, num, elapsed } from "./client";
import { BreadArt, Dialog, Empty, Field, Product, Reasons } from "./ui";
import type {
  BatchAction,
  Balance,
  DisplayAction,
  Facts,
  Load,
  PanelProps,
} from "./types";

const labels: Record<string, string> = {
  count: "Пересчёт",
  empty: "Пустая витрина",
  restock: "Пополнение",
  thaw: "Начать разморозку",
  proof: "Начать расстойку",
  start: "Запустить выпечку",
  yield: "Записать выход",
  shelf: "Выложить на витрину",
  waste: "Списать",
  transfer_out: "Передать в другую точку",
  done: "Выложено",
};
function step(load: Load, balance: Balance) {
  const batch = balance.batches[load.id];
  if (!batch) {
    const prep = balance.preparing?.[load.id];
    const { thaw, proof } = load.card;
    const units = load.trays * load.card.tray;
    const start = date(load.start);
    if (thaw && !prep?.thawing)
      return {
        kind: "thaw",
        at: start - (thaw + proof) * 60000,
        units,
      } as const;
    const thawed = prep?.thawing ? date(prep.thawing) + thaw * 60000 : 0;
    if (proof && !prep?.proofing)
      return {
        kind: "proof",
        at: Math.max(start - proof * 60000, thawed),
        units,
      } as const;
    const ready = prep?.proofing ? date(prep.proofing) + proof * 60000 : thawed;
    return { kind: "start", at: Math.max(start, ready), units } as const;
  }
  if (!batch.yielded)
    return {
      kind: "yield",
      at: date(batch.started) + load.card.bake * 60000,
      units: load.trays * load.card.tray,
    } as const;
  const placed = Object.values(batch.placed).reduce((a, b) => a + b, 0);
  const left = Math.min(
    batch.good - placed,
    (balance.lots[load.id]?.quantity ?? 0) -
      (balance.lots[load.id]?.shelf ?? 0),
  );
  return {
    kind: left > 0 ? "shelf" : "done",
    at: date(batch.yielded) + load.card.cool * 60000,
    units: left > 0 ? left : placed,
  } as const;
}

export function Baker(p: PanelProps) {
  const { data, events } = p.work.view;
  const { approved, store, balance, shift, cards } = data;
  const tz = store.timezone;
  const path = "shifts/" + shift.id;
  const lead = p.work.profile.roles.includes("lead");
  const [selected, setSelected] = useState("");
  const [dialog, setDialog] = useState("");
  const [fact, setFact] = useState<Facts>();
  const [error, setError] = useState("");
  const [diff, setDiff] = useState<Record<string, number>>();
  const [resolve, setResolve] = useState("");
  const discrepancy = balance.discrepancies?.[resolve];
  const [sku, setSku] = useState("");
  const expired = p.now >= date(shift.end);
  const active = !expired && !balance.closed && p.now >= date(shift.start);
  const issued = new Map(approved?.loads.map((load) => [load.id, load]));
  for (const prep of Object.values(balance.preparing ?? {}))
    issued.set(prep.load.id, prep.load);
  for (const batch of Object.values(balance.batches))
    issued.set(batch.load.id, batch.load);
  const all = [...issued.values()]
    .map((load) => ({ load, ...step(load, balance) }))
    .sort(
      (a, b) =>
        Number(a.kind === "done") - Number(b.kind === "done") || a.at - b.at,
    );
  const current =
    all.find((x) => x.load.id === selected) ??
    all.find((x) => x.kind !== "done") ??
    all[0];
  const card = current?.load.card;
  const choices = new Map(
    [...Object.values(cards), ...all.map((row) => row.load.card)].map((c) => [
      c.sku,
      c,
    ]),
  );
  const action = current?.kind;
  const due = current?.at ?? p.now;
  const tooEarly =
    (action !== "start" || !!balance.preparing?.[current?.load.id]) &&
    p.now < due;
  const timed = ["start", "thaw", "proof"].includes(dialog);
  const planned = current
    ? date(current.load.start) -
      (dialog === "thaw"
        ? current.load.card.thaw + current.load.card.proof
        : dialog === "proof"
          ? current.load.card.proof
          : 0) *
        60000
    : 0;
  const disabled = !active || tooEarly || p.busy || action === "done";
  const oven = shift.ovens.find((o) => o.id === current?.load.oven);
  const open = (name: string) => {
    setDialog(name);
    setError("");
    setDiff(undefined);
  };
  const close = () => setDialog("");
  const post = async (route: string, value: unknown, text: string) => {
    if (await p.run(() => api(path + route, store.id, "POST", value), text))
      close();
    else setError("Сохранение не подтверждено. Проверьте данные и соединение.");
  };
  const options = [...choices.values()].map((c) => (
    <option value={c.sku} key={c.sku}>
      {c.name}
    </option>
  ));
  const failures = error ? <p role="alert">{error}</p> : null;
  async function submit(f: FormData) {
    if (!current || !approved) return;
    const reason = field(f, "reason");
    const amount = timed ? 0 : num(f, "units");
    const reject = num(f, "reject");
    if (dialog === "yield" && amount + reject !== current.units) {
      setError("Сумма выхода и брака должна быть " + current.units);
      return;
    }
    if (dialog === "yield" && reject > 0 && !reason) {
      setError("Укажите причину брака");
      return;
    }
    if (dialog === "shelf" && amount > current.units) {
      setError("Осталось выложить " + current.units + " шт.");
      return;
    }
    const value: BatchAction = {
      key: uid(),
      kind: dialog as BatchAction["kind"],
      at: iso(p.now),
      batch: current.load.id,
      plan:
        balance.batches[current.load.id]?.plan ??
        balance.preparing?.[current.load.id]?.plan ??
        approved.revision,
      units: amount,
      reject,
      reason: reason || undefined,
    };
    if (await p.record(value)) {
      setSelected("");
      close();
    } else
      setError("Запись не сохранена. Проверьте время, остаток и статус смены.");
  }
  return (
    <>
      <div className="heading">
        <div>
          <div className="overline">
            Задания · {time(shift.start, tz)} – {time(shift.end, tz)}
          </div>
          <h1>Смена пекаря</h1>
        </div>
        <div className="syncbox">
          <Clock3 size={17} />
          <div>
            Синхронизация · {time(data.as_of, tz)}
            <small>
              {p.work.pending.length
                ? "Ожидают отправки · " + p.work.pending.length
                : "Очередь пуста"}
            </small>
          </div>
        </div>
      </div>
      {!active && (
        <div className="notice">
          {balance.closed
            ? "Смена закрыта"
            : expired
              ? "Срок плана истёк. Запуск новых операций заблокирован."
              : "Смена ещё не началась"}
        </div>
      )}
      {balance.conflicts.map((key) => {
        const gap = balance.discrepancies?.[key];
        return (
          <div className="notice" role="status" key={key}>
            <AlertTriangle />
            {gap ? (
              <span>
                {choices.get(gap.sku)?.name ?? gap.sku} · {time(gap.at, tz)}. На
                витрине {gap.actual} шт., по журналу {gap.expected} шт.
              </span>
            ) : (
              <span>
                Начата работа по отменённому заданию {key.slice(0, 8)}
              </span>
            )}
            {lead && (
              <button
                disabled={!p.online || p.busy}
                onClick={() => {
                  setResolve(key);
                  open("resolve");
                }}
              >
                Разобрать
              </button>
            )}
          </div>
        );
      })}
      {!approved ? (
        <section className="card">
          <Empty>
            Управляющий ещё не выдал план. Обновите смену после утверждения.
          </Empty>
        </section>
      ) : !all.length ? (
        <section className="card">
          <Empty>В выданном плане нет заданий</Empty>
        </section>
      ) : (
        current &&
        card && (
          <div className="bakergrid">
            <section className="bake card">
              <div className="kicker">
                <Flame size={17} />
                {oven?.name} · {card.temperature} °C
              </div>
              <h2>{card.name}</h2>
              <p>
                Противни · {current.load.trays} × {card.tray} шт. · Всего{" "}
                {current.load.trays * card.tray} шт.
              </p>
              {!!balance.batches[current.load.id]?.reject && (
                <p>Брак · {balance.batches[current.load.id].reject} шт.</p>
              )}
              {card.sku.includes("croissant") && <BreadArt />}
              {(card.thaw > 0 || card.proof > 0) && (
                <p className="prepTime">
                  {[
                    card.thaw ? "Разморозка " + card.thaw + " мин" : "",
                    card.proof ? "Расстойка " + card.proof + " мин" : "",
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                  <span>Печь по плану в {time(current.load.start, tz)}</span>
                </p>
              )}
              <div className="timer">
                <span>
                  <Timer size={20} />
                  {action === "done"
                    ? "Выкладка завершена"
                    : p.now >= due
                      ? "Пора выполнить"
                      : "До действия"}
                </span>
                <b>
                  {action === "done" ? (
                    <Check />
                  ) : (
                    elapsed(Math.max(0, due - p.now))
                  )}
                </b>
              </div>
              <button
                className="primary full"
                disabled={disabled}
                onClick={() => open(action)}
              >
                {action === "start" ? <Play /> : <Check />}
                {labels[action]}
                {action === "shelf" && " · " + current.units + " шт."}
              </button>
              <div className="bakeSteps">
                {[
                  ["Выпечка", card.bake + " мин"],
                  ["Охлаждение", card.cool + " мин"],
                  ["Срок", card.life + " мин"],
                ].map(([label, v]) => (
                  <div key={label}>
                    <small>{label}</small>
                    <strong>{v}</strong>
                  </div>
                ))}
              </div>
              <details>
                <summary>Почему эта партия</summary>
                <p>
                  {approved.reason}.{" "}
                  {approved.model ? "Модель " + approved.model + ". " : ""}Карта
                  v{card.version}. Время на разморозку и расстойку ·{" "}
                  {card.thaw + card.proof} мин. Изменение задания согласуйте с
                  управляющим.
                </p>
                {approved.advice.forecast?.items
                  .filter((i) => i.sku_id === card.sku && i.status === "ok")
                  .map((i) => (
                    <p key={i.sku_id}>
                      Спрос до закрытия · {i.p10}–{i.p90} шт., медиана {i.p50}.
                    </p>
                  ))}
              </details>
            </section>
            <section className="card tasklist">
              <div className="row">
                <h2>Очередь заданий</h2>
                <span className="pill ok">v{approved.revision}</span>
              </div>
              {all.map((row) => (
                <button
                  className={
                    row.load.id === current.load.id ? "task active" : "task"
                  }
                  key={row.load.id}
                  onClick={() => setSelected(row.load.id)}
                >
                  <b>{time(row.at, tz)}</b>
                  <div>
                    <strong>{row.load.card.name}</strong>
                    <small>
                      {labels[row.kind]} · {row.units} шт.
                    </small>
                  </div>
                  {row.kind === "done" ? <Check /> : <ChevronRight />}
                </button>
              ))}
              <div className="line">
                <span>Выпущено</span>
                <b>{balance.produced} шт.</b>
              </div>
              <div className="line">
                <span>Списано</span>
                <b>{balance.waste} шт.</b>
              </div>
            </section>
          </div>
        )
      )}
      <section className="card detail">
        <div className="row">
          <h2>Витрина</h2>
          <div className="tools">
            {lead && (
              <button
                disabled={!active || !p.online}
                onClick={() => open("opening")}
              >
                Начальный остаток
              </button>
            )}
            <button
              disabled={!active || (!p.online && !approved) || !choices.size}
              onClick={() => open("check")}
            >
              Пересчёт и наличие
            </button>
          </div>
        </div>
        {Object.values(balance.lots).length ? (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Изделие</th>
                  <th>Партия</th>
                  <th>В точке</th>
                  <th>На витрине</th>
                  <th>Годен до</th>
                  <th>Действие</th>
                </tr>
              </thead>
              <tbody>
                {Object.values(balance.lots).map((lot) => (
                  <tr key={lot.batch}>
                    <td>
                      <Product
                        sku={lot.sku}
                        name={choices.get(lot.sku)?.name ?? lot.sku}
                      />
                    </td>
                    <td>{lot.batch.slice(0, 10)}</td>
                    <td>{lot.quantity}</td>
                    <td>{lot.shelf}</td>
                    <td>
                      {time(lot.expires, tz)}{" "}
                      {date(lot.expires) <= p.now && "· срок истёк"}
                    </td>
                    <td>
                      <button
                        className="text"
                        disabled={
                          !active || !lot.quantity || (!p.online && !approved)
                        }
                        onClick={() => {
                          setSku(lot.batch);
                          open("move");
                        }}
                      >
                        Движение <ArrowRight />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>Остатков пока нет. После выхода здесь появятся партии.</Empty>
        )}
      </section>
      {lead && (
        <section className="card detail">
          <div className="row">
            <h2>Журнал смены</h2>
            <button
              disabled={balance.closed || !p.online}
              onClick={() => open("close")}
            >
              Закрыть смену
            </button>
          </div>
          {events
            .filter((e) => e.source === "tablet")
            .reverse()
            .map((e) => (
              <div className="line journal" key={e.key}>
                <b>{time(e.at, tz)}</b>
                <div>
                  {labels[e.detail.kind]} ·{" "}
                  {e.detail.load?.card.name ??
                    e.detail.batch?.slice(0, 8) ??
                    e.detail.sku}{" "}
                  · {e.detail.units ?? e.detail.good ?? e.detail.load?.trays}
                  <small>
                    {e.actor} · v{e.revision} {e.detail.reason}
                  </small>
                </div>
                {e.detail.batch && !balance.closed && (
                  <button
                    className="text"
                    onClick={() => {
                      setFact(e);
                      open("correct");
                    }}
                  >
                    Исправить
                  </button>
                )}
              </div>
            ))}
          {!events.some((e) => e.source === "tablet") && (
            <Empty>Фактов с планшета пока нет</Empty>
          )}
        </section>
      )}
      {["thaw", "proof", "start", "yield", "shelf"].includes(dialog) &&
        current &&
        card && (
          <Dialog title={labels[dialog]} close={close}>
            <form
              className="fields"
              onSubmit={(e) => {
                e.preventDefault();
                void submit(new FormData(e.currentTarget));
              }}
            >
              <h3>
                {card.name} · {current.units} шт.
              </h3>
              <p>
                {oven?.name} · {card.temperature} °C · {time(p.now, tz)}
              </p>
              {!timed && (
                <Field
                  name="units"
                  label={
                    dialog === "yield" ? "Годные изделия" : "Выложить, шт."
                  }
                  value={current.units}
                  min={dialog === "yield" ? 0 : 1}
                />
              )}
              {dialog === "yield" && (
                <Field name="reject" label="Брак" value={0} />
              )}
              {timed && Math.abs(p.now - planned) > 300000 ? (
                <Reasons />
              ) : (
                <label>
                  Причина отклонения
                  <input
                    name="reason"
                    maxLength={120}
                    placeholder="Если изменилось время или есть брак"
                  />
                </label>
              )}
              {failures}
              <button className="primary" disabled={p.busy}>
                Подтвердить
              </button>
            </form>
          </Dialog>
        )}
      {dialog === "move" && (
        <Dialog title="Движение партии" close={close}>
          <form
            className="fields"
            onSubmit={async (e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              const item: BatchAction = {
                key: uid(),
                kind: field(f, "kind") === "waste" ? "waste" : "transfer_out",
                batch: sku,
                at: iso(p.now),
                units: num(f, "units"),
                reject: 0,
                reason: field(f, "reason"),
                plan: approved?.revision ?? 1,
              };
              if (!approved)
                await post("/actions", [item], "Движение зарегистрировано");
              else if (await p.record(item)) close();
              else setError("Проверьте количество и причину движения.");
            }}
          >
            <label>
              Операция
              <select name="kind">
                <option value="waste">Списать</option>
                <option value="transfer_out">Передать в другую точку</option>
              </select>
            </label>
            <Field
              label="Количество"
              min={1}
              name="units"
              value={balance.lots[sku]?.quantity}
            />
            <Reasons />
            {failures}
            <button className="primary">Зарегистрировать</button>
          </form>
        </Dialog>
      )}
      {["opening", "check"].includes(dialog) && (
        <Dialog
          title={
            dialog === "opening" ? "Остаток на начало" : "Наличие на витрине"
          }
          close={close}
        >
          <form
            className="fields"
            onSubmit={async (e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              const kind = field(f, "kind");
              const units = kind === "empty" ? 0 : num(f, "units");
              if (dialog === "check" && approved) {
                if (kind === "restock" && units <= 0) {
                  setError("Укажите положительный остаток после пополнения");
                  return;
                }
                const product = field(f, "sku");
                const expected = Object.values(balance.lots)
                  .filter(
                    (lot) => lot.sku === product && date(lot.expires) > p.now,
                  )
                  .reduce((n, lot) => n + lot.shelf, 0);
                if (
                  await p.record({
                    kind: kind as DisplayAction["kind"],
                    key: uid(),
                    at: iso(p.now),
                    sku: product,
                    units,
                  })
                ) {
                  close();
                  if (units !== expected)
                    p.notify(
                      "Расхождение с учётом планшета · " +
                        (units - expected) +
                        " шт. Сверьте кассу и журнал.",
                      true,
                    );
                } else setError("Проверьте количество и статус смены");
                return;
              }
              const detail =
                dialog === "opening"
                  ? {
                      kind: "opening",
                      lot: {
                        batch: field(f, "batch"),
                        sku: field(f, "sku"),
                        quantity: units,
                        shelf: units,
                        expires: iso(p.now + num(f, "life") * 60000),
                      },
                    }
                  : { kind, sku: field(f, "sku"), units };
              let delta = 0;
              if (
                await p.run(async () => {
                  const result = await api<{ difference: number | null }>(
                    path + "/observations",
                    store.id,
                    "POST",
                    { key: uid(), detail },
                  );
                  delta = result.difference ?? 0;
                }, "Наблюдение записано")
              ) {
                close();
                if (delta)
                  p.notify(
                    "Расхождение с учётом · " +
                      delta +
                      " шт. Проверьте журнал.",
                    true,
                  );
              } else setError("Не удалось сохранить наблюдение");
            }}
          >
            <label>
              Изделие
              <select name="sku" required>
                {options}
              </select>
            </label>
            {dialog === "opening" ? (
              <>
                <label>
                  Номер партии
                  <input
                    name="batch"
                    required
                    pattern="[a-zA-Z0-9][a-zA-Z0-9_.\-]*"
                  />
                </label>
                <Field
                  name="life"
                  label="Осталось минут до окончания срока"
                  min={1}
                />
              </>
            ) : (
              <label>
                Событие
                <select name="kind">
                  <option value="count">Пересчёт</option>
                  <option value="empty">Товар закончился</option>
                  <option value="restock">Витрина пополнена</option>
                </select>
              </label>
            )}
            <Field name="units" label="На витрине, шт." value={0} />
            {failures}
            <button className="primary">Записать факт</button>
          </form>
        </Dialog>
      )}
      {dialog === "resolve" && (
        <Dialog
          title={discrepancy ? "Сверка витрины" : "Подтвердить начало работы"}
          close={close}
        >
          <form
            className="fields"
            onSubmit={(e) => {
              e.preventDefault();
              void post(
                "/resolve/" + resolve,
                { reason: field(new FormData(e.currentTarget), "reason") },
                discrepancy
                  ? "Сверка витрины подтверждена"
                  : "Начало работы подтверждено старшим",
              );
            }}
          >
            <p>
              {discrepancy ? (
                <>
                  {choices.get(discrepancy.sku)?.name ?? discrepancy.sku} в{" "}
                  {time(discrepancy.at, tz)}. На витрине {discrepancy.actual}{" "}
                  шт., по журналу {discrepancy.expected} шт. Проверьте кассу и
                  движения партий. Укажите, почему остаток в журнале теперь
                  верен. Подтверждение не меняет количество.
                </>
              ) : (
                <>
                  Пекарь начал работу по отменённому заданию. Выпуск остаётся в
                  журнале. Опишите результат сверки.
                </>
              )}
            </p>
            <Reasons />
            {failures}
            <button className="primary">Подтвердить факт</button>
          </form>
        </Dialog>
      )}
      {dialog === "correct" && fact && (
        <Dialog title="Исправить с подтверждением" close={close}>
          <form
            className="fields"
            onSubmit={(e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              void post(
                "/correct/" + fact.key,
                {
                  previous: fact.revision,
                  units: num(f, "units"),
                  reject: num(f, "reject"),
                  reason: field(f, "reason"),
                },
                "Новая ревизия записана",
              );
            }}
          >
            <p>Исходная запись v{fact.revision} сохранится в истории.</p>
            <Field
              label="Количество"
              name="units"
              value={fact.detail.units ?? fact.detail.good}
            />
            {fact.detail.kind === "yield" && (
              <Field label="Брак" name="reject" value={fact.detail.reject} />
            )}
            <Reasons />
            {failures}
            <button className="primary">Подтверждаю исправление</button>
          </form>
        </Dialog>
      )}
      {dialog === "close" && (
        <Dialog title="Закрытие смены" close={close}>
          <form
            className="fields"
            onSubmit={async (e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              const counted = Object.fromEntries(
                Object.keys(balance.lots).map((key) => [key, num(f, key)]),
              );
              let discrepancies: Record<string, number> | undefined;
              const success = await p.run(async () => {
                const r = await api<{
                  closed: boolean;
                  differences: Record<string, number>;
                }>(path + "/close", store.id, "POST", {
                  key: uid(),
                  counted,
                  cash_reason: field(f, "cash_reason") || null,
                  preparation_reason: field(f, "preparation_reason") || null,
                  reason: field(f, "reason") || null,
                });
                if (!r.closed) discrepancies = r.differences;
              }, "Пересчёт обработан");
              if (discrepancies) setDiff(discrepancies);
              else if (success) close();
              else
                setError(
                  "Проверьте выход всех партий и нерешённые расхождения",
                );
            }}
          >
            <p>
              Убедитесь, что все планшеты отправили очередь. Введите
              пересчитанный остаток каждой партии. Закрытая смена не принимает
              новые факты.
            </p>
            {Object.keys(balance.preparing ?? {}).length > 0 && (
              <label>
                Остались заготовки без выпуска. Укажите причину и действие по
                каждой партии
                {Object.values(balance.preparing ?? {}).map((prep) => (
                  <small key={prep.load.id}>
                    {prep.load.card.name} ·{" "}
                    {prep.load.trays * prep.load.card.tray} шт.
                  </small>
                ))}
                <input
                  name="preparation_reason"
                  required
                  maxLength={120}
                  pattern=".*\S.*"
                />
              </label>
            )}
            {(data.cash_paused ||
              !data.complete_to ||
              date(data.complete_to) < Math.min(p.now, date(shift.end))) && (
              <label>
                Подтверждаю сверку кассы до закрытия
                <input
                  name="cash_reason"
                  required
                  maxLength={120}
                  placeholder="Как проверена полнота чеков"
                  pattern=".*\S.*"
                />
              </label>
            )}
            {Object.values(balance.lots).map((lot) => (
              <Field
                key={lot.batch}
                name={lot.batch}
                label={lot.sku + " · " + lot.batch.slice(0, 8)}
                value={lot.quantity}
              />
            ))}
            {diff && (
              <>
                <p>
                  Расхождения ·{" "}
                  {Object.entries(diff)
                    .map(([k, v]) => k.slice(0, 8) + " " + v + " шт.")
                    .join(", ")}
                </p>
                <Reasons />
              </>
            )}
            {failures}
            <button className="primary">
              {diff ? "Подтверждаю расхождение" : "Сверить и закрыть"}
            </button>
          </form>
        </Dialog>
      )}
    </>
  );
}
