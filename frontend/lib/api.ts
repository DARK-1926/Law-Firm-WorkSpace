// Small fetch/WebSocket helpers. In production the UI is served by FastAPI on the same origin (API = "").
export const API: string = process.env.NEXT_PUBLIC_API_URL || "";

export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, code: string, detail: string) {
    super(detail);
    this.status = status;
    this.code = code;
  }
}

export const getToken = (): string | null => (typeof window === "undefined" ? null : sessionStorage.getItem("ws_token"));
export const setToken = (t: string | null) => (t ? sessionStorage.setItem("ws_token", t) : sessionStorage.removeItem("ws_token"));

export async function api(path: string, opts: { method?: string; body?: any; form?: FormData; headers?: Record<string, string> } = {}): Promise<any> {
  const headers: Record<string, string> = { ...(opts.headers || {}) };
  const t = getToken();
  if (t) headers["Authorization"] = "Bearer " + t;
  let body: any = undefined;
  if (opts.form) body = opts.form;
  else if (opts.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(opts.body);
  }
  const r = await fetch(API + path, { method: opts.method || (body ? "POST" : "GET"), headers, body });
  if (r.status === 401 && path !== "/api/login") {
    setToken(null);
    if (typeof window !== "undefined") window.location.hash = "#/login";
  }
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("application/json") ? await r.json() : null;
  if (!r.ok) throw new ApiError(r.status, data?.code || "error", data?.detail || r.statusText);
  return data;
}

export async function apiBlob(path: string): Promise<Blob> {
  const t = getToken();
  const r = await fetch(API + path, { headers: t ? { Authorization: "Bearer " + t } : {} });
  if (!r.ok) throw new ApiError(r.status, "error", "Could not open this file.");
  return r.blob();
}

export async function download(path: string, filename: string) {
  const b = await apiBlob(path);
  const url = URL.createObjectURL(b);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export const wsUrl = (): string => (API || window.location.origin).replace(/^http/, "ws") + "/ws";

export const uid = (): string => "op-" + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
export const newBlockId = (): string => "b_" + Math.random().toString(36).slice(2, 12) + Date.now().toString(36);

// ---- inline markup helpers (only <b> and <i>; & < > escaped) live in markup.ts so they can be tested
export { esc, unesc, plain, toEdit, fromEdit, hasBrokenTag, editOffset, plainOffset, moveCaret, applyStyle } from "./markup";
export function markupToHtml(m: string): string {
  return m; // markup only contains <b>/<i> and escaped text, so it is already safe HTML
}
export const fmtTime = (ts: number) => new Date(ts * 1000).toLocaleString();
