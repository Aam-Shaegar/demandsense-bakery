import { useState } from "react";
import {
  ArrowRight,
  BookOpen,
  CalendarPlus,
  Check,
  ChevronRight,
  CircleCheck,
  KeyRound,
  MapPin,
  Pencil,
  Plus,
  ShieldCheck,
  Store as StoreIcon,
  UserPlus,
} from "lucide-react";
import { api, field, message, Failure } from "./client";
import {
  BrandFields,
  PointFields,
  ScheduleFields,
  readBrand,
  readPoint,
  readSchedule,
  PrivateCode,
} from "./setup";
import type { Location } from "./setup";
import type { Brand, Card, Profile, Store } from "./types";
import { Dialog } from "./ui";
import { useStoreData, Wait } from "./reports";

type Member = {
  actor: string;
  roles: string[];
  stores: string[];
  state: "active" | "expired" | "pending" | "revoked";
  expires: string | null;
};
type Directory = {
  revision: number;
  brand: Brand;
  locations: Location[];
  members: Member[];
};
type Invite = { invitation: string; expires: string | null };
const roles: Record<string, string> = {
  baker: "Пекарь",
  lead: "Старший смены",
  manager: "Управляющий",
  technologist: "Технолог",
  director: "Директор",
  admin: "Администратор обмена",
  integration: "Ключ кассы",
};
const statuses = {
  active: "Активен",
  expired: "Истёк срок",
  revoked: "Доступ отозван",
  pending: "Приглашён",
};
type Change =
  | { kind: "brand" }
  | { kind: "point"; point?: Location }
  | { kind: "invite"; user?: Member }
  | { kind: "revoke"; user: Member };
type Props = {
  profile: Profile;
  store: Store;
  sync: () => Promise<void>;
  notify: (msg: string, error?: boolean) => void;
  select: (id: string) => void;
};

export function Company({ profile, store, sync, notify, select }: Props) {
  const { rows: data, error } = useStoreData<Directory>(
    "company",
    store.id,
    profile.now,
  );
  const [edit, show] = useState<Change>();
  const [issued, issue] = useState<Invite>();
  const [problem, warn] = useState("");
  const [conflict, mark] = useState(false);
  const [busy, wait] = useState(false);
  const [machine, service] = useState(false);
  function open(value?: Change) {
    warn("");
    show(value);
    mark(false);
    service(
      value?.kind === "invite" && !!value.user?.roles.includes("integration"),
    );
  }
  if (!data || error) return <Wait error={error} />;
  const point = edit?.kind === "point" ? edit.point : undefined;
  const member = edit?.kind === "invite" ? edit.user : undefined;
  const lookup = (id: string) =>
    data.locations.find((l) => l.store.id === id)?.store.name ?? id;
  const title =
    edit?.kind === "point"
      ? point
        ? "Настройки точки"
        : "Новая точка"
      : edit?.kind === "brand"
        ? "Оформление кабинета"
        : edit?.kind === "revoke"
          ? "Отозвать доступ?"
          : "Новый доступ";
  return (
    <>
      <div className="heading">
        <div>
          <div className="overline">Управление компанией</div>
          <h1>{data.brand.name}</h1>
        </div>
        <button onClick={() => open({ kind: "brand" })}>
          <Pencil />
          Оформление
        </button>
      </div>
      <section className="card detail settings">
        <div className="row">
          <h2>Точки · {data.locations.length}</h2>
          <button className="text" onClick={() => open({ kind: "point" })}>
            <Plus />
            Добавить точку
          </button>
        </div>
        {data.locations.map((location) => (
          <div className="entry" key={location.store.id}>
            <div className="entryName">
              <span className="tile">
                <StoreIcon size={20} />
              </span>
              <div>
                <strong>{location.store.name}</strong>
                <small>
                  {location.store.id} · {location.store.timezone}
                </small>
              </div>
            </div>
            <div>
              {location.schedule.opens} – {location.schedule.closes}
              <small>
                Печей · {location.schedule.ovens.length} &nbsp; Сотрудников ·{" "}
                {location.schedule.people}
              </small>
            </div>
            <div className="actions">
              <button onClick={() => open({ kind: "point", point: location })}>
                Настроить
              </button>
              <button
                className="icon"
                aria-label={"Открыть " + location.store.name}
                onClick={() => select(location.store.id)}
              >
                <ArrowRight />
              </button>
            </div>
          </div>
        ))}
      </section>
      <section className="card detail settings">
        <div className="row">
          <h2>Команда и доступ</h2>
          <button className="primary" onClick={() => open({ kind: "invite" })}>
            <UserPlus />
            Пригласить
          </button>
        </div>
        <p>
          Сотрудник увидит только назначенные точки. Одноразовое приглашение
          действует 24 часа. Для автоматического импорта создайте отдельный ключ
          кассы.
        </p>
        {data.members.map((person) => (
          <div className="entry" key={person.actor}>
            <div className="entryName">
              <span className="tile">
                {person.actor === "owner" ? (
                  <ShieldCheck size={20} />
                ) : person.roles.includes("integration") ? (
                  <KeyRound size={20} />
                ) : (
                  person.actor[0].toUpperCase()
                )}
              </span>
              <div>
                <strong>{person.actor}</strong>
                <small>
                  {person.actor === "owner"
                    ? "Владелец компании"
                    : person.roles.map((role) => roles[role]).join(", ")}
                </small>
              </div>
            </div>
            <div>
              <span
                className={
                  "pill " + (person.state === "active" ? "ok" : "wait")
                }
              >
                {statuses[person.state]}
              </span>
              <small>
                {person.actor === "owner"
                  ? "Все точки"
                  : person.stores.map(lookup).join(", ")}
              </small>
            </div>
            <div className="actions">
              {person.actor !== "owner" &&
                (person.state === "active" || person.state === "pending" ? (
                  <button
                    className="danger"
                    onClick={() => open({ kind: "revoke", user: person })}
                  >
                    Отозвать
                  </button>
                ) : (
                  <button
                    onClick={() => open({ kind: "invite", user: person })}
                  >
                    Выдать заново
                  </button>
                ))}
            </div>
          </div>
        ))}
      </section>
      {edit && (
        <Dialog
          title={title}
          close={() => {
            if (!busy) open();
          }}
        >
          <form
            className="fields"
            onSubmit={async (e) => {
              e.preventDefault();
              if (busy) return;
              wait(true);
              warn("");
              const f = new FormData(e.currentTarget);
              try {
                if (edit.kind === "brand")
                  await api(
                    "company",
                    store.id,
                    "PUT",
                    readBrand(f),
                    data.revision,
                  );
                if (edit.kind === "point")
                  await api(
                    "company/locations",
                    store.id,
                    point ? "PUT" : "POST",
                    { store: readPoint(f), schedule: readSchedule(f) },
                    data.revision,
                  );
                if (edit.kind === "revoke")
                  await api(
                    "company/members/" + edit.user.actor,
                    store.id,
                    "DELETE",
                    undefined,
                    data.revision,
                  );
                if (edit.kind === "invite") {
                  const stores = f.getAll("locations").map(String),
                    roles = machine
                      ? ["integration"]
                      : f.getAll("roles").map(String);
                  if (!stores.length || !roles.length)
                    throw new Error("Выберите хотя бы одну роль и точку");
                  issue(
                    await api<Invite>(
                      "company/invitations",
                      store.id,
                      "POST",
                      { actor: field(f, "actor"), stores, roles },
                      data.revision,
                    ),
                  );
                }
                open();
                await sync();
                if (edit.kind !== "invite")
                  notify(
                    edit.kind === "revoke"
                      ? "Доступ отозван"
                      : "Настройки сохранены",
                  );
              } catch (e) {
                if (e instanceof Failure && e.status === 409) mark(true);
                warn(message(e));
              } finally {
                wait(false);
              }
            }}
          >
            {edit.kind === "brand" && <BrandFields initial={data.brand} />}
            {edit.kind === "point" && (
              <>
                <PointFields
                  point={point?.store}
                  locked={!!point}
                  code={"shop-" + (data.locations.length + 1)}
                />
                {point && (
                  <small>
                    Изменения расписания и печей применяются к новым сменам.
                    Часовой пояс и режим продаж закрепляются при открытии первой
                    смены.
                  </small>
                )}
                <ScheduleFields initial={point?.schedule} />
              </>
            )}
            {edit.kind === "invite" && (
              <>
                <label>
                  Тип доступа
                  <select
                    value={machine ? "key" : "human"}
                    onChange={(e) => service(e.target.value === "key")}
                  >
                    <option value="human">Сотрудник</option>
                    <option value="key">Интеграция с кассой</option>
                  </select>
                </label>
                <label>
                  Код пользователя
                  <input
                    name="actor"
                    placeholder={machine ? "pos-01" : "baker-01"}
                    pattern="[a-zA-Z0-9][a-zA-Z0-9_.\-]{0,95}"
                    required
                    defaultValue={member?.actor}
                    readOnly={!!member}
                  />
                </label>
                <small>
                  Латинские буквы и цифры, без персональных данных. Не
                  используйте код прежнего сотрудника для нового человека.
                </small>
                {!machine && (
                  <fieldset className="checks">
                    <legend>Роли</legend>
                    {Object.entries(roles)
                      .filter(([id]) => id !== "integration")
                      .map(([id, label]) => (
                        <label key={id} className="check">
                          <input
                            name="roles"
                            type="checkbox"
                            value={id}
                            defaultChecked={
                              member
                                ? member.roles.includes(id)
                                : id === "baker"
                            }
                          />
                          {label}
                        </label>
                      ))}
                  </fieldset>
                )}
                <fieldset className="checks" key={String(machine)}>
                  <legend>{machine ? "Точка кассы" : "Доступные точки"}</legend>
                  {data.locations.map((l) => (
                    <label className="check" key={l.store.id}>
                      <input
                        type={machine ? "radio" : "checkbox"}
                        name="locations"
                        value={l.store.id}
                        defaultChecked={
                          member && !machine
                            ? member.stores.includes(l.store.id)
                            : l.store.id === store.id
                        }
                      />
                      {l.store.name} · {l.store.id}
                    </label>
                  ))}
                </fieldset>
              </>
            )}
            {edit.kind === "revoke" && (
              <p>
                Пользователь <strong>{edit.user.actor}</strong> потеряет доступ
                к серверу. Проверьте отправку несинхронизированных фактов с
                планшета перед отзывом. Локальная копия открытой смены может
                сохраниться до её окончания.
              </p>
            )}
            {problem && <p role="alert">{problem}</p>}
            {conflict && (
              <button
                type="button"
                onClick={() => {
                  open();
                  void sync().catch((e) => notify(message(e), true));
                }}
              >
                Обновить настройки
              </button>
            )}
            <button
              disabled={busy}
              className={edit.kind === "revoke" ? "danger" : "primary"}
            >
              {edit.kind === "invite"
                ? machine
                  ? "Выпустить ключ"
                  : "Создать приглашение"
                : edit.kind === "revoke"
                  ? "Подтвердить отзыв"
                  : "Сохранить"}
            </button>
          </form>
        </Dialog>
      )}
      {issued && (
        <Dialog
          title={issued.expires ? "Приглашение готово" : "Ключ кассы создан"}
          close={() => issue(undefined)}
        >
          <div className="fields">
            <p>
              {issued.expires
                ? "Передайте код сотруднику по закрытому каналу. На странице входа он выберет «У меня есть приглашение». Код действителен до " +
                  new Date(issued.expires).toLocaleString("ru-RU") +
                  "."
                : "Сохраните ключ в защищённом хранилище интеграции. Система покажет его только один раз."}
            </p>
            <PrivateCode
              title={issued.expires ? "Код приглашения" : "Служебный ключ"}
              value={issued.invitation}
            />
            <button className="primary" onClick={() => issue(undefined)}>
              <Check />
              Готово
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}

export function StartDay({
  profile,
  store,
  change,
  start,
}: {
  profile: Profile;
  store: Store;
  change: (tab: string) => void;
  start: () => void;
}) {
  const canManage = profile.roles.includes("manager");
  const canSee =
    canManage ||
    profile.roles.some((r) => ["admin", "technologist"].includes(r));
  if (!canSee)
    return (
      <div className="card empty">
        В этой точке ещё нет смен. Управляющий может создать первую смену.
      </div>
    );
  return (
    <CheckList store={store} change={change} start={start} profile={profile} />
  );
}

function CheckList({
  store,
  profile,
  change,
  start,
}: {
  profile: Profile;
  store: Store;
  change: (tab: string) => void;
  start: () => void;
}) {
  const { rows, error } = useStoreData<Card[]>("cards", store.id, profile.now);
  if (!rows || error) return <Wait error={error} />;
  const approved = new Set(rows.filter((c) => c.approved).map((c) => c.sku))
    .size;
  const manage = profile.roles.includes("manager");
  return (
    <>
      <div className="heading">
        <div>
          <div className="overline">Начало работы</div>
          <h1>{store.name}</h1>
        </div>
      </div>
      <section className="startDay">
        <div>
          <span className="kicker">
            <MapPin size={17} />
            {store.timezone}
          </span>
          <h2>Подготовьте первую смену</h2>
          <p>
            В этой точке ещё нет смен. Для плана нужны утверждённые изделия,
            печи и остатки заготовок.
          </p>
        </div>
      </section>
      <section className="card detail setupList">
        {profile.owner && (
          <button onClick={() => change("company")}>
            <CircleCheck />
            <span>
              <strong>Точка настроена</strong>
              <small>Проверьте расписание, печи и доступы команды</small>
            </span>
            <ChevronRight />
          </button>
        )}
        <button onClick={() => change("cards")}>
          {approved ? <CircleCheck /> : <BookOpen />}
          <span>
            <strong>
              {approved
                ? "Утверждено изделий · " + approved
                : "Добавьте технологические карты"}
            </strong>
            <small>
              Укажите цену, выход с противня, время выпечки и срок реализации
            </small>
          </span>
          <ChevronRight />
        </button>
        {manage && (
          <button onClick={start} disabled={!approved && !!profile.brand}>
            <CalendarPlus />
            <span>
              <strong>Создайте первую смену</strong>
              <small>
                Подтвердите время работы и доступное количество изделий
              </small>
            </span>
            <ChevronRight />
          </button>
        )}
      </section>
    </>
  );
}
