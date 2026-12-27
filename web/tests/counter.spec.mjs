import { test, expect } from "@playwright/test";
import { mkdir } from "node:fs/promises";
const folder = process.env.DS_PREVIEW;
const shot = async (page, file) => {
  await mkdir(folder, { recursive: true });
  await page.screenshot({ path: folder + "/" + file + ".png", fullPage: true });
};
test("План, экраны, планшет без сети и повтор доставки", async ({
  page,
  context,
}) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/?training");
  await expect(page.getByRole("heading", { name: "План дня" })).toBeVisible();
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
  await page.evaluate(() => document.fonts.ready.then(() => true));
  const track = page.locator(".track").first();
  const boundary = await page.locator(".axis > span").boundingBox();
  const range = await page.locator(".timeline .bar").evaluateAll((nodes) =>
    nodes.map((el) => {
      const r = el.getBoundingClientRect();
      return [r.left, r.right];
    }),
  );
  const edge = boundary.x + boundary.width;
  expect(range.filter(([l, r]) => l < edge - 1 && r > edge)).toHaveLength(0);
  expect(await track.count()).toBe(1);
  const right = await page.locator(".schedule .scroll").boundingBox();
  expect(
    range.filter(
      ([l, r]) => l < right.x + right.width && r > right.x + right.width + 1,
    ),
  ).toHaveLength(0);
  await shot(page, "plan");
  await page.getByRole("button", { name: /Маржа по факту/ }).press("Enter");
  await expect(
    page.getByRole("dialog", { name: "Разбор смены" }),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Список", exact: true }).click();
  await expect(page.getByRole("table").first()).toBeVisible();
  await page.getByRole("button", { name: "Изменить партию" }).click();
  await page.getByLabel("Причина изменения").fill("Проверка графика");
  await page.getByRole("button", { name: "Сохранить черновик" }).click();
  await expect(page.getByText("Черновик · v3")).toBeVisible();
  await page.getByRole("button", { name: "Утвердить", exact: true }).click();
  await page.getByRole("button", { name: "Выдать задания пекарю" }).click();
  await expect(page.getByText("Утверждён · v4")).toBeVisible();
  for (const [name, title, file] of [
    ["Сеть", "Сеть пекарен", "network"],
    ["Техкарты", "Технологические карты", "cards"],
    ["Обмен", "Обмен данными", "exchange"],
  ]) {
    await page.getByRole("button", { name, exact: true }).click();
    await expect(page.getByRole("heading", { name: title })).toBeVisible();
    if (file === "network") {
      const row = page.getByRole("table").first().getByRole("row").nth(1);
      await row.getByRole("button").click();
      const outcome = page.getByRole("dialog", { name: "Разбор смены" });
      await expect(outcome).toContainText("Время без товара");
      await expect(outcome).toContainText("Фактическая маржа");
      await shot(page, "outcome");
      await outcome.getByRole("button", { name: "Закрыть окно" }).click();
      await expect(page.getByText("Пока не расширять пилот")).toBeVisible();
      await expect(page.getByText("+0,6 п. п.", { exact: true })).toBeVisible();
      await page.getByText("Доверительные интервалы 95% и группы").click();
      await expect(
        page.getByText("Обычный план", { exact: true }),
      ).toBeVisible();
      await shot(page, "pilot");
      await page.getByText("Доверительные интервалы 95% и группы").click();
    }
    if (file === "exchange") {
      await page.getByText("Подробности измерений").click();
      await expect(page.getByText(/Уникальных строк кассы/)).toBeVisible();
      await page.getByText("Точность по группам").click();
      await expect(
        page.getByText(/Пока нет сопоставленных прогнозов/),
      ).toBeVisible();
    }
    await shot(page, file);
  }
  await page.getByRole("button", { name: "Смена пекаря", exact: true }).click();
  await page.setViewportSize({ width: 1024, height: 820 });
  await expect(
    page.getByRole("button", { name: "Запустить выпечку", exact: true }),
  ).toBeEnabled();
  await shot(page, "tablet");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(
    page.getByRole("button", { name: "Запустить выпечку", exact: true }),
  ).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(390);
  await shot(page, "mobile");
  await context.setOffline(true);
  await page.reload();
  await expect(page.getByText("Офлайн", { exact: true })).toBeVisible();
  await page
    .getByRole("button", { name: "Запустить выпечку", exact: true })
    .click();
  await page.getByRole("button", { name: "Подтвердить", exact: true }).click();
  await expect(page.getByText("Ожидают отправки · 1")).toBeVisible();
  await page.reload();
  await expect(page.getByText("Ожидают отправки · 1")).toBeVisible();
  await shot(page, "offline");
  const request = page.waitForRequest((req) => req.url().endsWith("/actions"));
  await context.setOffline(false);
  const upload = await request;
  await expect(page.getByText("Очередь пуста")).toBeVisible();
  const body = upload.postDataJSON();
  const duplicate = await context.request.post("/api/v1/shifts/day/actions", {
    data: body,
    headers: { "X-Requested-With": "DemandSense" },
  });
  expect(duplicate.ok()).toBeTruthy();
  const current = await (
    await context.request.get("/api/v1/shifts/day")
  ).json();
  expect(current.events.filter((e) => e.key === body[0].key)).toHaveLength(1);
  await page.setViewportSize({ width: 1024, height: 820 });
  await page.getByRole("button", { name: "Пересчёт и наличие" }).press("Enter");
  await page
    .getByRole("combobox", { name: "Изделие" })
    .selectOption("croissant");
  await page.getByLabel("На витрине, шт.").fill("2");
  await page.getByRole("button", { name: "Записать факт" }).click();
  const gap = page.getByText(/На витрине 2 шт., по журналу 4 шт./);
  await expect(gap).toBeVisible();
  await shot(page, "shelf-gap");
  await page
    .getByRole("button", { name: "План дня", exact: true })
    .press("Enter");
  await expect(page.getByText(/Старшему нужно открыть/)).toBeVisible();
  await page
    .getByRole("button", { name: "Смена пекаря", exact: true })
    .press("Enter");
  await page
    .getByRole("button", { name: "Разобрать", exact: true })
    .press("Enter");
  const check = page.getByRole("dialog", { name: "Сверка витрины" });
  await expect(check).toContainText("Подтверждение не меняет количество");
  await check
    .getByLabel("Причина изменения")
    .fill("Пересчитаны два ряда по две штуки");
  await check.getByRole("button", { name: "Подтвердить факт" }).press("Enter");
  await expect(check).toBeHidden();
  await expect(gap).toHaveCount(0);
  const updated = await (
    await context.request.get("/api/v1/shifts/day")
  ).json();
  expect(updated.data.balance.conflicts).toEqual([]);
  expect(
    updated.events.filter((e) => e.detail.kind === "resolved"),
  ).toHaveLength(1);
  expect(errors).toEqual([]);
});
