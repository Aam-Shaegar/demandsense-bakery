import { test, expect } from "@playwright/test";
import axe from "axe-core";

async function assess(page, screen) {
  const available = await page.evaluate(() => !!window.axe);
  if (!available) await page.evaluate(axe.source);
  const assessment = await page.evaluate(async () => {
    const report = await window.axe.run({
      runOnly: {
        type: "tag",
        values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"],
      },
      resultTypes: ["violations"],
    });
    return report.violations.map((v) => ({
      rule: v.id,
      impact: v.impact,
      nodes: v.nodes.map((n) => [n.target, n.failureSummary]),
    }));
  });
  expect.soft(assessment, screen).toEqual([]);
}

test("Доступность входа и основных экранов", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByLabel("Код доступа")).toBeVisible();
  await assess(page, "Вход");
  await page.getByLabel("Код доступа").fill("bakery-training");
  await page.getByRole("button", { name: "Войти" }).press("Enter");
  await expect(page.getByRole("heading", { name: "План дня" })).toBeVisible();
  await page.evaluate(() => document.fonts.ready.then(() => true));
  await assess(page, "План");
  const checkDialog = async (name) => {
    const trigger = page.getByRole("button", { name, exact: true });
    await trigger.press("Enter");
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "Закрыть окно" }),
    ).toBeFocused();
    await assess(page, name);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(trigger).toBeFocused();
  };
  for (const name of ["Ресурсы", "+ Смена", "Партия", "Изменить партию"])
    await checkDialog(name);
  for (const [name, title] of [
    ["Смена пекаря", "Смена пекаря"],
    ["Сеть", "Сеть пекарен"],
    ["Техкарты", "Технологические карты"],
    ["Обмен", "Обмен данными"],
  ]) {
    await page.getByRole("button", { name, exact: true }).press("Enter");
    await expect(
      page.getByRole("heading", { name: title, exact: true }),
    ).toBeVisible();
    await assess(page, title);
    if (name === "Смена пекаря") {
      await checkDialog("Пересчёт и наличие");
      await checkDialog("Запустить выпечку");
    }
    if (name === "Техкарты") await checkDialog("Новая карта");
    if (name === "Обмен") await checkDialog("Привязать код");
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await page
    .getByRole("button", { name: "Смена пекаря", exact: true })
    .press("Enter");
  await expect(
    page.getByRole("heading", { name: "Смена пекаря" }),
  ).toBeVisible();
  await assess(page, "Узкий экран");
});
