import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "tests",
  testMatch: process.env.DS_ENROLL
    ? "company.spec.mjs"
    : process.env.DS_CALENDAR
      ? "calendar.spec.mjs"
      : process.env.DS_LATE
        ? "late.spec.mjs"
        : process.env.DS_OFFLINE
          ? "offline.spec.mjs"
          : process.env.DS_STACK
            ? "stack.spec.mjs"
            : process.env.DS_REPLAY
              ? "replay.spec.mjs"
              : ["access.spec.mjs", "counter.spec.mjs"],
  reporter: "line",
  workers: 1,
  timeout: 50000,
  use: {
    baseURL: process.env.DS_URL,
    viewport: { width: 1440, height: 1010 },
    locale: "ru-RU",
    serviceWorkers: "allow",
    screenshot: "only-on-failure",
  },
});
