import { useState } from "react";
import { api, field, num, rub, time, message, iso, date } from "./client";
import {
  ArrowRight,
  Check,
  Download,
  FileUp,
  Plus,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { Dialog, Empty, Field, Metric, Product, Reasons } from "./ui";
import { Outcome } from "./outcome";
import type { Card, PanelProps, Total, View, Store, Profile } from "./types";

import {
  useRows,
  useStoreData,
  Wait,
  MonthPanel,
  HealthPanel,
  PilotPanel,
  ModelPanel,
} from "./reports";
type CardProps = Pick<PanelProps, "busy" | "now" | "run"> & {
  store: Store;
  profile: Profile;
  openShift: () => void;
  initial: boolean;
};
export function Cards(p: CardProps) {
  const { rows, error } = useStoreData<Card[]>(
    "cards",
    p.store.id,
    p.profile.now,
  );
  const [edit, setEdit] = useState<Card | null>();
  const [failed, setFailed] = useState("");
  const { store } = p;
  const tech = p.profile.roles.includes("technologist");
  const manager = p.profile.roles.includes("manager");
  if (!rows || error) return <Wait error={error} />;
  const latest = rows.filter(
    (c, i) => rows.findIndex((o) => o.sku === c.sku) === i,
  );
  const open = (c: Card | null) => {
    setEdit(c);
    setFailed("");
  };
  return (
    <>
      <div className="heading">
        <div>
          <div className="overline">Справочник изделий</div>
          <h1>Технологические карты</h1>
        </div>
        {tech && (
          <button className="primary" onClick={() => open(null)}>
            <Plus />
            Новая карта
          </button>
        )}
      </div>
      {p.initial && manager && rows.some((r) => r.approved) && (
        <div className="readyBanner">
          <div>
            <strong>Есть утверждённые изделия</strong>
            <p>Укажите заготовки и вместимость витрины для первой смены.</p>
          </div>
          <button className="primary" onClick={p.openShift}>
            Создать смену <ArrowRight />
          </button>
        </div>
      )}
      <div className="cards">
        {latest.map((c) => (
          <section className="card recipe" key={c.sku}>
            <div className="row">
              <Product sku={c.sku} name={c.name} />
              <span className={"pill " + (c.approved ? "ok" : "wait")}>
                {c.approved ? "Утверждена" : "Черновик"}
              </span>
            </div>
            <p>
              {c.sku} · v{c.version} ·{" "}
              {new Date(c.valid_from).toLocaleDateString("ru-RU", {
                timeZone: store.timezone,
              })}
            </p>
            <div className="line">
              <span>Выпечка</span>
              <strong>
                {c.temperature} °C · {c.bake} мин
              </strong>
            </div>
            <div className="line">
              <span>Выход с противня</span>
              <strong>{c.tray} шт.</strong>
            </div>
            <div className="line">
              <span>Срок реализации</span>
              <strong>{c.life} мин</strong>
            </div>
            <div className="line">
              <span>Затраты / цена</span>
              <strong>
                {rub(c.cost)} / {rub(c.price)}
              </strong>
            </div>
            <details>
              <summary>История и состав</summary>
              {rows
                .filter((x) => x.sku === c.sku)
                .map((v) => (
                  <p key={v.version}>
                    v{v.version} · {v.approved ? "Утверждена" : "Черновик"} ·{" "}
                    {v.name} · {v.thaw} мин разморозки, {v.proof} мин расстойки,{" "}
                    {v.cool} мин охлаждения. Состав ·{" "}
                    {Object.entries(v.ingredients)
                      .map(([k, n]) => k + " × " + n)
                      .join(", ") || "нет данных"}
                  </p>
                ))}
            </details>
            <div className="row">
              {tech && (
                <button className="text" onClick={() => open(c)}>
                  Изменить <ArrowRight />
                </button>
              )}
              {manager && !c.approved && (
                <button
                  disabled={p.busy}
                  onClick={() =>
                    p.run(
                      () =>
                        api(
                          "cards/" + c.sku + "/" + c.version + "/approve",
                          store.id,
                          "POST",
                        ),
                      "Карта утверждена",
                    )
                  }
                >
                  <Check />
                  Утвердить
                </button>
              )}
            </div>
          </section>
        ))}
      </div>
      {!latest.length && (
        <Empty>Создайте карту или примите справочник из 1С.</Empty>
      )}
      {edit !== undefined && (
        <Dialog
          close={() => setEdit(undefined)}
          title={edit ? "Новая версия карты" : "Новая карта"}
        >
          <form
            className="fields"
            onSubmit={async (e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              try {
                const ingredients = Object.fromEntries(
                  field(f, "ingredients")
                    .split(",")
                    .filter(Boolean)
                    .map((part) => {
                      const [key, n] = part.trim().split("=");
                      if (!key || !Number.isInteger(Number(n)) || Number(n) < 1)
                        throw new Error(
                          "Состав задаётся в виде flour=60, butter=20",
                        );
                      return [key, Number(n)];
                    }),
                );
                const value = {
                  name: field(f, "name"),
                  sku: field(f, "sku"),
                  group: field(f, "group"),
                  version: (edit?.version ?? 0) + 1,
                  valid_from: iso(p.now + num(f, "delay") * 60000),
                  tray: num(f, "tray"),
                  temperature: num(f, "temperature"),
                  thaw: num(f, "thaw"),
                  proof: num(f, "proof"),
                  bake: num(f, "bake"),
                  cool: num(f, "cool"),
                  life: num(f, "life"),
                  price: num(f, "price"),
                  cost: num(f, "cost"),
                  disposal: num(f, "disposal"),
                  markdown: num(f, "markdown"),
                  substitutes: f.getAll("substitute").map(String),
                  ingredients,
                };
                if (
                  await p.run(
                    () => api("cards", store.id, "POST", value),
                    "Карта сохранена для утверждения",
                  )
                )
                  setEdit(undefined);
                else
                  setFailed(
                    "Проверьте код, срок, версию и кратность длительностей",
                  );
              } catch (e) {
                setFailed(message(e));
              }
            }}
          >
            <div className="grid2">
              <label>
                Код изделия
                <input
                  name="sku"
                  placeholder="Например, bread-01"
                  pattern="[a-zA-Z0-9][a-zA-Z0-9_.\-]{0,95}"
                  required
                  readOnly={!!edit}
                  defaultValue={edit?.sku}
                />
              </label>
              <label>
                Название
                <input name="name" required defaultValue={edit?.name} />
              </label>
              <label>
                Группа
                <input
                  name="group"
                  required
                  pattern="[a-zA-Z0-9][a-zA-Z0-9_.\-]{0,95}"
                  defaultValue={edit?.group ?? "bakery"}
                />
              </label>
              <Field label="Действует через, мин" name="delay" value={0} />
              <Field
                label="Штук на противне"
                name="tray"
                min={1}
                value={edit?.tray ?? 6}
              />
              <Field
                label="Температура, °C"
                name="temperature"
                min={30}
                value={edit?.temperature ?? 180}
              />
              <Field
                label="Разморозка, мин"
                name="thaw"
                step={5}
                value={edit?.thaw ?? 0}
              />
              <Field
                label="Расстойка, мин"
                name="proof"
                step={5}
                value={edit?.proof ?? 0}
              />
              <Field
                label="Выпечка, мин"
                name="bake"
                min={5}
                step={5}
                value={edit?.bake ?? 20}
              />
              <Field
                label="Охлаждение, мин"
                name="cool"
                step={5}
                value={edit?.cool ?? 10}
              />
              <Field
                label="Срок, мин"
                name="life"
                min={1}
                value={edit?.life ?? 180}
              />
              <Field
                label="Цена, коп."
                name="price"
                min={1}
                value={edit?.price}
              />
              <Field label="Затраты, коп." name="cost" value={edit?.cost} />
              <Field
                label="Утилизация, коп."
                name="disposal"
                value={edit?.disposal ?? 0}
              />
              <Field
                label="Уценка, %"
                name="markdown"
                value={edit?.markdown ?? 0}
              />
            </div>
            <label>
              Состав на изделие
              <input
                name="ingredients"
                placeholder="flour=60, butter=20"
                defaultValue={Object.entries(edit?.ingredients ?? {})
                  .map(([k, n]) => k + "=" + n)
                  .join(", ")}
              />
            </label>
            <div>Разрешённые замены</div>
            {latest
              .filter((c) => c.sku !== edit?.sku)
              .map((c) => (
                <label className="check" key={c.sku}>
                  <input
                    type="checkbox"
                    name="substitute"
                    value={c.sku}
                    defaultChecked={edit?.substitutes.includes(c.sku)}
                  />
                  {c.name}
                </label>
              ))}
            {failed && <p role="alert">{failed}</p>}
            <button className="primary" disabled={p.busy}>
              Сохранить версию
            </button>
          </form>
        </Dialog>
      )}
    </>
  );
}

type ExchangeInfo = {
  jobs: {
    id: string;
    kind: string;
    receipt: string | null;
    error: string | null;
    done: string | null;
    attempts: number;
    body: { kind: string; units: number };
  }[];
  issues: {
    reason: string;
    line: { code: string; unit: string; key: string; revision: number };
  }[];
  mappings: { code: string; unit: string; sku: string; factor: number }[];
  complete_to: string | null;
  cash_paused: boolean;
};
export function Exchange(p: PanelProps) {
  const { store, shift, cards } = p.work.view.data;
  const { rows, error } = useRows<ExchangeInfo>("exchange/" + shift.id, p);
  const [dialog, setDialog] = useState("");
  const [failed, setFailed] = useState("");
  const [line, setLine] = useState({ code: "", unit: "" });
  const admin = p.work.profile.roles.includes("admin");
  const lead = p.work.profile.roles.includes("lead");
  const open = (name: string) => {
    setDialog(name);
    setFailed("");
  };
  if (!rows || error) return <Wait error={error} />;
  const delay = rows.complete_to
    ? Math.max(0, Math.floor((p.now - date(rows.complete_to)) / 60000))
    : null;
  return (
    <>
      <div className="heading">
        <div>
          <div className="overline">Касса и 1С</div>
          <h1>Обмен данными</h1>
        </div>
        <div className="actions">
          {lead && (
            <button
              onClick={() => open("reconcile")}
              disabled={!!rows.issues.length || p.work.view.data.balance.closed}
            >
              <ShieldCheck />
              Сверить кассу
            </button>
          )}
          {admin && (
            <button className="primary" onClick={() => open("import")}>
              <FileUp />
              Загрузить JSON
            </button>
          )}
        </div>
      </div>
      {rows.cash_paused && (
        <div role="alert" className="notice">
          После задержки нужна ручная сверка кассы старшим смены.
        </div>
      )}
      <div className="metrics card">
        <Metric
          name="Касса проверена до"
          value={
            rows.complete_to ? time(rows.complete_to, store.timezone) : "—"
          }
        />
        <Metric name="Задержка" value={delay == null ? "—" : delay + " мин"} />
        <Metric name="На сверке" value={rows.issues.length} />
        <Metric
          name="В очереди"
          value={rows.jobs.filter((j) => !j.done).length}
        />
      </div>
      <section className="card detail">
        <div className="row">
          <h2>Сопоставление товаров</h2>
          {admin && (
            <button
              className="text"
              onClick={() => {
                setLine({ code: "", unit: "pcs" });
                open("map");
              }}
            >
              <Plus />
              Привязать код
            </button>
          )}
        </div>
        {rows.issues.map((issue) => (
          <div
            className="line"
            key={issue.line.key + "/" + issue.line.revision}
          >
            <b>
              {issue.line.code} · {issue.line.unit}
            </b>
            <span>
              {issue.reason}
              <small>
                {issue.line.key} · v{issue.line.revision}
              </small>
            </span>
            {admin && (
              <button
                onClick={() => {
                  setLine(issue.line);
                  open("map");
                }}
              >
                Сопоставить
              </button>
            )}
          </div>
        ))}
        {rows.mappings.map((m) => (
          <div className="line" key={m.code + "/" + m.unit}>
            <span>
              {m.code} · {m.unit}
            </span>
            <b>
              {cards[m.sku]?.name ?? m.sku} × {m.factor}
            </b>
          </div>
        ))}
        {!rows.mappings.length && !rows.issues.length && (
          <Empty>Нет поступивших кодов кассы</Empty>
        )}
      </section>
      <section className="card detail">
        <h2>Последние задания</h2>
        {rows.jobs.length ? (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Задание</th>
                  <th>Идентификатор</th>
                  <th>Попытки</th>
                  <th>Результат</th>
                  <th>Квитанция</th>
                </tr>
              </thead>
              <tbody>
                {rows.jobs.map((j) => (
                  <tr key={j.kind + "/" + j.id}>
                    <td>
                      {j.kind === "account"
                        ? (j.body.kind === "production"
                            ? "Выпуск"
                            : j.body.kind === "waste"
                              ? "Списание"
                              : "Исправление") +
                          " · " +
                          j.body.units +
                          " шт."
                        : j.kind === "replan"
                          ? "Пересчёт"
                          : j.kind === "catalogue"
                            ? "Справочники 1С"
                            : j.kind === "feedback"
                              ? "Итоги для обучения"
                              : j.kind === "receipts"
                                ? "Чеки"
                                : j.kind}
                    </td>
                    <td title={j.id}>{j.id.slice(0, 12)}</td>
                    <td>{j.attempts}</td>
                    <td>
                      {j.done
                        ? "Завершено"
                        : j.error
                          ? "Ошибка · " + j.error
                          : "Ожидание"}
                    </td>
                    <td>
                      {j.receipt ??
                        (admin && !j.done ? (
                          <button
                            disabled={p.busy}
                            className="text"
                            onClick={() =>
                              p.run(
                                () =>
                                  api("jobs/retry", store.id, "POST", {
                                    key: j.id,
                                    kind: j.kind,
                                  }),
                                "Задание возвращено в очередь",
                              )
                            }
                          >
                            <RefreshCw />
                            Повторить
                          </button>
                        ) : (
                          "—"
                        ))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>Новых заданий нет</Empty>
        )}
      </section>
      {admin && (
        <div className="split">
          <HealthPanel {...p} />
          <ModelPanel {...p} />
        </div>
      )}
      {dialog && (
        <Dialog
          title={
            dialog === "map"
              ? "Привязка товара"
              : dialog === "import"
                ? "Импорт выгрузки"
                : "Подтвердить сверку"
          }
          close={() => open("")}
        >
          <form
            className="fields"
            onSubmit={async (e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              let path = "shifts/" + shift.id + "/reconcile";
              let value: unknown;
              try {
                if (dialog === "import") {
                  const file = f.get("file") as File;
                  if (file.size > 4000000) throw new Error("Файл больше 4 МБ");
                  value = JSON.parse(await file.text());
                  path = "shifts/" + shift.id + "/" + field(f, "kind");
                } else if (dialog === "map") {
                  value = {
                    code: field(f, "code"),
                    unit: field(f, "unit"),
                    sku: field(f, "sku"),
                    factor: num(f, "factor"),
                  };
                  path = "mappings";
                } else value = { reason: field(f, "reason") };
                if (
                  await p.run(
                    () =>
                      api(
                        path,
                        store.id,
                        dialog === "map" ? "PUT" : "POST",
                        value,
                      ),
                    dialog === "map"
                      ? "Привязка сохранена. Повторите исходную выгрузку."
                      : "Данные приняты",
                  )
                )
                  open("");
                else
                  setFailed(
                    "Не удалось завершить операцию. Проверьте детали после закрытия окна.",
                  );
              } catch (e) {
                setFailed(message(e));
              }
            }}
          >
            {dialog === "map" ? (
              <>
                <label>
                  Внешний код
                  <input required name="code" defaultValue={line.code} />
                </label>
                <label>
                  Единица
                  <input required name="unit" defaultValue={line.unit} />
                </label>
                <label>
                  Изделие
                  <select name="sku" required>
                    {Object.values(cards).map((c) => (
                      <option key={c.sku} value={c.sku}>
                        {c.name}
                      </option>
                    ))}
                  </select>
                </label>
                <Field name="factor" label="Штук в единице" min={1} value={1} />
              </>
            ) : dialog === "import" ? (
              <>
                <label>
                  Источник
                  <select name="kind">
                    <option value="receipts">Кассовые строки</option>
                    <option value="catalogue">Справочник и квитанции 1С</option>
                  </select>
                </label>
                <label>
                  Обезличенный JSON
                  <input
                    name="file"
                    type="file"
                    required
                    accept=".json,application/json"
                  />
                </label>
              </>
            ) : (
              <>
                <p>
                  Подтверждаю, что все операции до текущего времени сверены с
                  кассой.
                </p>
                <Reasons />
              </>
            )}
            {failed && <p role="alert">{failed}</p>}
            <button className="primary" disabled={p.busy}>
              Подтвердить
            </button>
          </form>
        </Dialog>
      )}
    </>
  );
}

export function Network(p: PanelProps) {
  const { rows, error } = useRows<Total[]>("network", p);
  const [filter, setFilter] = useState("");
  const [drill, setDrill] = useState<View>();
  const [reading, setReading] = useState(false);
  async function inspect(row: Total) {
    setReading(true);
    try {
      setDrill(await api<View>("shifts/" + row.shift, row.store));
    } catch (e) {
      p.notify(message(e), true);
    } finally {
      setReading(false);
    }
  }
  if (!rows || error) return <Wait error={error} />;
  const list = rows.filter((r) => !filter || r.day === filter);
  const sum = (
    field: "revenue" | "margin" | "waste" | "absence" | "unknown_minutes",
  ) => list.reduce((v, r) => v + r[field], 0);
  const max = Math.max(1, ...list.map((r) => Math.abs(r.margin)));
  return (
    <>
      <div className="heading">
        <div>
          <div className="overline">Фактические показатели</div>
          <h1>Сеть пекарен</h1>
        </div>
        <div className="tools">
          <select
            aria-label="День отчёта"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          >
            <option value="">Все даты</option>
            {[...new Set(rows.map((r) => r.day))]
              .sort()
              .reverse()
              .map((v) => (
                <option key={v}>{v}</option>
              ))}
          </select>
          <a className="button primary" href="/api/v1/network.csv" download>
            <Download />
            Весь отчёт CSV
          </a>
        </div>
      </div>
      <div className="metrics card">
        <Metric name="Выручка" value={rub(sum("revenue"))} />
        <Metric name="Маржа" value={rub(sum("margin"))} />
        <Metric name="Списания" value={sum("waste") + " шт."} />
        <Metric
          name="Нет на витрине"
          value={
            list.some((r) => r.availability_known)
              ? sum("absence") + " мин"
              : "Нет данных"
          }
          detail={
            sum("unknown_minutes")
              ? "Нет наблюдений · " + sum("unknown_minutes") + " мин"
              : undefined
          }
        />
      </div>
      <section className="card detail">
        <h2>Результаты по точкам</h2>
        <p>
          Маржа учитывает затраты выпуска, запусков, утилизации и переработок.
          Минуты отсутствия суммируются по изделиям.
        </p>
        {list.length ? (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Пекарня</th>
                  <th>Смена</th>
                  <th>Маржа</th>
                  <th>Списано на 100 шт.</th>
                  <th>Отсутствие</th>
                  <th>Статус</th>
                </tr>
              </thead>
              <tbody>
                {list.map((r) => (
                  <tr key={r.store + "/" + r.shift}>
                    <td>
                      <button
                        className="text"
                        disabled={reading}
                        onClick={() => void inspect(r)}
                      >
                        {r.name} <ArrowRight />
                      </button>
                    </td>
                    <td>{r.day}</td>
                    <td>
                      <b>{rub(r.margin)}</b>
                      <div
                        className={"meter " + (r.margin < 0 ? "negative" : "")}
                      >
                        <i
                          style={{
                            width: (Math.abs(r.margin) / max) * 100 + "%",
                          }}
                        />
                      </div>
                    </td>
                    <td>{r.waste_rate ?? "—"}</td>
                    <td>
                      {r.availability_known ? r.absence + " мин" : "Нет данных"}
                    </td>
                    <td>{r.closed ? "Закрыта" : "В работе"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty>За выбранный период нет смен</Empty>
        )}
      </section>
      {drill && (
        <Outcome
          view={drill}
          close={() => setDrill(undefined)}
          openPlan={
            p.work.profile.roles.includes("manager")
              ? () => {
                  void p
                    .select(drill.data.store.id, drill.data.shift.id, "plan")
                    .catch((e) => p.notify(message(e), true));
                }
              : undefined
          }
        />
      )}
      <PilotPanel {...p} />
      <div className="split">
        <MonthPanel {...p} />
        <HealthPanel {...p} />
      </div>
      <ModelPanel {...p} />
    </>
  );
}
