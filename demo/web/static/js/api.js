// All calls go to this server. It adds the persona token; the browser never holds one.
import { sleep } from "./ui.js";

export class ApiError extends Error {
  constructor(status, message, detail) {
    super(message);
    this.status = status;
    this.detail = detail;
    this.title = TITLES[status] || "İşlem tamamlanamadı";
  }
}

const TITLES = {
  400: "İstek geçersiz", 403: "Erişim yok", 404: "Bulunamadı", 409: "Haklar değişti",
  429: "Model şu an yoğun", 502: "Kütüphane çekirdeği yanıt vermedi", 503: "Servis şu an hazır değil",
};

async function parse(res) {
  const text = await res.text();
  const type = res.headers.get("content-type") || "";
  if (type.includes("json")) { try { return text ? JSON.parse(text) : null; } catch { /* fall through */ } }
  return text;
}

async function request(url, opts = {}) {
  let res;
  try {
    res = await fetch(url, { ...opts, headers: { Accept: "application/json", ...(opts.body ? { "Content-Type": "application/json" } : {}) }, body: opts.body ? JSON.stringify(opts.body) : undefined });
  } catch (e) {
    if (e?.name === "AbortError") throw e;
    throw new ApiError(0, "Sunucuya ulaşılamadı. Bağlantını kontrol edip yeniden dene.");
  }
  let data = await parse(res);
  if (!res.ok && typeof data === "string" && data.startsWith("{")) { try { data = JSON.parse(data); } catch { /* keep the text */ } }
  if (!res.ok) {
    const raw = typeof data === "string" ? data : data?.error;
    const detail = typeof raw === "string" ? raw : undefined;
    throw new ApiError(res.status, explain(res.status, detail), [400, 409].includes(res.status) ? detail : undefined);
  }
  return data;
}

function explain(status, detail) {
  if (status === 403) return "Bu kullanıcının bu kaynağı görme hakkı yok. Bu, demonun beklenen davranışı olabilir.";
  if (status === 404) return detail && /erased/.test(detail) ? "Bu içerik yasal silme ile kaldırıldı." : "Böyle bir kayıt yok ya da bu kullanıcı göremiyor.";
  if (status === 429) return /open jobs/.test(detail || "") ? "Bu kullanıcının üç sorusu zaten sırada; biri bitince yeniden dene." : detail || "Biraz bekleyip yeniden dene.";
  if (status === 502) return "Model hizmeti ya da çekirdek yanıt vermedi; biraz sonra yeniden dene.";
  if (status === 503) return detail || "Demo verisi hazırlanıyor; birkaç dakika sonra yeniden dene.";
  return detail || `Beklenmeyen yanıt (HTTP ${status}).`;
}

const qs = (params) => {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) for (const x of [].concat(v)) if (x != null) p.append(k, x);
  const s = p.toString();
  return s ? `?${s}` : "";
};

export const own = (path, params, signal) => request(`api/${path}${qs(params)}`, { signal });

export function core(persona) {
  const base = `api/k/${persona}/v1/`;
  return {
    get: (path, params, signal) => request(base + path + qs(params), { signal }),
    post: (path, body, signal) => request(base + path, { method: "POST", body: body ?? {}, signal }),
    persona,
  };
}

// A call that uses the model may wait on the server for its turn. `onWait()` runs while calls wait there.
export async function inQueue(call, onWait, signal) {
  let done = false;
  (async () => {
    for (;;) {
      await sleep(1500, signal);
      if (done) return;
      const queue = await own("sira", null, signal);
      if (!done && queue.waiting) onWait();
    }
  })().catch(() => {}); // only a hint: the call itself reports its errors
  try { return await call; } finally { done = true; }
}

// The long call: ask as a background job and poll it. `onStatus(status, elapsedMs)` reports progress: "waiting" (on the
// server, no job yet), then the status of the job. The question is sent once: one question makes one job. `timeoutMs` is
// for everything: the time in the queues (with 3 open jobs, the last one may wait for two others), and a request that
// never ends. The server cancels a job after 300 s, so the page gives up first and cancels it.
export async function ask(persona, question, { signal, onStatus, timeoutMs = 240000 } = {}) {
  const c = core(persona);
  const t0 = Date.now();
  const limit = AbortSignal.timeout(timeoutMs);
  const stop = signal ? AbortSignal.any([signal, limit]) : limit;
  let job = null; // the path of the job, when Core has made it
  try {
    const started = await inQueue(c.post("ask", { question }, stop), () => onStatus?.("waiting", Date.now() - t0), stop);
    if (!started?.job_id) throw new ApiError(502, "Çekirdek bir iş numarası vermedi.");
    job = `jobs/${encodeURIComponent(started.job_id)}`;
    for (;;) {
      const state = await c.get(job, null, stop);
      onStatus?.(state.status, Date.now() - t0);
      if (state.status === "succeeded") return await c.get(`${job}/result`, null, stop);
      if (state.status === "failed") throw new ApiError(502, "Cevap hazırlanamadı.", state.error);
      if (state.status === "cancelled") throw new ApiError(409, "Cevap iptal edildi.");
      await sleep(1000, stop);
    }
  } catch (e) {
    // the visitor left, the time is over, or the service is away: nobody waits for the job
    if (job && (stop.aborted || e?.status === 503)) fetch(`${base(persona)}${job}/cancel`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", keepalive: true }).catch(() => {});
    if (signal?.aborted) throw new DOMException("aborted", "AbortError");
    if (limit.aborted) throw new ApiError(503, "Cevap zamanında hazır olmadı; biraz sonra yeniden dene.");
    throw e;
  }
}
const base = (persona) => `api/k/${persona}/v1/`;

// Handle of a passage: <book>@<content_id>/<profile_id>/<path>#<ordinal>
export function parseHandle(handle) {
  const at = handle.indexOf("@");
  if (at < 0) return { book: handle, path: "", handle };
  const book = handle.slice(0, at);
  const [contentId, profileId, ...rest] = handle.slice(at + 1).split("/");
  const tail = rest.join("/");
  const hash = tail.lastIndexOf("#");
  return { book, contentId, profileId, path: hash < 0 ? tail : tail.slice(0, hash), ordinal: hash < 0 ? null : Number(tail.slice(hash + 1)), handle };
}

export const filePath = (book, contentId, path) =>
  `files/${encodeURIComponent(book)}/${encodeURIComponent(contentId)}/${path.split("/").map(encodeURIComponent).join("/")}`;
