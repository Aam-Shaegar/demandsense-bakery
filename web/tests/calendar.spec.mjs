import { expect, test } from "@playwright/test";
import { mkdir } from "node:fs/promises";

test("Ближайшая смена и первый рабочий день новой точки", async ({
  page,
  context,
}) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const place = page.getByRole("combobox", { name: "Пекарня" });
  const shift = page.getByRole("combobox", { name: "Дата смены" });
  const add = page.getByRole("button", { name: "+ Смена" });
  const dialog = page.getByRole("dialog", { name: "Новая смена" });
  const sync = page.getByRole("button", { name: "Синхронизировать" });
  await page.goto("/?training");
  await expect(place).toHaveValue("s7");
  await expect(shift).toHaveValue("test1");
  await shift.selectOption("test3");
  await expect(shift).toHaveValue("test3");
  await sync.click();
  await expect(page.getByText("Данные обновлены")).toBeVisible();
  await expect(shift).toHaveValue("test3");
  await place.selectOption("s9");
  await expect(place).toHaveValue("s9");
  await expect(shift).toHaveValue("test-1");
  await place.selectOption("s8");
  const empty = page.getByText(/В этой точке ещё нет смен/);
  await expect(empty).toBeVisible();
  await sync.click();
  await expect(page.getByText("Данные обновлены")).toBeVisible();
  await expect(place).toHaveValue("s8");
  await expect(empty).toBeVisible();
  await context.setOffline(true);
  await expect(add).toBeDisabled();
  await context.setOffline(false);
  await expect(add).toBeEnabled();
  await expect(place).toHaveValue("s8");
  await expect(empty).toBeVisible();
  await add.click();
  await expect(dialog.getByLabel("Дата")).toHaveValue("2026-09-11");
  await expect(dialog.getByText(/11 сентября 2026.*08:00–19:00/)).toBeVisible();
  await dialog.getByLabel("Код изделия").fill("croissant");
  await mkdir(process.env.DS_PREVIEW, { recursive: true });
  await page.screenshot({ path: process.env.DS_PREVIEW + "/first.png" });
  await dialog.getByRole("button", { name: "Создать смену" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "План дня" })).toBeVisible();
  await expect(place).toHaveValue("s8");
  await expect(shift.locator("option")).toHaveCount(1);
  await add.click();
  await expect(dialog.getByLabel("Дата")).toHaveValue("2026-09-12");
  await dialog.getByLabel("Дата").fill("2026-09-11");
  await dialog.getByRole("button", { name: "Создать смену" }).click();
  await expect(dialog.getByRole("alert")).toContainText("пересекаться");
  await page.keyboard.press("Escape");
  await expect(shift.locator("option")).toHaveCount(1);
  expect(errors).toEqual([]);
});
