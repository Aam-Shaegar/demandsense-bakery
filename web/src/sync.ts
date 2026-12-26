import { api, date } from "./client";
import type { Action, Work } from "./types";

const key = "shift";
const storeName = "saved";
const actor = (w: Work) =>
  [
    w.profile.network,
    w.profile.actor,
    w.view.data.store.id,
    w.view.data.shift.id,
  ].join("/");

function offlineCopy(work: Work): Work {
  const copy = structuredClone(work);
  const { data } = copy.view;
  copy.profile.roles = ["baker"];
  copy.profile.stores = [
    {
      store: data.store,
      shifts: [
        { id: data.shift.id, start: data.shift.start, end: data.shift.end },
      ],
    },
  ];
  copy.view.events = [];
  copy.view.latest = null;
  copy.view.totals = null;
  data.cards = {};
  data.balance.revenue = 0;
  Object.assign(data.balance, { sales: {} });
  if (data.approved)
    data.approved.advice = { forecast: data.approved.advice.forecast };
  data.shift.reserves = [];
  data.shift.ovens.forEach((oven) => (oven.start_cost = 0));
  const loads = [
    ...(data.approved?.loads ?? []),
    ...Object.values(data.balance.batches).map((batch) => batch.load),
  ];
  for (const load of loads)
    Object.assign(load.card, {
      price: 0,
      cost: 0,
      disposal: 0,
      ingredients: {},
    });
  return copy;
}

function apply(w: Work, item: Action) {
  const { balance, approved } = w.view.data;
  const load = approved?.loads.find((x) => x.id === item.batch);
  if (!load || !approved || item.plan !== approved.revision)
    throw new Error("Обновите утверждённые задания");
  const existing = balance.batches[item.batch];
  if (item.kind === "start") {
    if (existing) throw new Error("Партия уже начата");
    balance.batches[item.batch] = {
      load,
      started: item.at,
      author: w.profile.actor,
      yielded: null,
      good: 0,
      reject: 0,
      placed: {},
    };
  } else if (item.kind === "yield") {
    if (
      !existing ||
      existing.yielded ||
      item.units + item.reject !== load.trays * load.card.tray ||
      date(item.at) < date(existing.started) + load.card.bake * 60000
    )
      throw new Error("Проверьте время и количество изделий");
    Object.assign(existing, {
      yielded: item.at,
      good: item.units,
      reject: item.reject,
    });
    balance.produced += item.units;
    balance.lots[item.batch] = {
      batch: item.batch,
      sku: load.card.sku,
      quantity: item.units,
      shelf: 0,
      expires: new Date(date(item.at) + load.card.life * 60000).toISOString(),
    };
  } else {
    const lot = balance.lots[item.batch];
    if (!existing?.yielded || !lot || item.units <= 0)
      throw new Error("Сначала укажите выход");
    if (item.kind === "shelf") {
      if (
        lot.shelf + item.units > lot.quantity ||
        date(item.at) >= date(lot.expires) ||
        date(item.at) < date(existing.yielded) + load.card.cool * 60000
      )
        throw new Error("Проверьте количество, охлаждение и срок");
      existing.placed[item.key] = item.units;
      lot.shelf += item.units;
    } else {
      if (lot.quantity < item.units) throw new Error("Недостаточно изделий");
      lot.quantity -= item.units;
      lot.shelf = Math.max(0, lot.shelf - item.units);
      if (item.kind === "waste") balance.waste += item.units;
    }
  }
}

export class ShiftSync {
  private db: Promise<IDBDatabase>;
  constructor() {
    this.db = new Promise((resolve, reject) => {
      const open = indexedDB.open("demandsense", 1);
      open.onupgradeneeded = () => open.result.createObjectStore(storeName);
      open.onerror = () => reject(open.error);
      open.onsuccess = () => resolve(open.result);
    });
  }

  private async update(change: (value?: Work) => Work | undefined) {
    const database = await this.db;
    return new Promise<Work | undefined>((resolve, reject) => {
      const tx = database.transaction(storeName, "readwrite", {
        durability: "strict",
      });
      const store = tx.objectStore(storeName);
      const request = store.get(key);
      let value: Work | undefined;
      request.onsuccess = () => {
        try {
          value = change(request.result);
          if (value) store.put(value, key);
          else store.delete(key);
        } catch (error) {
          tx.abort();
          reject(error);
        }
      };
      tx.oncomplete = () => resolve(value);
      tx.onabort = () =>
        reject(tx.error ?? new Error("Не удалось сохранить очередь"));
    });
  }

  async restore() {
    const value = await this.update((v) => v);
    if (
      value &&
      date(value.view.data.as_of) + Date.now() - value.synced >=
        date(value.view.data.shift.end)
    )
      return;
    return value;
  }

  async remember(w: Work) {
    await this.update((old) => {
      if (old?.pending.length) {
        if (actor(old) !== actor(w))
          throw new Error("Сначала синхронизируйте предыдущую смену");
        return old;
      }
      if (
        !w.view.data.approved ||
        w.view.data.balance.closed ||
        !w.profile.roles.some((r) => r === "baker" || r === "lead")
      )
        return;
      return offlineCopy(w);
    });
  }

  async enqueue(work: Work, item: Action) {
    const next = await this.update((state) => {
      if (
        !state ||
        actor(state) !== actor(work) ||
        state.view.data.balance.closed ||
        date(item.at) >= date(state.view.data.shift.end) ||
        date(item.at) < date(state.view.data.shift.start)
      )
        throw new Error("Нет доступной смены для записи");
      if (state.pending.some((action) => action.key === item.key)) return state;
      if (state.pending.length >= 250)
        throw new Error("Сначала синхронизируйте накопившиеся факты");
      apply(state, item);
      state.pending.push(item);
      return state;
    });
    if (!next) throw new Error("Не удалось сохранить факт");
    return {
      ...work,
      pending: next.pending,
      view: {
        ...work.view,
        data: { ...work.view.data, balance: next.view.data.balance },
      },
    };
  }

  async flush(network: string, user: string) {
    const local = await this.update((w) => w);
    if (!local?.pending.length) return;
    if (local.profile.network !== network || local.profile.actor !== user)
      throw new Error(
        "Очередь принадлежит другому сотруднику. Войдите под его учётной записью",
      );
    const data = local.view.data;
    const response = await api<{ accepted: string[]; conflicts: string[] }>(
      "shifts/" + data.shift.id + "/actions",
      data.store.id,
      "POST",
      local.pending,
    );
    const accepted = new Set(response.accepted);
    const saved = await this.update((w) => {
      if (w && actor(w) === actor(local))
        w.pending = w.pending.filter((action) => !accepted.has(action.key));
      return w;
    });
    if (saved?.pending.length)
      throw new Error("Часть очереди ещё не принята сервером");
    return response;
  }

  async clear() {
    await this.update((value) => {
      if (value?.pending.length)
        throw new Error("Сначала отправьте накопившиеся факты");
      return undefined;
    });
  }
}
