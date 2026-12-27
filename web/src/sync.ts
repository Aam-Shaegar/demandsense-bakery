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

type Packet = {
  owner: string;
  pending: Action[];
  snapshot?: Work;
};

const pack = (w: Work): Packet => ({
  owner: actor(w),
  pending: w.pending,
  snapshot: w,
});

function limited(raw?: Packet | Work): Packet | undefined {
  if (!raw) return;
  const packet = "owner" in raw ? raw : pack(raw);
  const w = packet.snapshot;
  if (!w) return packet.pending.length ? packet : undefined;
  const data = w.view.data;
  const elapsed = Date.now() - w.synced;
  if (
    elapsed < -1000 ||
    date(data.as_of) + elapsed >= date(data.shift.end) ||
    data.balance.closed
  ) {
    delete packet.snapshot;
    return packet.pending.length ? packet : undefined;
  }
  return packet;
}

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
  Object.assign(data.balance, { sales: {}, fulfilled: {} });
  if (data.approved) {
    const forecast = data.approved.advice.forecast;
    data.approved.advice = forecast
      ? {
          forecast: {
            source: forecast.source,
            fallback: forecast.fallback,
            items: forecast.items.map(
              ({ sku_id, p10, p50, p90, status, deficit }) => ({
                sku_id,
                p10,
                p50,
                p90,
                status,
                deficit,
              }),
            ),
          },
        }
      : {};
    data.approved.reason = "Утверждено управляющим";
    Object.assign(data.approved, {
      scenario: null,
      snapshot: null,
      model: null,
    });
  }
  Object.assign(data.shift, { reserves: [], change_cost: 0, overtime_cost: 0 });
  data.shift.ovens.forEach((oven) => (oven.start_cost = 0));
  const loads = [
    ...(data.approved?.loads ?? []),
    ...Object.values(data.balance.batches).map((batch) => batch.load),
    ...Object.values(data.balance.preparing ?? {}).map((prep) => prep.load),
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
  if (
    !Number.isSafeInteger(item.units) ||
    item.units < 0 ||
    item.units > 1000000
  )
    throw new Error("Проверьте количество изделий");
  if ("sku" in item) {
    if (
      (item.kind === "empty" && item.units) ||
      (item.kind === "restock" && !item.units)
    )
      throw new Error("Проверьте наличие изделий на витрине");
    return;
  }
  if (item.kind === "waste" || item.kind === "transfer_out") {
    const lot = balance.lots[item.batch];
    if (
      !lot ||
      !item.units ||
      lot.quantity < item.units ||
      !item.reason?.trim()
    )
      throw new Error("Проверьте остаток и причину движения");
    lot.quantity -= item.units;
    lot.shelf = Math.max(0, lot.shelf - item.units);
    if (item.kind === "waste") balance.waste += item.units;
    return;
  }
  const existing = balance.batches[item.batch];
  const preparing = (balance.preparing ??= {});
  const prep = preparing[item.batch];
  const load =
    existing?.load ??
    prep?.load ??
    approved?.loads.find((x) => x.id === item.batch);
  if (
    !load ||
    !approved ||
    item.plan !== (existing?.plan ?? prep?.plan ?? approved.revision)
  )
    throw new Error("Обновите утверждённые задания");
  if (item.kind === "thaw" || item.kind === "proof" || item.kind === "start") {
    if (existing) throw new Error("Партия уже начата");
    const { thaw, proof } = load.card;
    const at = date(item.at);
    const scheduled =
      date(load.start) -
      (item.kind === "thaw"
        ? thaw + proof
        : item.kind === "proof"
          ? proof
          : 0) *
        60000;
    if (Math.abs(at - scheduled) > 300000 && !item.reason?.trim())
      throw new Error("Укажите причину изменения времени");
    if (at < date(load.card.valid_from))
      throw new Error("Карта ещё не действует");
    const current = prep ?? {
      load,
      plan: item.plan,
      thawing: null,
      proofing: null,
    };
    if (item.kind === "thaw") {
      if (!thaw || prep) throw new Error("Проверьте этап разморозки");
      preparing[item.batch] = { ...current, thawing: item.at };
      return;
    }
    if (thaw && (!prep?.thawing || at < date(prep.thawing) + thaw * 60000))
      throw new Error("Разморозка не завершена");
    if (item.kind === "proof") {
      if (!proof || prep?.proofing) throw new Error("Проверьте этап расстойки");
      preparing[item.batch] = { ...current, proofing: item.at };
      return;
    }
    if (proof && (!prep?.proofing || at < date(prep.proofing) + proof * 60000))
      throw new Error("Расстойка не завершена");
    delete preparing[item.batch];
    balance.batches[item.batch] = {
      load,
      plan: item.plan,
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
      !Number.isSafeInteger(item.reject) ||
      item.reject < 0 ||
      (item.reject > 0 && !item.reason?.trim()) ||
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
    if (
      lot.shelf + item.units > lot.quantity ||
      date(item.at) >= date(lot.expires) ||
      date(item.at) < date(existing.yielded) + load.card.cool * 60000
    )
      throw new Error("Проверьте количество, охлаждение и срок");
    existing.placed[item.key] = item.units;
    lot.shelf += item.units;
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

  private async update(change: (value?: Packet) => Packet | undefined) {
    const database = await this.db;
    return new Promise<Packet | undefined>((resolve, reject) => {
      const tx = database.transaction(storeName, "readwrite", {
        durability: "strict",
      });
      const store = tx.objectStore(storeName);
      const request = store.get(key);
      let value: Packet | undefined;
      request.onsuccess = () => {
        try {
          value = limited(change(limited(request.result)));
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
    const w = value?.snapshot;
    if (
      !w ||
      date(w.view.data.as_of) + Date.now() - w.synced <
        date(w.view.data.shift.start)
    )
      return;
    return w;
  }

  async lock() {
    const value = await this.update((packet) =>
      packet?.pending.length
        ? { owner: packet.owner, pending: packet.pending }
        : undefined,
    );
    return value?.pending.length ?? 0;
  }

  async remember(w: Work) {
    await this.update((old) => {
      if (old?.pending.length) {
        throw new Error("Сначала синхронизируйте накопившиеся факты");
      }
      if (
        !w.view.data.approved ||
        w.view.data.balance.closed ||
        !w.profile.roles.some((r) => r === "baker" || r === "lead")
      )
        return;
      return pack(offlineCopy(w));
    });
  }

  async enqueue(work: Work, item: Action) {
    const next = await this.update((packet) => {
      const state = packet?.snapshot;
      if (
        !state ||
        actor(state) !== actor(work) ||
        state.view.data.balance.closed ||
        date(item.at) >= date(state.view.data.shift.end) ||
        date(item.at) < date(state.view.data.shift.start)
      )
        throw new Error("Нет доступной смены для записи");
      if (state.pending.some((action) => action.key === item.key))
        return packet;
      apply(state, item);
      state.pending.push(item);
      return packet;
    });
    if (!next?.snapshot) throw new Error("Не удалось сохранить факт");
    return {
      ...work,
      pending: next.pending,
      view: {
        ...work.view,
        data: { ...work.view.data, balance: next.snapshot.view.data.balance },
      },
    };
  }

  async flush(network: string, user: string) {
    const local = await this.update((w) => w);
    if (!local?.pending.length) return;
    const [tenant, employee, store, shift] = local.owner.split("/");
    if (tenant !== network || employee !== user)
      throw new Error(
        "Очередь принадлежит другому сотруднику. Войдите под его учётной записью",
      );
    const conflicts = new Set<string>();
    for (let offset = 0; offset < local.pending.length; offset += 250) {
      const part = local.pending.slice(offset, offset + 250);
      const response = await api<{ accepted: string[]; conflicts: string[] }>(
        "shifts/" + shift + "/actions",
        store,
        "POST",
        part,
      );
      const accepted = new Set(response.accepted);
      const sent = new Set(part.map((item) => item.key));
      await this.update((w) => {
        if (w && w.owner === local.owner) {
          w.pending = w.pending.filter(
            ({ key }) => !sent.has(key) || !accepted.has(key),
          );
          if (w.snapshot) w.snapshot.pending = w.pending;
        }
        return w;
      });
      if (part.some(({ key }) => !accepted.has(key)))
        throw new Error("Часть очереди ещё не принята сервером");
      response.conflicts.forEach((key) => conflicts.add(key));
    }
    return { conflicts: [...conflicts] };
  }

  async clear() {
    await this.update((value) => {
      if (value?.pending.length)
        throw new Error("Сначала отправьте накопившиеся факты");
      return undefined;
    });
  }
}
