// Small DOM helpers. Text always goes in as text, never as HTML: a model answer is untrusted.

export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "on") for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  append(el, kids);
  return el;
}

export function append(el, kids) {
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

export function clear(el) { el.replaceChildren(); return el; }

const dateFmt = new Intl.DateTimeFormat("tr-TR", { dateStyle: "medium", timeStyle: "short", timeZone: "Europe/Istanbul" });
const timeFmt = new Intl.DateTimeFormat("tr-TR", { timeStyle: "medium", timeZone: "Europe/Istanbul" });

export function when(value) {
  if (value == null || value === "") return "—";
  const d = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  return Number.isNaN(d.getTime()) ? String(value) : dateFmt.format(d);
}

export function clock(value) {
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "—" : timeFmt.format(d);
}

export function bytes(n) {
  if (n == null) return "—";
  if (n < 1024) return `${n} B`;
  return n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
}

export function short(text, n = 12) {
  if (!text) return "—";
  const s = String(text);
  return s.length > n * 2 ? `${s.slice(0, n)}…${s.slice(-4)}` : s;
}

export function chip(text, tone = "", title) { return h("span", { class: `chip ${tone}`.trim(), title }, text); }

export function mono(text, title) { return h("span", { class: "mono break", title }, text ?? "—"); }

export function kv(rows) {
  const dl = h("dl", { class: "kv" });
  for (const row of rows) {
    if (!row) continue;
    const [k, v] = row;
    if (v === undefined) continue;
    dl.append(h("dt", { text: k }), h("dd", null, v === null || v === "" ? h("span", { class: "faint" }, "bilgi yok") : v));
  }
  return dl;
}

export function section(title, ...kids) {
  return h("section", { class: "section" }, title && h("div", { class: "sec-head" }, h("h2", { text: title })), kids);
}

export function loading() {
  return h("div", { class: "skeleton", role: "status", "aria-label": "Yükleniyor" }, h("i"), h("i"), h("i"));
}

export function progress(text) {
  return h("div", { class: "progress", role: "status" }, h("span", { class: "spinner" }), h("span", { text }));
}

export function empty(title, text) {
  return h("div", { class: "state empty" }, h("strong", { text: title }), text && h("span", { text }));
}

export function notice(tone, title, text) {
  return h("div", { class: `state ${tone}`, role: tone === "error" ? "alert" : "status" },
    h("strong", { text: title }), text && h("span", { text }));
}

export function errorState(err, retry) {
  const box = h("div", { class: "state error", role: "alert" },
    h("strong", { text: err?.title || "İşlem tamamlanamadı" }),
    h("span", { text: err?.message || String(err) }));
  if (err?.detail) box.append(h("div", { class: "detail", text: err.detail }));
  if (retry) box.append(h("div", { class: "row" }, h("button", { class: "btn ghost small", type: "button", on: { click: retry } }, "Yeniden dene")));
  return box;
}

export function copyButton(text, label = "Kopyala") {
  const btn = h("button", { class: "btn ghost small", type: "button" }, label);
  btn.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(text); btn.textContent = "Kopyalandı"; }
    catch { btn.textContent = "Kopyalanamadı"; }
    setTimeout(() => { btn.textContent = label; }, 1600);
  });
  return btn;
}

export function sleep(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(new DOMException("aborted", "AbortError"));
    const t = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => { clearTimeout(t); reject(new DOMException("aborted", "AbortError")); }, { once: true });
  });
}

export const isAbort = (e) => e?.name === "AbortError";
