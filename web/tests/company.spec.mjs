import { test, expect } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { execFileSync } from "node:child_process";
import axe from "axe-core";

test.use({ screenshot: "off", trace: "off", video: "off" });

async function quality(page, name) {
  const close = page.getByRole("button", { name: "Закрыть сообщение" });
  if (await close.isVisible()) await close.click();
  await page.evaluate(axe.source);
  const errors = await page.evaluate(async () =>
    (
      await window.axe.run({
        runOnly: {
          type: "tag",
          values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
        },
        resultTypes: ["violations"],
      })
    ).violations.map((v) => [v.id, v.nodes.map((n) => n.target)]),
  );
  expect.soft(errors, name).toEqual([]);
  await page.evaluate(() => document.fonts.ready.then(() => true));
  await mkdir(process.env.DS_PREVIEW, { recursive: true });
  for (const [suffix, width, height] of [
    ["", 1366, 920],
    ["-phone", 390, 844],
  ]) {
    await page.setViewportSize({ width, height });
    expect
      .soft(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
        name + suffix,
      )
      .toBe(true);
    await page.screenshot({
      path: process.env.DS_PREVIEW + "/" + name + suffix + ".png",
      fullPage: true,
    });
  }
  await page.setViewportSize({ width: 1366, height: 920 });
}

test("Настройка организации, команда, техкарта и первая смена", async ({
  page,
  browser,
}) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.name));
  const button = (name, root = page) =>
    root.getByRole("button", { name, exact: true });
  const next = () => button("Продолжить").click();
  const dialog = page.getByRole("dialog");
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "Настройте свою пекарню" }),
  ).toBeVisible();
  await quality(page, "company-start");
  await page.locator("input[type=file]").setInputFiles(process.env.DS_ENROLL);
  await expect(page.getByLabel("Код приглашения")).not.toHaveValue("");
  await next();
  await page.getByLabel("Название компании").fill("Белый колос");
  await page.getByLabel("Море").check();
  await page.getByLabel("Название точки").fill("Садовая");
  await page.getByLabel("Часовой пояс").selectOption("Asia/Yekaterinburg");
  await quality(page, "company-profile");
  await next();
  await page.getByLabel("Открытие").fill("06:30");
  await page.getByLabel("Противней").fill("4");
  await button("Добавить печь").click();
  await page.getByLabel("Режимы, °C").last().fill("210, 230");
  await next();
  await expect(page.getByText("Сохраните доступ")).toBeVisible();
  await page.getByText("Показать ключ").click();
  const otp = await page.locator(".mfa code").textContent();
  const code = execFileSync(
    process.env.DS_PYTHON,
    ["-c", "import sys,pyotp; print(pyotp.TOTP(sys.stdin.read()).now())"],
    { input: otp, encoding: "utf8" },
  ).trim();
  await page.getByLabel("Код из приложения").fill(code);
  await page.getByLabel(/Я сохранил/).check();
  await button("Открыть кабинет").click();
  await expect(
    page.getByRole("heading", { name: "Подготовьте первую смену" }),
  ).toBeVisible();
  await quality(page, "company-guide");
  await button("Компания").click();
  await button("Добавить точку").click();
  await dialog.getByLabel("Название точки").fill("Вокзальная");
  await button("Сохранить", dialog).click();
  await expect(
    page.getByText("Вокзальная", { exact: true }).filter({ visible: true }),
  ).toBeVisible();
  await button("Пригласить").click();
  await dialog.getByLabel("Код пользователя").fill("shift-02");
  await button("Создать приглашение", dialog).click();
  const invitation = await dialog.getByLabel("Код приглашения").inputValue();
  await button("Готово", dialog).click();
  await quality(page, "company-team");
  const guest = await browser.newContext({ baseURL: process.env.DS_URL });
  try {
    const colleague = await guest.newPage();
    await colleague.goto("/");
    await button("У меня есть приглашение", colleague).click();
    await colleague.getByLabel("Код приглашения").fill(invitation);
    await button("Продолжить", colleague).click();
    await colleague.getByLabel(/Я сохранил/).check();
    await button("Открыть кабинет", colleague).click();
    await expect(
      colleague.getByText(/В этой точке ещё нет смен/),
    ).toBeVisible();
    await expect(button("Компания", colleague)).toHaveCount(0);
    await expect(colleague.getByLabel("Пекарня").locator("option")).toHaveCount(
      1,
    );
    await button("Отозвать").click();
    await button("Подтвердить отзыв", dialog).click();
    await expect(dialog.getByRole("alert")).toContainText(
      "Настройки изменились",
    );
    await button("Обновить настройки", dialog).click();
    await expect(page.getByText("Активен", { exact: true })).toHaveCount(2);
    await button("Отозвать").click();
    await button("Подтвердить отзыв", dialog).click();
    await expect(
      page.getByText("Доступ отозван", { exact: true }).first(),
    ).toBeVisible();
    await button("Синхронизировать", colleague).click();
    await expect(button("Войти", colleague)).toBeVisible();
  } finally {
    await guest.close();
  }
  await button("Техкарты").click();
  await button("Новая карта").click();
  await dialog.getByLabel("Код изделия").fill("bread-01");
  await dialog.getByLabel("Название", { exact: true }).fill("Подовый хлеб");
  await dialog.getByLabel("Цена, коп.").fill("14500");
  await dialog.getByLabel("Затраты, коп.").fill("4900");
  await button("Сохранить версию", dialog).click();
  await button("Утвердить").click();
  await button("Создать смену").click();
  await expect(dialog.getByLabel("Начало")).toHaveValue("06:30");
  await expect(dialog.getByText(/Печь 2 · 3/)).toBeVisible();
  await dialog
    .getByLabel("Дата", { exact: true })
    .fill(new Date(Date.now() + 86400000).toISOString().slice(0, 10));
  await dialog.getByLabel("Заготовки", { exact: true }).fill("48");
  await dialog.getByLabel("Мест на витрине").fill("24");
  await button("Создать смену", dialog).click();
  await expect(page.getByRole("heading", { name: "План дня" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "План дня" })).toBeVisible();
  await expect(page.getByLabel("Пекарня")).toHaveValue("main");
  await expect(page.locator(".workspace")).toHaveAttribute(
    "data-accent",
    "ocean",
  );
  await quality(page, "company-plan");
  expect(errors).toEqual([]);
});
