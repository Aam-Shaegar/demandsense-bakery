import { test, expect } from "@playwright/test";
import { mkdir } from "node:fs/promises";
test("Рабочая сборка и назначение учебной версии", async ({
  page,
  context,
}) => {
  const folder = process.env.DS_PREVIEW;
  await mkdir(folder, { recursive: true });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const html = await page.goto("/?training");
  expect(html.headers()["content-security-policy"]).toContain(
    "frame-ancestors 'none'",
  );
  await expect(page.getByRole("heading", { name: "План дня" })).toBeVisible();
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
  const state = await (await context.request.get("/api/v1/models")).json();
  expect(state.state.phase).toBe("pilot");
  expect(state.versions[0].passed).toBeTruthy();
  const response = page.waitForResponse((r) => r.url().endsWith("/replan"));
  await page.getByRole("button", { name: "Пересчитать", exact: true }).click();
  const answer = await response;
  expect(answer.status(), await answer.text()).toBe(200);
  const draft = await answer.json();
  expect(draft.model).toBe(state.state.active);
  expect(draft.advice.forecast.source).toBe("model");
  expect(draft.advice.forecast.items.length).toBe(4);
  await expect(page.getByText("Черновик · v" + draft.revision)).toBeVisible();
  await page.getByRole("button", { name: "Закрыть сообщение" }).click();
  await page.screenshot({ path: folder + "/stack.png", fullPage: true });
  await page.getByRole("button", { name: "Утвердить", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "Выдать задания пекарю" }),
  ).toBeVisible();
  await page.screenshot({ path: folder + "/stack-review.png", fullPage: true });
  console.log(
    JSON.stringify({
      version: draft.model,
      solver: draft.solver,
      snapshot: draft.snapshot,
      loads: draft.loads.length,
      revision: draft.revision,
      delta: draft.advice.margin,
      trace: answer.headers()["x-request-id"],
    }),
  );
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Обмен", exact: true }).click();
  await page.getByText(/Реестр моделей/).click();
  await expect(page.getByText(/Снижение WAPE/).first()).toBeVisible();
  await page.getByRole("button", { name: "Вернуть предыдущую модель" }).click();
  await expect(
    page.getByRole("dialog", { name: "Подтвердите возврат" }),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await page.screenshot({ path: folder + "/stack-model.png", fullPage: true });
  const after = await (await context.request.get("/api/v1/models")).json();
  expect(after.state).toEqual(state.state);
  expect(errors).toEqual([]);
});
