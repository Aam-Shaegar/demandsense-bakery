import { test, expect } from "@playwright/test";
import { mkdir } from "node:fs/promises";
test("Два противня и один запуск при повторе доставки", async ({
  page,
  context,
}) => {
  const folder = process.env.DS_PREVIEW;
  await mkdir(folder, { recursive: true });
  await page.clock.setFixedTime(new Date("2026-09-10T13:00:00Z"));
  await page.goto("/?training");
  await expect(page.getByRole("heading", { name: "План дня" })).toBeVisible();
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
  const calculate = page.waitForResponse((resp) =>
    resp.url().endsWith("/replan"),
  );
  await page.getByRole("button", { name: "Пересчитать", exact: true }).click();
  const response = await calculate;
  expect(response.status(), await response.text()).toBe(200);
  const draft = await response.json();
  expect(draft.loads[0].trays).toBe(2);
  expect(
    draft.advice.alternatives.map((x) => [x.units, x.expected_sales, x.margin]),
  ).toEqual([
    [0, 4, 0],
    [6, 10, 39000],
    [12, 15, 72000],
    [18, 16.5, 63000],
  ]);
  await expect(page.getByText("Черновик · v1")).toBeVisible();
  await page.getByRole("button", { name: "Утвердить", exact: true }).click();
  await expect(
    page.getByRole("row").filter({ hasText: "720 ₽" }),
  ).toContainText("12 шт.");
  await page.screenshot({ path: folder + "/choice.png", fullPage: true });
  await page.getByRole("button", { name: "Выдать задания пекарю" }).click();
  await expect(page.getByText("Утверждён · v2")).toBeVisible();
  await page.getByRole("button", { name: "Смена пекаря", exact: true }).click();
  await context.setOffline(true);
  await page.reload();
  await page
    .getByRole("button", { name: "Запустить выпечку", exact: true })
    .click();
  await page.getByRole("button", { name: "Подтвердить", exact: true }).click();
  await expect(page.getByText("Ожидают отправки · 1")).toBeVisible();
  await page.reload();
  await expect(page.getByText("Ожидают отправки · 1")).toBeVisible();
  await page.screenshot({
    path: folder + "/replay-offline.png",
    fullPage: true,
  });
  const sending = page.waitForRequest((r) => r.url().endsWith("/actions"));
  await context.setOffline(false);
  const request = await sending;
  await expect(page.getByText("Очередь пуста")).toBeVisible();
  const duplicate = await context.request.post("/api/v1/shifts/day/actions", {
    headers: { "X-Requested-With": "DemandSense" },
    data: request.postDataJSON(),
  });
  expect(duplicate.status()).toBe(200);
  const view = await (await context.request.get("/api/v1/shifts/day")).json();
  expect(view.events.filter((e) => e.detail.kind === "start")).toHaveLength(1);
  expect(view.data.balance.batches[draft.loads[0].id].started).toBe(
    "2026-09-10T13:00:00Z",
  );
});
