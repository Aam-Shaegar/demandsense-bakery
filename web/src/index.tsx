import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Building2,
  CalendarDays,
  ChartNoAxesCombined,
  ChefHat,
  CloudOff,
  CloudCheck,
  NotebookTabs,
  ArrowLeftRight,
  LogOut,
  Store as StoreIcon,
  RefreshCw,
  X,
  ArrowRight,
  WifiOff,
  LoaderCircle,
  ShieldCheck,
} from "lucide-react";
import type {
  Action,
  Connection,
  PanelProps,
  Profile,
  View,
  Work,
} from "./types";
import { api, date, time, day, Failure, message, field } from "./client";
import { Setup } from "./setup";
import { Company, StartDay } from "./company";
import { CompanyShift } from "./companyShift";
import { ShiftSync } from "./sync";
import { Logo, BreadArt } from "./ui";
import { PlanDay, NewShift } from "./plan";
import { Baker } from "./shift";
import { Cards, Exchange, Network } from "./office";
import "@fontsource-variable/golos-text";
import "./style.css";
import "./company.css";

const pages = [
  {
    id: "plan",
    title: "План дня",
    Icon: CalendarDays,
    roles: ["manager", "lead"],
  },
  {
    id: "baker",
    title: "Смена пекаря",
    Icon: ChefHat,
    roles: ["baker", "lead"],
  },
  {
    id: "network",
    title: "Сеть",
    Icon: ChartNoAxesCombined,
    roles: ["director"],
  },
  {
    id: "cards",
    title: "Техкарты",
    Icon: NotebookTabs,
    roles: ["manager", "technologist", "admin"],
  },
  {
    id: "exchange",
    title: "Обмен",
    Icon: ArrowLeftRight,
    roles: ["admin", "lead"],
  },
  { id: "company", title: "Компания", Icon: Building2, roles: ["admin"] },
];
const allow = (profile: Profile) =>
  pages.filter(
    (page) =>
      (page.id !== "company" || profile.owner) &&
      page.roles.some((role) => profile.roles.includes(role)),
  );
const storage = new ShiftSync();

function App() {
  const [info, setInfo] = useState<Connection>({
    training: false,
    automatic: false,
  });
  const [joining, join] = useState<boolean>();
  const [work, setWork] = useState<Work>();
  const [profile, setProfile] = useState<Profile>();
  const [page, setPage] = useState("plan");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [online, setOnline] = useState(navigator.onLine);
  const [toast, setToast] = useState<{ msg: string; error: boolean }>();
  const [tick, setTick] = useState(Date.now());
  const [newShift, setNewShift] = useState(false);
  const [emptyStore, setEmptyStore] = useState("");
  const [receivedAt, setReceivedAt] = useState(Date.now());
  const timer = useRef<number>(0);
  const sequence = useRef(0);
  const notify = (msg: string, error = false) => {
    window.clearTimeout(timer.current);
    setToast({ msg, error });
    if (!error)
      timer.current = window.setTimeout(() => setToast(undefined), 4500);
  };
  function problem(e: unknown) {
    if (e instanceof Failure && e.status === 401) {
      void storage.lock().catch((error) => notify(message(error), true));
      setProfile(undefined);
      setWork(undefined);
    }
    if (e instanceof Failure && e.status === 0) setOnline(false);
    notify(message(e), true);
  }
  async function refresh(store?: string, shift?: string, target?: string) {
    const seq = ++sequence.current;
    const caps = await api<Connection>("info");
    setInfo(caps);
    const user = await api<Profile>("me");
    const available = allow(user);
    const selected =
      user.stores.find((x) => x.store.id === store) ?? user.stores[0];
    if (!selected || !available.length)
      throw new Error("Попросите администратора назначить точку и роль");
    const calendar = [...selected.shifts].sort(
      (a, b) => date(a.start) - date(b.start),
    );
    const active =
      selected.shifts.find((s) => s.id === shift) ??
      selected.shifts.find(
        (s) => date(s.start) <= date(user.now) && date(s.end) > date(user.now),
      ) ??
      calendar.find((s) => date(s.start) > date(user.now)) ??
      calendar.at(-1);
    const result = await storage
      .flush(user.network, user.actor)
      .catch(async (error) => {
        if (!(error instanceof Failure) || [401, 403].includes(error.status)) {
          await storage.lock();
          setProfile(undefined);
          setWork(undefined);
        }
        throw error;
      });
    if (seq !== sequence.current) return;
    if (result?.conflicts.length)
      notify("Факт принят. Старшему нужно сверить расхождения смены.", true);
    if (!active) {
      await storage.lock();
      if (seq !== sequence.current) return;
      setOnline(true);
      setProfile(user);
      setReceivedAt(Date.now());
      setEmptyStore(selected.store.id);
      setWork(undefined);
      setPage((p) =>
        available.some((x) => x.id === (target ?? p))
          ? (target ?? p)
          : available[0].id,
      );
      return;
    }
    const view = await api<View>("shifts/" + active.id, selected.store.id);
    if (seq !== sequence.current) return;
    const value = {
      profile: user,
      view,
      pending: [],
      synced: Date.now(),
      info: caps,
    };
    await storage.remember(value);
    if (seq !== sequence.current) return;
    setTick(Date.now());
    setProfile(user);
    setWork(value);
    setOnline(true);
    setPage((p) =>
      available.some((x) => x.id === (target ?? p))
        ? (target ?? p)
        : available[0].id,
    );
  }
  const sync = async () =>
    refresh(work?.view.data.store.id ?? emptyStore, work?.view.data.shift.id);
  async function run(task: () => Promise<unknown>, success: string) {
    if (busy) return false;
    setBusy(true);
    setToast(undefined);
    try {
      await task();
      await sync();
      notify(success);
      return true;
    } catch (e) {
      problem(e);
      return false;
    } finally {
      setBusy(false);
    }
  }
  async function record(item: Action) {
    if (!work || busy) return false;
    setBusy(true);
    try {
      const next = await storage.enqueue(work, item);
      setWork(next);
      if (navigator.onLine) {
        try {
          await sync();
          notify("Факт принят сервером");
        } catch (e) {
          problem(e);
        }
      } else notify("Сохранено на планшете. Отправим после подключения.");
      return true;
    } catch (e) {
      problem(e);
      return false;
    } finally {
      setBusy(false);
    }
  }
  async function login(credential: string, code = "") {
    setBusy(true);
    setToast(undefined);
    try {
      await api("sessions", undefined, "POST", { credential, code });
      await refresh();
    } catch (e) {
      problem(e);
    } finally {
      setBusy(false);
    }
  }
  async function initial() {
    try {
      await refresh();
    } catch (e) {
      if (e instanceof Failure && e.status === 0) {
        const value = await storage.restore();
        if (value) {
          setProfile(value.profile);
          setInfo(value.info);
          setWork(value);
          setPage("baker");
          setOnline(false);
        } else problem(e);
      } else if (e instanceof Failure && e.status === 401) {
        const waiting = await storage.lock();
        if (waiting)
          notify(
            "Ожидают отправки · " +
              waiting +
              ". Войдите под своей учётной записью.",
            true,
          );
        if (
          !waiting &&
          location.search === "?training" &&
          (await api<Connection>("info")).training
        ) {
          history.replaceState(null, "", "/");
          await login("bakery-training");
        }
      } else problem(e);
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => {
    void initial().catch(problem);
    const id = window.setInterval(() => setTick(Date.now()), 1000);
    return () => {
      clearInterval(id);
      clearTimeout(timer.current);
    };
  }, []);
  useEffect(() => {
    const down = () => setOnline(false);
    const up = () => {
      if (profile) void sync().catch(problem);
      else void initial().catch(problem);
    };
    window.addEventListener("offline", down);
    window.addEventListener("online", up);
    return () => {
      window.removeEventListener("offline", down);
      window.removeEventListener("online", up);
    };
  }, [work, profile, emptyStore]);
  async function logout() {
    try {
      if (!navigator.onLine)
        throw new Error("Чтобы выйти, подключитесь к сети");
      await storage.clear();
      await api("sessions/current", undefined, "DELETE");
      setWork(undefined);
      setProfile(undefined);
      setToast(undefined);
      join(false);
      setPage("plan");
    } catch (e) {
      problem(e);
    }
  }
  useEffect(() => {
    if (online || !work) return;
    const data = work.view.data;
    const now = date(data.as_of) + tick - work.synced;
    if (now >= date(data.shift.end) || tick < work.synced - 1000) {
      setWork(undefined);
      setProfile(undefined);
      void storage.restore().catch(problem);
      notify(
        "Срок плана истёк. Подключитесь к сети для отправки очереди.",
        true,
      );
    }
  }, [online, tick, work]);
  const msg = toast && (
    <div
      role={toast.error ? "alert" : "status"}
      className={"toast " + (toast.error ? "error" : "")}
    >
      <span>{toast.msg}</span>
      <button
        aria-label="Закрыть сообщение"
        onClick={() => setToast(undefined)}
      >
        <X size={19} />
      </button>
    </div>
  );
  if (loading)
    return (
      <div className="loading">
        <Logo />
        <LoaderCircle className="spin" />
        Загружаем смену…
      </div>
    );
  if (!profile && info.company && (joining ?? info.initial))
    return (
      <Setup
        initial={!!info.initial}
        close={() => join(false)}
        complete={async () => {
          await refresh(undefined, undefined, "plan");
          join(false);
        }}
      />
    );
  if (!profile)
    return (
      <div className="signin">
        <section>
          <Logo />
          <div className="welcome">
            <span className="kicker">Управление выпечкой</span>
            <h1>
              План на день.
              <br />
              Партия за партией.
            </h1>
            <p>
              Планируйте загрузку печей, отмечайте выход и сверяйте итоги смены
              в одном месте.
            </p>
          </div>
          <BreadArt />
        </section>
        <div>
          <form
            className="card fields login"
            onSubmit={(e) => {
              e.preventDefault();
              const f = new FormData(e.currentTarget);
              void login(field(f, "credential"), field(f, "code"));
            }}
          >
            <h2>Вход в пекарню</h2>
            <p>Используйте код, выданный администратором сети.</p>
            <label>
              Код доступа
              <input
                name="credential"
                type="password"
                autoComplete="current-password"
                required
              />
            </label>
            <label>
              Второй фактор
              <input
                name="code"
                inputMode="numeric"
                autoComplete="one-time-code"
                placeholder="Если требуется для вашей роли"
              />
            </label>
            <button className="primary" disabled={busy}>
              Войти <ArrowRight />
            </button>
          </form>
          {info.company && (
            <button
              className="demo"
              onClick={() => {
                setToast(undefined);
                join(true);
              }}
            >
              {info.initial ? "Настроить компанию" : "У меня есть приглашение"}{" "}
              <ArrowRight size={17} />
            </button>
          )}
          {info.training && (
            <button
              className="demo"
              disabled={busy}
              onClick={() => login("bakery-training")}
            >
              Открыть учебную смену <ArrowRight size={17} />
            </button>
          )}
          {!online && (
            <button onClick={() => initial().catch(problem)}>
              Проверить подключение
            </button>
          )}
        </div>
        {msg}
      </div>
    );
  const permitted = allow(profile);
  const data = work?.view.data;
  const selected =
    profile.stores.find((s) => s.store.id === (data?.store.id ?? emptyStore)) ??
    profile.stores[0];
  const tz = selected.store.timezone;
  const now = work
    ? date(work.view.data.as_of) + Math.max(tick - work.synced, 0)
    : date(profile.now) + Math.max(tick - receivedAt, 0);
  const panel = work
    ? ({
        work,
        now,
        online,
        busy,
        run,
        sync,
        notify,
        record,
        select: refresh,
      } satisfies PanelProps)
    : null;
  const select = (store: string, shift?: string, target?: string) => {
    setToast(undefined);
    void refresh(store, shift, target).catch(problem);
  };
  const label = profile.owner
    ? "Владелец"
    : profile.roles.includes("manager")
      ? "Управляющий"
      : profile.roles.includes("lead")
        ? "Старший смены"
        : profile.roles.includes("baker")
          ? "Пекарь"
          : profile.roles.includes("director")
            ? "Директор"
            : profile.roles.includes("technologist")
              ? "Технолог"
              : "Администратор";
  return (
    <div className="workspace" data-accent={profile.brand?.accent}>
      <aside>
        {profile.brand ? (
          <div className="identity">
            <Logo />
            <strong title={profile.brand.name}>{profile.brand.name}</strong>
          </div>
        ) : (
          <Logo />
        )}
        <nav aria-label="Разделы">
          {permitted.map(({ id, title, Icon }) => (
            <button
              key={id}
              disabled={!online && id !== "baker"}
              aria-label={title}
              aria-current={page === id ? "page" : undefined}
              onClick={() => {
                setToast(undefined);
                setPage(id);
              }}
            >
              <Icon size={20} />
              <span className="wideTitle">{title}</span>
              <span className="shortTitle">
                {id === "plan" ? "План" : id === "baker" ? "Смена" : title}
              </span>
              {id === "baker" && !!work?.pending.length && (
                <b>{work.pending.length}</b>
              )}
            </button>
          ))}
        </nav>
        <div className="account">
          {info.training && (
            <div className="training">
              <ShieldCheck size={17} /> Учебная среда
            </div>
          )}
          <div className="row">
            <span className="avatar">{profile.actor[0].toUpperCase()}</span>
            <div>
              <strong>{label}</strong>
              <small>{profile.actor}</small>
            </div>
            <button
              title="Выйти"
              aria-label="Выйти"
              className="icon"
              onClick={logout}
            >
              <LogOut size={19} />
            </button>
          </div>
        </div>
      </aside>
      <section className="main">
        <header>
          <div className="tools">
            <label className="picker">
              <StoreIcon size={18} />
              <select
                disabled={!online}
                aria-label="Пекарня"
                value={selected.store.id}
                onChange={(e) => select(e.target.value)}
              >
                {profile.stores.map((s) => (
                  <option key={s.store.id} value={s.store.id}>
                    {s.store.name}
                  </option>
                ))}
              </select>
            </label>
            {data && (
              <label className="picker">
                <CalendarDays size={18} />
                <select
                  disabled={!online}
                  aria-label="Дата смены"
                  value={data.shift.id}
                  onChange={(e) => select(data.store.id, e.target.value)}
                >
                  {selected.shifts.map((s) => (
                    <option key={s.id} value={s.id}>
                      {day(s.start, tz)}
                      {selected.shifts.filter(
                        (v) => day(v.start, tz) === day(s.start, tz),
                      ).length > 1
                        ? " · " + time(s.start, tz)
                        : ""}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {profile.roles.includes("manager") && (
              <button
                className="text"
                disabled={!online}
                onClick={() => setNewShift(true)}
              >
                + Смена
              </button>
            )}
          </div>
          <div className="tools">
            <span className={"connection " + (!online ? "off" : "")}>
              {online ? <CloudCheck size={18} /> : <CloudOff size={18} />}
              {online ? "На связи" : "Офлайн"}
            </span>
            <span className="clock">{time(now, tz)}</span>
            <button
              className="icon"
              aria-label="Синхронизировать"
              title="Синхронизировать"
              disabled={busy}
              onClick={() => void run(async () => {}, "Данные обновлены")}
            >
              <RefreshCw size={17} className={busy ? "spin" : ""} />
            </button>
            <button className="icon mobile" aria-label="Выйти" onClick={logout}>
              <LogOut size={18} />
            </button>
          </div>
        </header>
        {!online && (
          <div className="notice">
            <WifiOff />
            Нет подключения. Доступны выданные задания и очередь планшета.
          </div>
        )}
        {newShift && info.company && (
          <CompanyShift
            key={selected.store.id}
            base={data?.shift}
            store={selected.store}
            serverNow={now}
            close={() => setNewShift(false)}
            onSave={async (shift) => {
              await api("shifts", selected.store.id, "POST", shift);
              await refresh(selected.store.id, shift.id, "plan");
              setNewShift(false);
              notify("Смена создана");
            }}
          />
        )}
        {newShift && !info.company && (
          <NewShift
            base={data?.shift}
            serverNow={now}
            store={selected.store}
            close={() => setNewShift(false)}
            onSave={async (shift) => {
              await api("shifts", selected.store.id, "POST", shift);
              await refresh(selected.store.id, shift.id, "plan");
              setNewShift(false);
              notify("Смена создана");
            }}
          />
        )}
        <article key={page + selected.store.id + data?.shift.id}>
          {online && page === "company" && profile.owner ? (
            <Company
              profile={profile}
              store={selected.store}
              sync={sync}
              notify={notify}
              select={(id) => select(id, undefined, "plan")}
            />
          ) : online && page === "cards" ? (
            <Cards
              profile={profile}
              store={selected.store}
              run={run}
              now={now}
              busy={busy}
              initial={!data}
              openShift={() => setNewShift(true)}
            />
          ) : panel && data ? (
            !online && page !== "baker" ? (
              <div className="card empty">
                Для работы с кабинетом восстановите связь.
              </div>
            ) : page === "plan" ? (
              <PlanDay {...panel} />
            ) : page === "baker" ? (
              <Baker {...panel} />
            ) : page === "exchange" ? (
              <Exchange {...panel} />
            ) : (
              <Network {...panel} />
            )
          ) : online ? (
            <StartDay
              store={selected.store}
              profile={profile}
              change={setPage}
              start={() => setNewShift(true)}
            />
          ) : (
            <div className="card empty">
              Подключитесь к сети, чтобы открыть первую смену.
            </div>
          )}
        </article>
      </section>
      {msg}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
if ("serviceWorker" in navigator)
  navigator.serviceWorker.register("/sw.js").catch(() => {
    document.body.insertAdjacentText(
      "beforeend",
      "Установка автономного режима недоступна на этом устройстве.",
    );
  });
