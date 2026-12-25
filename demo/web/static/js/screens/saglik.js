import { core, own } from "../api.js";
import { PERSONA } from "../labels.js";
import { h, clear, chip, mono, when, kv, loading, errorState, isAbort } from "../ui.js";

export default {
  id: "saglik",
  title: "Sağlık",
  group: "Sistem",
  persona: false,
  proves: "Demonun ayakta ve taze olduğunu tek bakışta gösterir: çekirdek yanıt veriyor mu, veri ne zaman yüklendi, ne zaman sıfırlanacak, jetonlar hangi kimlikle çalışıyor.",
  async render({ root, signal }) {
    const mount = h("div", { "aria-live": "polite" });
    root.append(mount);
    const load = async () => {
      clear(mount).append(loading());
      try {
        const d = await own("durum", null, signal);
        const ids = await Promise.all(["ayse", "misafir", "asistan", "kurator"].map((p) =>
          core(p).get("whoami", null, signal).then((w) => ({ p, w }), (e) => { if (isAbort(e)) throw e; return { p, e }; })));
        clear(mount).append(view(d, ids, signal));
      } catch (e) {
        if (!isAbort(e)) clear(mount).append(errorState(e, load));
      }
    };
    load();
  },
};

function countdown(target, signal) {
  const el = h("span", { class: "tnum" });
  const tick = () => {
    const ms = new Date(target) - Date.now();
    if (Number.isNaN(ms)) { el.textContent = ""; return; }
    if (ms <= 0) { el.textContent = "sıfırlama şimdi ya da çok yakında"; return; }
    const m = Math.floor(ms / 60000);
    el.textContent = `${Math.floor(m / 60)} sa ${m % 60} dk sonra`;
  };
  tick();
  const t = setInterval(tick, 15000);
  signal.addEventListener("abort", () => clearInterval(t), { once: true });
  return el;
}

function view(d, ids, signal) {
  const ready = d.ready;
  const ok = d.core?.ok && !!ready;
  return h("div", { class: "stack" },
    h("section", { class: "section stack" },
      h("div", { class: `light` }, h("span", { class: `dot ${ok ? "ok" : "bad"}` }), ok ? "Her şey hazır" : !d.core?.ok ? "Çekirdek yanıt vermiyor" : "Veri henüz hazır değil"),
      kv([
        ["Çekirdek", d.core?.ok ? chip("yanıt veriyor", "ok") : chip(d.core?.error || `HTTP ${d.core?.http ?? "—"}`, "bad")],
        ["Çekirdek sürümü", ready?.core_version ? mono(ready.core_version) : null],
        ["Veri yüklendi", ready?.seed_at ? when(ready.seed_at) : null],
        ["Sonraki sıfırlama", ready?.next_reset ? h("span", null, when(ready.next_reset), " · ", countdown(ready.next_reset, signal)) : null],
        ["Örnek kitaplar", Array.isArray(ready?.books) ? h("span", { class: "chips" }, ready.books.map((b) => chip(typeof b === "string" ? b : b.book ?? b.slug ?? JSON.stringify(b)))) : null],
        ["Örnek paket", ready && ready.import_id != null ? `kayıt #${ready.import_id}` : null],
        ["Sunucu saati", when(d.server_time)],
      ])),
    h("section", { class: "section" },
      h("div", { class: "sec-head" }, h("h2", { text: "Kimlikler" }), h("span", { class: "small muted", text: "Her jetonu çekirdek kendisi doğrular; kimlik başlıkla değiştirilemez." })),
      h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Demo kullanıcısı", "Çekirdeğin gördüğü kimlik", "Adına çalıştığı", "Durum"].map((t) => h("th", { text: t })))),
        h("tbody", null, ids.map(({ p, w, e }) => h("tr", null,
          h("td", null, h("strong", { text: PERSONA[p].name }), h("div", { class: "small muted", text: PERSONA[p].role })),
          h("td", null, w ? mono(w.principal) : "—"),
          h("td", null, w?.on_behalf_of ? mono(w.on_behalf_of) : h("span", { class: "faint" }, "—")),
          h("td", null, w ? chip("jeton geçerli", "ok") : chip(e?.message ?? "hata", "bad")))))))));
}
