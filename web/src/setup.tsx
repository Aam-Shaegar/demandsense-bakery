import { useState } from "react";
import { QRCodeSVG } from "qrcode.react";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  Copy,
  Eye,
  EyeOff,
  FileUp,
  Flame,
  Plus,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { api, field, num, message, Failure } from "./client";
import { Field, BreadArt, Logo } from "./ui";
import type { Brand, Oven, Store } from "./types";

export type Schedule = {
  ovens: Oven[];
  opens: string;
  closes: string;
  people: number;
  change_cost: number;
};
export type Location = { store: Store; schedule: Schedule };
type Enrollment = {
  actor: string;
  initial: boolean;
  credential: string;
  otp: string | null;
  expires: string;
};
const themes = { pine: "Хвоя", berry: "Вишня", ocean: "Море", coffee: "Кофе" };
const regions = [
  "Europe/Kaliningrad",
  "Europe/Moscow",
  "Europe/Samara",
  "Asia/Yekaterinburg",
  "Asia/Omsk",
  "Asia/Novosibirsk",
  "Asia/Krasnoyarsk",
  "Asia/Irkutsk",
  "Asia/Yakutsk",
  "Asia/Vladivostok",
  "Asia/Magadan",
  "Asia/Kamchatka",
  "UTC",
];
const idPattern = "[a-zA-Z0-9][a-zA-Z0-9_.\\-]{0,95}";

export function BrandFields({ initial }: { initial?: Brand }) {
  return (
    <>
      <label>
        Название компании
        <input
          name="company"
          maxLength={80}
          required
          placeholder="Например, Хлебная мастерская"
          defaultValue={initial?.name}
        />
      </label>
      <fieldset className="themeOptions">
        <legend>Цвет кабинета</legend>
        {Object.entries(themes).map(([id, title]) => (
          <label key={id} data-accent={id}>
            <input
              type="radio"
              name="accent"
              value={id}
              defaultChecked={id === (initial?.accent ?? "pine")}
            />
            <span>
              <i />
              {title}
            </span>
          </label>
        ))}
      </fieldset>
    </>
  );
}

export function readBrand(f: FormData): Brand {
  const name = field(f, "company");
  if (!name) throw new Error("Укажите название компании");
  return { name, accent: field(f, "accent") };
}

export function PointFields({
  point,
  locked = false,
  code = "main",
}: {
  point?: Store;
  locked?: boolean;
  code?: string;
}) {
  const local =
    Intl.DateTimeFormat().resolvedOptions().timeZone || "Europe/Moscow";
  const zones = [
    ...new Set([
      point?.timezone ?? local,
      ...regions,
      ...(Intl.supportedValuesOf?.("timeZone") ?? []),
    ]),
  ];
  return (
    <>
      <div className="grid2">
        <label>
          Название точки
          <input
            required
            name="place"
            maxLength={120}
            defaultValue={point?.name}
            placeholder="Пекарня на Садовой"
          />
        </label>
        <label>
          Код точки
          <input
            name="store"
            pattern={idPattern}
            required
            readOnly={locked}
            defaultValue={point?.id ?? code}
            title="Латиница, цифры, точка, дефис или подчёркивание"
          />
        </label>
      </div>
      <label>
        Часовой пояс
        <select name="timezone" defaultValue={point?.timezone ?? local}>
          {zones.map((z) => (
            <option key={z}>{z}</option>
          ))}
        </select>
      </label>
      <label>
        Как поступают продажи
        <select
          name="mode"
          defaultValue={point?.daily_only === false ? "live" : "daily"}
        >
          <option value="daily">Вручную или итогами за день</option>
          <option value="live">Чеки со временем продажи</option>
        </select>
      </label>
      <small>
        Для автоматического пересчёта внутри смены нужны чеки с временем. При
        суточных итогах доступен план на завтра и ручная корректировка.
      </small>
    </>
  );
}

export function readPoint(f: FormData): Store {
  const name = field(f, "place");
  if (!name) throw new Error("Укажите название точки");
  return {
    name,
    id: field(f, "store"),
    timezone: field(f, "timezone"),
    daily_only: field(f, "mode") === "daily",
  };
}

export function ScheduleFields({ initial }: { initial?: Schedule }) {
  const [ids, setIds] = useState(initial?.ovens.map((o) => o.id) ?? ["oven-1"]);
  return (
    <>
      <div className="clockFields">
        <label>
          Открытие
          <input
            name="opens"
            type="time"
            step={300}
            required
            defaultValue={initial?.opens ?? "07:00"}
          />
        </label>
        <label>
          Закрытие
          <input
            name="closes"
            type="time"
            step={300}
            required
            defaultValue={initial?.closes ?? "21:00"}
          />
        </label>
        <Field
          name="people"
          label="Сотрудники"
          min={1}
          value={initial?.people ?? 2}
        />
      </div>
      <Field
        name="change"
        label="Изменение плана, ₽"
        value={(initial?.change_cost ?? 0) / 100}
        step={0.01}
      />
      {ids.map((id, index) => {
        const oven = initial?.ovens.find((o) => o.id === id);
        return (
          <div key={id} className="ovenFields fields">
            <div className="row">
              <strong>
                <Flame size={18} /> Печь {index + 1}
              </strong>
              {ids.length > 1 && (
                <button
                  type="button"
                  className="icon danger"
                  onClick={() => setIds(ids.filter((key) => key !== id))}
                  aria-label={"Убрать печь " + (index + 1)}
                >
                  <Trash2 />
                </button>
              )}
            </div>
            <input type="hidden" name="ovens" value={id} />
            <div className="grid2">
              <label>
                Название печи
                <input
                  required
                  name={id + "name"}
                  maxLength={120}
                  defaultValue={oven?.name ?? "Печь " + (index + 1)}
                />
              </label>
              <Field
                label="Противней"
                name={id + "trays"}
                value={oven?.trays ?? 3}
                min={1}
              />
              <label>
                Режимы, °C
                <input
                  required
                  name={id + "temps"}
                  defaultValue={oven?.temperatures.join(", ") ?? "180, 200"}
                  placeholder="180, 200"
                />
              </label>
              <Field
                label="Переналадка, мин"
                name={id + "setup"}
                value={oven?.setup ?? 5}
                step={5}
              />
            </div>
            <Field
              label="Стоимость запуска, ₽"
              name={id + "cost"}
              value={oven ? oven.start_cost / 100 : 0}
              step={0.01}
            />
            <label className="check">
              <input
                type="checkbox"
                name={id + "active"}
                defaultChecked={oven?.available ?? true}
              />
              Доступна для планирования
            </label>
          </div>
        );
      })}
      <button
        type="button"
        disabled={ids.length >= 100}
        onClick={() =>
          setIds([...ids, "oven-" + crypto.randomUUID().slice(0, 8)])
        }
      >
        <Plus />
        Добавить печь
      </button>
    </>
  );
}

export function readSchedule(f: FormData): Schedule {
  const opens = field(f, "opens"),
    closes = field(f, "closes");
  if (opens === closes)
    throw new Error("Укажите разное время открытия и закрытия");
  const ovens = f
    .getAll("ovens")
    .map(String)
    .map((id) => {
      const temperatures = [
        ...new Set(
          field(f, id + "temps")
            .split(/[,;\s]+/)
            .filter(Boolean)
            .map(Number),
        ),
      ];
      const name = field(f, id + "name");
      if (
        !name ||
        !temperatures.length ||
        temperatures.some((t) => !Number.isInteger(t) || t < 30 || t > 400)
      )
        throw new Error(
          "Введите название печи и температуры от 30 до 400 °C через запятую",
        );
      return {
        id,
        name,
        temperatures,
        trays: num(f, id + "trays"),
        setup: num(f, id + "setup"),
        start_cost: Math.round(100 * num(f, id + "cost")),
        available: f.has(id + "active"),
      };
    });
  if (!ovens.some((o) => o.available))
    throw new Error("Включите хотя бы одну печь");
  return {
    opens,
    closes,
    people: num(f, "people"),
    ovens,
    change_cost: Math.round(100 * num(f, "change")),
  };
}

export function PrivateCode({
  value,
  title,
}: {
  value: string;
  title: string;
}) {
  const [visible, show] = useState(false);
  const [copied, confirm] = useState("");
  return (
    <div className="privateCode">
      <label>
        {title}
        <input
          type={visible ? "text" : "password"}
          readOnly
          value={value}
          autoComplete="off"
          onFocus={(e) => e.target.select()}
        />
      </label>
      <div className="row">
        <button className="text" type="button" onClick={() => show(!visible)}>
          {visible ? <EyeOff /> : <Eye />}
          {visible ? "Скрыть" : "Показать"}
        </button>
        <button
          className="text"
          type="button"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(value);
              confirm("Скопировано");
            } catch {
              show(true);
              confirm("Выделите и скопируйте код");
            }
          }}
        >
          <Copy />
          {copied || "Скопировать"}
        </button>
      </div>
    </div>
  );
}

export function Setup({
  initial,
  close,
  complete,
}: {
  initial: boolean;
  close: () => void;
  complete: () => Promise<void>;
}) {
  const [step, go] = useState(0);
  const [key, setKey] = useState("");
  const [grant, issue] = useState<Enrollment>();
  const [brand, setBrand] = useState<Brand>();
  const [point, setPoint] = useState<Store>();
  const [schedule, setSchedule] = useState<Schedule>();
  const [error, warn] = useState("");
  const [busy, wait] = useState(false);
  const first = grant?.initial ?? initial;
  const steps = first
    ? ["Приглашение", "Компания и точка", "Производство", "Личный доступ"]
    : ["Приглашение", "Личный доступ"];
  const active = first ? step : step === 0 ? 0 : 1;
  const next = (n: number) => {
    go(n);
    warn("");
    window.scrollTo(0, 0);
  };
  const title =
    step === 0
      ? initial
        ? "Настройте свою пекарню"
        : "Доступ по приглашению"
      : step === 1
        ? "Ваша компания"
        : step === 2
          ? "Обычная смена"
          : "Сохраните доступ";
  return (
    <main className="setup" data-accent={brand?.accent}>
      <section className="guide">
        <Logo />
        <div>
          <span className="kicker">
            {first ? "Запуск компании" : "Первый вход"}
          </span>
          <ol>
            {steps.map((label, i) => (
              <li
                className={i <= active ? "reached" : ""}
                aria-current={i === active ? "step" : undefined}
                key={label}
              >
                <b>{i < active ? <Check size={18} /> : i + 1}</b>
                {label}
              </li>
            ))}
          </ol>
        </div>
        <BreadArt />
      </section>
      <div className="setupPane">
        <form
          key={step}
          autoComplete="off"
          className="fields"
          onSubmit={async (e) => {
            e.preventDefault();
            if (busy) return;
            wait(true);
            warn("");
            const f = new FormData(e.currentTarget);
            try {
              if (step === 0) {
                const value = await api<Enrollment>(
                  "enrollment",
                  undefined,
                  "POST",
                  { invitation: key.trim() },
                );
                issue(value);
                next(value.initial ? 1 : 3);
              } else if (step === 1) {
                const nextBrand = readBrand(f);
                const nextPoint = readPoint(f);
                setBrand(nextBrand);
                setPoint(nextPoint);
                next(2);
              } else if (step === 2) {
                setSchedule(readSchedule(f));
                next(3);
              } else if (grant) {
                await api("enrollment/activate", undefined, "POST", {
                  invitation: key.trim(),
                  credential: grant.credential,
                  code: field(f, "code"),
                  registration: first
                    ? { brand, location: { store: point, schedule } }
                    : null,
                });
                await complete();
              }
            } catch (e) {
              warn(
                e instanceof Failure && e.status === 401
                  ? step === 0
                    ? "Приглашение недействительно, уже использовано или истекло. Запросите новое."
                    : "Проверьте одноразовый код и срок приглашения. Используйте последний выданный QR-код."
                  : message(e),
              );
            } finally {
              wait(false);
            }
          }}
        >
          <div>
            <span className="overline">
              Шаг {active + 1} из {steps.length}
            </span>
            <h1>{title}</h1>
          </div>
          {step === 0 && (
            <>
              <p>
                {initial
                  ? "При установке создано одноразовое приглашение владельца. Выберите файл invitation из закрытого каталога установки или вставьте код."
                  : "Введите одноразовый код от владельца компании. Приглашение действует сутки с момента выдачи."}
              </p>
              <label>
                Код приглашения
                <input
                  type="password"
                  required
                  value={key}
                  onChange={(e) => setKey(e.target.value)}
                  placeholder="Вставьте код"
                  autoComplete="off"
                />
              </label>
              <label className="fileButton">
                <FileUp size={19} />
                Загрузить из файла
                <input
                  type="file"
                  accept=".txt,text/plain"
                  onChange={async (e) => {
                    const file = e.target.files?.[0];
                    if (!file) return;
                    if (file.size > 128) {
                      warn("Выберите небольшой текстовый файл приглашения");
                      return;
                    }
                    const value = (await file.text()).trim();
                    if (!/^[a-zA-Z0-9_-]{48}$/.test(value)) {
                      warn("Проверьте содержимое файла приглашения");
                      return;
                    }
                    setKey(value);
                    warn("");
                  }}
                />
              </label>
              <small>
                <ShieldCheck size={16} /> Доступ к кабинету закрыт для
                посетителей без приглашения.
              </small>
            </>
          )}
          {step === 1 && (
            <>
              <BrandFields initial={brand} />
              <h2>Первая точка</h2>
              <PointFields point={point} />
            </>
          )}
          {step === 2 && (
            <>
              <p>
                Задайте типовую смену для точки «{point?.name}». Эти параметры
                можно менять при планировании.
              </p>
              <ScheduleFields initial={schedule} />
            </>
          )}
          {step === 3 && grant && (
            <>
              <p>
                Ваш профиль · <strong>{grant.actor}</strong>. Сохраните этот код
                доступа в менеджере паролей. После входа он больше не
                отображается.
              </p>
              <PrivateCode
                title="Личный код доступа"
                value={grant.credential}
              />
              {grant.otp && (
                <>
                  <div className="mfa">
                    <QRCodeSVG
                      size={146}
                      marginSize={3}
                      value={
                        "otpauth://totp/DemandSense:" +
                        encodeURIComponent(
                          (brand?.name ?? "Bakery") + "-" + grant.actor,
                        ) +
                        "?secret=" +
                        grant.otp +
                        "&issuer=DemandSense"
                      }
                      title="QR-код для приложения аутентификации"
                    />
                    <div>
                      <h3>Второй фактор</h3>
                      <p>
                        Отсканируйте QR-код в приложении для одноразовых кодов
                        или добавьте ключ вручную.
                      </p>
                      <details>
                        <summary>Показать ключ</summary>
                        <code>{grant.otp}</code>
                      </details>
                    </div>
                  </div>
                  <label>
                    Код из приложения
                    <input
                      required
                      pattern="[0-9]{6}"
                      inputMode="numeric"
                      name="code"
                      autoComplete="one-time-code"
                      maxLength={6}
                      placeholder="6 цифр"
                    />
                  </label>
                </>
              )}
              <label className="check">
                <input type="checkbox" required />Я сохранил личный код доступа
              </label>
            </>
          )}
          {error && <p role="alert">{error}</p>}
          <div className="row">
            <button
              className="text"
              type="button"
              disabled={busy}
              onClick={() =>
                step === 0 ? close() : next(step === 3 && !first ? 0 : step - 1)
              }
            >
              <ArrowLeft />
              {step === 0 ? "Ко входу" : "Назад"}
            </button>
            <button className="primary" disabled={busy}>
              {step === 3 ? "Открыть кабинет" : "Продолжить"}
              <ArrowRight />
            </button>
          </div>
        </form>
      </div>
    </main>
  );
}
