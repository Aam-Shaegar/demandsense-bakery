import { useEffect, useState } from "react";
import { ArrowDownRight, ShieldCheck, TriangleAlert } from "lucide-react";
import { api, rub, message } from "./client";
import type { PanelProps } from "./types";
import { Empty } from "./ui";

export function useRows<T>(path: string, p: PanelProps) {
  const [rows, setRows] = useState<T>();
  const [error, setError] = useState("");
  const id = p.work.view.data.store.id;
  useEffect(() => {
    let live = true;
    setError("");
    setRows(undefined);
    api<T>(path, id)
      .then((value) => {
        if (live) setRows(value);
      })
      .catch((e) => {
        if (live) setError(message(e));
      });
    return () => {
      live = false;
    };
  }, [id, path, p.work.synced]);
  return { rows, error };
}
export function Wait({ error }: { error: string }) {
  return (
    <div className="card empty" role="status">
      {error || "Загружаем данные…"}
    </div>
  );
}

type Interval = { value: number; low: number; high: number };
type Trial = {
  id: string;
  synthetic: boolean;
  start: string;
  until: string;
  daily_cost: number;
  store_days: number;
  rejected: number;
  pairs: number;
  required_pairs: number;
  model: string;
  rules: string;
  decision: {
    available: boolean;
    paid: boolean;
    powered: boolean;
    expand: boolean;
  };
  effects: {
    margin: Interval;
    absence: Interval;
    waste: Interval;
    overtime: Interval;
  };
  assignment: Record<string, string>;
};
type Statement = {
  period: string;
  working_days: number;
  actual_margin: number;
  production_cost: number;
  operating_cost: number;
  setup: number;
  recurring: number;
  net_before_setup: Interval | null;
  pilot: string | null;
  success: number;
  reversed: number;
};
type Health = {
  p95_ms: number | null;
  max_queue_s: number;
  model_failed: number;
  reconciled: number | null;
  calculations: number;
  availability: number | null;
  alerts: string[];
};
const plain = (n: number) =>
  n.toLocaleString("ru-RU", { maximumFractionDigits: 2 });
const signed = (n: number) => (n > 0 ? "+" : "") + plain(n);

export function PilotPanel(p: PanelProps) {
  const { rows, error } = useRows<Trial[]>("pilots", p);
  const [active, select] = useState("");
  if (!rows || error) return <Wait error={error} />;
  if (!rows.length)
    return (
      <Empty>Итоги пилота появятся после фиксации контрольного периода.</Empty>
    );
  const trial = rows.find((item) => item.id === active) ?? rows[0];
  const { effects, decision } = trial;
  const period = new Intl.DateTimeFormat("ru-RU", {
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  }).formatRange(
    new Date(trial.start),
    new Date(Date.parse(trial.until) - 86400000),
  );
  return (
    <section className="card detail study">
      <div className="row">
        <div>
          <div className="overline">
            {trial.synthetic ? "Синтетический пилот" : "Пилот"} · {period}
          </div>
          <h2>
            {decision.expand
              ? "Можно расширять пилот"
              : "Пока не расширять пилот"}
          </h2>
        </div>
        {rows.length > 1 && (
          <select
            aria-label="Результаты пилота"
            value={trial.id}
            onChange={(e) => select(e.target.value)}
          >
            {rows.map((t) => (
              <option key={t.id} value={t.id}>
                {t.id}
              </option>
            ))}
          </select>
        )}
        <span className="pill">Пар кластеров · {trial.pairs}</span>
      </div>
      <p>
        Сравнение с обычным планированием по исходному назначению. Учтено{" "}
        {trial.store_days} рабочих дней по точкам. Отклонённых рекомендаций —{" "}
        {trial.rejected}.
      </p>
      <div className="studyColumns">
        <div className={"outcome " + (decision.paid ? "pass" : "caution")}>
          <div className="tools">
            {decision.paid ? <ShieldCheck /> : <TriangleAlert />}
            <b>
              {decision.paid
                ? "Расходы покрыты"
                : "Окупаемость не подтверждена"}
            </b>
          </div>
          <strong>{rub(effects.margin.low)}</strong>{" "}
          <span>при расходах {rub(trial.daily_cost)} в день</span>
          <p>
            Нижняя граница прироста маржи на точку. Оценка —{" "}
            {rub(effects.margin.value)}.
          </p>
        </div>
        <div className={"outcome " + (decision.available ? "pass" : "caution")}>
          <div className="tools">
            {decision.available ? <ShieldCheck /> : <TriangleAlert />}
            <b>
              {decision.available
                ? "Товар доступен"
                : "Превышен порог отсутствия"}
            </b>
          </div>
          <strong>{signed(effects.absence.high)} п. п.</strong>{" "}
          <span>при пределе +0,5 п. п.</span>
          <p>Верхняя граница изменения доли времени с пустой витриной.</p>
        </div>
      </div>
      {!decision.powered && (
        <div className="notice">
          Продолжите наблюдение. Для решения нужны полные периоды и не менее{" "}
          {trial.required_pairs} пар.
        </div>
      )}
      <details>
        <summary>Доверительные интервалы 95% и группы</summary>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Изменение</th>
                <th>Оценка</th>
                <th>Снизу</th>
                <th>Сверху</th>
              </tr>
            </thead>
            <tbody>
              {(
                [
                  ["Маржа на точку в день", effects.margin, rub],
                  ["Отсутствие, п. п.", effects.absence, signed],
                  ["Списано на 100 шт.", effects.waste, signed],
                  ["Сверхурочные, мин", effects.overtime, signed],
                ] as const
              ).map(([label, interval, format]) => (
                <tr key={label}>
                  <td>{label}</td>
                  <td>{format(interval.value)}</td>
                  <td>{format(interval.low)}</td>
                  <td>{format(interval.high)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p>
          Модель {trial.model} · правила {trial.rules}
        </p>
        {["control", "treatment"].map((g) => (
          <div key={g} className="line">
            <b>{g === "control" ? "Обычный план" : "DemandSense"}</b>
            {Object.keys(trial.assignment)
              .filter((k) => trial.assignment[k] === g)
              .join(", ")}
          </div>
        ))}
      </details>
    </section>
  );
}

export function MonthPanel(p: PanelProps) {
  const [month, select] = useState(p.work.view.data.shift.start.slice(0, 7));
  const { rows: r, error } = useRows<Statement>("months/" + month + "-01", p);
  return (
    <section className="card detail">
      <div className="row">
        <h2>Итог месяца</h2>
        <input
          aria-label="Отчётный месяц"
          type="month"
          value={month}
          onChange={(e) => e.target.value && select(e.target.value)}
        />
      </div>
      {!r || error ? (
        <Wait error={error} />
      ) : (
        <>
          <p>
            {p.work.view.data.store.name} · рабочих дней с закрытой сменой —{" "}
            {r.working_days}
          </p>
          <div className="line">
            Фактическая маржа<b>{rub(r.actual_margin)}</b>
          </div>
          <div className="line">
            Выпуск<b>{rub(r.production_cost)}</b>
          </div>
          <div className="line">
            Запуски, утилизация и сверхурочные<b>{rub(r.operating_cost)}</b>
          </div>
          <div className="line">
            Подписка и сопровождение<b>{rub(r.recurring)}</b>
          </div>
          <div className="line">
            Настройка обмена<b>{rub(r.setup)}</b>
          </div>
          {r.net_before_setup ? (
            <p>
              После регулярных расходов по оценке пилота {r.pilot} —{" "}
              {rub(r.net_before_setup.value)}. Интервал от{" "}
              {rub(r.net_before_setup.low)} до {rub(r.net_before_setup.high)}.
            </p>
          ) : (
            <p>
              Для оценки окупаемости нужны закрытые смены и завершённый пилот
              этой точки.
            </p>
          )}
        </>
      )}
    </section>
  );
}

export function HealthPanel(p: PanelProps) {
  const { rows: r, error } = useRows<Health>("operations", p);
  if (!r || error) return <Wait error={error} />;
  const rate = (value: number | null) =>
    value === null ? "Нет полного окна" : plain(100 * value) + "%";
  return (
    <section className="card detail">
      <div className="row">
        <h2>Работа сервиса</h2>
        <span className="pill">30 дней</span>
      </div>
      <div className="line">
        Доступность<b>{rate(r.availability)}</b>
      </div>
      <div className="line">
        Время пересчёта, P95
        <b>
          {r.p95_ms === null ? "Нет данных" : plain(r.p95_ms / 1000) + " с"}
        </b>
      </div>
      <div className="line">
        Самое старое задание<b>{plain(r.max_queue_s)} с</b>
      </div>
      <div className="line">
        Отказы прогноза<b>{r.model_failed}</b>
      </div>
      <div className="line">
        Строки кассы сопоставлены
        <b>{r.reconciled === null ? "Нет загрузок" : rate(r.reconciled)}</b>
      </div>
      {r.alerts.length > 0 && (
        <div className="notice">
          <ArrowDownRight />
          Нужна проверка · {r.alerts.join(", ")}
        </div>
      )}
    </section>
  );
}
