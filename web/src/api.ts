const CSRF_KEY = "tm_csrf";

export type NoticeDoc = {
  version: string;
  invited_only: boolean;
  map: { client_tiles: boolean; js_api: boolean; tile_cache: boolean; display: string; server_rest: string; response_cache: string; mcp: string };
  fonts: { cjk_ready: boolean; missing_cjk_action: string; ui: { family: string; license: string; source: string; use: string }[]; export: { family: string; license: string; installed: boolean; cjk: boolean }[] };
  privacy: { location_default: boolean; vision_default: boolean; logs: string; delete: string; google_fonts: string };
  scope: { no_booking: boolean; no_payment_proxy: boolean; stage?: string; profile?: string };
  fees: { art_max_fen: number; art_max_attempts: number; unknown_billing: string };
  trial: { script: string[]; success: string; target: string };
  business_now?: string;
  timezone?: string;
};

export function csrfToken() {
  return sessionStorage.getItem(CSRF_KEY) || "";
}

export function setCsrf(token: string) {
  sessionStorage.setItem(CSRF_KEY, token);
}

export function clearCsrf() {
  sessionStorage.removeItem(CSRF_KEY);
}

export async function api(path: string, init: RequestInit = {}) {
  const headers = new Headers(init.headers);
  const method = (init.method || "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD") {
    if (!headers.has("X-CSRF-Token")) headers.set("X-CSRF-Token", csrfToken());
    if (!headers.has("Idempotency-Key")) headers.set("Idempotency-Key", crypto.randomUUID().replaceAll("-", ""));
  }
  if (init.body && typeof init.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return fetch(path, { ...init, headers, credentials: "include" });
}

export async function readJson<T>(response: Response): Promise<T> {
  const body = (await response.json()) as T;
  if (!response.ok) {
    const error = body as { error?: { code?: string } };
    throw new Error(error.error?.code || `HTTP_${response.status}`);
  }
  return body;
}

export async function fetchNotices() {
  const response = await api("/api/v1/notices");
  return readJson<NoticeDoc>(response);
}

export async function login(username: string, password: string) {
  const response = await api("/api/v1/sessions", { method: "POST", body: JSON.stringify({ username, password }) });
  const body = await readJson<{ csrf_token: string }>(response);
  setCsrf(body.csrf_token);
  return body;
}

export async function restoreSession() {
  const response = await api("/api/v1/sessions/current");
  if (response.status === 401) {
    clearCsrf();
    return null;
  }
  const body = await readJson<{ authenticated: boolean; csrf_token: string }>(response);
  setCsrf(body.csrf_token);
  return body;
}

export async function logout() {
  const response = await api("/api/v1/sessions/current", { method: "DELETE" });
  clearCsrf();
  if (response.status === 401) return;
  await readJson(response);
}
