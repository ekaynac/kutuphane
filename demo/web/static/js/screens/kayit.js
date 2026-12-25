import { own } from "../api.js";
import { h, clear, chip, mono, when, loading, empty, errorState, isAbort } from "../ui.js";

const OUTCOME = {
  ok: ["Tamam", "ok"],
  not_sent: ["Gönderilmedi: çıkış politikası", "warn"],
  failed: ["Hata", "bad"],
};

export default {
  id: "kayit",
  title: "Model kayıtları",
  group: "Kayıtlar",
  persona: false,
  proves: "Çekirdeğin modele yaptığı her çağrı kendi defterine yazılır: kim adına, hangi rota, hangi kitaplardan, ne sonuçla. Kayıtta içerik yok; kimlik ve sonuç var.",
  async render({ root, signal }) {
    let limit = 50;
    const mount = h("div", { "aria-live": "polite" });
    const select = h("select", { "aria-label": "Satır sayısı" }, [25, 50, 100, 200].map((n) => h("option", { value: n, selected: n === limit }, `Son ${n} çağrı`)));
    const reload = async () => {
      clear(mount).append(loading());
      try {
        const { rows } = await own("kayit/model-calls", { limit }, signal);
        clear(mount).append(view(rows));
      } catch (e) {
        if (!isAbort(e)) clear(mount).append(errorState(e, reload));
      }
    };
    select.addEventListener("change", () => { limit = Number(select.value); reload(); });
    root.append(h("div", { class: "stack" },
      h("div", { class: "row" }, h("div", { class: "grow" }), select, h("button", { class: "btn ghost", type: "button", on: { click: reload } }, "Yenile")),
      mount));
    reload();
  },
};

function view(rows) {
  if (!rows.length) return empty("Henüz model çağrısı yok", "Bir soru sorduğunda ya da arama yaptığında çağrılar burada görünür.");
  const counts = { ok: 0, not_sent: 0, failed: 0 };
  const routes = new Map();
  for (const r of rows) { counts[r.outcome] = (counts[r.outcome] || 0) + 1; routes.set(r.route, (routes.get(r.route) || 0) + 1); }
  return h("div", { class: "stack" },
    h("div", { class: "row" },
      chip(`${rows.length} çağrı`), chip(`${counts.ok} tamam`, "ok"),
      counts.not_sent ? chip(`${counts.not_sent} politika gereği gönderilmedi`, "warn") : null,
      counts.failed ? chip(`${counts.failed} hata`, "bad") : null,
      [...routes].map(([route, n]) => chip(`${route} × ${n}`, "info"))),
    h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, ["Zaman", "Rota", "Model", "Çağıran", "Adına", "Kaynak kitaplar", "Sonuç"].map((t) => h("th", { text: t })))),
      h("tbody", null, rows.map((r) => {
        const [text, tone] = OUTCOME[r.outcome] || [r.outcome, ""];
        return h("tr", null,
          h("td", { class: "nowrap" }, when(r.at)),
          h("td", null, mono(r.route)),
          h("td", null, mono(r.model)),
          h("td", null, mono(r.principal)),
          h("td", null, r.on_behalf_of ? mono(r.on_behalf_of) : h("span", { class: "faint" }, "—")),
          h("td", null, h("span", { class: "chips" }, (r.source_books || []).map((b) => chip(b)))),
          h("td", null, chip(text, tone), r.http_status && r.outcome !== "ok" ? h("div", { class: "small muted", text: `HTTP ${r.http_status}` }) : null, r.error && r.outcome === "failed" ? h("div", { class: "small muted break", text: r.error }) : null));
      })))),
    h("p", { class: "small faint" }, "Not: çekirdek bu sürümde çağrının amacını (cevap, arama, dizinleme) ayrı bir sütunda tutmaz; rota ve kaynak kitaplar kaydın kendisidir."));
}
