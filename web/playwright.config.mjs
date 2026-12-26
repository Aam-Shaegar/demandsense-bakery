import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "tests",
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
