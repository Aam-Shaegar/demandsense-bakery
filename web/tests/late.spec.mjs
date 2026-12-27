import { test, expect } from "@playwright/test";
import { writeFile, mkdir } from "node:fs/promises";
test("Запоздалый чек, расчёт зарегистрированной моделью и подтверждение", async ({
  page,
  context,
}) => {
  const folder = process.env.DS_PREVIEW;
  await mkdir(folder, { recursive: true });
  const now = Date.parse("2026-09-10T16:00:00+03:00");
  const instant = (offset) => new Date(now + offset * 60000).toISOString();
  const clock = async (offset) => {
    await writeFile(process.env.DS_LATE, instant(offset));
    await page.clock.setFixedTime(new Date(instant(offset)));
  };
  await clock(0);
  const post = async (path, data) => {
    const resp = await context.request.post("/api/v1/shifts/day/" + path, {
      data,
      headers: { "X-Requested-With": "DemandSense", "X-Store": "s7" },
    });
    expect(resp.status(), await resp.text()).toBe(200);
    return resp.json();
  };
  const button = (name) => page.getByRole("button", { name, exact: true });
  const calculate = async () => {
    await button("Синхронизировать").click();
    await expect(button("Синхронизировать")).toBeEnabled();
    const response = page.waitForResponse((r) => r.url().endsWith("/replan"));
    await button("Пересчитать").click();
    const result = await response;
    expect(result.status(), await result.text()).toBe(200);
    const draft = await result.json();
    await expect(page.getByText("Черновик · v" + draft.revision)).toBeVisible();
    return draft;
  };
  await page.goto("/?training");
  await expect(page.getByRole("heading", { name: "План дня" })).toBeVisible();
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
  await post("catalogue", {
    store: "s7",
    mappings: [{ code: "cr", unit: "pcs", sku: "croissant", factor: 1 }],
    opening: [
      {
        batch: "initial",
        sku: "croissant",
        quantity: 6,
        shelf: 6,
        expires: instant(150),
      },
    ],
  });
  await post("receipts", { complete_to: instant(0), lines: [] });
  const first = await calculate();
  expect(first.revision).toBe(1);
  await clock(5);
  const slow = {
    key: "slow-1555",
    revision: 1,
    at: instant(-5),
    code: "cr",
    unit: "pcs",
    packs: 2,
    amount: 24000,
  };
  for (const n of [1, 0]) {
    const upload = await post("receipts", {
      complete_to: instant(5),
      lines: [slow],
    });
    expect(upload.accepted).toBe(n);
    expect(upload.sold).toBe(2);
  }
  await clock(15);
  const second = await calculate();
  expect(second.revision).toBe(2);
  expect(second.snapshot).not.toEqual(first.snapshot);
  expect(second.loads).toHaveLength(1);
  expect(second.advice.forecast.source).toBe("model");
  await page.screenshot({ path: folder + "/late.png", fullPage: true });
  await clock(16);
  await button("Утвердить").click();
  await button("Выдать задания пекарю").click();
  await expect(page.getByText("Утверждён · v3")).toBeVisible();
  const batch = second.loads[0].id;
  const start = Math.max(16, (Date.parse(second.loads[0].start) - now) / 60000);
  await button("Смена пекаря").click();
  await context.setOffline(true);
  await clock(start);
  await page.reload();
  await button("Запустить выпечку").click();
  await button("Подтвердить").click();
  await expect(page.getByText("Ожидают отправки · 1")).toBeVisible();
  const delivered = page.waitForResponse((r) => r.url().endsWith("/actions"));
  await context.setOffline(false);
  const receipt = await delivered;
  expect(receipt.status(), await receipt.text()).toBe(200);
  await expect(page.getByText("Очередь пуста")).toBeVisible();
  await clock(start + 30);
  const base = { batch, plan: 3, units: 6 };
  await post("actions", [
    { ...base, kind: "yield", key: "baked", at: instant(start + 20) },
    { ...base, kind: "shelf", key: "shelved", at: instant(start + 30) },
  ]);
  await clock(150);
  const reserved = {
    ...slow,
    at: instant(120),
    key: "pickup",
    packs: 8,
    amount: 96000,
    reserved: 8,
  };
  await post("receipts", { complete_to: instant(150), lines: [reserved] });
  await post("actions", [
    {
      ...base,
      key: "discard",
      kind: "waste",
      at: instant(149),
      units: 2,
      reason: "Конец дня",
    },
  ]);
  await page.reload();
  await expect(page.getByRole("heading", { name: "План дня" })).toBeVisible();
  await button("Смена пекаря").click();
  await button("Закрыть смену").click();
  await page
    .getByLabel("Подтверждаю сверку кассы до закрытия")
    .fill("Сверены утренний чек и выдача заказа");
  const summary = page.waitForResponse((r) => r.url().endsWith("/close"));
  await button("Сверить и закрыть").click();
  const closed = await summary;
  expect(closed.status(), await closed.text()).toBe(200);
  expect((await closed.json()).closed).toBeTruthy();
  await expect(page.getByText("Смена закрыта", { exact: true })).toBeVisible();
  await page.screenshot({ path: folder + "/late-closed.png", fullPage: true });
});
