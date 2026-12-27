import { test, expect } from "@playwright/test";
import { mkdir, writeFile } from "node:fs/promises";

test("Подготовка, выпуск, витрина и списание без связи до конца смены", async ({
  page,
  context,
}) => {
  const folder = process.env.DS_PREVIEW;
  await mkdir(folder, { recursive: true });
  const failures = [];
  page.on("pageerror", (e) => failures.push(e.message));
  const packet = () =>
    page.evaluate(
      () =>
        new Promise((resolve, reject) => {
          const db = indexedDB.open("demandsense", 1);
          db.onerror = () => reject(db.error);
          db.onsuccess = () => {
            const get = db.result
              .transaction("saved")
              .objectStore("saved")
              .get("shift");
            get.onsuccess = () => {
              db.result.close();
              resolve(get.result);
            };
            get.onerror = () => reject(get.error);
          };
        }),
    );
  const time = async (hhmm) => {
    await page.clock.setFixedTime(new Date("2026-09-10T" + hhmm + ":00+03:00"));
  };
  const button = (name) => page.getByRole("button", { name, exact: true });
  const login = async (code) => {
    await page.getByLabel("Код доступа").fill(code);
    await button("Войти").click();
  };
  const pending = (n) =>
    expect(
      page.getByText("Ожидают отправки · " + n, { exact: true }),
    ).toBeVisible();
  const confirm = () => button("Подтвердить").click();
  await time("08:00");
  await page.goto("/");
  await login("oven-shift");
  const heading = page.getByRole("heading", { name: "Смена пекаря" });
  await expect(heading).toBeVisible();
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
  const saved = await packet();
  expect(saved.snapshot.view.data.approved.loads[0].card.cost).toBe(0);
  expect(saved.snapshot.view.events).toEqual([]);
  expect(saved.snapshot.view.data.balance.fulfilled).toEqual({});
  expect(saved.snapshot.view.latest).toBeNull();
  await context.setOffline(true);
  await page.reload();
  await expect(page.getByText("Офлайн", { exact: true })).toBeVisible();
  await button("Начать разморозку").click();
  await confirm();
  await pending(1);
  await page.reload();
  await expect(button("Начать расстойку")).toBeDisabled();
  await time("08:10");
  await button("Начать расстойку").click();
  await confirm();
  await pending(2);
  await expect(button("Запустить выпечку")).toBeDisabled();
  const copy = await page.locator(".prepTime").boundingBox();
  const art = await page.locator(".bake .breadArt").boundingBox();
  expect(copy.x + copy.width).toBeLessThanOrEqual(art.x);
  await page.screenshot({ path: folder + "/proofing.png", fullPage: true });
  await time("08:25");
  await button("Запустить выпечку").click();
  await confirm();
  await pending(3);
  await expect(button("Записать выход")).toBeDisabled();
  await time("08:45");
  await button("Записать выход").click();
  await page.getByLabel("Годные изделия").fill("11");
  await confirm();
  await expect(
    page.getByText("Сумма выхода и брака должна быть 12"),
  ).toBeVisible();
  await page.getByLabel("Брак", { exact: true }).fill("1");
  await page.getByLabel("Причина отклонения").fill("Повреждение");
  await confirm();
  await pending(4);
  await page.reload();
  await pending(4);
  await expect(button("Выложить на витрину · 11 шт.")).toBeDisabled();
  await time("08:55");
  await button("Выложить на витрину · 11 шт.").click();
  await confirm();
  await pending(5);
  const observe = async (kind, amount) => {
    await button("Пересчёт и наличие").click();
    await page.getByLabel("Событие").selectOption(kind);
    await page.getByLabel("На витрине, шт.").fill(amount);
    await button("Записать факт").click();
  };
  await time("08:56");
  await expect(page.locator(".clock")).toHaveText("08:56");
  await observe("restock", "11");
  await pending(6);
  await time("12:00");
  await expect(page.locator(".clock")).toHaveText("12:00");
  await button("Движение").click();
  await page.getByLabel("Причина изменения").fill("Истёк срок");
  await button("Зарегистрировать").click();
  await pending(7);
  await time("18:29");
  await page.reload();
  await pending(7);
  await observe("empty", "0");
  await pending(8);
  await expect(page.getByText("Выложено · 11 шт.")).toBeVisible();
  await page.screenshot({
    path: folder + "/offline-shift.png",
    fullPage: true,
  });
  await time("18:30");
  await expect(heading).toHaveCount(0);
  await expect(page.getByText(/Срок плана истёк/)).toBeVisible();
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Вход в пекарню" }),
  ).toBeVisible();
  const locked = await packet();
  expect(Object.keys(locked).sort()).toEqual(["owner", "pending"]);
  expect(locked.pending).toHaveLength(8);
  await writeFile(process.env.DS_OFFLINE, "end");
  const verify = page.waitForResponse(
    (r) => r.url().endsWith("/me") && r.status() === 401,
  );
  await context.setOffline(false);
  await verify;
  await login("other-user");
  await expect(
    page.getByText(/Очередь принадлежит другому сотруднику/),
  ).toBeVisible();
  expect((await packet()).pending).toHaveLength(8);
  const delivery = page.waitForResponse((r) => r.url().endsWith("/actions"));
  await login("oven-shift");
  const receipt = await delivery;
  expect(receipt.status(), await receipt.text()).toBe(200);
  expect((await receipt.json()).accepted).toEqual(
    locked.pending.map((a) => a.key),
  );
  await expect(heading).toBeVisible();
  await expect(page.getByText("Очередь пуста")).toBeVisible();
  await expect(button("Выложено")).toBeDisabled();
  expect(await packet()).toBeUndefined();
  const resend = async (body) =>
    context.request.post("/api/v1/shifts/day/actions", {
      data: body,
      headers: { "X-Requested-With": "DemandSense" },
    });
  const result = await resend(locked.pending);
  expect(result.status()).toBe(200);
  expect(await result.json()).toEqual(await receipt.json());
  expect((await resend(Array(251).fill(locked.pending[0]))).status()).toBe(422);
  expect(failures).toEqual([]);
});
