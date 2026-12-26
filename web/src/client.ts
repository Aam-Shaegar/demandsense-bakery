export class Failure extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function api<T>(
  path: string,
  store?: string,
  method = "GET",
  payload?: unknown,
  revision?: number,
): Promise<T> {
  const headers: Record<string, string> = { "X-Requested-With": "DemandSense" };
  if (store) headers["X-Store"] = store;
  if (path.endsWith("/replan")) headers["Idempotency-Key"] = uid();
  if (payload !== undefined) headers["Content-Type"] = "application/json";
  if (revision !== undefined) headers["If-Match"] = '"' + revision + '"';
  let response: Response;
  try {
    response = await fetch("/api/v1/" + path, {
      method,
      headers,
      body: payload === undefined ? undefined : JSON.stringify(payload),
      cache: "no-store",
      signal: AbortSignal.timeout(path.endsWith("replan") ? 65000 : 12000),
    });
  } catch {
    throw new Failure(
      0,
      "Нет связи с сервером. Проверьте подключение и повторите.",
    );
  }
  if (!response.ok) {
    const type = response.headers.get("content-type") || "";
    const detail = type.includes("json")
      ? (await response.json()).detail
      : null;
    throw new Failure(
      response.status,
      typeof detail === "string"
        ? detail
        : "Запрос не выполнен, код " + response.status,
    );
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

export const uid = () => crypto.randomUUID();
export const date = (text: string | number) => new Date(text).getTime();
export const iso = (value: number) => new Date(value).toISOString();
export const rub = (value: number) =>
  new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 }).format(
    value / 100,
  ) + " ₽";
export const time = (value: string | number, tz: string) =>
  new Date(value).toLocaleTimeString("ru-RU", {
    hour: "2-digit",
    minute: "2-digit",
    timeZone: tz,
  });
export const day = (value: string | number, tz: string) =>
  new Date(value).toLocaleDateString("ru-RU", {
    day: "numeric",
    month: "long",
    weekday: "short",
    timeZone: tz,
  });
export const elapsed = (ms: number) =>
  [
    Math.floor(ms / 3600000),
    Math.floor(ms / 60000) % 60,
    Math.floor(ms / 1000) % 60,
  ]
    .map((v) => String(v).padStart(2, "0"))
    .join(":");
export const num = (f: FormData, key: string) => Number(f.get(key));
export const field = (f: FormData, key: string) =>
  String(f.get(key) ?? "").trim();
export const message = (e: unknown) =>
  e instanceof Error ? e.message : "Не удалось завершить действие";
export function instant(start: string, tz: string, hhmm: string): string {
  for (let i = 0; i < 1440; i += 1) {
    const value = date(start) + 60000 * i;
    if (time(value, tz) === hhmm) return iso(value);
  }
  throw new Error("Проверьте время в часовом поясе точки");
}
