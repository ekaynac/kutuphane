import { core } from "../api.js";
import { PERSONA } from "../labels.js";
import { h, clear, chip, when, loading, empty, errorState, notice, isAbort } from "../ui.js";

export default {
  id: "akis",
  title: "Haber akışı",
  group: "Kayıtlar",
  persona: true,
  proves: "Kitaplarda ne değiştiğini yoklamadan, ucuzca öğrenirsin: akış yalnızca okuma hakkı olan kitapları anlatır ve model çağırmaz.",
  async render({ root, persona, signal }) {
    root.append(loading());
    try {
      const xml = await core(persona).get("feed", null, signal);
      clear(root).append(view(xml, persona));
    } catch (e) {
      if (isAbort(e)) return;
      clear(root).append(e.status === 404
        ? notice("warn", "Bu özellik bir sonraki sürümde (v1.1.1'de yok)", "Haber akışı çekirdeğin sonraki sürümünde gelecek. Vitrin v1.1.1 çalıştırdığı için bu uç şimdilik 404 veriyor; ekran, sürüm yükselince kendiliğinden dolacak.")
        : errorState(e));
    }
  },
};

const text = (el, sel) => el.querySelector(sel)?.textContent?.trim() || "";

function view(xml, persona) {
  if (typeof xml !== "string") return empty("Akış beklenen biçimde değil", "Çekirdek Atom (XML) yerine başka bir yanıt verdi.");
  const doc = new DOMParser().parseFromString(xml, "application/xml");
  if (doc.querySelector("parsererror")) return empty("Akış okunamadı", "Çekirdeğin yanıtı geçerli bir Atom belgesi değil.");
  const entries = [...doc.querySelectorAll("entry")];
  const title = text(doc.documentElement, ":scope > title");
  if (!entries.length) return empty("Akışta henüz kayıt yok", `${PERSONA[persona].short} için okunabilen kitaplarda yeni bir değişiklik yok.`);
  return h("div", { class: "stack" },
    h("div", { class: "row small muted" }, title && h("strong", { text: title }), chip(`${entries.length} kayıt`), text(doc.documentElement, ":scope > updated") && `Güncelleme: ${when(text(doc.documentElement, ":scope > updated"))}`),
    h("ol", { class: "timeline" }, entries.map((e) => {
      const link = e.querySelector("link")?.getAttribute("href");
      const cats = [...e.querySelectorAll("category")].map((c) => c.getAttribute("term") || c.getAttribute("label")).filter(Boolean);
      return h("li", { class: "tl-item" },
        h("div", { class: "tl-meta" }, h("strong", { text: text(e, "title") || "(başlıksız)" }), text(e, "updated") && h("span", { class: "small muted", text: when(text(e, "updated")) }), cats.map((c) => chip(c))),
        (text(e, "summary") || text(e, "content")) && h("p", { class: "tl-text", text: text(e, "summary") || text(e, "content") }),
        text(e, "author > name") && h("div", { class: "small muted", text: `Yazan: ${text(e, "author > name")}` }),
        link && /^https?:/.test(link) ? h("a", { class: "small", href: link, rel: "noreferrer noopener", text: link }) : null);
    })));
}
